from __future__ import annotations

import argparse

from src.core.db import SessionLocal
from src.models.customer import Customer
from src.models.supplier import Supplier
from src.services import audit_service


def main() -> None:
    ap = argparse.ArgumentParser(description="فك ربط كارت عميل بمورد")
    ap.add_argument("--customer-id", type=int, required=True)
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args()
    db = SessionLocal()
    try:
        card = db.get(Customer, args.customer_id)
        if card is None or not card.supplier_id:
            print("الكارت غير موجود أو غير مربوط بمورد")
            return
        sup = db.get(Supplier, card.supplier_id)
        print(f"{card.id} {card.name} ← مورد {sup.id} {sup.name}")
        if not args.yes:
            print("عرض فقط — أضف --yes للتنفيذ")
            return
        before = card.supplier_id
        card.supplier_id = None
        audit_service.record(db, action="customer.unlink_supplier", actor_user_id=None,
                             entity_type="customer", entity_id=card.id,
                             before={"supplier_id": before}, after={"supplier_id": None})
        db.commit()
        print("تم")
    finally:
        db.close()


if __name__ == "__main__":
    main()
