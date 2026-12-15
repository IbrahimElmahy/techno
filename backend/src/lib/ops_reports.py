from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.core.money import ZERO, ZERO_QTY, to_money, to_qty
from src.lib import report_statement
from src.models.cheque import Cheque, ChequeDirection, ChequeStatus
from src.models.coupon_receipt import CouponReceipt, CouponReceiptLine, receipt_counted
from src.models.customer import Customer
from src.models.inspection import Inspection, VisitKind
from src.models.loyalty import Coupon, CouponType, PointRecord
from src.models.org import Branch
from src.models.reservation import Reservation
from src.models.supplier import Supplier
from src.models.trade_order import TradeOrder
from src.models.user import User

SUBJECTS = ("points", "coupons", "coupon_receipts", "inspections", "cheques",
            "orders", "reservations")
LEVELS = ("detail", "summary")
GROUPS = ("none", "customer", "supplier", "rep", "kind", "status", "month", "branch", "shop")

DEFAULT_LIMIT = 500
MAX_LIMIT = 5000

_STATEMENT_SOURCE = {
    "points": (PointRecord, ()),
    "coupons": (Coupon, ()),
    "coupon_receipts": (CouponReceipt, ()),
    "inspections": (Inspection, ()),
    "cheques": (Cheque, ("description",)),
    "orders": (TradeOrder, ()),
    "reservations": (Reservation, ()),
}


def statement_supported(subject: str) -> bool:
    model, extra = _STATEMENT_SOURCE[subject]
    return report_statement.supported(model, extra)


def _statement_of(subject: str, obj) -> str | None:
    model, extra = _STATEMENT_SOURCE[subject]
    return report_statement.text_of(obj, extra)


class OpsReportError(ValueError):
    pass


def _as_date(value) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.fromisoformat(str(value)[:19]).date()


def _lookups(db: Session) -> dict:
    return {
        "customers": {c.id: c.name for c in db.scalars(select(Customer)).all()},
        "suppliers": {s.id: s.name for s in db.scalars(select(Supplier)).all()},
        "users": {u.id: (u.full_name or u.username) for u in db.scalars(select(User)).all()},
        "branches": {b.id: b.name for b in db.scalars(select(Branch)).all()},
    }


def _row(*, when: date | None = None, document_number: str | None = None,
         party_id: int | None = None, party: str | None = None,
         rep_id: int | None = None, rep: str | None = None,
         kind: str = "", label: str = "", status: str = "",
         branch_id: int | None = None, branch: str | None = None,
         shop: str | None = None, quantity=ZERO_QTY, amount=ZERO,
         counts: bool = True, statement: str | None = None,
         extra: dict | None = None) -> dict:
    return {
        "date": str(when) if when else None,
        "period": str(when)[:7] if when else "",
        "document_number": document_number,
        "party_id": party_id, "party": party,
        "rep_id": rep_id, "rep": rep,
        "kind": kind, "label": label, "status": status,
        "branch_id": branch_id, "branch": branch,
        "shop": shop,
        "statement": statement,
        "quantity": str(to_qty(Decimal(str(quantity or 0)))),
        "amount": str(to_money(Decimal(str(amount or 0)))),
        "counts": counts,
        **(extra or {}),
    }


def _within(when: date | None, date_from: date | None, date_to: date | None) -> bool:
    if when is None:
        return not (date_from or date_to)
    if date_from and when < date_from:
        return False
    return not (date_to and when > date_to)


def _point_label(kind: str) -> str:
    from src.services.points_service import KIND_LABELS

    return KIND_LABELS.get(kind, kind)


def _collect_points(db, look, filters) -> list[dict]:
    date_from, date_to = filters["date_from"], filters["date_to"]
    stmt = select(PointRecord)
    if date_from:
        stmt = stmt.where(PointRecord.created_at >= date_from)
    if date_to:
        stmt = stmt.where(PointRecord.created_at < date_to + timedelta(days=1))
    if filters.get("customer_id"):
        stmt = stmt.where(PointRecord.customer_id == filters["customer_id"])

    rows = []
    for record in db.scalars(stmt.order_by(PointRecord.created_at.desc(), PointRecord.id.desc())).all():
        when = record.created_at.date() if record.created_at else None
        kind = record.kind.value
        rows.append(_row(
            when=when,
            party_id=record.customer_id, party=look["customers"].get(record.customer_id),
            rep_id=record.actor_user_id, rep=look["users"].get(record.actor_user_id),
            kind=_point_label(kind), label=_point_label(kind), status=kind,
            quantity=record.delta,
            statement=_statement_of("points", record),
            extra={"delta": str(record.delta),
                   "sales_invoice_id": record.sales_invoice_id,
                   "coupon_id": record.coupon_id},
        ))
    return rows


_COUPON_STATUS = {"issued": "مصروف", "redeemed": "مستهلك", "voided": "ملغي"}


def _side(kind) -> str | None:
    k = str(kind or "")
    if "ذهب" in k:
        return "gold"
    if "فض" in k:
        return "silver"
    return None


def _collect_coupons(db, look, filters) -> list[dict]:
    date_from, date_to = filters["date_from"], filters["date_to"]
    types = {t.id: t.name for t in db.scalars(select(CouponType)).all()}
    rows = []
    for coupon in db.scalars(select(Coupon).order_by(Coupon.created_at.desc(), Coupon.id.desc())).all():
        when = coupon.created_at.date() if coupon.created_at else None
        if not _within(when, date_from, date_to):
            continue
        if filters.get("customer_id") and coupon.customer_id != filters["customer_id"]:
            continue
        status = coupon.status.value
        rows.append(_row(
            when=when,
            party_id=coupon.customer_id, party=look["customers"].get(coupon.customer_id),
            kind=types.get(coupon.coupon_type_id, coupon.kind.value),
            label=_COUPON_STATUS.get(status, status), status=status,
            quantity=1, amount=coupon.value,
            statement=_statement_of("coupons", coupon),
            counts=status != "voided",
            extra={"serial": coupon.serial,
                   "points_consumed": coupon.points_consumed,
                   **_sides_of({_side(types.get(coupon.coupon_type_id, coupon.kind.value)): 1})},
        ))
    return rows


def _collect_coupon_receipts(db, look, filters) -> list[dict]:
    date_from, date_to = filters["date_from"], filters["date_to"]
    rows = []
    line_sums = dict(db.execute(
        select(CouponReceiptLine.receipt_id,
               func.sum(func.coalesce(CouponReceiptLine.value, CouponReceipt.declared_value, 0)))
        .join(CouponReceipt, CouponReceipt.id == CouponReceiptLine.receipt_id)
        .group_by(CouponReceiptLine.receipt_id)).all())
    kind_col = func.coalesce(CouponReceiptLine.coupon_kind, CouponReceipt.declared_kind, "")
    per_kind: dict = {}
    for rid, kind, n in db.execute(
            select(CouponReceiptLine.receipt_id, kind_col, func.count(CouponReceiptLine.id))
            .join(CouponReceipt, CouponReceipt.id == CouponReceiptLine.receipt_id)
            .group_by(CouponReceiptLine.receipt_id, kind_col)).all():
        side = _side(kind)
        if side:
            per_kind.setdefault(rid, {})[side] = per_kind.get(rid, {}).get(side, 0) + int(n)
    for receipt in db.scalars(select(CouponReceipt).where(receipt_counted())
                              .order_by(CouponReceipt.id.desc())).all():
        when = receipt.received_date or (
            receipt.created_at.date() if receipt.created_at else None)
        if not _within(when, date_from, date_to):
            continue
        if filters.get("customer_id") and receipt.customer_id != filters["customer_id"]:
            continue
        if filters.get("rep_id") and receipt.rep_user_id != filters["rep_id"]:
            continue
        rows.append(_row(
            when=when, document_number=receipt.document_number,
            party_id=receipt.customer_id, party=look["customers"].get(receipt.customer_id),
            rep_id=receipt.rep_user_id, rep=look["users"].get(receipt.rep_user_id),
            kind=receipt.declared_kind or "عادي",
            label=receipt.declared_kind or "عادي",
            status=receipt.customer_type or "",
            quantity=receipt.coupon_count,
            amount=(Decimal(str(line_sums[receipt.id])) if receipt.id in line_sums
                    else Decimal(str(receipt.declared_value or 0))
                    * Decimal(str(receipt.coupon_count or 0))),
            statement=_statement_of("coupon_receipts", receipt),
            extra={**_sides_of(per_kind.get(receipt.id) or (
                       {_side(receipt.declared_kind): int(receipt.coupon_count or 0)})),
                   "declared_value": str(receipt.declared_value or 0),
                   "synced": receipt.client_uuid is not None,
                   "notes": receipt.notes},
        ))
    return rows


def _sides_of(counts: dict) -> dict:
    return {"gold": int(counts.get("gold", 0)), "silver": int(counts.get("silver", 0))}


_VISIT_LABEL = {VisitKind.technician: "معاينة فني", VisitKind.regular: "زيارة عادية"}


def _collect_inspections(db, look, filters) -> list[dict]:
    date_from, date_to = filters["date_from"], filters["date_to"]
    rows = []
    for visit in db.scalars(select(Inspection).order_by(Inspection.inspection_date.desc(), Inspection.id.desc())).all():
        when = visit.inspection_date
        if not _within(when, date_from, date_to):
            continue
        if filters.get("rep_id") and visit.rep_user_id != filters["rep_id"]:
            continue
        if filters.get("customer_id") and visit.customer_id != filters["customer_id"]:
            continue
        status = visit.status.value
        rows.append(_row(
            when=when, document_number=visit.document_number,
            party_id=visit.customer_id,
            party=look["customers"].get(visit.customer_id) or visit.owner_name,
            rep_id=visit.rep_user_id, rep=look["users"].get(visit.rep_user_id),
            kind=visit.inspection_type or _VISIT_LABEL.get(visit.visit_kind, ""),
            label=_VISIT_LABEL.get(visit.visit_kind, visit.visit_kind.value),
            status=status,
            shop=visit.purchase_shop,
            quantity=visit.total_points,
            counts=status != "rejected",
            statement=_statement_of("inspections", visit),
            extra={"visit_kind": visit.visit_kind.value,
                   "technician_name": visit.technician_name,
                   "owner_name": visit.owner_name,
                   "printed": visit.printed,
                   "items": len(visit.items or [])},
        ))
    return rows


_CHEQUE_STATUS = {"pending": "تحت التحصيل", "settled": "محصّل",
                  "bounced": "مرتد", "cancelled": "ملغي"}


def _collect_cheques(db, look, filters, *, today: date) -> list[dict]:
    date_from, date_to = filters["date_from"], filters["date_to"]
    rows = []
    for cheque in db.scalars(select(Cheque).order_by(Cheque.due_date.desc(), Cheque.id.desc())).all():
        if not _within(cheque.due_date, date_from, date_to):
            continue
        incoming = cheque.direction == ChequeDirection.incoming
        if filters.get("customer_id") and not (
                incoming and cheque.customer_id == filters["customer_id"]):
            continue
        party_id = cheque.customer_id if incoming else cheque.supplier_id
        party = (look["customers"] if incoming else look["suppliers"]).get(party_id)
        status = cheque.status.value
        days = (cheque.due_date - today).days if cheque.due_date else None
        rows.append(_row(
            when=cheque.due_date, document_number=cheque.document_number,
            party_id=party_id, party=party,
            kind="وارد" if incoming else "صادر",
            label=_CHEQUE_STATUS.get(status, status), status=status,
            quantity=1, amount=cheque.amount,
            counts=status not in ("cancelled",),
            statement=_statement_of("cheques", cheque),
            extra={"cheque_number": cheque.cheque_number,
                   "bank_name": cheque.bank_name,
                   "issue_date": str(cheque.issue_date) if cheque.issue_date else None,
                   "due_date": str(cheque.due_date) if cheque.due_date else None,
                   "settled_on": str(cheque.settled_on) if cheque.settled_on else None,
                   "direction": cheque.direction.value,
                   "days_to_due": days,
                   "overdue": bool(days is not None and days < 0
                                   and cheque.status == ChequeStatus.pending)},
        ))
    return rows


_ORDER_STATUS = {"open": "مفتوح", "converted": "تحوّل إلى فاتورة", "cancelled": "ملغي"}


def _collect_orders(db, look, filters, *, today: date) -> list[dict]:
    date_from, date_to = filters["date_from"], filters["date_to"]
    rows = []
    for order in db.scalars(select(TradeOrder).order_by(TradeOrder.order_date.desc(), TradeOrder.id.desc())).all():
        if not _within(order.order_date, date_from, date_to):
            continue
        sale = order.kind.value == "sale"
        if filters.get("customer_id") and not (
                sale and order.customer_id == filters["customer_id"]):
            continue
        party_id = order.customer_id if sale else order.supplier_id
        party = (look["customers"] if sale else look["suppliers"]).get(party_id)
        status = order.status.value
        late = bool(order.due_date and order.due_date < today and status == "open")
        rows.append(_row(
            when=order.order_date, document_number=order.document_number,
            party_id=party_id, party=party,
            branch_id=order.branch_id, branch=look["branches"].get(order.branch_id),
            kind="طلب بيع" if sale else "طلب شراء",
            label=_ORDER_STATUS.get(status, status), status=status,
            quantity=len(order.lines or []), amount=order.total,
            counts=status != "cancelled",
            statement=_statement_of("orders", order),
            extra={"order_kind": order.kind.value,
                   "due_date": str(order.due_date) if order.due_date else None,
                   "converted_invoice_id": order.converted_invoice_id,
                   "late": late},
        ))
    return rows


_RESERVATION_STATUS = {"active": "سارٍ", "converted": "تحوّل إلى فاتورة", "cancelled": "ملغي"}
_HOLD_PLACE = {"warehouse": "مخزن", "custody": "عهدة مندوب"}


def _collect_reservations(db, look, filters, *, today: date) -> list[dict]:
    date_from, date_to = filters["date_from"], filters["date_to"]
    rows = []
    for hold in db.scalars(select(Reservation).order_by(Reservation.expires_on.desc(), Reservation.id.desc())).all():
        if not _within(hold.expires_on, date_from, date_to):
            continue
        if filters.get("customer_id") and hold.customer_id != filters["customer_id"]:
            continue
        status = hold.status.value
        rows.append(_row(
            when=hold.expires_on, document_number=hold.document_number,
            party_id=hold.customer_id, party=look["customers"].get(hold.customer_id),
            kind=_HOLD_PLACE.get(hold.location_kind.value, hold.location_kind.value),
            label=_RESERVATION_STATUS.get(status, status), status=status,
            quantity=hold.quantity,
            counts=status == "active",
            statement=_statement_of("reservations", hold),
            extra={"item_id": hold.item_id,
                   "expires_on": str(hold.expires_on),
                   "expired": bool(hold.expires_on and hold.expires_on < today
                                   and status == "active")},
        ))
    return rows


_GROUP_KEY = {
    "customer": ("party_id", "party"),
    "supplier": ("party_id", "party"),
    "rep": ("rep_id", "rep"),
    "kind": ("kind", "kind"),
    "status": ("label", "label"),
    "month": ("period", "period"),
    "branch": ("branch_id", "branch"),
    "shop": ("shop", "shop"),
}


def _group(rows: list[dict], group_by: str) -> list[dict]:
    key_field, label_field = _GROUP_KEY[group_by]
    buckets: dict = {}
    for row in rows:
        key = row.get(key_field)
        bucket = buckets.setdefault(key, {
            "key": key, "label": row.get(label_field) or "— بدون —",
            "rows": 0, "counted": 0, "quantity": ZERO_QTY, "amount": ZERO,
            "gold": 0, "silver": 0,
        })
        bucket["rows"] += 1
        if not row.get("counts", True):
            continue
        bucket["counted"] += 1
        bucket["quantity"] += Decimal(row["quantity"])
        bucket["amount"] += Decimal(row["amount"])
        bucket["gold"] += int(row.get("gold") or 0)
        bucket["silver"] += int(row.get("silver") or 0)
    out = [{
        "key": b["key"], "label": b["label"], "rows": b["rows"], "counted": b["counted"],
        "gold": b["gold"], "silver": b["silver"],
        "quantity": str(to_qty(b["quantity"])), "amount": str(to_money(b["amount"])),
    } for b in buckets.values()]
    if group_by == "month":
        out.sort(key=lambda r: str(r["key"] or ""), reverse=True)
    else:
        out.sort(key=lambda r: (Decimal(r["amount"]), Decimal(r["quantity"])), reverse=True)
    return out


def _totals(rows: list[dict]) -> dict:
    counted = [r for r in rows if r.get("counts", True)]
    return {
        "rows": len(rows),
        "counted": len(counted),
        "excluded": len(rows) - len(counted),
        "quantity": str(to_qty(sum((Decimal(r["quantity"]) for r in counted), ZERO_QTY))),
        "amount": str(to_money(sum((Decimal(r["amount"]) for r in counted), ZERO))),
        "gold": sum(int(r.get("gold") or 0) for r in counted),
        "silver": sum(int(r.get("silver") or 0) for r in counted),
    }


def _only_branch(db: Session, rows: list[dict], branch_id: int) -> list[dict]:
    cust = dict(db.execute(select(Customer.id, Customer.branch_id)).all())
    supp = dict(db.execute(select(Supplier.id, Supplier.branch_id)).all())
    users = dict(db.execute(select(User.id, User.branch_id)).all())

    def owner(r: dict) -> int | None:
        if r.get("branch_id") is not None:
            return r["branch_id"]
        pid = r.get("party_id")
        if pid is not None:
            outgoing = r.get("direction") in ("outgoing", "out", "payable")
            b = supp.get(pid) if outgoing else cust.get(pid)
            if b is not None:
                return b
        rid = r.get("rep_id")
        return users.get(rid) if rid is not None else None

    return [r for r in rows if owner(r) in (branch_id, None)]


def ops(
    db: Session,
    *,
    subject: str = "inspections",
    level: str = "detail",
    group_by: str = "none",
    date_from=None,
    date_to=None,
    customer_id: int | None = None,
    rep_id: int | None = None,
    status: str | None = None,
    kind: str | None = None,
    due_within_days: int | None = None,
    only_open: bool = False,
    limit: int | None = None,
    offset: int = 0,
    today: date | None = None,
    statement: str | None = None,
    branch_id: int | None = None,
) -> dict:
    if subject not in SUBJECTS:
        raise OpsReportError(f"موضوع غير معروف: {subject}")
    if level not in LEVELS:
        raise OpsReportError(f"مستوى غير معروف: {level}")
    if group_by not in GROUPS:
        raise OpsReportError(f"تجميع غير معروف: {group_by}")
    if level == "summary" and group_by == "none":
        raise OpsReportError("يتطلب الملخّص تجميعاً.")

    today = today or date.today()
    look = _lookups(db)
    filters = {
        "date_from": _as_date(date_from), "date_to": _as_date(date_to),
        "customer_id": customer_id, "rep_id": rep_id,
    }
    if due_within_days is not None:
        filters["date_from"] = filters["date_from"] or today
        filters["date_to"] = today + timedelta(days=int(due_within_days))

    if subject == "points":
        rows = _collect_points(db, look, filters)
    elif subject == "coupons":
        rows = _collect_coupons(db, look, filters)
    elif subject == "coupon_receipts":
        rows = _collect_coupon_receipts(db, look, filters)
    elif subject == "inspections":
        rows = _collect_inspections(db, look, filters)
    elif subject == "cheques":
        rows = _collect_cheques(db, look, filters, today=today)
    elif subject == "orders":
        rows = _collect_orders(db, look, filters, today=today)
    else:
        rows = _collect_reservations(db, look, filters, today=today)

    if branch_id is not None:
        rows = _only_branch(db, rows, branch_id)
    rows.sort(key=lambda r: r["date"] or "", reverse=True)

    if status:
        rows = [r for r in rows if r["status"] == status]
    if kind:
        rows = [r for r in rows if r["kind"] == kind]
    if only_open:
        rows = [r for r in rows if r["status"] in ("pending", "open", "active", "issued")]
    wanted = report_statement.needle(statement)
    if wanted:
        rows = [r for r in rows if report_statement.matches(r.get("statement"), wanted)]
    supported = statement_supported(subject)

    totals = _totals(rows)

    if level == "summary" or group_by != "none":
        grouped = _group(rows, group_by)
        return {"subject": subject, "level": level, "group_by": group_by,
                "rows": grouped, "totals": totals, "statement_supported": supported,
                "page": {"limit": None, "offset": 0, "total_rows": len(grouped),
                         "truncated": False}}

    size = min(int(limit or DEFAULT_LIMIT), MAX_LIMIT) if limit != 0 else len(rows)
    start = max(0, int(offset or 0))
    page = rows[start:start + size] if size else rows[start:]
    return {
        "subject": subject, "level": level, "group_by": group_by,
        "rows": page, "totals": totals, "statement_supported": supported,
        "page": {"limit": size or None, "offset": start, "total_rows": len(rows),
                 "truncated": start + len(page) < len(rows)},
    }


def top_customers(db: Session, *, metric: str = "points", limit: int = 20,
                  date_from=None, date_to=None) -> dict:
    if metric not in ("points", "coupons"):
        raise OpsReportError(f"مقياس غير معروف: {metric}")
    subject = "points" if metric == "points" else "coupons"
    report = ops(db, subject=subject, level="summary", group_by="customer",
                 date_from=date_from, date_to=date_to)
    rows = report["rows"][:max(1, int(limit))]
    return {"subject": subject, "metric": metric, "level": "summary",
            "group_by": "customer", "rows": rows, "totals": report["totals"],
            "page": {"limit": limit, "offset": 0,
                     "total_rows": len(report["rows"]),
                     "truncated": len(report["rows"]) > len(rows)}}
