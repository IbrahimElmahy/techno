from __future__ import annotations

import argparse

from sqlalchemy import select

from src.core.db import SessionLocal
from src.models.ledger import LedgerEntry, LedgerLine
from src.services import audit_service, payroll_service, secure_hash_service

ACTOR = 1


def run(execute: bool) -> None:
    db = SessionLocal()
    try:
        shared = payroll_service.accounts(db)
        targets = {
            shared["insurance_payable"].id: payroll_service.insurance_payable,
            shared["employer_insurance"].id: payroll_service.employer_insurance,
        }
        moved = 0
        for line, entry in db.execute(
            select(LedgerLine, LedgerEntry).join(LedgerEntry, LedgerEntry.id == LedgerLine.entry_id)
            .where(LedgerLine.account_id.in_(list(targets)), LedgerEntry.branch_id.is_not(None))
        ).all():
            if secure_hash_service.is_hashed(entry):
                print(f"  ! القيد {entry.id} مُجزّأ — اتساب")
                continue
            target = targets[line.account_id](db, entry.branch_id)
            if target.id == line.account_id:
                continue
            print(f"  قيد {entry.id} ({entry.entry_type}) فرع {entry.branch_id}: "
                  f"{line.amount} ← {target.code} {target.name}")
            line.account_id = target.id
            moved += 1
        for branch in (1, 2, 3):
            for acc in (payroll_service.insurance_payable(db, branch),
                        payroll_service.employer_insurance(db, branch)):
                print(f"فرع {branch}: {acc.code} {acc.name}")
        db.flush()
        audit_service.record(db, action="payroll.insurance_by_branch", actor_user_id=ACTOR,
                             entity_type="account", entity_id=shared["insurance_payable"].id,
                             after={"moved": moved})
        print(f"سطور اتنقلت: {moved}")
        if execute:
            db.commit()
            print("اتحفظ.")
        else:
            db.rollback()
            print("تجربة فقط — أضف --yes للحفظ.")
    finally:
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="حساب تأمينات لكل فرع ونقل سطور الحساب المشترك")
    ap.add_argument("--yes", action="store_true")
    run(ap.parse_args().yes)


if __name__ == "__main__":
    main()
