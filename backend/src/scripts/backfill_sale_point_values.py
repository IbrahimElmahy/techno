from __future__ import annotations

import argparse
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import func, select

from src.core.db import SessionLocal
from src.models.loyalty import PointKind, PointRecord, ProductPointValue
from src.models.sales import SalesInvoiceLine

Q = Decimal("0.001")


def main() -> None:
    ap = argparse.ArgumentParser(description="تثبيت نقاط كل سطر بيع بالنقاط التي اكتسبتها الفاتورة فعلاً")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    with SessionLocal() as db:
        current = {i: Decimal(str(v or 0)) for i, v in db.execute(
            select(ProductPointValue.item_id, ProductPointValue.point_value)).all()}
        earned = {i: Decimal(str(v or 0)) for i, v in db.execute(
            select(PointRecord.sales_invoice_id, func.sum(PointRecord.delta))
            .where(PointRecord.kind == PointKind.earn, PointRecord.sales_invoice_id.is_not(None))
            .group_by(PointRecord.sales_invoice_id)).all()}
        lines = db.scalars(select(SalesInvoiceLine).where(
            SalesInvoiceLine.point_value.is_(None))).all()
        by_invoice: dict[int, list[SalesInvoiceLine]] = defaultdict(list)
        for ln in lines:
            by_invoice[ln.invoice_id].append(ln)

        stats = defaultdict(int)
        for invoice_id, rows in by_invoice.items():
            e = earned.get(invoice_id, Decimal(0))
            c = sum((current.get(r.item_id, Decimal(0)) * Decimal(str(r.quantity)) for r in rows),
                    Decimal(0)).quantize(Q)
            if e <= 0:
                for r in rows:
                    r.point_value = Decimal(0)
                stats["no_points"] += 1
            elif c == e:
                for r in rows:
                    r.point_value = current.get(r.item_id, Decimal(0))
                stats["exact"] += 1
            elif c > 0:
                ratio = e / c
                for r in rows:
                    r.point_value = (current.get(r.item_id, Decimal(0)) * ratio).quantize(Q)
                stats["scaled"] += 1
            else:
                qty = sum((Decimal(str(r.quantity)) for r in rows), Decimal(0))
                for r in rows:
                    r.point_value = (e / qty).quantize(Q) if qty > 0 else Decimal(0)
                stats["by_quantity"] += 1

        print(f"lines={len(lines)} invoices={len(by_invoice)} " + " ".join(
            f"{k}={v}" for k, v in sorted(stats.items())))
        if args.apply:
            db.commit()
            print("applied")
        else:
            db.rollback()
            print("dry run")


if __name__ == "__main__":
    main()
