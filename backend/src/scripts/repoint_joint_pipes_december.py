from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select

from src.core.db import SessionLocal
from src.models.catalog import Item
from src.models.loyalty import PointKind, PointRecord, ProductPointValue
from src.models.sales import SalesInvoice, SalesInvoiceLine, SalesReturn
from src.services import audit_service

Q = Decimal("0.001")
FROM = date(2026, 12, 1)


def main() -> None:
    ap = argparse.ArgumentParser(description="نقاط المواسير الجوان في فواتير ديسمبر بالقيمة الحالية")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    with SessionLocal() as db:
        current = {i: Decimal(str(v)) for i, v in db.execute(
            select(Item.id, ProductPointValue.point_value)
            .join(ProductPointValue, ProductPointValue.item_id == Item.id)
            .where(Item.name.like("ماسور%جوان%"))).all()}
        lines = db.scalars(
            select(SalesInvoiceLine).join(SalesInvoice, SalesInvoice.id == SalesInvoiceLine.invoice_id)
            .where(SalesInvoice.invoice_date >= FROM,
                   SalesInvoiceLine.item_id.in_(current.keys()),
                   SalesInvoiceLine.point_value > 0)).all()
        touched: set[int] = set()
        for ln in lines:
            new = current[ln.item_id]
            if Decimal(str(ln.point_value)) != new:
                ln.point_value = new
                touched.add(ln.invoice_id)
        db.flush()

        customers: dict[int, Decimal] = defaultdict(Decimal)
        changed_earn = changed_rev = 0
        for inv_id in sorted(touched):
            inv = db.get(SalesInvoice, inv_id)
            values = {}
            total = Decimal(0)
            for ln in inv.lines:
                v = Decimal(str(ln.point_value or 0))
                values.setdefault(ln.item_id, v)
                total += v * Decimal(str(ln.quantity))
            total = total.quantize(Q)
            earns = db.scalars(select(PointRecord).where(
                PointRecord.sales_invoice_id == inv_id, PointRecord.kind == PointKind.earn)).all()
            if len(earns) == 1 and Decimal(str(earns[0].delta)) != total:
                customers[inv.customer_id] += total - Decimal(str(earns[0].delta))
                earns[0].delta = total
                changed_earn += 1
            for ret in db.scalars(select(SalesReturn).where(SalesReturn.sales_invoice_id == inv_id)).all():
                rev = db.scalars(select(PointRecord).where(
                    PointRecord.sales_return_id == ret.id, PointRecord.kind == PointKind.reverse)).all()
                if len(rev) != 1:
                    continue
                r = sum((values.get(rl.item_id, Decimal(0)) * Decimal(str(rl.quantity))
                         for rl in ret.lines), Decimal(0)).quantize(Q)
                if Decimal(str(rev[0].delta)) != -r:
                    customers[inv.customer_id] += -r - Decimal(str(rev[0].delta))
                    rev[0].delta = -r
                    changed_rev += 1
        db.flush()

        negative = []
        for cid in customers:
            bal = db.scalar(select(func.coalesce(func.sum(PointRecord.delta), 0))
                            .where(PointRecord.customer_id == cid))
            if bal < 0:
                negative.append((cid, bal))
        print(f"lines={sum(1 for _ in lines)} invoices={len(touched)} earn_changed={changed_earn} "
              f"returns_changed={changed_rev} customers={len(customers)} "
              f"points_delta={sum(customers.values())}")
        print("negative balances:", negative)
        if args.apply:
            audit_service.record(db, action="points.repoint_joint_pipes_dec", actor_user_id=1,
                                 entity_type="point_record", entity_id=None,
                                 after={"invoices": len(touched), "delta": str(sum(customers.values()))})
            db.commit()
            print("applied")
        else:
            db.rollback()
            print("dry run")


if __name__ == "__main__":
    main()
