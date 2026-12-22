from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.loyalty import (
    PURSE_BY_KIND,
    PointPurse,
    Coupon,
    CouponStatus,
    CouponType,
    PointConversion,
    PointKind,
    PointRecord,
    ProductPointValue,
)


class PointError(Exception):
    pass


def _points(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.001"))


def balance(db: Session, customer_id: int, purse: PointPurse | None = None) -> Decimal:
    from src.services import points_service

    return points_service.balance(db, customer_id, purse)


def _post_record(
    db: Session,
    *,
    customer_id: int,
    kind: PointKind,
    delta: int,
    sales_invoice_id: int | None = None,
    sales_return_id: int | None = None,
    origin_earn_id: int | None = None,
    conversion_id: int | None = None,
    coupon_id: int | None = None,
    actor_user_id: int | None = None,
) -> PointRecord:
    rec = PointRecord(
        customer_id=customer_id,
        kind=kind,
        purse=PURSE_BY_KIND.get(
            kind.value if hasattr(kind, "value") else str(kind), PointPurse.both),
        delta=_points(delta),
        sales_invoice_id=sales_invoice_id,
        sales_return_id=sales_return_id,
        origin_earn_id=origin_earn_id,
        conversion_id=conversion_id,
        coupon_id=coupon_id,
        actor_user_id=actor_user_id,
    )
    db.add(rec)
    db.flush()
    return rec


def _point_value(db: Session, item_id: int) -> Decimal:
    ppv = db.scalar(select(ProductPointValue).where(ProductPointValue.item_id == item_id))
    return _points(ppv.point_value) if ppv else _points(0)


KEPT_POINTS = "kept_point_values"


def keep_point_values(db: Session, invoice) -> None:
    kept = {}
    for line in invoice.lines:
        if line.point_value is not None and line.item_id not in kept:
            kept[line.item_id] = _points(line.point_value)
    db.info.setdefault(KEPT_POINTS, {})[invoice.id] = kept


def earn_for_invoice(db: Session, invoice) -> PointRecord | None:
    kept = db.info.get(KEPT_POINTS, {}).pop(invoice.id, {})
    total = _points(0)
    for line in invoice.lines:
        value = kept.get(line.item_id)
        if value is None:
            value = _point_value(db, line.item_id)
        line.point_value = value
        total += value * Decimal(str(line.quantity))
    db.flush()
    total = _points(total)
    if total <= 0:
        return None
    return _post_record(
        db, customer_id=invoice.customer_id, kind=PointKind.earn, delta=total,
        sales_invoice_id=invoice.id,
    )


def _invoice_values(invoice) -> dict[int, Decimal]:
    values: dict[int, Decimal] = {}
    for line in invoice.lines:
        if line.point_value is not None and line.item_id not in values:
            values[line.item_id] = _points(line.point_value)
    return values


def _earn_record_for_invoice(db: Session, invoice_id: int) -> PointRecord | None:
    return db.scalar(
        select(PointRecord).where(
            PointRecord.sales_invoice_id == invoice_id, PointRecord.kind == PointKind.earn
        )
    )


def reverse_for_return(db: Session, sales_return, invoice) -> PointRecord | None:
    original = _invoice_values(invoice)
    r = _points(0)
    for line in sales_return.lines:
        value = original.get(line.item_id)
        if value is None:
            value = _point_value(db, line.item_id)
        r += value * Decimal(str(line.quantity))
    r = _points(r)
    if r <= 0:
        return None
    earn = _earn_record_for_invoice(db, invoice.id)
    return _post_record(
        db, customer_id=invoice.customer_id, kind=PointKind.reverse, delta=-r,
        sales_return_id=sales_return.id, origin_earn_id=earn.id if earn else None,
    )


def reverse_for_standalone_return(db: Session, sales_return) -> PointRecord | None:
    r = _points(0)
    for line in sales_return.lines:
        r += _point_value(db, line.item_id) * Decimal(str(line.quantity))
    r = _points(r)
    if r <= 0:
        return None
    return _post_record(
        db, customer_id=sales_return.customer_id, kind=PointKind.reverse, delta=-r,
        sales_return_id=sales_return.id,
    )


def reconcile_return(db: Session, customer_id: int, sales_return_id: int) -> None:
    if balance(db, customer_id) >= 0:
        return
    issued = db.scalars(
        select(Coupon)
        .where(Coupon.customer_id == customer_id, Coupon.status == CouponStatus.issued)
        .order_by(Coupon.id.desc())
    ).all()
    for coupon in issued:
        if balance(db, customer_id) >= 0:
            break
        coupon.status = CouponStatus.voided
        db.flush()
        _post_record(
            db, customer_id=customer_id, kind=PointKind.void_reclaim,
            delta=_points(coupon.points_consumed), coupon_id=coupon.id,
            sales_return_id=sales_return_id,
        )


def _next_serial(db: Session) -> str:
    from src.services.numbering import next_document_number

    return next_document_number(db, Coupon, "CPN", column=Coupon.serial, width=8)


def convert(db: Session, *, customer_id: int, coupon_type_ids: list[int], actor_user_id: int) -> list[Coupon]:
    if not coupon_type_ids:
        raise PointError("اختر نوع كوبون واحداً على الأقل.")
    available = balance(db, customer_id, PointPurse.coupon)
    conversion = PointConversion(customer_id=customer_id, actor_user_id=actor_user_id)
    db.add(conversion)
    db.flush()
    coupons: list[Coupon] = []
    for type_id in coupon_type_ids:
        ct = db.get(CouponType, type_id)
        if ct is None or not ct.active:
            raise PointError("نوع الكوبون غير موجود أو مقفل.")
        cost = _points(ct.point_cost)
        if cost > available:
            raise PointError("نقاط العميل غير كافية لنوع الكوبون المختار.")
        available -= cost
        coupon = Coupon(
            serial=_next_serial(db), customer_id=customer_id, coupon_type_id=ct.id,
            kind=ct.kind, value=ct.value, points_consumed=int(ct.point_cost),
            status=CouponStatus.issued, conversion_id=conversion.id,
        )
        db.add(coupon)
        db.flush()
        _post_record(
            db, customer_id=customer_id, kind=PointKind.converted, delta=-cost,
            conversion_id=conversion.id, coupon_id=coupon.id, actor_user_id=actor_user_id,
        )
        coupons.append(coupon)
    return coupons
