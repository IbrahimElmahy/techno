from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import Date, case, cast, func, select
from sqlalchemy.orm import Session

from src.auth import branch_scope
from src.auth.dependencies import CurrentUser, require_capability
from src.auth.rbac import CAP_VOUCHER_READ, RoleName
from src.core.db import get_db
from src.core.money import to_money
from src.lib import report_statement
from src.models.catalog import Item
from src.models.customer import Customer
from src.models.sales import SalesInvoice, SalesInvoiceLine
from src.models.user import Role, User
from src.models.voucher import Voucher, VoucherKind, signed_amount

router = APIRouter(tags=["rep-reports"], prefix="/rep-reports")

ZERO = Decimal("0.00")


class CollectionRow(BaseModel):
    rep_user_id: int
    rep_name: str
    receipts: int
    collected: Decimal


class CollectionByCustomerRow(BaseModel):
    rep_user_id: int
    rep_name: str
    customer_id: int | None
    customer_name: str | None
    receipts: int
    collected: Decimal


class RepItemRow(BaseModel):
    rep_user_id: int
    rep_name: str
    item_id: int
    item_name: str
    quantity: Decimal
    net: Decimal


def _reps(db: Session) -> dict[int, str]:
    rows = db.scalars(
        select(User).join(Role, User.role_id == Role.id)
        .where(Role.name.in_((RoleName.sales_rep, RoleName.rep_supervisor)))
    ).all()
    return {r.id: (r.full_name or r.username) for r in rows}


def _scope(current: CurrentUser, rep_id: int | None) -> int | None:
    return current.id if current.role == RoleName.sales_rep else rep_id


def _receipts(db: Session, current: CurrentUser, date_from, date_to, rep_id: int | None,
              statement: str | None = None) -> list[tuple[int, int | None, Decimal]]:
    rep = func.coalesce(Voucher.rep_user_id, Voucher.actor_user_id)
    stmt = select(rep.label("rep"), Voucher.customer_id, signed_amount().label("amt"),
                  Voucher.statement1,
                  Voucher.description).where(Voucher.kind == VoucherKind.receipt)
    if date_from:
        stmt = stmt.where(Voucher.voucher_date >= date_from)
    if date_to:
        stmt = stmt.where(Voucher.voucher_date <= date_to)
    if rep_id is not None:
        stmt = stmt.where(rep == rep_id)
    stmt = branch_scope.scope(stmt, Voucher, current)
    wanted = report_statement.needle(statement)
    return [(r.rep, r.customer_id, to_money(r.amt)) for r in db.execute(stmt)
            if report_statement.matches_obj(r, wanted, ("description",))]


@router.get("/collections", response_model=list[CollectionRow])
def collections(
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    rep_id: int | None = Query(default=None),
    statement: str | None = Query(default=None, description="البيان — جزء من النص"),
    current: CurrentUser = Depends(require_capability(CAP_VOUCHER_READ)),
    db: Session = Depends(get_db),
) -> list[CollectionRow]:
    reps = _reps(db)
    scope = _scope(current, rep_id)

    totals: dict[int, tuple[int, Decimal]] = {}
    for rid, _cid, amt in _receipts(db, current, date_from, date_to, scope, statement):
        if rid not in reps:
            continue
        count, amount = totals.get(rid, (0, ZERO))
        totals[rid] = (count + 1, amount + amt)

    rows = [
        CollectionRow(rep_user_id=rid, rep_name=reps[rid], receipts=c, collected=to_money(a))
        for rid, (c, a) in totals.items()
    ]
    rows.sort(key=lambda r: r.collected, reverse=True)
    return rows


@router.get("/collections-by-customer", response_model=list[CollectionByCustomerRow])
def collections_by_customer(
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    rep_id: int | None = Query(default=None),
    statement: str | None = Query(default=None, description="البيان — جزء من النص"),
    current: CurrentUser = Depends(require_capability(CAP_VOUCHER_READ)),
    db: Session = Depends(get_db),
) -> list[CollectionByCustomerRow]:
    reps = _reps(db)
    scope = _scope(current, rep_id)
    names = {c.id: c.name for c in db.scalars(select(Customer)).all()}

    totals: dict[tuple[int, int | None], tuple[int, Decimal]] = {}
    for rid, cid, amt in _receipts(db, current, date_from, date_to, scope, statement):
        if rid not in reps:
            continue
        key = (rid, cid)
        count, amount = totals.get(key, (0, ZERO))
        totals[key] = (count + 1, amount + amt)

    rows = [
        CollectionByCustomerRow(
            rep_user_id=rid, rep_name=reps[rid], customer_id=cid,
            customer_name=names.get(cid) if cid else None,
            receipts=c, collected=to_money(a),
        )
        for (rid, cid), (c, a) in totals.items()
    ]
    rows.sort(key=lambda r: (r.rep_name, -r.collected))
    return rows


@router.get("/items", response_model=list[RepItemRow])
def rep_items(
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    rep_id: int | None = Query(default=None),
    statement: str | None = Query(default=None, description="البيان — جزء من النص"),
    current: CurrentUser = Depends(require_capability(CAP_VOUCHER_READ)),
    db: Session = Depends(get_db),
) -> list[RepItemRow]:
    reps = _reps(db)
    scope = _scope(current, rep_id)
    rid = func.coalesce(SalesInvoice.rep_id, Customer.rep_id)
    when = func.coalesce(SalesInvoice.invoice_date, cast(SalesInvoice.created_at, Date))
    ratio = case((SalesInvoice.gross > 0, SalesInvoice.net / SalesInvoice.gross), else_=1)
    stmt = (select(rid.label("rid"), SalesInvoiceLine.item_id, SalesInvoice.statement1,
                   SalesInvoice.statement2, SalesInvoice.statement3,
                   func.sum(SalesInvoiceLine.quantity).label("qty"),
                   func.sum(SalesInvoiceLine.line_total * ratio).label("net"))
            .join(SalesInvoice, SalesInvoice.id == SalesInvoiceLine.invoice_id)
            .outerjoin(Customer, Customer.id == SalesInvoice.customer_id)
            .where(rid.in_(list(reps)))
            .group_by(rid, SalesInvoiceLine.item_id, SalesInvoice.statement1,
                      SalesInvoice.statement2, SalesInvoice.statement3))
    if date_from:
        stmt = stmt.where(when >= date_from)
    if date_to:
        stmt = stmt.where(when <= date_to)
    if scope is not None:
        stmt = stmt.where(rid == scope)
    stmt = branch_scope.scope(stmt, SalesInvoice, current)
    wanted = report_statement.needle(statement)
    items = dict(db.execute(select(Item.id, Item.name)).all())

    totals: dict[tuple[int, int], tuple[Decimal, Decimal]] = {}
    for r in db.execute(stmt):
        if not report_statement.matches_obj(r, wanted):
            continue
        key = (r.rid, r.item_id)
        qty, value = totals.get(key, (Decimal("0.000"), ZERO))
        totals[key] = (qty + Decimal(str(r.qty or 0)), value + to_money(r.net or 0))

    rows = [
        RepItemRow(
            rep_user_id=rid, rep_name=reps[rid], item_id=iid,
            item_name=items.get(iid, f"#{iid}"), quantity=qty, net=to_money(value),
        )
        for (rid, iid), (qty, value) in totals.items()
    ]
    rows.sort(key=lambda r: (r.rep_name, -r.net))
    return rows
