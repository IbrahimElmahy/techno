from __future__ import annotations

import argparse

from sqlalchemy import select

from src.core.db import SessionLocal
from src.models.hr_payroll_run import PayrollLine, PayrollRun, PayrollRunStatus
from src.services import ledger_service, payroll_service


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--actor", type=int, default=1)
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        run = db.get(PayrollRun, args.run_id)
        if run is None or run.status != PayrollRunStatus.posted:
            raise SystemExit("المسير غير موجود أو غير مرحّل.")
        if run.accrual_entry_id:
            raise SystemExit(f"للمسير قيد استحقاق بالفعل: {run.accrual_entry_id}")
        if not payroll_service.accrues(run):
            raise SystemExit("الشهر قبل بداية الاستحقاق.")
        lines = db.scalars(select(PayrollLine).where(PayrollLine.run_id == run.id)).all()
        paid = [x for x in lines if x.paid]
        if paid:
            raise SystemExit(f"يوجد {len(paid)} مرتب مصروف — ألغِ الصرف أولاً.")
        label = f"استحقاق مرتبات {run.year}-{run.month:02d}"
        entry_lines = payroll_service.accrual_lines(db, run, lines, label)
        for x in entry_lines:
            print(x.account_id, x.direction.value, x.amount, x.statement)
        if not args.yes:
            db.rollback()
            print("تجربة فقط — أضف --yes للحفظ.")
            return
        entry = ledger_service.post_entry(
            db, entry_type="payroll_accrual", actor_user_id=args.actor,
            entry_date=payroll_service._period_end(run.year, run.month),
            branch_id=run.branch_id, description=label, lines=entry_lines,
        )
        run.accrual_entry_id = entry.id
        db.commit()
        print("قيد", entry.id)
    finally:
        db.close()


if __name__ == "__main__":
    main()
