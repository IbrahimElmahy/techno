from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import case, func, select

from src.core.db import SessionLocal
from src.models.catalog import Item
from src.models.role import RoleName
from src.models.stock import LocationKind, StockDirection, StockMovement
from src.models.transfer import TransferRoute
from src.models.user import User
from src.models.warehouse import Warehouse
from src.services import stock_permit_service, transfer_service

WH = LocationKind.warehouse
NOTE = "تسوية رصيد سالب"


def balances(db) -> dict[tuple[int, int], Decimal]:
    signed = func.sum(case((StockMovement.direction == StockDirection.in_, StockMovement.quantity),
                           else_=-StockMovement.quantity))
    rows = db.execute(select(StockMovement.item_id, StockMovement.location_id, signed)
                      .where(StockMovement.location_kind == WH)
                      .group_by(StockMovement.item_id, StockMovement.location_id)).all()
    return {(i, w): Decimal(str(q)) for i, w, q in rows if q}


def plan(db) -> tuple[list, dict]:
    bal = balances(db)
    whs = {w.id: w for w in db.scalars(select(Warehouse)).all()}
    transfers, receipts = [], defaultdict(list)
    for (item_id, wh_id), q in sorted(bal.items(), key=lambda x: x[1]):
        if q >= 0:
            continue
        need = -q
        target = whs[wh_id]
        sources = sorted(
            ((w, have) for (i, w), have in bal.items()
             if i == item_id and w != wh_id and have >= need
             and whs[w].branch_id == target.branch_id and whs[w].inventory_role != "wip"),
            key=lambda x: (-x[1], x[0]))
        if sources:
            src, have = sources[0]
            bal[(item_id, src)] = have - need
            transfers.append((item_id, src, wh_id, need))
        else:
            receipts[wh_id].append((item_id, need))
    return transfers, receipts


def run(*, user: str, on: date, execute: bool) -> None:
    db = SessionLocal()
    try:
        actor = db.scalar(select(User).where(User.username == user))
        transfers, receipts = plan(db)
        ids = {t[0] for t in transfers} | {i for ls in receipts.values() for i, _ in ls}
        items = {i.id: i for i in db.scalars(select(Item).where(Item.id.in_(ids or [-1])))}
        whs = {w.id: w for w in db.scalars(select(Warehouse)).all()}
        print(f"تحويلات: {len(transfers)} · أذونات إضافة: {len(receipts)} — بتاريخ {on}")
        for item_id, src, dst, qty in transfers:
            it = items[item_id]
            print(f"  تحويل  {it.code:<12} {it.name[:30]:<30} {qty:>8}  {whs[src].name} ← {whs[dst].name}")
        for wh_id, lines in receipts.items():
            for item_id, qty in lines:
                it = items[item_id]
                print(f"  إضافة  {it.code:<12} {it.name[:30]:<30} {qty:>8}  في {whs[wh_id].name}")
        if not execute:
            print("عرض فقط — أضف --yes للتنفيذ")
            return
        for item_id, src, dst, qty in transfers:
            t = transfer_service.initiate(
                db, item_id=item_id, quantity=qty, route=TransferRoute.central_to_branch,
                source_kind=WH, source_id=src, dest_kind=WH, dest_id=dst,
                initiated_by=actor.id, transfer_date=on, notes=NOTE)
            transfer_service.approve(db, transfer_id=t.id, approver_role=RoleName.system_admin,
                                     approver_branch_id=None, approver_user_id=actor.id,
                                     is_admin=True)
            print(f"{t.document_number} ← {items[item_id].code}")
        for wh_id, lines in receipts.items():
            p = stock_permit_service.create_permit(
                db, kind="receipt", warehouse_id=wh_id, actor_user_id=actor.id, notes=NOTE,
                permit_date=on, lines=[{"item_id": i, "quantity": str(q)} for i, q in lines])
            print(f"{p.document_number} ← {whs[wh_id].name}: {len(lines)} صنف بتكلفة {p.total_cost}")
        db.flush()
        left = [k for k, q in balances(db).items() if q < 0]
        if left:
            db.rollback()
            raise SystemExit(f"لسه فيه سالب: {left}")
        db.commit()
        print("تم — مافيش رصيد سالب.")
    finally:
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="تصفير الأرصدة السالبة بتحويل من مخزن في نفس الفرع أو إذن إضافة")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--date", default=str(date.today()))
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()
    run(user=a.user, on=date.fromisoformat(a.date), execute=a.yes)


if __name__ == "__main__":
    main()
