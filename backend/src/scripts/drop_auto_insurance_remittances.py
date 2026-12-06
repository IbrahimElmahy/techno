from __future__ import annotations

import argparse
from decimal import Decimal

from sqlalchemy import case, func, select

from src.core.db import SessionLocal
from src.core.money import to_money
from src.models.hr_payroll_run import PayrollRemittance
from src.models.ledger import Account, Direction, LedgerEntry, LedgerLine
from src.services import audit_service, secure_hash_service
from src.services.document_edit_service import _drop_entry

ACTOR = 1
REASON = "payroll.auto_insurance_remit.drop"


def balances(db) -> dict[int, Decimal]:
    signed = case((LedgerLine.direction == Direction.debit, LedgerLine.amount),
                  else_=-LedgerLine.amount)
    return {a: to_money(Decimal(str(v))) for a, v in db.execute(
        select(LedgerLine.account_id, func.sum(signed)).group_by(LedgerLine.account_id))}


def run(execute: bool) -> None:
    db = SessionLocal()
    try:
        rows = db.scalars(select(PayrollRemittance).where(
            PayrollRemittance.payment_entry_id.is_not(None)).order_by(PayrollRemittance.id)).all()
        if not rows:
            print("مافيش سداد تأمينات اتعمل تلقائياً مع صرف المرتبات.")
            return
        before = balances(db)
        expected: dict[int, Decimal] = {}
        for r in rows:
            entry = db.get(LedgerEntry, r.ledger_entry_id) if r.ledger_entry_id else None
            if entry is not None and secure_hash_service.is_hashed(entry):
                print(f"القيد {entry.id} مُجزّأ — توقف.")
                db.rollback()
                return
            lines = list(entry.lines) if entry is not None else []
            for ln in lines:
                sign = 1 if ln.direction == Direction.debit else -1
                expected[ln.account_id] = to_money(
                    expected.get(ln.account_id, Decimal(0)) - sign * Decimal(str(ln.amount)))
            print(f"{r.document_number} فرع {r.branch_id} {r.remit_date} {r.amount} "
                  f"— قيد {r.ledger_entry_id} مع صرف {r.payment_entry_id}")
            for ln in lines:
                acc = db.get(Account, ln.account_id)
                print(f"    {ln.direction.value:6} {ln.amount:>10} {acc.code} {acc.name}")
            snapshot = {"document_number": r.document_number, "amount": str(r.amount),
                        "remit_date": str(r.remit_date), "ledger_entry_id": r.ledger_entry_id,
                        "payment_entry_id": r.payment_entry_id, "branch_id": r.branch_id,
                        "treasury_id": r.treasury_id, "notes": r.notes}
            entry_id, rid = r.ledger_entry_id, r.id
            r.ledger_entry_id = None
            db.flush()
            _drop_entry(db, entry_id, actor_user_id=ACTOR, reason=REASON,
                        document=r.document_number)
            db.delete(r)
            db.flush()
            audit_service.record(db, action="payroll.remit_delete", actor_user_id=ACTOR,
                                 entity_type="payroll_remittance", entity_id=rid,
                                 before=snapshot, after={"reason": REASON})
        after = balances(db)
        ok = True
        for a in sorted(set(before) | set(after)):
            diff = to_money(after.get(a, Decimal(0)) - before.get(a, Decimal(0)))
            want = expected.get(a, Decimal(0))
            if diff != want:
                ok = False
                print(f"  ! حساب {a}: فرق {diff} والمتوقع {want}")
            elif diff:
                acc = db.get(Account, a)
                print(f"  {acc.code} {acc.name}: {before.get(a, 0):,} ← {after.get(a, 0):,} "
                      f"({diff:+,})")
        if not ok:
            print("فروق غير متوقعة — لم يُحفظ شيء.")
            db.rollback()
        elif execute:
            db.commit()
            print("اتحفظ.")
        else:
            db.rollback()
            print("تجربة فقط — أضف --yes للحفظ.")
    finally:
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="مسح سداد التأمينات اللي اتعمل تلقائياً مع صرف المرتبات")
    ap.add_argument("--yes", action="store_true")
    run(ap.parse_args().yes)


if __name__ == "__main__":
    main()
