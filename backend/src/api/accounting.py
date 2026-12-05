from __future__ import annotations

from datetime import date
from datetime import date as DateType
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.lib import entry_text
from src.auth import branch_scope
from src.auth.dependencies import CurrentUser, require_capability
from src.auth.rbac import (
    CAP_ACCOUNTING_CHART_READ,
    CAP_ACCOUNTING_CHART_WRITE,
    CAP_ACCOUNTING_JOURNAL_POST,
    CAP_ACCOUNTING_JOURNAL_REVERSE,
    CAP_ACCOUNTING_TRIAL_BALANCE_READ,
)
from src.core.db import get_db
from src.lib.doc_order import newest_first
from src.models.customer import Customer
from src.models.employee import Employee
from src.models.journal import JOURNAL_KIND_LABEL, Journal, JournalKind
from src.models.ledger import (
    Account,
    AccountNature,
    Direction,
    EntryState,
    LedgerEntry,
    LedgerLine,
    PartnerKind,
)
from src.models.role import RoleName
from src.models.supplier import Supplier
from src.services import (
    account_routing_service,
    accounting_dashboard_service,
    chart_service,
    journal_registry,
    journal_service,
    lock_date_service,
    move_registry,
    opening_balance_service,
    reconcile_service,
    secure_hash_service,
    trial_balance_service,
)
from src.services.account_routing_service import RoutingError
from src.services.chart_service import ChartError
from src.services.journal_service import JournalError, JournalLineInput
from src.services.opening_balance_service import OpeningLineInput

router = APIRouter(tags=["accounting"])


def _ensure_accounting_branch(current: CurrentUser, target_branch_id: int | None) -> None:
    if current.sees_all:
        return
    if current.branch_id != target_branch_id:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "forbidden", "message": "Out-of-branch accounting access denied."},
        )


class AccountOut(BaseModel):
    id: int
    code: str | None
    name: str | None
    parent_id: int | None
    account_type: str | None = None
    nature: AccountNature | None
    normal_side: Direction
    is_postable: bool
    is_system: bool
    active: bool
    appears_in: str | None = None
    main_level: str | None = None
    reconcilable: bool = False
    balance: Decimal
    children: list[AccountOut] | None = None
    owner_name: str | None = None
    owner_group: str | None = None
    employee: bool = False
    customer_id: int | None = None
    customer_name: str | None = None
    family: str | None = None


class AccountCreate(BaseModel):
    code: str = ""
    name: str
    parent_id: int | None = None
    nature: AccountNature
    is_postable: bool
    appears_in: str | None = None
    main_level: str | None = None


class AccountUpdate(BaseModel):
    name: str | None = None
    active: bool | None = None
    reconcilable: bool | None = None
    appears_in: str | None = None
    main_level: str | None = None


class JournalLineIn(BaseModel):
    account_id: int
    direction: Direction
    amount: Decimal
    statement: str | None = None
    cost_center_id: int | None = None
    cost_center_distribution: dict[str, Decimal] | None = None
    partner_kind: str | None = None
    partner_id: int | None = None


class JournalEntryCreate(BaseModel):
    date: date
    description: str = ""
    branch_id: int | None = None
    journal_id: int | None = None
    state: str = EntryState.posted.value
    partner_kind: str | None = None
    partner_id: int | None = None
    due_date: DateType | None = None
    lines: list[JournalLineIn] = Field(min_length=1)


class JournalEntryUpdate(BaseModel):
    date: DateType | None = None
    description: str | None = None
    branch_id: int | None = None
    journal_id: int | None = None
    partner_kind: str | None = None
    partner_id: int | None = None
    due_date: DateType | None = None
    lines: list[JournalLineIn] | None = None


class JournalOut(BaseModel):
    id: int
    code: str
    name: str
    kind: str
    kind_label: str
    active: bool
    is_system: bool
    sort_order: int
    restrict_mode_hash: bool = False


class JournalCreate(BaseModel):
    code: str = Field(min_length=1, max_length=12)
    name: str = Field(min_length=1, max_length=120)
    kind: str = JournalKind.general.value
    sort_order: int = 100


class JournalUpdate(BaseModel):
    name: str | None = None
    kind: str | None = None
    active: bool | None = None
    sort_order: int | None = None
    restrict_mode_hash: bool | None = None


class JournalLineOut(BaseModel):
    account_id: int
    direction: Direction
    amount: Decimal
    statement: str | None = None
    cost_center_id: int | None = None
    partner_kind: str | None = None
    partner_id: int | None = None
    date_maturity: date | None = None
    cost_center_distribution: dict[str, Decimal] | None = None
    amount_residual: Decimal | None = None
    full_reconcile_id: int | None = None


class JournalEntryOut(BaseModel):
    id: int
    entry_type: str
    date: date | None
    description: str
    branch_id: int | None
    actor_user_id: int
    reverses_entry_id: int | None
    lines: list[JournalLineOut]
    total: Decimal
    journal_id: int | None = None
    journal_code: str | None = None
    journal_name: str | None = None
    state: str = EntryState.posted.value
    number: str | None = None
    total_credit: Decimal = Decimal("0.00")
    balanced: bool = True
    move_type: str | None = None
    move_type_label: str | None = None
    partner_kind: str | None = None
    partner_id: int | None = None
    partner_name: str | None = None
    due_date: date | None = None
    manual: bool = True
    payment_state: str | None = None
    payment_state_label: str | None = None
    residual: Decimal | None = None


class OpeningLineIn(BaseModel):
    account_id: int
    amount: Decimal


class OpeningBalancesCreate(BaseModel):
    date: date
    branch_id: int | None = None
    lines: list[OpeningLineIn] = Field(min_length=1)


class TrialBalanceRowOut(BaseModel):
    account_id: int
    code: str | None
    name: str | None
    is_postable: bool
    opening: Decimal
    period_debit: Decimal
    period_credit: Decimal
    closing: Decimal
    nature: str | None = None


class TrialBalanceOut(BaseModel):
    from_: date = Field(alias="from")
    to: date
    branch_id: int | None
    rows: list[TrialBalanceRowOut]
    grand_total_debit: Decimal
    grand_total_credit: Decimal
    balanced: bool
    checks: dict = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


def _account_out(db: Session, acc: Account, *, with_children: bool = False,
                 owner_names: dict[int, str] | None = None,
                 balances: dict[int, Decimal] | None = None,
                 kids_by_parent: dict[int, list[Account]] | None = None) -> AccountOut:
    children = None
    if with_children:
        if kids_by_parent is not None:
            kids = kids_by_parent.get(acc.id, [])
        else:
            kids = db.scalars(
                select(Account).where(Account.parent_id == acc.id).order_by(Account.code)
            ).all()
        children = [_account_out(db, k, with_children=True, owner_names=owner_names,
                                 balances=balances, kids_by_parent=kids_by_parent)
                    for k in kids]
    return AccountOut(
        id=acc.id, code=acc.code, name=acc.name, parent_id=acc.parent_id,
        account_type=acc.account_type.value if acc.account_type else None, nature=acc.nature,
        normal_side=acc.normal_side, is_postable=acc.is_postable, is_system=acc.is_system,
        active=acc.active, appears_in=acc.appears_in,
        main_level=getattr(acc, "main_level", None),
        reconcilable=bool(getattr(acc, "reconcilable", False)),
        balance=(balances.get(acc.id, Decimal("0.00")) if balances is not None
                 else chart_service.account_balance(db, acc.id)), children=children,
        owner_name=(owner_names or {}).get(acc.id),
        owner_group=chart_service.owner_group_label(acc.account_type),
    )


def _partner_names(db: Session, entries) -> dict[tuple[str, int], str]:
    wanted: dict[str, set[int]] = {}
    for entry in entries:
        if entry.partner_kind and entry.partner_id:
            wanted.setdefault(entry.partner_kind, set()).add(entry.partner_id)
    if not wanted:
        return {}
    models = {
        PartnerKind.customer.value: Customer,
        PartnerKind.supplier.value: Supplier,
        PartnerKind.employee.value: Employee,
    }
    out: dict[tuple[str, int], str] = {}
    for kind, ids in wanted.items():
        model = models.get(kind)
        if model is None:
            continue
        for row_id, name in db.execute(
            select(model.id, model.name).where(model.id.in_(ids))
        ).all():
            out[(kind, int(row_id))] = name
    return out


def _entry_out(entry: LedgerEntry, partner_names: dict | None = None) -> JournalEntryOut:
    total = sum(
        (l.amount for l in entry.lines if l.direction == Direction.debit), Decimal("0.00")
    )
    total_credit = sum(
        (l.amount for l in entry.lines if l.direction == Direction.credit), Decimal("0.00")
    )
    journal = entry.journal
    return JournalEntryOut(
        id=entry.id, entry_type=entry.entry_type, date=entry.entry_date,
        description=entry_text.arabic(entry.description), branch_id=entry.branch_id, actor_user_id=entry.actor_user_id,
        reverses_entry_id=entry.reverses_entry_id,
        journal_id=entry.journal_id,
        journal_code=journal.code if journal else None,
        journal_name=journal.name if journal else None,
        state=entry.state or EntryState.posted.value,
        number=entry.number,
        total_credit=total_credit,
        balanced=(total == total_credit),
        lines=[
            JournalLineOut(account_id=l.account_id, direction=l.direction, amount=l.amount,
                           statement=l.statement, cost_center_id=l.cost_center_id,
                           cost_center_distribution=(
                               {str(d.cost_center_id): Decimal(d.percent)
                                for d in l.distributions} or None),
                           partner_kind=l.partner_kind, partner_id=l.partner_id,
                           date_maturity=l.date_maturity,
                           amount_residual=l.amount_residual,
                           full_reconcile_id=l.full_reconcile_id)
            for l in entry.lines
        ],
        total=total,
        move_type=entry.move_type,
        move_type_label=move_registry.MOVE_TYPE_LABEL.get(entry.move_type or ""),
        partner_kind=entry.partner_kind,
        partner_id=entry.partner_id,
        partner_name=(partner_names or {}).get((entry.partner_kind, entry.partner_id)),
        due_date=entry.invoice_date_due,
        payment_state=entry.payment_state,
        payment_state_label=reconcile_service.PAYMENT_STATE_LABEL.get(
            entry.payment_state or ""),
        residual=sum(
            (abs(Decimal(str(l.amount_residual))) for l in entry.lines
             if l.amount_residual is not None),
            Decimal("0.00"),
        ) if any(l.amount_residual is not None for l in entry.lines) else None,
    )


@router.get("/accounts", response_model=list[AccountOut])
def list_accounts(
    tree: bool = False,
    postable_only: bool = False,
    active: bool | None = None,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_READ)),
    db: Session = Depends(get_db),
) -> list[AccountOut]:
    stmt = branch_scope.scope(select(Account), Account, current)
    if tree:
        stmt = stmt.where(Account.parent_id.is_(None))
    if postable_only:
        stmt = stmt.where(Account.is_postable.is_(True))
    if active is not None:
        stmt = stmt.where(Account.active.is_(active))
    accounts = list(db.scalars(stmt.order_by(Account.code)).all())
    scope = accounts if not tree else list(db.scalars(
        branch_scope.scope(select(Account), Account, current)).all())
    owner_names = chart_service.bulk_owner_names(db, scope)
    balances = chart_service.bulk_balances(db, branch_scope.visible_branch_id(current))
    kids_by_parent: dict[int, list[Account]] | None = None
    if tree:
        kids_by_parent = {}
        for a in sorted(scope, key=lambda x: x.code or ""):
            if a.parent_id is not None:
                kids_by_parent.setdefault(a.parent_id, []).append(a)
    out = [_account_out(db, a, with_children=tree, owner_names=owner_names,
                        balances=balances, kids_by_parent=kids_by_parent)
           for a in accounts]
    links = chart_service.customer_account_links(db)

    def mark(rows: list[AccountOut]) -> None:
        for row in rows:
            hit = links.get(row.id)
            if hit is not None:
                row.customer_id, row.customer_name, row.family = hit
            if row.children:
                mark(row.children)

    mark(out)
    if not tree:
        staff = _employee_account_ids(db)
        for row in out:
            row.employee = row.id in staff
    return out


def _employee_account_ids(db: Session) -> set[int]:
    def key(name: str | None, branch_id: int | None) -> tuple:
        return " ".join((name or "").split()), branch_id

    people = {key(n, b) for n, b in db.execute(select(Employee.name, Employee.branch_id)).all()}
    payroll = {i for (i,) in db.execute(
        select(Employee.salary_account_id).where(Employee.salary_account_id.is_not(None))).all()}
    rows = db.execute(select(Account.id, Account.parent_id, Account.name, Account.branch_id,
                             Account.nature, Account.is_postable)).all()
    parent = {r.id: r.parent_id for r in rows}
    wage_groups = {r.id for r in rows if not r.is_postable and r.nature == AccountNature.expense
                   and any(w in (r.name or "") for w in _WAGE_WORDS)}

    def under_wages(a_id: int) -> bool:
        cur, hops = parent.get(a_id), 0
        while cur is not None and hops < 12:
            if cur in wage_groups:
                return True
            cur, hops = parent.get(cur), hops + 1
        return False

    return {r.id for r in rows
            if r.nature == AccountNature.expense and r.is_postable and r.id not in payroll
            and (key(r.name, r.branch_id) in people or under_wages(r.id))}


_WAGE_WORDS = ("اجور", "أجور", "مرتبات", "رواتب")


@router.get("/accounts/stopped-employees", response_model=list[int])
def stopped_employee_accounts(
    _: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_READ)),
    db: Session = Depends(get_db),
) -> list[int]:
    def key(name: str | None, branch_id: int | None) -> tuple:
        return " ".join((name or "").split()), branch_id

    active = {key(n, b) for n, b in db.execute(
        select(Employee.name, Employee.branch_id).where(Employee.active.is_(True))).all()}
    stopped = {key(n, b) for n, b in db.execute(
        select(Employee.name, Employee.branch_id).where(Employee.active.is_(False))).all()} - active
    if not stopped:
        return []
    return [a_id for a_id, name, branch_id in db.execute(
        select(Account.id, Account.name, Account.branch_id)
        .where(Account.nature == AccountNature.expense, Account.is_postable.is_(True))).all()
        if key(name, branch_id) in stopped]


@router.post("/accounts", response_model=AccountOut, status_code=status.HTTP_201_CREATED)
def create_account(
    body: AccountCreate,
    _: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_WRITE)),
    db: Session = Depends(get_db),
) -> AccountOut:
    try:
        acc = chart_service.create_account(
            db, code=body.code, name=body.name, nature=body.nature,
            is_postable=body.is_postable, parent_id=body.parent_id,
            appears_in=body.appears_in, main_level=body.main_level,
        )
    except ChartError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "chart_conflict", "message": str(exc)})
    db.commit()
    return _account_out(db, acc)


@router.get("/accounts/{account_id}", response_model=AccountOut)
def get_account(
    account_id: int,
    _: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_READ)),
    db: Session = Depends(get_db),
) -> AccountOut:
    acc = db.get(Account, account_id)
    if acc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "not_found", "message": "Account not found"})
    return _account_out(db, acc)


@router.patch("/accounts/{account_id}", response_model=AccountOut)
def update_account(
    account_id: int,
    body: AccountUpdate,
    _: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_WRITE)),
    db: Session = Depends(get_db),
) -> AccountOut:
    try:
        acc = chart_service.update_account(
            db, account_id=account_id, name=body.name, active=body.active,
            appears_in=body.appears_in, main_level=body.main_level,
            reconcilable=body.reconcilable,
        )
    except ChartError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "chart_conflict", "message": str(exc)})
    db.commit()
    return _account_out(db, acc)


@router.delete("/accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
def deactivate_account(
    account_id: int,
    _: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_WRITE)),
    db: Session = Depends(get_db),
) -> None:
    try:
        chart_service.deactivate_account(db, account_id=account_id)
    except ChartError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "chart_conflict", "message": str(exc)})
    db.commit()


@router.get("/journal-entries", response_model=list[JournalEntryOut])
def list_journal_entries(
    from_: date | None = Query(default=None, alias="from"),
    to: date | None = None,
    branch_id: int | None = None,
    cost_center_id: int | None = None,
    journal_id: int | None = None,
    state: str | None = None,
    partner_kind: str | None = None,
    partner_id: int | None = None,
    limit: int | None = None,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_READ)),
    db: Session = Depends(get_db),
) -> list[JournalEntryOut]:
    stmt = branch_scope.scope(
        select(LedgerEntry).where(journal_service.manual_entry_sql()),
        LedgerEntry, current,
    )
    if journal_id is not None:
        stmt = stmt.where(LedgerEntry.journal_id == journal_id)
    if state == EntryState.posted.value:
        stmt = stmt.where(
            LedgerEntry.state.is_(None) | (LedgerEntry.state == EntryState.posted.value)
        )
    elif state is not None:
        stmt = stmt.where(LedgerEntry.state == state)
    if branch_id is not None:
        stmt = stmt.where(LedgerEntry.branch_id == branch_id)
    if from_ is not None:
        stmt = stmt.where(LedgerEntry.entry_date >= from_)
    if to is not None:
        stmt = stmt.where(LedgerEntry.entry_date <= to)
    if cost_center_id is not None:
        from src.models.analytic import LedgerLineDistribution

        stmt = stmt.where(
            LedgerEntry.lines.any(
                (LedgerLine.cost_center_id == cost_center_id)
                | LedgerLine.id.in_(
                    select(LedgerLineDistribution.line_id).where(
                        LedgerLineDistribution.cost_center_id == cost_center_id)
                )
            )
        )
    if partner_kind is not None:
        stmt = stmt.where(LedgerEntry.partner_kind == partner_kind)
    if partner_id is not None:
        stmt = stmt.where(LedgerEntry.partner_id == partner_id)
    stmt = stmt.order_by(*newest_first(LedgerEntry, LedgerEntry.entry_date))
    if limit is not None and limit > 0:
        stmt = stmt.limit(limit)
    entries = list(db.scalars(stmt).all())
    names = _partner_names(db, entries)
    return [_entry_out(e, names) for e in entries]


@router.get("/journal-entries/{entry_id}", response_model=JournalEntryOut)
def get_journal_entry(
    entry_id: int,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_READ)),
    db: Session = Depends(get_db),
) -> JournalEntryOut:
    from src.auth import branch_scope as _bs

    entry = db.get(LedgerEntry, entry_id)
    if entry is not None and not _bs.may_see(current, entry):
        entry = None
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "not_found", "message": "Entry not found"})
    out = _entry_out(entry, _partner_names(db, [entry]))
    out.manual = journal_service.is_manual(db, entry)
    return out


@router.post("/journal-entries", response_model=JournalEntryOut, status_code=status.HTTP_201_CREATED)
def post_journal_entry(
    body: JournalEntryCreate,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_JOURNAL_POST)),
    db: Session = Depends(get_db),
) -> JournalEntryOut:
    branch_id = body.branch_id if body.branch_id is not None else current.branch_id
    _ensure_accounting_branch(current, branch_id)
    try:
        entry = journal_service.post_entry(
            db,
            entry_date=body.date,
            description=body.description,
            branch_id=branch_id,
            lines=[
                JournalLineInput(l.account_id, l.direction, l.amount, l.statement,
                                 l.cost_center_id, l.partner_kind, l.partner_id,
                                 l.cost_center_distribution)
                for l in body.lines
            ],
            actor_user_id=current.id,
            journal_id=body.journal_id,
            state=body.state,
            partner_kind=body.partner_kind,
            partner_id=body.partner_id,
            invoice_date_due=body.due_date,
        )
    except JournalError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            {"code": "journal_invalid", "message": str(exc)})
    db.commit()
    return _entry_out(entry, _partner_names(db, [entry]))


@router.patch("/journal-entries/{entry_id}", response_model=JournalEntryOut)
def update_journal_entry(
    entry_id: int,
    body: JournalEntryUpdate,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_JOURNAL_POST)),
    db: Session = Depends(get_db),
) -> JournalEntryOut:
    existing = db.get(LedgerEntry, entry_id)
    if existing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            {"code": "not_found", "message": "القيد غير موجود"})
    _ensure_accounting_branch(current, existing.branch_id)
    try:
        entry = journal_service.update_draft(
            db, entry_id=entry_id, actor_user_id=current.id,
            entry_date=body.date, description=body.description,
            branch_id=body.branch_id, journal_id=body.journal_id,
            partner_kind=body.partner_kind, partner_id=body.partner_id,
            invoice_date_due=body.due_date,
            lines=None if body.lines is None else [
                JournalLineInput(l.account_id, l.direction, l.amount, l.statement,
                                 l.cost_center_id, l.partner_kind, l.partner_id,
                                 l.cost_center_distribution)
                for l in body.lines
            ],
        )
    except JournalError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            {"code": "journal_invalid", "message": str(exc)})
    db.commit()
    return _entry_out(entry, _partner_names(db, [entry]))


@router.put("/journal-entries/{entry_id}", response_model=JournalEntryOut)
def replace_journal_entry(
    entry_id: int,
    body: JournalEntryCreate,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_JOURNAL_REVERSE)),
    db: Session = Depends(get_db),
) -> JournalEntryOut:
    existing = db.get(LedgerEntry, entry_id)
    if existing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            {"code": "not_found", "message": "القيد غير موجود"})
    _ensure_accounting_branch(current, existing.branch_id)
    branch_id = body.branch_id if body.branch_id is not None else existing.branch_id
    _ensure_accounting_branch(current, branch_id)
    try:
        entry = journal_service.replace_entry(
            db, entry_id=entry_id, actor_user_id=current.id,
            entry_date=body.date, description=body.description,
            branch_id=branch_id, journal_id=body.journal_id,
            partner_kind=body.partner_kind, partner_id=body.partner_id,
            invoice_date_due=body.due_date,
            lines=[
                JournalLineInput(l.account_id, l.direction, l.amount, l.statement,
                                 l.cost_center_id, l.partner_kind, l.partner_id,
                                 l.cost_center_distribution)
                for l in body.lines
            ],
        )
    except JournalError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT,
                            {"code": "journal_conflict", "message": str(exc)})
    db.commit()
    return _entry_out(entry, _partner_names(db, [entry]))


@router.delete("/journal-entries/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_journal_entry(
    entry_id: int,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_JOURNAL_REVERSE)),
    db: Session = Depends(get_db),
) -> None:
    existing = db.get(LedgerEntry, entry_id)
    if existing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            {"code": "not_found", "message": "القيد غير موجود"})
    _ensure_accounting_branch(current, existing.branch_id)
    try:
        journal_service.delete_entry(db, entry_id=entry_id, actor_user_id=current.id)
    except JournalError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT,
                            {"code": "journal_conflict", "message": str(exc)})
    db.commit()


@router.post("/journal-entries/{entry_id}/post", response_model=JournalEntryOut)
def post_draft_entry(
    entry_id: int,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_JOURNAL_POST)),
    db: Session = Depends(get_db),
) -> JournalEntryOut:
    existing = db.get(LedgerEntry, entry_id)
    if existing is not None:
        _ensure_accounting_branch(current, existing.branch_id)
    try:
        entry = journal_service.post_draft(db, entry_id=entry_id, actor_user_id=current.id)
    except JournalError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            {"code": "journal_invalid", "message": str(exc)})
    db.commit()
    return _entry_out(entry, _partner_names(db, [entry]))


@router.post("/journal-entries/{entry_id}/reset-to-draft", response_model=JournalEntryOut)
def reset_entry_to_draft(
    entry_id: int,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_JOURNAL_REVERSE)),
    db: Session = Depends(get_db),
) -> JournalEntryOut:
    existing = db.get(LedgerEntry, entry_id)
    if existing is not None:
        _ensure_accounting_branch(current, existing.branch_id)
    try:
        entry = journal_service.reset_to_draft(db, entry_id=entry_id, actor_user_id=current.id)
    except JournalError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            {"code": "journal_conflict", "message": str(exc)})
    db.commit()
    return _entry_out(entry, _partner_names(db, [entry]))


@router.post("/journal-entries/{entry_id}/cancel", response_model=JournalEntryOut)
def cancel_journal_entry(
    entry_id: int,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_JOURNAL_REVERSE)),
    db: Session = Depends(get_db),
) -> JournalEntryOut:
    existing = db.get(LedgerEntry, entry_id)
    if existing is not None:
        _ensure_accounting_branch(current, existing.branch_id)
    try:
        entry = journal_service.cancel_entry(db, entry_id=entry_id, actor_user_id=current.id)
    except JournalError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            {"code": "journal_conflict", "message": str(exc)})
    db.commit()
    return _entry_out(entry, _partner_names(db, [entry]))


def _journal_out(j: Journal) -> JournalOut:
    return JournalOut(
        id=j.id, code=j.code, name=j.name, kind=j.kind,
        kind_label=JOURNAL_KIND_LABEL.get(j.kind, j.kind),
        active=j.active, is_system=j.is_system, sort_order=j.sort_order,
        restrict_mode_hash=bool(j.restrict_mode_hash),
    )


@router.get("/journals", response_model=list[JournalOut])
def list_journals(
    active: bool | None = None,
    _: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_READ)),
    db: Session = Depends(get_db),
) -> list[JournalOut]:
    journal_registry.ensure_seeded(db)
    db.commit()
    stmt = select(Journal)
    if active is not None:
        stmt = stmt.where(Journal.active.is_(active))
    rows = db.scalars(stmt.order_by(Journal.sort_order, Journal.code)).all()
    return [_journal_out(j) for j in rows]


@router.post("/journals", response_model=JournalOut, status_code=status.HTTP_201_CREATED)
def create_journal(
    body: JournalCreate,
    _: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_WRITE)),
    db: Session = Depends(get_db),
) -> JournalOut:
    code = body.code.strip().upper()
    if db.scalar(select(Journal).where(Journal.code == code)) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            {"code": "duplicate", "message": "يوجد دفتر بالكود نفسه."})
    if body.kind not in {k.value for k in JournalKind}:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            {"code": "invalid", "message": "نوع الدفتر غير معروف."})
    journal = Journal(code=code, name=body.name.strip(), kind=body.kind,
                      sort_order=body.sort_order, is_system=False, active=True)
    db.add(journal)
    db.commit()
    db.refresh(journal)
    return _journal_out(journal)


@router.patch("/journals/{journal_id}", response_model=JournalOut)
def update_journal(
    journal_id: int,
    body: JournalUpdate,
    _: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_WRITE)),
    db: Session = Depends(get_db),
) -> JournalOut:
    journal = db.get(Journal, journal_id)
    if journal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            {"code": "not_found", "message": "الدفتر غير موجود"})
    if body.name is not None:
        journal.name = body.name.strip()
    if body.kind is not None:
        if body.kind not in {k.value for k in JournalKind}:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                {"code": "invalid", "message": "نوع الدفتر غير معروف."})
        journal.kind = body.kind
    if body.sort_order is not None:
        journal.sort_order = body.sort_order
    if body.restrict_mode_hash is not None:
        if not body.restrict_mode_hash and db.scalar(
            select(LedgerEntry.id).where(
                LedgerEntry.journal_id == journal.id,
                LedgerEntry.inalterable_hash.is_not(None),
            ).limit(1)
        ) is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {"code": "hash_locked",
                 "message": "يحتوي هذا الدفتر على قيود مؤمّنة بالتجزئة — لا يمكن إيقاف السلسلة بعد بدئها."})
        journal.restrict_mode_hash = body.restrict_mode_hash
    if body.active is not None:
        if journal.is_system and not body.active:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {"code": "system_journal", "message": "لا يمكن تعطيل دفتر النظام."})
        journal.active = body.active
    db.commit()
    db.refresh(journal)
    return _journal_out(journal)


@router.post("/journal-entries/{entry_id}/reverse", response_model=JournalEntryOut,
             status_code=status.HTTP_201_CREATED)
def reverse_journal_entry(
    entry_id: int,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_JOURNAL_REVERSE)),
    db: Session = Depends(get_db),
) -> JournalEntryOut:
    original = db.get(LedgerEntry, entry_id)
    if original is not None:
        _ensure_accounting_branch(current, original.branch_id)
    try:
        reversal = journal_service.reverse_entry(db, entry_id=entry_id, actor_user_id=current.id)
    except JournalError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "journal_conflict", "message": str(exc)})
    db.commit()
    return _entry_out(reversal, _partner_names(db, [reversal]))


@router.post("/opening-balances", response_model=JournalEntryOut, status_code=status.HTTP_201_CREATED)
def post_opening_balances(
    body: OpeningBalancesCreate,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_JOURNAL_POST)),
    db: Session = Depends(get_db),
) -> JournalEntryOut:
    if body.branch_id is not None:
        _ensure_accounting_branch(current, body.branch_id)
    try:
        entry = opening_balance_service.post_opening_balances(
            db,
            entry_date=body.date,
            branch_id=body.branch_id,
            lines=[OpeningLineInput(l.account_id, l.amount) for l in body.lines],
            actor_user_id=current.id,
        )
    except JournalError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            {"code": "opening_invalid", "message": str(exc)})
    db.commit()
    return _entry_out(entry, _partner_names(db, [entry]))


@router.get("/trial-balance-tree")
def get_trial_balance_tree(
    from_: date | None = Query(None, alias="from"),
    to: date | None = Query(None),
    branch_id: int | None = None,
    cost_center_id: int | None = None,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_TRIAL_BALANCE_READ)),
    db: Session = Depends(get_db),
) -> dict:
    from src.auth import branch_scope

    if not current.sees_all:
        branch_id = current.branch_id
    elif branch_id is None:
        branch_id = branch_scope.visible_branch_id(current)
    return trial_balance_service.trial_balance_tree(
        db, from_date=from_ or date(date.today().year, 1, 1), to_date=to or date.today(),
        branch_id=branch_id, cost_center_id=cost_center_id)


@router.get("/trial-balance", response_model=TrialBalanceOut)
def get_trial_balance(
    from_: date | None = Query(None, alias="from"),
    to: date | None = Query(None),
    branch_id: int | None = None,
    include_groups: bool = True,
    cost_center_id: int | None = None,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_TRIAL_BALANCE_READ)),
    db: Session = Depends(get_db),
) -> TrialBalanceOut:
    if not current.sees_all:
        branch_id = current.branch_id
    elif branch_id is None:
        branch_id = branch_scope.visible_branch_id(current)
    if from_ is None:
        from_ = date(2000, 1, 1)
    if to is None:
        to = date.today()
    result = trial_balance_service.trial_balance(
        db, from_date=from_, to_date=to, branch_id=branch_id, include_groups=include_groups,
        cost_center_id=cost_center_id,
    )
    return TrialBalanceOut(
        from_=result.from_date,
        to=result.to_date,
        branch_id=result.branch_id,
        rows=[
            TrialBalanceRowOut(
                account_id=r.account_id, code=r.code, name=r.name, is_postable=r.is_postable,
                opening=r.opening, period_debit=r.period_debit, period_credit=r.period_credit,
                closing=r.closing, nature=r.nature,
            )
            for r in result.rows
        ],
        grand_total_debit=result.grand_total_debit,
        grand_total_credit=result.grand_total_credit,
        balanced=result.balanced,
        checks=result.checks,
    )


class RoutingOut(BaseModel):
    role: str
    label: str
    account_id: int
    account_code: str | None = None
    account_name: str | None = None
    source: str
    nature_warning: str | None = None


class RoutingIn(BaseModel):
    role: str
    account_id: int | None = None


@router.get("/account-routing", response_model=list[RoutingOut])
def read_account_routing(
    branch_id: int | None = None,
    _: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_READ)),
    db: Session = Depends(get_db),
) -> list[RoutingOut]:
    rows = account_routing_service.current_routing(db, branch_id=branch_id)
    db.commit()
    return [RoutingOut(**r) for r in rows]


@router.put("/account-routing", response_model=list[RoutingOut])
def set_account_routing(
    body: RoutingIn,
    branch_id: int | None = None,
    _: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_WRITE)),
    db: Session = Depends(get_db),
) -> list[RoutingOut]:
    try:
        account_routing_service.set_routing(
            db, body.role, account_id=body.account_id, branch_id=branch_id)
    except RoutingError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            {"code": "routing_invalid", "message": str(exc)}) from exc
    rows = account_routing_service.current_routing(db, branch_id=branch_id)
    db.commit()
    return [RoutingOut(**r) for r in rows]


class LockDatesOut(BaseModel):
    fiscalyear_lock_date: DateType | None = None
    period_lock_date: DateType | None = None
    payment_terms_days: int = 0


class LockDatesIn(BaseModel):
    fiscalyear_lock_date: DateType | None = None
    period_lock_date: DateType | None = None
    payment_terms_days: int | None = None
    note: str | None = None


@router.get("/accounting/lock-dates", response_model=LockDatesOut)
def get_lock_dates(
    _: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_READ)),
    db: Session = Depends(get_db),
) -> LockDatesOut:
    row = lock_date_service.get_settings(db)
    db.commit()
    return LockDatesOut(fiscalyear_lock_date=row.fiscalyear_lock_date,
                        period_lock_date=row.period_lock_date,
                        payment_terms_days=int(row.payment_terms_days or 0))


@router.put("/accounting/lock-dates", response_model=LockDatesOut)
def set_lock_dates(
    body: LockDatesIn,
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_WRITE)),
    db: Session = Depends(get_db),
) -> LockDatesOut:
    if not current.is_admin:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "forbidden", "message": "أقفال التواريخ لمدير النظام والمالك فقط."})
    row = lock_date_service.set_lock_dates(
        db, actor_user_id=current.id,
        fiscalyear_lock_date=body.fiscalyear_lock_date,
        period_lock_date=body.period_lock_date,
        note=body.note,
    )
    if body.payment_terms_days is not None:
        if body.payment_terms_days < 0:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                {"code": "invalid", "message": "لا يمكن أن تكون مهلة السداد بالسالب."})
        row.payment_terms_days = body.payment_terms_days
    db.commit()
    return LockDatesOut(fiscalyear_lock_date=row.fiscalyear_lock_date,
                        period_lock_date=row.period_lock_date,
                        payment_terms_days=int(row.payment_terms_days or 0))


class JournalIntegrityOut(BaseModel):
    journal_id: int
    journal_code: str
    journal_name: str
    restricted: bool
    entries: int
    first_number: str | None = None
    last_number: str | None = None
    first_date: DateType | None = None
    last_date: DateType | None = None
    intact: bool
    broken_entry_id: int | None = None
    broken_number: str | None = None
    problems: list[str] = []


@router.get("/accounting/integrity", response_model=list[JournalIntegrityOut])
def check_integrity(
    _: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_TRIAL_BALANCE_READ)),
    db: Session = Depends(get_db),
) -> list[JournalIntegrityOut]:
    return [JournalIntegrityOut(**vars(r)) for r in secure_hash_service.check_all(db)]


@router.get("/accounting/dashboard", response_model=dict)
def accounting_dashboard(
    current: CurrentUser = Depends(require_capability(CAP_ACCOUNTING_CHART_READ)),
    db: Session = Depends(get_db),
) -> dict:
    from src.auth import branch_scope

    return accounting_dashboard_service.dashboard(
        db, branch_id=branch_scope.visible_branch_id(current))
