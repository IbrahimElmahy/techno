from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from src.auth import branch_scope
from src.auth.dependencies import CurrentUser, require_capability
from src.auth.rbac import CAP_CUSTOMER_READ, CAP_CUSTOMER_REASSIGN, CAP_CUSTOMER_WRITE
from src.core.client_app import is_mobile_app
from src.core.db import get_db
from src.core.fast_json import model_json
from src.core.money import to_money
from src.lib import arabic
from src.lib import phones as phone_fmt
from src.models.catalog import PriceTier
from src.models.contact import PhoneOwner
from src.models.customer import Customer, CustomerAccount
from src.models.role import Role, RoleName
from src.models.user import User
from src.services import (
    audit_service,
    contact_service,
    customer_profile_service,
    customer_service,
    ledger_service,
)
from src.services.customer_service import CustomerError

router = APIRouter(tags=["customers"], prefix="/customers")


class _CustomerCard(BaseModel):
    branch_id: int | None = None
    email: str | None = None
    tax_number: str | None = None
    commercial_register: str | None = None
    discount_pct: Decimal | None = None
    vat_pct: Decimal | None = None
    is_cash: bool | None = None


class CustomerCreate(_CustomerCard):
    name: str
    customer_type: str
    rep_id: int | None = None
    service_rep_id: int | None = None
    territory_id: int
    phone: str | None = None
    default_price_tier: PriceTier | None = None
    governorate_id: int | None = None
    markaz: str | None = None
    address: str | None = None
    phones: list[str] | None = None


class CustomerUpdate(_CustomerCard):
    name: str | None = None
    phone: str | None = None
    customer_type: str | None = None
    default_price_tier: PriceTier | None = None
    active: bool | None = None
    governorate_id: int | None = None
    markaz: str | None = None
    address: str | None = None
    phones: list[str] | None = None
    service_rep_id: int | None = None


class CustomerOut(BaseModel):
    id: int
    code: str
    name: str
    place: str | None = None
    customer_type: str
    phone: str | None
    rep_id: int | None
    service_rep_id: int | None = None
    supplier_id: int | None = None
    supplier_name: str | None = None
    territory_id: int
    default_price_tier: PriceTier | None = None
    active: bool
    governorate_id: int | None = None
    markaz: str | None = None
    address: str | None = None
    phones: list[str] = []
    branch_id: int | None = None
    email: str | None = None
    tax_number: str | None = None
    commercial_register: str | None = None
    discount_pct: Decimal | None = None
    vat_pct: Decimal | None = None
    is_cash: bool = False
    default_return_warehouse_id: int | None = None
    balance: Decimal | None = None


class CustomerCreated(CustomerOut):
    duplicate_phone_customer_ids: list[int] = []


class CustomerReassign(BaseModel):
    new_rep_id: int | None = None
    new_territory_id: int


class CustomerAccountOut(BaseModel):
    id: int | None = None
    customer_id: int
    account_id: int | None = None
    balance: Decimal
    balance_derived: bool = True
    family: str | None = None
    commission_pct: Decimal | None = None


class CustomerAccountsOut(BaseModel):
    customer_id: int
    accounts: list[CustomerAccountOut]
    total_balance: Decimal


def _supplier_name(db, supplier_id: int | None) -> str | None:
    if not supplier_id:
        return None
    from src.models.supplier import Supplier

    row = db.get(Supplier, supplier_id)
    return row.name if row else None


def _out(c: Customer, db: Session | None = None,
         phones: dict[int, list[str]] | None = None) -> CustomerOut:
    if phones is not None:
        extra = phones.get(c.id, [])
    else:
        extra = (contact_service.phone_values(db, PhoneOwner.customer, c.id)
                 if db is not None else [])
    return CustomerOut(
        id=c.id, code=c.code, name=c.name, customer_type=c.customer_type,
        phone=phone_fmt.display(c.phone) or None,
        rep_id=c.rep_id, service_rep_id=c.service_rep_id,
        supplier_id=getattr(c, "supplier_id", None),
        supplier_name=(_supplier_name(db, getattr(c, "supplier_id", None))
                       if db is not None else None),
        territory_id=c.territory_id,
        default_price_tier=c.default_price_tier, active=c.active,
        governorate_id=c.governorate_id, markaz=c.markaz, address=c.address, phones=extra,
        branch_id=c.branch_id, email=c.email, tax_number=c.tax_number,
        commercial_register=c.commercial_register, discount_pct=c.discount_pct,
        vat_pct=c.vat_pct, is_cash=c.is_cash,
        default_return_warehouse_id=getattr(c, "default_return_warehouse_id", None),
    )


def _apply_card(c: Customer, body: _CustomerCard) -> None:
    for field in ("branch_id", "email", "tax_number", "commercial_register",
                  "discount_pct", "vat_pct", "is_cash"):
        val = getattr(body, field)
        if val is not None:
            setattr(c, field, val)


def _scope_filter(stmt, current: CurrentUser, *, view_filter: bool = True):
    branch_id = current.branch_id
    if current.is_admin:
        branch_id = branch_scope.visible_branch_id(current) if view_filter else None
        if branch_id is None:
            return stmt
    elif current.rep_id is not None:
        return stmt.where(Customer.rep_id == current.rep_id)
    if branch_id is not None:
        from sqlalchemy import and_, or_

        from src.models.org import Territory

        branch_territories = select(Territory.id).where(Territory.branch_id == branch_id)
        return stmt.where(or_(
            Customer.branch_id == branch_id,
            and_(Customer.branch_id.is_(None), Customer.territory_id.in_(branch_territories)),
        ))
    return stmt


def _seen(db: Session, customer_id: int, current: CurrentUser) -> Customer:
    c = db.scalar(_scope_filter(select(Customer).where(Customer.id == customer_id), current,
                                view_filter=False))
    if c is None:
        raise HTTPException(404, {"code": "not_found", "message": "Customer not found"})
    return c


class PaginatedCustomersOut(BaseModel):
    rows: list[CustomerOut]
    total: int
    limit: int
    offset: int


class CustomersSummaryOut(BaseModel):
    total_count: int
    debtors_count: int
    total_debt: Decimal


def _party_group_filter(stmt, party_group: str | None):
    if party_group == "employees":
        return stmt.where(Customer.customer_type == "employee")
    if party_group == "branches":
        return stmt.where(Customer.customer_type == "internal")
    if party_group == "customers":
        return stmt.where(Customer.customer_type.notin_(("employee", "internal")))
    return stmt


@router.get("/summary", response_model=CustomersSummaryOut)
def customers_summary(
    rep_id: int | None = Query(None),
    service_rep_id: int | None = Query(None),
    territory_id: int | None = Query(None),
    q: str | None = Query(None),
    customer_type: str | None = Query(None),
    governorate_id: int | None = Query(None),
    active: bool | None = Query(None),
    balance_filter: str | None = Query(None),
    hide_employees: bool = Query(False),
    party_group: str | None = Query(None, pattern="^(customers|employees|branches)$"),
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_READ)),
    db: Session = Depends(get_db),
) -> CustomersSummaryOut:
    from sqlalchemy import case, func
    from src.models.ledger import Account, Direction, LedgerLine
    from src.services import ledger_service

    base_stmt = customer_profile_service.apply_filters(
        _scope_filter(select(Customer), current),
        q=q, customer_type=customer_type, rep_id=rep_id,
        service_rep_id=service_rep_id, territory_id=territory_id,
        governorate_id=governorate_id, active=active,
    )
    base_stmt = base_stmt.where(Customer.customer_type != "owner")
    if hide_employees and customer_type != "employee":
        base_stmt = base_stmt.where(Customer.customer_type != "employee")
    base_stmt = _party_group_filter(base_stmt, party_group)
    signed = case(
        (LedgerLine.direction == Direction.debit, LedgerLine.amount),
        else_=-LedgerLine.amount,
    )
    bal_subq = (
        select(CustomerAccount.customer_id, func.coalesce(func.sum(signed), 0).label("balance"))
        .join(Account, Account.id == CustomerAccount.account_id)
        .join(
            LedgerLine,
            (LedgerLine.account_id == Account.id) & ledger_service.posted_line_cond(),
            isouter=True,
        )
        .group_by(CustomerAccount.customer_id)
        .subquery()
    )
    cust_subq = base_stmt.order_by(None).subquery()
    joined = (
        select(
            cust_subq.c.id,
            func.coalesce(bal_subq.c.balance, 0).label("balance")
        )
        .outerjoin(bal_subq, bal_subq.c.customer_id == cust_subq.c.id)
    )
    if balance_filter == "debtors":
        joined = joined.where(func.coalesce(bal_subq.c.balance, 0) > 0)
    elif balance_filter == "settled":
        joined = joined.where(func.coalesce(bal_subq.c.balance, 0) == 0)
    elif balance_filter == "credit":
        joined = joined.where(func.coalesce(bal_subq.c.balance, 0) < 0)

    j_subq = joined.subquery()
    sum_stmt = select(
        func.count(j_subq.c.id).label("total_count"),
        func.coalesce(func.sum(case((j_subq.c.balance > 0, 1), else_=0)), 0).label("debtors_count"),
        func.coalesce(func.sum(case((j_subq.c.balance > 0, j_subq.c.balance), else_=0)), Decimal("0.00")).label("total_debt"),
    )
    row = db.execute(sum_stmt).one()
    return CustomersSummaryOut(
        total_count=int(row.total_count or 0),
        debtors_count=int(row.debtors_count or 0),
        total_debt=Decimal(str(row.total_debt or 0)),
    )


def place_of(territory: str | None, markaz: str | None, address: str | None) -> str | None:
    parts: list[str] = []
    for p in (territory, markaz, address):
        p = (p or "").strip()
        if not p or p == "0":
            continue
        if any(arabic.bare(p) == arabic.bare(x) for x in parts):
            continue
        parts.append(p)
    return "، ".join(parts) or None


def _territory_names(db: Session) -> dict[int, str]:
    from src.models.org import Territory

    return dict(db.execute(select(Territory.id, Territory.name)).all())


class CustomerOptionOut(BaseModel):
    id: int
    code: str
    name: str
    place: str | None = None
    phone: str | None = None
    customer_type: str | None = None
    rep_id: int | None = None
    default_price_tier: str | None = None
    discount_pct: Decimal | None = None
    territory_id: int | None = None
    governorate_id: int | None = None


@router.get("/options", response_model=list[CustomerOptionOut])
def customer_options(
    q: str | None = Query(default=None, description="بحث بالاسم أو الكود أو الهاتف"),
    customer_type: str | None = Query(default=None),
    limit: int = Query(default=500, ge=1, le=20000),
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_READ)),
    db: Session = Depends(get_db),
) -> list[CustomerOptionOut]:
    stmt = _scope_filter(
        select(Customer.id, Customer.code, Customer.name, Customer.phone,
               Customer.customer_type, Customer.rep_id,
               Customer.default_price_tier, Customer.discount_pct,
               Customer.territory_id, Customer.governorate_id,
               Customer.markaz, Customer.address),
        current).where(Customer.active.is_(True),
                       Customer.customer_type != "owner")
    if customer_type:
        stmt = stmt.where(Customer.customer_type == customer_type)
    if q:
        like = f"%{arabic.bare(q)}%"
        stmt = stmt.where(or_(arabic.sort_key(Customer.name).like(like),
                              arabic.sort_key(Customer.code).like(like),
                              Customer.phone.ilike(f"%{q.strip()}%")))
    rows = db.execute(
        stmt.order_by(*arabic.match_order(q, Customer.name, Customer.code),
                      arabic.sort_key(Customer.name), Customer.name)
        .limit(limit)).all()
    terr = _territory_names(db)
    return [
        CustomerOptionOut(
            id=r.id, code=r.code, name=r.name,
            place=place_of(terr.get(r.territory_id), r.markaz, r.address),
            phone=phone_fmt.display(r.phone) or None,
            customer_type=getattr(r.customer_type, "value", r.customer_type),
            rep_id=r.rep_id,
            default_price_tier=getattr(r.default_price_tier, "value", r.default_price_tier),
            discount_pct=r.discount_pct,
            territory_id=r.territory_id, governorate_id=r.governorate_id)
        for r in rows
    ]


class CustomerDebtRow(BaseModel):
    id: int
    code: str
    name: str
    phone: str | None = None
    customer_type: str
    active: bool = True
    branch_id: int | None = None
    branch_name: str | None = None
    territory_id: int | None = None
    territory_name: str | None = None
    governorate_id: int | None = None
    governorate_name: str | None = None
    markaz: str | None = None
    rep_id: int | None = None
    rep_name: str | None = None
    balance_white: Decimal
    balance_poly: Decimal
    balance_other: Decimal
    total: Decimal
    last_movement_date: date | None = None
    last_payment_date: date | None = None
    last_sale_date: date | None = None
    days_since_payment: int | None = None


class CustomerDebtsSummary(BaseModel):
    count: int
    sum_white: Decimal
    sum_poly: Decimal
    sum_other: Decimal
    sum_total: Decimal
    sum_debit: Decimal
    sum_credit: Decimal
    debtors_count: int
    creditors_count: int
    other_count: int


class CustomerDebtsCounts(BaseModel):
    stagnant: int = 0
    debtors: int
    creditors: int
    nonzero: int
    all: int


class CustomerDebtsOut(BaseModel):
    rows: list[CustomerDebtRow]
    total: int
    limit: int
    offset: int
    summary: CustomerDebtsSummary
    counts: CustomerDebtsCounts


_DEBT_SORTS = {"total", "white", "poly", "other", "name", "code", "last_date",
               "phone", "type", "branch", "territory", "rep", "governorate", "markaz",
               "last_payment", "last_sale", "days_since_payment"}


@router.get("/debts", response_model=CustomerDebtsOut)
def customer_debts(
    q: str | None = Query(None, description="الاسم أو الكود أو الهاتف"),
    rep_id: int | None = Query(None),
    territory_id: int | None = Query(None),
    branch_id: int | None = Query(None),
    governorate_id: int | None = Query(None),
    customer_type: str | None = Query(None),
    family: str | None = Query(None, description="أبيض / بولي / other — من رصيده عليها غير صفري"),
    status: str = Query("debtors", description="debtors | creditors | nonzero | all | stagnant"),
    stagnant_days: int = Query(90, ge=0, le=3650),
    include_employees: bool = Query(False),
    min_total: Decimal | None = Query(None),
    max_total: Decimal | None = Query(None),
    active: bool | None = Query(None),
    as_of: date | None = Query(None, description="الرصيد حتى هذا التاريخ"),
    sort: str = Query("total"),
    order: str = Query("desc"),
    limit: int = Query(100, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_READ)),
    db: Session = Depends(get_db),
):
    from sqlalchemy import and_, case, func

    from src.models.org import Branch, Governorate, Territory
    from src.services.customer_merge_service import FAMILY_POLY, FAMILY_WHITE

    base = customer_profile_service.apply_filters(
        _scope_filter(select(Customer.id), current),
        customer_type=customer_type, rep_id=rep_id, territory_id=territory_id,
        governorate_id=governorate_id, active=active,
    ).where(Customer.customer_type != "owner")
    if not include_employees and customer_type not in ("employee", "internal"):
        base = base.where(Customer.customer_type.notin_(("employee", "internal")))
    if branch_id is not None:
        branch_terr = select(Territory.id).where(Territory.branch_id == branch_id)
        base = base.where(or_(
            Customer.branch_id == branch_id,
            and_(Customer.branch_id.is_(None), Customer.territory_id.in_(branch_terr)),
        ))
    if q and q.strip():
        for word in q.split():
            like = f"%{arabic.bare(word)}%"
            conds = [arabic.sort_key(Customer.name).like(like),
                     arabic.sort_key(Customer.code).like(like),
                     Customer.phone.ilike(f"%{word.strip()}%")]
            digits = (arabic.western_digits(word) or "").strip()
            if digits.isdigit() and digits.lstrip("0"):
                conds.append(Customer.phone.like(f"%{digits.lstrip('0')}%"))
            base = base.where(or_(*conds))
    cust_ids = base.subquery("cust_ids")

    bal = customer_profile_service.family_balances_subquery(as_of)
    zero = Decimal("0")
    white = func.coalesce(bal.c.white, zero)
    poly = func.coalesce(bal.c.poly, zero)
    other = func.coalesce(bal.c.other, zero)
    total = func.coalesce(bal.c.total, zero)

    joined = (
        select(
            cust_ids.c.id.label("id"),
            white.label("white"), poly.label("poly"), other.label("other"),
            total.label("total"), bal.c.last_date.label("last_date"),
            bal.c.last_credit.label("last_credit"), bal.c.last_debit.label("last_debit"),
        )
        .select_from(cust_ids)
        .outerjoin(bal, bal.c.customer_id == cust_ids.c.id)
    )
    if family:
        fam_col = {FAMILY_WHITE: white, FAMILY_POLY: poly}.get(family, other)
        joined = joined.where(fam_col != 0)
    if min_total is not None:
        joined = joined.where(total >= min_total)
    if max_total is not None:
        joined = joined.where(total <= max_total)

    stagnant_cut = (as_of or date.today()) - timedelta(days=stagnant_days)
    pre = joined.subquery("pre")
    c_row = db.execute(select(
        func.coalesce(func.sum(case((and_(pre.c.total > 0, or_(
            pre.c.last_credit.is_(None), pre.c.last_credit < stagnant_cut)), 1), else_=0)), 0),
        func.count(),
        func.coalesce(func.sum(case((pre.c.total > 0, 1), else_=0)), 0),
        func.coalesce(func.sum(case((pre.c.total < 0, 1), else_=0)), 0),
        func.coalesce(func.sum(case((pre.c.total != 0, 1), else_=0)), 0),
    ).select_from(pre)).one()
    counts = CustomerDebtsCounts(stagnant=int(c_row[0] or 0), all=int(c_row[1] or 0),
                                 debtors=int(c_row[2] or 0), creditors=int(c_row[3] or 0),
                                 nonzero=int(c_row[4] or 0))

    if status == "debtors":
        joined = joined.where(total > 0)
    elif status == "creditors":
        joined = joined.where(total < 0)
    elif status == "nonzero":
        joined = joined.where(total != 0)
    elif status == "stagnant":
        joined = joined.where(total > 0, or_(bal.c.last_credit.is_(None),
                                             bal.c.last_credit < stagnant_cut))
    flt = joined.subquery("flt")

    s = db.execute(select(
        func.count(),
        func.coalesce(func.sum(flt.c.white), zero),
        func.coalesce(func.sum(flt.c.poly), zero),
        func.coalesce(func.sum(flt.c.other), zero),
        func.coalesce(func.sum(flt.c.total), zero),
        func.coalesce(func.sum(case((flt.c.total > 0, flt.c.total), else_=zero)), zero),
        func.coalesce(func.sum(case((flt.c.total < 0, -flt.c.total), else_=zero)), zero),
        func.coalesce(func.sum(case((flt.c.total > 0, 1), else_=0)), 0),
        func.coalesce(func.sum(case((flt.c.total < 0, 1), else_=0)), 0),
        func.coalesce(func.sum(case((flt.c.other != 0, 1), else_=0)), 0),
    ).select_from(flt)).one()
    summary = CustomerDebtsSummary(
        count=int(s[0] or 0), sum_white=to_money(s[1] or 0), sum_poly=to_money(s[2] or 0),
        sum_other=to_money(s[3] or 0), sum_total=to_money(s[4] or 0),
        sum_debit=to_money(s[5] or 0), sum_credit=to_money(s[6] or 0),
        debtors_count=int(s[7] or 0), creditors_count=int(s[8] or 0),
        other_count=int(s[9] or 0))

    sort_key = sort if sort in _DEBT_SORTS else "total"
    sort_col = {
        "total": flt.c.total, "white": flt.c.white, "poly": flt.c.poly,
        "other": flt.c.other, "last_date": flt.c.last_date,
        "last_payment": flt.c.last_credit, "last_sale": flt.c.last_debit,
        "days_since_payment": flt.c.last_credit,
        "name": arabic.sort_key(Customer.name), "code": Customer.code,
        "phone": Customer.phone, "type": Customer.customer_type,
        "branch": Branch.name, "territory": Territory.name, "rep": User.full_name,
        "governorate": Governorate.name, "markaz": Customer.markaz,
    }[sort_key]
    ascending = (order == "asc") != (sort_key == "days_since_payment")
    never_first = sort_key == "days_since_payment" and order != "asc"
    ordered = [sort_col.isnot(None) if never_first else sort_col.is_(None),
               sort_col.asc() if ascending else sort_col.desc()]
    page_stmt = (
        select(
            Customer, flt.c.white, flt.c.poly, flt.c.other, flt.c.total, flt.c.last_date,
            flt.c.last_credit, flt.c.last_debit,
            Branch.name.label("branch_name"), Territory.name.label("territory_name"),
            Governorate.name.label("governorate_name"), User.full_name.label("rep_name"),
        )
        .select_from(flt)
        .join(Customer, Customer.id == flt.c.id)
        .outerjoin(Branch, Branch.id == Customer.branch_id)
        .outerjoin(Territory, Territory.id == Customer.territory_id)
        .outerjoin(Governorate, Governorate.id == Customer.governorate_id)
        .outerjoin(User, User.id == Customer.rep_id)
        .order_by(*ordered, Customer.id.desc())
        .limit(limit).offset(offset)
    )
    rows = []
    for r in db.execute(page_stmt).all():
        c: Customer = r[0]
        rows.append(CustomerDebtRow(
            id=c.id, code=c.code, name=c.name,
            phone=phone_fmt.display(c.phone) or None,
            customer_type=getattr(c.customer_type, "value", c.customer_type),
            active=c.active, branch_id=c.branch_id, branch_name=r.branch_name,
            territory_id=c.territory_id, territory_name=r.territory_name,
            governorate_id=c.governorate_id, governorate_name=r.governorate_name,
            markaz=c.markaz, rep_id=c.rep_id, rep_name=r.rep_name or None,
            balance_white=to_money(r.white or 0), balance_poly=to_money(r.poly or 0),
            balance_other=to_money(r.other or 0), total=to_money(r.total or 0),
            last_movement_date=r.last_date,
            last_payment_date=r.last_credit, last_sale_date=r.last_debit,
            days_since_payment=((as_of or date.today()) - r.last_credit).days
            if r.last_credit else None,
        ))

    out = CustomerDebtsOut(rows=rows, total=summary.count, limit=limit, offset=offset,
                           summary=summary, counts=counts)
    return model_json(out, headers={"X-Total-Count": str(summary.count)})


@router.get("", response_model=None)
def list_customers(
    request: Request,
    response: Response,
    rep_id: int | None = Query(None),
    service_rep_id: int | None = Query(None),
    territory_id: int | None = Query(None),
    q: str | None = Query(None),
    customer_type: str | None = Query(None),
    governorate_id: int | None = Query(None),
    active: bool | None = Query(None),
    balance_filter: str | None = Query(None),
    hide_employees: bool = Query(False),
    party_group: str | None = Query(None, pattern="^(customers|employees|branches)$"),
    limit: int | None = Query(None),
    offset: int = Query(0),
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_READ)),
    db: Session = Depends(get_db),
):
    if active is None and is_mobile_app(request):
        active = True
    stmt = customer_profile_service.apply_filters(
        _scope_filter(select(Customer), current),
        q=q, customer_type=customer_type, rep_id=rep_id,
        service_rep_id=service_rep_id, territory_id=territory_id,
        governorate_id=governorate_id, active=active,
    ).where(Customer.customer_type != "owner")
    if hide_employees and customer_type != "employee":
        stmt = stmt.where(Customer.customer_type != "employee")
    stmt = _party_group_filter(stmt, party_group)

    if balance_filter and balance_filter != "all":
        all_rows = list(db.scalars(stmt.order_by(Customer.id.desc())).all())
        balances = customer_profile_service.bulk_balances(db, [c.id for c in all_rows])
        filtered_rows = customer_profile_service.filter_by_balance(all_rows, balances, balance_filter)
        total = len(filtered_rows)
        if limit is not None:
            clamped_limit = min(limit, 500)
            rows = filtered_rows[offset:offset + clamped_limit]
        else:
            rows = filtered_rows
    else:
        from sqlalchemy import func
        total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
        p_stmt = stmt.order_by(Customer.id.desc())
        if limit is not None:
            clamped_limit = min(limit, 500)
            p_stmt = p_stmt.limit(clamped_limit).offset(offset)
        rows = list(db.scalars(p_stmt).all())
        balances = customer_profile_service.bulk_balances(db, [c.id for c in rows])

    phones = contact_service.bulk_phone_values(
        db, PhoneOwner.customer, [c.id for c in rows])
    terr = _territory_names(db)
    out = []
    for c in rows:
        item = _out(c, db, phones)
        item.balance = balances.get(c.id, Decimal("0.00"))
        item.place = place_of(terr.get(c.territory_id), c.markaz, c.address)
        out.append(item)

    response.headers["X-Total-Count"] = str(total)
    if limit is not None:
        page = PaginatedCustomersOut(rows=out, total=total, limit=min(limit, 500), offset=offset)
        return model_json(page, headers={"X-Total-Count": str(total)})
    return model_json(out, headers={"X-Total-Count": str(total)})


@router.post("", response_model=CustomerCreated, status_code=status.HTTP_201_CREATED)
def create_customer(
    body: CustomerCreate,
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_WRITE)),
    db: Session = Depends(get_db),
) -> CustomerCreated:
    if body.customer_type == "owner":
        raise HTTPException(422, {"code": "validation",
                                  "message": "يُسجَّل الملّاك من شاشة «الملّاك» في ما بعد البيع، وليس من العملاء"})
    try:
        result = customer_service.create_customer(
            db,
            name=body.name,
            customer_type=body.customer_type,
            rep_id=body.rep_id,
            service_rep_id=body.service_rep_id,
            territory_id=body.territory_id,
            branch_id=body.branch_id,
            phone=phone_fmt.normalize(body.phone),
            actor_user_id=current.id,
        )
    except CustomerError as exc:
        raise HTTPException(422, {"code": "validation", "message": str(exc)}) from exc
    c = result.customer
    if body.default_price_tier is not None:
        c.default_price_tier = body.default_price_tier
    c.governorate_id = body.governorate_id
    c.markaz = body.markaz
    c.address = body.address
    _apply_card(c, body)
    db.flush()
    contact_service.set_phones(db, PhoneOwner.customer, c.id, body.phones)
    db.commit()
    base = _out(c, db)
    return CustomerCreated(**base.model_dump(),
                           duplicate_phone_customer_ids=result.duplicate_phone_customer_ids)


@router.patch("/{customer_id}", response_model=CustomerOut)
def update_customer(
    customer_id: int,
    body: CustomerUpdate,
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_WRITE)),
    db: Session = Depends(get_db),
) -> CustomerOut:
    c = _seen(db, customer_id, current)
    was = (c.name, c.active, c.branch_id, c.territory_id, str(c.customer_type))
    if body.name is not None:
        c.name = body.name
    if body.phone is not None:
        c.phone = body.phone.strip() or None
    if body.customer_type is not None:
        if body.customer_type == "owner":
            raise HTTPException(422, {"code": "validation",
                                      "message": "الملّاك في شاشة «الملّاك» — لا يمكن تحويل المالك إلى كارت عميل"})
        if customer_service.is_after_sales_type(body.customer_type) and c.rep_id is not None:
            audit_service.record(db, action="customer.reassign", actor_user_id=current.id,
                                 entity_type="customer", entity_id=c.id,
                                 before={"rep_id": c.rep_id}, after={"rep_id": None})
            c.rep_id = None
        c.customer_type = body.customer_type
    if ("service_rep_id" in body.model_fields_set
            and body.service_rep_id != c.service_rep_id):
        if body.service_rep_id is not None:
            try:
                customer_service.assert_service_rep(
                    db, service_rep_id=body.service_rep_id,
                    branch_id=customer_service.customer_branch_id(
                        db, branch_id=body.branch_id or c.branch_id,
                        territory_id=c.territory_id))
            except CustomerError as exc:
                raise HTTPException(422, {"code": "validation", "message": str(exc)}) from exc
        c.service_rep_id = body.service_rep_id
    if body.default_price_tier is not None:
        c.default_price_tier = body.default_price_tier
    if body.active is not None:
        c.active = body.active
    for field in ("governorate_id", "markaz", "address"):
        val = getattr(body, field)
        if isinstance(val, str):
            val = val.strip() or None
            setattr(c, field, val)
        elif val is not None:
            setattr(c, field, val)
    _apply_card(c, body)
    if c.active and was != (c.name, c.active, c.branch_id, c.territory_id, str(c.customer_type)):
        try:
            customer_service.assert_not_twin(
                db, name=c.name, customer_type=c.customer_type, exclude_id=c.id,
                branch_id=customer_service.customer_branch_id(
                    db, branch_id=c.branch_id, territory_id=c.territory_id))
        except customer_service.CustomerError as exc:
            db.rollback()
            raise HTTPException(422, {"code": "validation", "message": str(exc)}) from exc
    customer_service.sync_account_names(db, c, was[0])
    contact_service.set_phones(db, PhoneOwner.customer, c.id, body.phones)
    db.flush()
    audit_service.record(db, action="customer.update", actor_user_id=current.id,
                         entity_type="customer", entity_id=c.id)
    db.commit()
    return _out(c, db)


@router.delete("/{customer_id}", status_code=status.HTTP_204_NO_CONTENT)
def deactivate_customer(
    customer_id: int,
    hard: bool = False,
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_WRITE)),
    db: Session = Depends(get_db),
) -> None:
    c = _seen(db, customer_id, current)
    if hard:
        try:
            customer_service.delete_customer(db, customer=c, actor_user_id=current.id)
        except CustomerError as exc:
            raise HTTPException(409, {"code": "has_history", "message": str(exc)}) from exc
        db.commit()
        return
    c.active = False
    db.flush()
    audit_service.record(db, action="customer.deactivate", actor_user_id=current.id,
                         entity_type="customer", entity_id=c.id)
    db.commit()


@router.get("/{customer_id}", response_model=CustomerOut)
def get_customer(
    customer_id: int,
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_READ)),
    db: Session = Depends(get_db),
) -> CustomerOut:
    c = _seen(db, customer_id, current)
    return _out(c, db)


@router.post("/{customer_id}/reassign", response_model=CustomerOut)
def reassign_customer(
    customer_id: int,
    body: CustomerReassign,
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_REASSIGN)),
    db: Session = Depends(get_db),
) -> CustomerOut:
    c = _seen(db, customer_id, current)
    if body.new_rep_id is not None and body.new_rep_id != c.rep_id:
        try:
            customer_service.assert_rep_matches_type(
                db, customer_type=c.customer_type, rep_id=body.new_rep_id)
        except CustomerError as exc:
            raise HTTPException(422, {"code": "validation", "message": str(exc)}) from exc
    customer_service.reassign_customer(
        db, customer=c,
        new_rep_id=body.new_rep_id if body.new_rep_id is not None else c.rep_id,
        new_territory_id=body.new_territory_id, actor_user_id=current.id,
    )
    db.commit()
    return _out(c, db)


class CustomerBulkAssign(BaseModel):
    rep_id: int
    customer_ids: list[int]
    territory_id: int | None = None


@router.post("/assign-rep", response_model=list[CustomerOut])
def assign_customers_to_rep(
    body: CustomerBulkAssign,
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_REASSIGN)),
    db: Session = Depends(get_db),
) -> list[CustomerOut]:
    rep = db.get(User, body.rep_id)
    if rep is None:
        raise HTTPException(404, {"code": "not_found", "message": "Rep not found"})
    role = db.get(Role, rep.role_id)
    if role is None or role.name not in (RoleName.sales_rep, RoleName.rep_supervisor):
        raise HTTPException(422, {"code": "validation", "message": "User is not a sales rep"})

    customers = list(db.scalars(select(Customer).where(Customer.id.in_(body.customer_ids))).all())
    found = {c.id for c in customers}
    missing = [cid for cid in body.customer_ids if cid not in found]
    if missing:
        raise HTTPException(404, {"code": "not_found",
                                  "message": f"Customers not found: {missing}"})

    for c in customers:
        try:
            customer_service.assert_rep_matches_type(
                db, customer_type=c.customer_type, rep_id=body.rep_id)
        except CustomerError as exc:
            raise HTTPException(422, {"code": "validation",
                                      "message": f"«{c.name}»: {exc}"}) from exc

    for c in customers:
        customer_service.reassign_customer(
            db, customer=c, new_rep_id=body.rep_id,
            new_territory_id=body.territory_id or c.territory_id,
            actor_user_id=current.id,
        )
    db.commit()
    return [_out(c, db) for c in customers]


class ProfileDocOut(BaseModel):
    id: int
    document_number: str
    doc_date: str | None = None
    amount: Decimal
    detail: str = ""


class CustomerProfileOut(BaseModel):
    customer: CustomerOut
    account_id: int | None
    balance: Decimal
    points_balance: Decimal
    total_sales: Decimal
    total_returns: Decimal
    total_receipts: Decimal
    invoice_count: int
    last_invoice_date: str | None = None
    invoices: list[ProfileDocOut] = []
    returns: list[ProfileDocOut] = []
    receipts: list[ProfileDocOut] = []
    cheques: list[dict] = []
    coupons: list[dict] = []


def _doc_out(d) -> ProfileDocOut:
    return ProfileDocOut(id=d.id, document_number=d.document_number,
                         doc_date=str(d.doc_date) if d.doc_date else None,
                         amount=d.amount, detail=d.detail)


@router.get("/{customer_id}/profile", response_model=CustomerProfileOut)
def customer_profile(
    customer_id: int,
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_READ)),
    db: Session = Depends(get_db),
) -> CustomerProfileOut:
    c = _seen(db, customer_id, current)
    p = customer_profile_service.profile(db, customer_id)
    base = _out(c, db)
    base.balance = p.balance
    return CustomerProfileOut(
        customer=base, account_id=p.account_id, balance=p.balance,
        points_balance=p.points_balance, total_sales=p.total_sales,
        total_returns=p.total_returns, total_receipts=p.total_receipts,
        invoice_count=p.invoice_count,
        last_invoice_date=str(p.last_invoice_date) if p.last_invoice_date else None,
        invoices=[_doc_out(d) for d in p.invoices],
        returns=[_doc_out(d) for d in p.returns],
        receipts=[_doc_out(d) for d in p.receipts],
        cheques=p.cheques, coupons=p.coupons,
    )


@router.get("/{customer_id}/records/{kind}/{record_id}")
def customer_record_detail(
    customer_id: int,
    kind: str,
    record_id: int,
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_READ)),
    db: Session = Depends(get_db),
) -> dict:
    c = _seen(db, customer_id, current)
    try:
        return customer_profile_service.record_detail(db, customer_id, kind, record_id)
    except customer_profile_service.CustomerProfileError as exc:
        raise HTTPException(404, {"code": "not_found", "message": str(exc)}) from exc


@router.get("/{customer_id}/accounts", response_model=CustomerAccountsOut)
def customer_accounts(
    customer_id: int,
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_READ)),
    db: Session = Depends(get_db),
) -> CustomerAccountsOut:
    _seen(db, customer_id, current)
    rows = db.scalars(select(CustomerAccount).where(
        CustomerAccount.customer_id == customer_id)).all()
    out = [CustomerAccountOut(
        id=a.id, customer_id=a.customer_id, account_id=a.account_id,
        balance=ledger_service.balance_of(db, a.account_id),
        family=a.family, commission_pct=a.commission_pct) for a in rows]
    out.sort(key=lambda a: (a.family is None, a.family or ""))
    return CustomerAccountsOut(
        customer_id=customer_id, accounts=out,
        total_balance=sum((a.balance for a in out), Decimal("0")))


@router.get("/{customer_id}/account", response_model=CustomerAccountOut)
def customer_account(
    customer_id: int,
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_READ)),
    db: Session = Depends(get_db),
) -> CustomerAccountOut:
    _seen(db, customer_id, current)
    acc = db.scalar(select(CustomerAccount).where(
        CustomerAccount.customer_id == customer_id,
        CustomerAccount.family.is_(None)))
    if acc is None:
        if db.scalar(select(CustomerAccount).where(
                CustomerAccount.customer_id == customer_id)) is not None:
            raise HTTPException(409, {
                "code": "multiple_accounts",
                "message": "لهذا العميل حساب لكل عائلة — استخدم /accounts"})
        return CustomerAccountOut(
            id=None, customer_id=customer_id, account_id=None, balance=Decimal("0"))
    return CustomerAccountOut(
        id=acc.id, customer_id=acc.customer_id, account_id=acc.account_id,
        balance=ledger_service.balance_of(db, acc.account_id),
        family=acc.family, commission_pct=acc.commission_pct,
    )
