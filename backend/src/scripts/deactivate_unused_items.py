from __future__ import annotations

import argparse

from sqlalchemy import func, select

from src.core.db import SessionLocal
from src.models.catalog import Item
from src.models.stock import StockMovement
from src.services import audit_service


def main() -> None:
    ap = argparse.ArgumentParser(description="إيقاف أصناف ليس لها أي حركة مخزنية")
    ap.add_argument("--ids", type=int, nargs="+", required=True)
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args()
    db = SessionLocal()
    try:
        plan = []
        for iid in args.ids:
            item = db.get(Item, iid)
            if item is None:
                print(f"{iid}: غير موجود")
                continue
            moves = db.scalar(select(func.count()).select_from(StockMovement)
                              .where(StockMovement.item_id == iid))
            if moves:
                print(f"{iid} {item.code} {item.name}: له {moves} حركة — لن يُوقف")
                continue
            if not item.active:
                print(f"{iid} {item.code} {item.name}: موقوف بالفعل")
                continue
            print(f"{iid} {item.code} {item.name}: سيُوقف")
            plan.append(item)
        if not args.yes:
            print("عرض فقط — أضف --yes للتنفيذ")
            return
        for item in plan:
            item.active = False
            audit_service.record(db, action="item.deactivate", actor_user_id=None,
                                 entity_type="item", entity_id=item.id,
                                 before={"active": True}, after={"active": False})
        db.commit()
        print(f"تم: {len(plan)}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
