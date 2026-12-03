from __future__ import annotations

import argparse

from sqlalchemy import select

from src.core.db import SessionLocal
from src.models.ledger import Account, LedgerEntry, LedgerLine
from src.models.purchasing import PurchaseInvoice
from src.models.supplier import Supplier
from src.services import audit_service, secure_hash_service

ACTOR = 1
BRANCH = {
    3771: 2,
    3782: 2,
    4694: 2,
    4639: 3,
}
PARENT = {
    4502: 1353,
    4503: 3818,
    4505: 3818,
}
ROUNDING = {2: 4506, 1: 3808}
ENTRY_BRANCH = {36784: 1}
SUPPLIER_BRANCH = {160: 3}
CASH_SUPPLIER = {3: (1, 154)}


def run(execute: bool) -> None:
    db = SessionLocal()
    try:
        for acc_id, branch in BRANCH.items():
            acc = db.get(Account, acc_id)
            print(f"فرع الحساب {acc.id} «{acc.name or acc.code}»: {acc.branch_id} ← {branch}")
            acc.branch_id = branch
        for acc_id, parent in PARENT.items():
            acc, head = db.get(Account, acc_id), db.get(Account, parent)
            print(f"«{acc.name}» تحت {head.code} «{head.name}» (فرع {head.branch_id})")
            acc.parent_id = parent
        for entry_id, branch in ENTRY_BRANCH.items():
            for entry in db.scalars(select(LedgerEntry).where(
                    (LedgerEntry.id == entry_id) | (LedgerEntry.reverses_entry_id == entry_id))):
                if entry.branch_id is None:
                    print(f"القيد {entry.id} ({entry.entry_type}) ← فرع {branch}")
                    entry.branch_id = branch
        for sup_id, branch in SUPPLIER_BRANCH.items():
            sup = db.get(Supplier, sup_id)
            if sup.branch_id != branch:
                print(f"المورد «{sup.name}»: فرع {sup.branch_id} ← {branch}")
                sup.branch_id = branch
        for branch, (wrong, right) in CASH_SUPPLIER.items():
            for inv in db.scalars(select(PurchaseInvoice).where(
                    PurchaseInvoice.branch_id == branch, PurchaseInvoice.supplier_id == wrong)):
                print(f"{inv.document_number}: المورد {wrong} ← {right}")
                inv.supplier_id = right
        moved = skipped = 0
        for line, entry in db.execute(
            select(LedgerLine, LedgerEntry).join(LedgerEntry, LedgerEntry.id == LedgerLine.entry_id)
            .where(LedgerLine.account_id == ROUNDING[2], LedgerEntry.branch_id == 1)).all():
            if secure_hash_service.is_hashed(entry):
                skipped += 1
                continue
            line.account_id = ROUNDING[1]
            moved += 1
        print(f"سطور فروق تقريب أكتوبر اتنقلت من حساب العلياء: {moved} (اتساب {skipped})")
        db.flush()
        audit_service.record(db, action="accounts.branch_mixups", actor_user_id=ACTOR,
                             entity_type="account", entity_id=ROUNDING[1],
                             after={"branch": BRANCH, "parent": PARENT, "rounding_lines": moved})
        if execute:
            db.commit()
            print("اتحفظ.")
        else:
            db.rollback()
            print("تجربة فقط — أضف --yes للحفظ.")
    finally:
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="تصحيح حسابات وسطور متسجلة على فرع غير فرعها")
    ap.add_argument("--yes", action="store_true")
    run(ap.parse_args().yes)


if __name__ == "__main__":
    main()
