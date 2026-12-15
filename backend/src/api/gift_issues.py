from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.auth import branch_scope
from src.auth.dependencies import CurrentUser, require_capability
from src.auth.rbac import CAP_COUPON_RECEIVE
from src.core.db import get_db
from src.models.catalog import Item
from src.models.customer import Customer
from src.models.gift_issue import GiftIssue
from src.models.warehouse import Warehouse
from src.services import gift_issue_service
from src.services.gift_issue_service import GiftIssueError

router = APIRouter(tags=["gift-issues"], prefix="/gift-issues")


class GiftLineIn(BaseModel):
    item_id: int
    quantity: Decimal = Field(gt=0)


class GiftIssueIn(BaseModel):
    issue_date: date
    warehouse_id: int
    technician_customer_id: int
    points: Decimal = Field(gt=0)
    notes: str | None = None
    lines: list[GiftLineIn]


def _out(db: Session, doc: GiftIssue) -> dict:
    tech = db.get(Customer, doc.technician_customer_id)
    wh = db.get(Warehouse, doc.warehouse_id)
    names = dict(db.execute(select(Item.id, Item.name).where(
        Item.id.in_([ln.item_id for ln in doc.lines]))).all()) if doc.lines else {}
    return {
        "id": doc.id, "document_number": doc.document_number,
        "issue_date": str(doc.issue_date), "warehouse_id": doc.warehouse_id,
        "warehouse": wh.name if wh else None,
        "technician_customer_id": doc.technician_customer_id,
        "technician": tech.name if tech else None,
        "points": str(doc.points), "notes": doc.notes, "cancelled": doc.cancelled,
        "lines": [{"item_id": ln.item_id, "item": names.get(ln.item_id),
                   "quantity": str(ln.quantity)} for ln in doc.lines],
    }


@router.get("")
def list_gift_issues(
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    technician_customer_id: int | None = Query(None),
    current: CurrentUser = Depends(require_capability(CAP_COUPON_RECEIVE)),
    db: Session = Depends(get_db),
) -> list[dict]:
    stmt = branch_scope.scope(select(GiftIssue), GiftIssue, current)
    if date_from:
        stmt = stmt.where(GiftIssue.issue_date >= date_from)
    if date_to:
        stmt = stmt.where(GiftIssue.issue_date <= date_to)
    if technician_customer_id:
        stmt = stmt.where(GiftIssue.technician_customer_id == technician_customer_id)
    docs = db.scalars(stmt.order_by(GiftIssue.issue_date.desc(), GiftIssue.id.desc())).all()
    return [_out(db, d) for d in docs]


@router.post("")
def create_gift_issue(
    body: GiftIssueIn,
    current: CurrentUser = Depends(require_capability(CAP_COUPON_RECEIVE)),
    db: Session = Depends(get_db),
) -> dict:
    try:
        doc = gift_issue_service.create(
            db, issue_date=body.issue_date, warehouse_id=body.warehouse_id,
            technician_customer_id=body.technician_customer_id, points=body.points,
            notes=body.notes, actor_user_id=current.id,
            lines=[ln.model_dump() for ln in body.lines])
        db.commit()
    except GiftIssueError as exc:
        db.rollback()
        raise HTTPException(422, {"code": "gift_invalid", "message": str(exc)}) from exc
    return _out(db, doc)


@router.post("/{issue_id}/cancel")
def cancel_gift_issue(
    issue_id: int,
    current: CurrentUser = Depends(require_capability(CAP_COUPON_RECEIVE)),
    db: Session = Depends(get_db),
) -> dict:
    doc = db.get(GiftIssue, issue_id)
    if doc is None or not branch_scope.may_see(current, doc):
        raise HTTPException(404, {"code": "not_found", "message": "غير موجود"})
    try:
        doc = gift_issue_service.cancel(db, issue_id=issue_id, actor_user_id=current.id)
        db.commit()
    except GiftIssueError as exc:
        db.rollback()
        raise HTTPException(422, {"code": "gift_invalid", "message": str(exc)}) from exc
    return _out(db, doc)
