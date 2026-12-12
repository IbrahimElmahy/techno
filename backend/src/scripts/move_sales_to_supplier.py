from __future__ import annotations

import argparse

from sqlalchemy import select, update

from src.core.db import SessionLocal
from src.models.customer import Customer, CustomerAccount
from src.models.ledger import LedgerEntry, LedgerLine
from src.models.loyalty import PointRecord
from src.models.org import Territory
from src.models.sales import SalesInvoice
from src.models.supplier import Supplier, SupplierAccount
from src.services import audit_service, customer_service, ledger_service


def supplier_card(db, supplier: Supplier, payable: int) -> Customer:
    card = db.scalar(select(Customer).where(Customer.supplier_id == supplier.id,
                                            Customer.active.is_(True)).order_by(Customer.id))
    if card is None:
        territory_id = db.scalar(select(Territory.id).where(
            Territory.branch_id == supplier.branch_id).order_by(Territory.id))
        card = Customer(code=customer_service._next_code(db), name=supplier.name,
                        customer_type="trader", phone=supplier.phone, address=supplier.address,
                        territory_id=territory_id, branch_id=supplier.branch_id,
                        supplier_id=supplier.id)
        db.add(card)
        db.flush()
        print(f"كارت عميل جديد للمورد: {card.id} {card.code}")
    links = db.scalars(select(CustomerAccount).where(CustomerAccount.customer_id == card.id)).all()
    if not links:
        db.add(CustomerAccount(customer_id=card.id, account_id=payable))
        db.flush()
    elif any(link.account_id != payable for link in links):
        raise SystemExit(f"كارت {card.id} مربوط بحساب غير حساب المورد")
    return card


def main() -> None:
    ap = argparse.ArgumentParser(description="نقل فواتير بيع إلى مورد (على حساب المورد)")
    ap.add_argument("--invoice-ids", type=int, nargs="+", required=True)
    ap.add_argument("--supplier-id", type=int, required=True)
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args()
    db = SessionLocal()
    try:
        supplier = db.get(Supplier, args.supplier_id)
        payable = db.scalar(select(SupplierAccount.account_id).where(
            SupplierAccount.supplier_id == supplier.id))
        if payable is None:
            raise SystemExit("المورد ليس له حساب")
        card = supplier_card(db, supplier, payable)
        for iid in args.invoice_ids:
            inv = db.get(SalesInvoice, iid)
            old_id = inv.customer_id
            old_accounts = set(db.scalars(select(CustomerAccount.account_id).where(
                CustomerAccount.customer_id == old_id)).all())
            entry = db.get(LedgerEntry, inv.ledger_entry_id)
            lines = db.scalars(select(LedgerLine).where(LedgerLine.entry_id == entry.id)).all()
            party = [ln for ln in lines if ln.account_id in old_accounts]
            if len(party) != 1:
                raise SystemExit(f"{inv.document_number}: سطر الطرف غير واضح ({len(party)})")
            print(f"{inv.document_number} {inv.net}: عميل {old_id} ← {card.id}، "
                  f"حساب {party[0].account_id} ← {payable}")
            inv.prior_balance = ledger_service.total_balance_of(db, [payable])
            party[0].account_id = payable
            for ln in lines:
                if ln.partner_id == old_id:
                    ln.partner_id = card.id
            if entry.partner_id == old_id:
                entry.partner_id = card.id
            db.execute(update(PointRecord).where(PointRecord.sales_invoice_id == inv.id,
                                                 PointRecord.customer_id == old_id)
                       .values(customer_id=card.id))
            inv.customer_id = card.id
            audit_service.record(db, action="sale.move_party", actor_user_id=None,
                                 entity_type="sales_invoice", entity_id=inv.id,
                                 before={"customer_id": old_id},
                                 after={"customer_id": card.id, "account_id": payable})
        if not args.yes:
            db.rollback()
            print("عرض فقط — أضف --yes للتنفيذ")
            return
        db.commit()
        print("تم")
    finally:
        db.close()


if __name__ == "__main__":
    main()
