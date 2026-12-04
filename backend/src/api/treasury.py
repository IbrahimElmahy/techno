from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import String, cast, exists, select
from sqlalchemy.orm import Session, aliased, selectinload

from src.lib import entry_text
from src.auth import branch_scope
from src.auth.dependencies import CurrentUser, require_capability
from src.auth.rbac import CAP_LEDGER_POST, CAP_LEDGER_READ, CAP_LEDGER_REVERSE, CAP_TREASURY_READ
from src.core.db import get_db
from src.lib.doc_order import newest_first
from src.models.ledger import Account, AccountType, Direction, LedgerEntry
from src.services import audit_service, ledger_service
from src.services.ledger_service import LedgerError, LineInput

router = APIRouter(tags=["treasury"])


def get_or_create_treasury_account(db: Session) -> Account:
    acc = db.scalar(select(Account).where(Account.account_type == AccountType.treasury))
    if acc is None:
        acc = Account(account_type=AccountType.treasury, owner_ref=None, normal_side=Direction.debit)
        db.add(acc)
        db.flush()
    return acc


class BalanceOut(BaseModel):
    account_id: int
    balance: Decimal


class AccountOut(BaseModel):
    id: int
    account_type: AccountType
    owner_ref: int | None
    normal_side: Direction
    active: bool


class LineIn(BaseModel):
    account_id: int
    direction: Direction
    amount: Decimal


class LedgerEntryCreate(BaseModel):
    entry_type: str
    description: str = ""
    branch_id: int | None = None
    rep_id: int | None = None
    lines: list[LineIn]


class LineOut(BaseModel):
    id: int
    account_id: int
    direction: Direction
    amount: Decimal


class LedgerEntryOut(BaseModel):
    id: int
    entry_type: str
    description: str
    actor_user_id: int
    rep_id: int | None
    branch_id: int | None
    reverses_entry_id: int | None
    reversed: bool = False
    lines: list[LineOut]


def _entry_out(entry: LedgerEntry, reversed_ids: set[int] | None = None) -> LedgerEntryOut:
    return LedgerEntryOut(
        reversed=entry.id in (reversed_ids or ()),
        id=entry.id,
        entry_type=entry.entry_type,
        description=entry_text.arabic(entry.description),
        actor_user_id=entry.actor_user_id,
        rep_id=entry.rep_id,
        branch_id=entry.branch_id,
        reverses_entry_id=entry.reverses_entry_id,
        lines=[
            LineOut(id=l.id, account_id=l.account_id, direction=l.direction, amount=l.amount)
            for l in entry.lines
        ],
    )


@router.get("/treasury/balance", response_model=BalanceOut)
def treasury_balance(
    current: CurrentUser = Depends(require_capability(CAP_TREASURY_READ)),
    db: Session = Depends(get_db),
) -> BalanceOut:
    from src.auth import branch_scope
    from src.models.treasury import Treasury

    acc = get_or_create_treasury_account(db)
    db.commit()
    branch_id = branch_scope.visible_branch_id(current)
    stmt = select(Treasury.account_id).where(
        Treasury.active.is_(True), Treasury.account_id.is_not(None))
    if branch_id is not None:
        stmt = stmt.where(Treasury.branch_id == branch_id)
    boxes = db.scalars(stmt).all()
    if not boxes:
        return BalanceOut(account_id=acc.id, balance=ledger_service.balance_of(db, acc.id))
    total = sum((ledger_service.balance_of(db, a) or Decimal("0") for a in boxes), Decimal("0"))
    return BalanceOut(account_id=acc.id, balance=total)


@router.post("/ledger/entries", response_model=LedgerEntryOut, status_code=status.HTTP_201_CREATED)
def post_ledger_entry(
    body: LedgerEntryCreate,
    current: CurrentUser = Depends(require_capability(CAP_LEDGER_POST)),
    db: Session = Depends(get_db),
) -> LedgerEntryOut:
    try:
        entry = ledger_service.post_entry(
            db,
            entry_type=body.entry_type,
            actor_user_id=current.id,
            lines=[LineInput(l.account_id, l.direction, l.amount) for l in body.lines],
            description=body.description,
            rep_id=body.rep_id,
            branch_id=body.branch_id,
        )
    except LedgerError as exc:
        raise HTTPException(422, {"code": "ledger_invalid", "message": str(exc)})
    audit_service.record(
        db, action="ledger.post", actor_user_id=current.id, entity_type="ledger_entry",
        entity_id=entry.id, after={"entry_type": entry.entry_type},
    )
    db.commit()
    return _entry_out(entry)


@router.get("/ledger/entries", response_model=list[LedgerEntryOut])
def list_ledger_entries(
    account_id: int | None = None,
    branch_id: list[int] | None = Query(default=None),
    entry_type: list[str] | None = Query(default=None),
    reversal: str | None = None,
    q: str | None = None,
    limit: int = Query(default=500, ge=1, le=5000),
    current: CurrentUser = Depends(require_capability(CAP_LEDGER_READ)),
    db: Session = Depends(get_db),
) -> list[LedgerEntryOut]:
    from src.models.ledger import LedgerLine

    stmt = branch_scope.scope(select(LedgerEntry), LedgerEntry, current)
    if branch_id:
        real = [b for b in branch_id if b]
        cond = LedgerEntry.branch_id.in_(real) if real else None
        if 0 in branch_id:
            cond = LedgerEntry.branch_id.is_(None) if cond is None else (
                cond | LedgerEntry.branch_id.is_(None))
        stmt = stmt.where(cond)
    if entry_type:
        stmt = stmt.where(LedgerEntry.entry_type.in_(entry_type))
    if reversal == "reversal":
        stmt = stmt.where(LedgerEntry.reverses_entry_id.is_not(None))
    elif reversal == "original":
        stmt = stmt.where(LedgerEntry.reverses_entry_id.is_(None))
    if account_id is not None:
        stmt = stmt.where(exists().where(LedgerLine.entry_id == LedgerEntry.id,
                                         LedgerLine.account_id == account_id))
    needle = (q or "").strip()
    if needle:
        stmt = stmt.where(LedgerEntry.description.ilike(f"%{needle}%")
                          | (cast(LedgerEntry.id, String) == needle)
                          | LedgerEntry.number.ilike(f"%{needle}%"))
    entries = db.scalars(
        stmt.options(selectinload(LedgerEntry.lines))
        .order_by(*newest_first(LedgerEntry, LedgerEntry.entry_date)).limit(limit)).all()
    ids = [e.id for e in entries]
    rev = aliased(LedgerEntry)
    reversed_ids = set(db.scalars(select(rev.reverses_entry_id).where(
        rev.reverses_entry_id.in_(ids)))) if ids else set()
    return [_entry_out(e, reversed_ids) for e in entries]


@router.get("/ledger/entry-types", response_model=list[str])
def list_entry_types(
    current: CurrentUser = Depends(require_capability(CAP_LEDGER_READ)),
    db: Session = Depends(get_db),
) -> list[str]:
    return list(db.scalars(select(LedgerEntry.entry_type).distinct().order_by(
        LedgerEntry.entry_type)))


@router.get("/ledger/accounts", response_model=list[AccountOut])
def list_accounts(
    current: CurrentUser = Depends(require_capability(CAP_LEDGER_READ)),
    db: Session = Depends(get_db),
) -> list[AccountOut]:
    return [
        AccountOut(
            id=a.id,
            account_type=a.account_type,
            owner_ref=a.owner_ref,
            normal_side=a.normal_side,
            active=a.active,
        )
        for a in db.scalars(branch_scope.scope(select(Account), Account, current)).all()
    ]


@router.post(
    "/ledger/entries/{entry_id}/reverse",
    response_model=LedgerEntryOut,
    status_code=status.HTTP_201_CREATED,
)
def reverse_ledger_entry(
    entry_id: int,
    current: CurrentUser = Depends(require_capability(CAP_LEDGER_REVERSE)),
    db: Session = Depends(get_db),
) -> LedgerEntryOut:
    try:
        reversal = ledger_service.reverse_entry(db, original_id=entry_id, actor_user_id=current.id)
    except LedgerError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "ledger_conflict", "message": str(exc)})
    audit_service.record(
        db, action="ledger.reverse", actor_user_id=current.id, entity_type="ledger_entry",
        entity_id=reversal.id, after={"reverses_entry_id": entry_id},
    )
    db.commit()
    return _entry_out(reversal)
