from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.core.money import ZERO_QTY, to_qty
from src.models.catalog import Item
from src.models.customer import Customer
from src.models.gift_issue import GiftIssue, GiftIssueLine
from src.models.stock import LocationKind, StockDirection
from src.models.warehouse import Warehouse
from src.services import audit_service, numbering, stock_service

DOC_TYPE = "gift_issue"
MOVE_TYPE = "loyalty_gift_out"
ZERO_POINTS = Decimal("0.000")


class GiftIssueError(Exception):
    pass


def _points(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.001"))


def create(db: Session, *, issue_date: date, warehouse_id: int, technician_customer_id: int,
           points, lines: list[dict], actor_user_id: int,
           notes: str | None = None) -> GiftIssue:
    wh = db.get(Warehouse, warehouse_id)
    if wh is None:
        raise GiftIssueError("المخزن غير موجود.")
    tech = db.get(Customer, technician_customer_id)
    if tech is None:
        raise GiftIssueError("الفني غير موجود.")
    pts = _points(points)
    if pts <= ZERO_POINTS:
        raise GiftIssueError("أدخل عدد نقاط الهدية.")
    if not lines:
        raise GiftIssueError("اختر هدية واحدة على الأقل.")

    need: dict[int, Decimal] = {}
    for raw in lines:
        item = db.get(Item, int(raw.get("item_id") or 0))
        if item is None:
            raise GiftIssueError("الصنف غير موجود.")
        q = to_qty(raw.get("quantity") or 0)
        if q <= ZERO_QTY:
            raise GiftIssueError(f"كمية «{item.name}» يجب أن تكون أكبر من صفر.")
        need[item.id] = need.get(item.id, ZERO_QTY) + q
    for item_id, q in need.items():
        have = to_qty(stock_service.on_hand(db, item_id, LocationKind.warehouse, warehouse_id))
        if have < q:
            name = db.get(Item, item_id).name
            raise GiftIssueError(f"رصيد «{name}» في المخزن {have.normalize():f} فقط.")

    doc = GiftIssue(
        document_number=numbering.next_document_number(db, GiftIssue, "GFT"),
        branch_id=wh.branch_id, issue_date=issue_date, warehouse_id=warehouse_id,
        technician_customer_id=technician_customer_id, points=pts, notes=notes,
        actor_user_id=actor_user_id)
    db.add(doc)
    db.flush()
    for raw in lines:
        q = to_qty(raw.get("quantity") or 0)
        item_id = int(raw["item_id"])
        mv = stock_service.post_movement(
            db, item_id=item_id, location_kind=LocationKind.warehouse,
            location_id=warehouse_id, movement_type=MOVE_TYPE,
            direction=StockDirection.out, quantity=q, actor_user_id=actor_user_id,
            source_doc_type=DOC_TYPE, source_doc_id=doc.id, movement_date=issue_date)
        db.add(GiftIssueLine(issue_id=doc.id, item_id=item_id, quantity=q,
                             stock_movement_id=mv.id))
    db.flush()
    audit_service.record(db, action="gift_issue.create", actor_user_id=actor_user_id,
                         entity_type="gift_issue", entity_id=doc.id,
                         after={"doc": doc.document_number, "points": str(pts),
                                "technician": technician_customer_id})
    return doc


def cancel(db: Session, *, issue_id: int, actor_user_id: int) -> GiftIssue:
    doc = db.get(GiftIssue, issue_id)
    if doc is None:
        raise GiftIssueError("الإذن غير موجود.")
    if doc.cancelled:
        raise GiftIssueError("الإذن ملغي بالفعل.")
    for line in doc.lines:
        if line.stock_movement_id:
            stock_service.reverse_movement(db, original_id=line.stock_movement_id,
                                           actor_user_id=actor_user_id)
    doc.cancelled = True
    db.flush()
    audit_service.record(db, action="gift_issue.cancel", actor_user_id=actor_user_id,
                         entity_type="gift_issue", entity_id=doc.id)
    return doc


def spent_by_technician(db: Session, *, date_from: date | None = None,
                        date_to: date | None = None,
                        branch_id: int | None = None) -> dict[int, Decimal]:
    stmt = (select(GiftIssue.technician_customer_id, func.sum(GiftIssue.points))
            .where(GiftIssue.cancelled.is_(False)))
    if date_from:
        stmt = stmt.where(GiftIssue.issue_date >= date_from)
    if date_to:
        stmt = stmt.where(GiftIssue.issue_date <= date_to)
    if branch_id is not None:
        stmt = stmt.where((GiftIssue.branch_id == branch_id) | GiftIssue.branch_id.is_(None))
    rows = db.execute(stmt.group_by(GiftIssue.technician_customer_id)).all()
    return {cid: _points(total) for cid, total in rows}
