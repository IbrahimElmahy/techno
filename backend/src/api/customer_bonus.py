from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.auth import branch_scope
from src.auth.dependencies import CurrentUser, require_capability
from src.auth.rbac import CAP_CUSTOMER_WRITE, CAP_SALES_READ, CAP_VOUCHER_WRITE
from src.core.db import get_db
from src.models.customer import Customer
from src.models.customer_bonus import CustomerBonusPlan
from src.models.role import RoleName
from src.services import customer_bonus_service as svc
from src.services import settlement_discount_service as discounts
from src.services.ledger_service import LedgerError

router = APIRouter(tags=["customer-bonus"], prefix="/customer-bonus")


class PlanIn(BaseModel):
    poly_pct: Decimal
    poly_parts: list[Decimal] | None = Field(default=None, max_length=3)
    white_pct: Decimal
    start_date: date
    opening_poly_paid: Decimal = Decimal("0")
    opening_white_paid: Decimal = Decimal("0")
    notes: str | None = Field(default=None, max_length=500)
    active: bool = True


class PayoutIn(BaseModel):
    family: str = Field(pattern="^(بولي|أبيض)$")
    amount: Decimal
    discount_date: date | None = None
    discount_account_id: int | None = None
    treasury_id: int
    notes: str | None = Field(default=None, max_length=500)


def _office(current: CurrentUser) -> None:
    if current.role == RoleName.sales_rep:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            {"code": "forbidden", "message": "بوانص العملاء من المكتب فقط."})


def _customer(db: Session, current: CurrentUser, customer_id: int) -> Customer:
    c = db.get(Customer, customer_id)
    if c is None or not branch_scope.may_see(current, c):
        raise HTTPException(404, {"code": "not_found", "message": "العميل غير موجود."})
    return c


def _refused(exc: Exception) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, {"code": "bonus_refused", "message": str(exc)})


@router.get("")
def bonus_summary(
    current: CurrentUser = Depends(require_capability(CAP_SALES_READ)),
    db: Session = Depends(get_db),
) -> dict:
    _office(current)
    return svc.summary(db, branch_id=branch_scope.visible_branch_id(current))


@router.get("/{customer_id}")
def bonus_statement(
    customer_id: int,
    current: CurrentUser = Depends(require_capability(CAP_SALES_READ)),
    db: Session = Depends(get_db),
) -> dict:
    _office(current)
    _customer(db, current, customer_id)
    try:
        return svc.statement(db, customer_id=customer_id,
                             branch_id=branch_scope.visible_branch_id(current))
    except svc.BonusError as exc:
        raise HTTPException(404, {"code": "not_found", "message": str(exc)})


@router.put("/{customer_id}")
def save_plan(
    customer_id: int,
    body: PlanIn,
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_WRITE)),
    db: Session = Depends(get_db),
) -> dict:
    _office(current)
    _customer(db, current, customer_id)
    try:
        svc.save_plan(db, customer_id=customer_id, poly_pct=body.poly_pct,
                      poly_parts=body.poly_parts,
                      white_pct=body.white_pct, start_date=body.start_date,
                      opening_poly_paid=body.opening_poly_paid,
                      opening_white_paid=body.opening_white_paid, notes=body.notes,
                      active=body.active)
    except svc.BonusError as exc:
        db.rollback()
        raise _refused(exc)
    db.commit()
    return svc.statement(db, customer_id=customer_id,
                         branch_id=branch_scope.visible_branch_id(current))


@router.delete("/{customer_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_plan(
    customer_id: int,
    current: CurrentUser = Depends(require_capability(CAP_CUSTOMER_WRITE)),
    db: Session = Depends(get_db),
) -> None:
    _office(current)
    _customer(db, current, customer_id)
    plan = db.query(CustomerBonusPlan).filter_by(customer_id=customer_id).one_or_none()
    if plan is not None:
        db.delete(plan)
        db.commit()


@router.get("/{customer_id}/accounts")
def payout_accounts(
    customer_id: int,
    family: str = Query(..., pattern="^(بولي|أبيض)$"),
    current: CurrentUser = Depends(require_capability(CAP_VOUCHER_WRITE)),
    db: Session = Depends(get_db),
) -> dict:
    _office(current)
    _customer(db, current, customer_id)
    try:
        return svc.payout_accounts(db, customer_id=customer_id, family=family)
    except discounts.DiscountError as exc:
        raise _refused(exc)


@router.post("/{customer_id}/payouts", status_code=status.HTTP_201_CREATED)
def create_payout(
    customer_id: int,
    body: PayoutIn,
    current: CurrentUser = Depends(require_capability(CAP_VOUCHER_WRITE)),
    db: Session = Depends(get_db),
) -> dict:
    _office(current)
    customer = _customer(db, current, customer_id)
    if db.query(CustomerBonusPlan).filter_by(customer_id=customer_id).one_or_none() is None:
        raise _refused(svc.BonusError("العميل ليس له بونص مسجّل."))
    try:
        doc = discounts.create(
            db, kind="allowed", customer_id=customer_id, supplier_id=None,
            amount=body.amount,
            discount_account_id=(body.discount_account_id or svc.payout_accounts(
                db, customer_id=customer_id, family=body.family)["default_id"]),
            discount_date=body.discount_date, external_document_number=None,
            notes=body.notes or f"صرف بونص {body.family} — {customer.name}",
            actor_user_id=current.id, bonus_family=body.family,
            treasury_id=body.treasury_id)
    except (discounts.DiscountError, LedgerError) as exc:
        db.rollback()
        raise _refused(exc)
    db.commit()
    return {"id": doc.id, "document_number": doc.document_number}
