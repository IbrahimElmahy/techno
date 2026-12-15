from __future__ import annotations

import sys
from collections import defaultdict
from datetime import date, datetime, time
from decimal import Decimal

from sqlalchemy import select

from src.core.db import SessionLocal
from src.models.customer import Customer
from src.models.inspection import Inspection, InspectionStatus
from src.models.loyalty import PointKind, PointRecord
from src.services import audit_service, points_service

FROM = date(2026, 1, 1)
ACTOR = 1


def _q(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.001"))


def run(*, execute: bool) -> None:
    db = SessionLocal()
    try:
        posted = select(PointRecord.inspection_id).where(PointRecord.inspection_id.is_not(None))
        rows = db.scalars(select(Inspection).where(
            Inspection.status == InspectionStatus.accepted,
            Inspection.merchant_customer_id.is_not(None),
            Inspection.total_points > 0,
            Inspection.inspection_date >= FROM,
            Inspection.id.not_in(posted),
        ).order_by(Inspection.inspection_date, Inspection.id)).all()

        per: dict[int, list[Decimal]] = defaultdict(list)
        for i in rows:
            per[i.merchant_customer_id].append(_q(i.total_points))
        names = dict(db.execute(select(Customer.id, Customer.name)
                                .where(Customer.id.in_(list(per)))).all()) if per else {}
        total = sum((sum(v, Decimal(0)) for v in per.values()), Decimal(0))
        print(f"معاينات: {len(rows)} · تجار: {len(per)} · نقاط: {total}")
        for cid, vals in sorted(per.items(), key=lambda kv: -sum(kv[1]))[:15]:
            print(f"  {names.get(cid, cid)}: {len(vals)} معاينة · {sum(vals)}")

        if not execute:
            print("تجربة فقط — أضف --execute للتنفيذ.")
            return
        for i in rows:
            points_service.post(
                db, customer_id=i.merchant_customer_id, kind=PointKind.inspection,
                delta=-_q(i.total_points), inspection_id=i.id, actor_user_id=ACTOR,
                created_at=datetime.combine(i.inspection_date, time(12, 0)), flush=False)
        db.flush()
        audit_service.record(
            db, action="points.backfill_inspections_2026", actor_user_id=ACTOR,
            entity_type="point_record", entity_id=0,
            after={"inspections": len(rows), "merchants": len(per), "points": str(total)})
        db.commit()
        print("تم.")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    run(execute="--execute" in sys.argv)
