from __future__ import annotations

import argparse
from calendar import monthrange
from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from src.core.db import SessionLocal
from src.core.money import ZERO, to_money
from src.models.employee import Employee
from src.models.hr_payroll_run import PayrollLine, PayrollRun, PayrollRunStatus
from src.models.ledger import Account, Direction, LedgerEntry, LedgerLine
from src.models.treasury import Treasury
from src.models.voucher import Voucher
from src.scripts.split_wages_payable import split_line
from src.services import audit_service, ledger_service, payroll_service, secure_hash_service
from src.services.document_edit_service import _drop_entry
from src.services.ledger_service import LineInput

SALARY_CODES = ("A5S-693", "A5S-917", "A5S-918", "A5S-919", "AL-A5S-1000", "AL-A5S-1001",
                "AL-A5S-111", "FC-A5S-112", "FC-A5S-140", "FC-A5S-141", "FC-A5S-65")
DEPARTMENT_ACCOUNT = {
    1: {None: "A5S-917"},
    2: {"الادارة": "AL-A5S-1000", "خدمه العملاء": "AL-A5S-1001", None: "AL-A5S-111"},
    3: {"الإنتاج": "FC-A5S-140", "الجودة": "FC-A5S-140", None: "FC-A5S-112"},
}
ENTRY_TYPE = "wages_accrual"
ACTOR = 1


def _period_of(day: date) -> tuple[int, int]:
    if day.day > 10:
        return day.year, day.month
    return (day.year - 1, 12) if day.month == 1 else (day.year, day.month - 1)


def _end(period: tuple[int, int]) -> date:
    return date(period[0], period[1], monthrange(*period)[1])


def _label(period: tuple[int, int]) -> str:
    return f"{period[0]}-{period[1]:02d}"


def setup(db) -> dict[int, Account]:
    for acc in db.scalars(select(Account).where(Account.code.in_(SALARY_CODES))):
        acc.is_salary = True
    db.flush()
    wages = {b: payroll_service.wages_payable(db, b) for b in DEPARTMENT_ACCOUNT}
    codes = {a.code: a.id for a in db.scalars(select(Account).where(Account.code.in_(SALARY_CODES)))}
    from src.models.hr_org import Department

    depts = {d.id: d.name for d in db.scalars(select(Department))}
    filled = 0
    for emp in db.scalars(select(Employee).where(Employee.salary_account_id.is_(None),
                                                Employee.branch_id.in_(list(DEPARTMENT_ACCOUNT)))):
        rule = DEPARTMENT_ACCOUNT[emp.branch_id]
        code = rule.get(depts.get(emp.department_id), rule[None])
        emp.salary_account_id = codes[code]
        filled += 1
    db.flush()
    for b, acc in wages.items():
        print(f"فرع {b}: {acc.code} {acc.name}")
    print(f"موظفين اتحدد لهم حساب مرتب: {filled}")
    return wages


def move_payments(db, wages: dict[int, Account]) -> int:
    salary = {a.id: a for a in db.scalars(select(Account).where(Account.is_salary.is_(True)))}
    cash = set(db.scalars(select(Treasury.account_id).where(Treasury.account_id.is_not(None))))
    moved = 0
    rows = db.execute(
        select(LedgerLine, LedgerEntry, Voucher)
        .join(LedgerEntry, LedgerEntry.id == LedgerLine.entry_id)
        .join(Voucher, Voucher.ledger_entry_id == LedgerEntry.id)
        .where(LedgerLine.account_id.in_(list(salary)),
               Voucher.party_account_id == LedgerLine.account_id)).all()
    for line, entry, _v in rows:
        if not any(x.account_id in cash for x in entry.lines):
            continue
        if secure_hash_service.is_hashed(entry):
            print(f"  ! القيد {entry.id} مُجزّأ — اتساب")
            continue
        branch = salary[line.account_id].branch_id
        if branch not in wages:
            continue
        line.account_id = payroll_service.wages_payable_for(db, line.account_id, branch).id
        moved += 1
    db.flush()
    return moved


def _payables(db, wages: dict[int, Account]) -> dict[int, int]:
    out = {a.id: b for b, a in wages.items()}
    for b, a in wages.items():
        for kid in db.scalars(select(Account.id).where(Account.parent_id == a.id)):
            out[kid] = b
    return out


def sources(db, wages: dict[int, Account], until: date) -> dict:
    by_wages = _payables(db, wages)
    out: dict[tuple, Decimal] = defaultdict(lambda: ZERO)
    rows = db.execute(
        select(LedgerLine, LedgerEntry, Voucher.party_account_id)
        .join(LedgerEntry, LedgerEntry.id == LedgerLine.entry_id)
        .join(Voucher, Voucher.ledger_entry_id == LedgerEntry.id)
        .join(Account, Account.id == Voucher.party_account_id)
        .where(LedgerLine.account_id.in_(list(by_wages)), Account.is_salary.is_(True),
               LedgerEntry.entry_date <= until)).all()
    for line, entry, party in rows:
        if ledger_service.is_posted(entry) is False:
            continue
        sign = Decimal(1) if line.direction == Direction.debit else Decimal(-1)
        key = (by_wages[line.account_id], _period_of(entry.entry_date), party, line.cost_center_id)
        out[key] += sign * Decimal(str(line.amount))
    return out


def repoint_runs(db, wages: dict[int, Account]) -> None:
    old = payroll_service.accounts(db)
    generic, payable = old["salary_expense"].id, old["salaries_payable"].id
    for run in db.scalars(select(PayrollRun).where(PayrollRun.status == PayrollRunStatus.posted)):
        target = wages.get(run.branch_id)
        if target is None or not run.accrual_entry_id:
            continue
        entry_ids = {run.accrual_entry_id} | set(db.scalars(select(PayrollLine.payment_entry_id).where(
            PayrollLine.run_id == run.id, PayrollLine.payment_entry_id.is_not(None))))
        for ln in db.scalars(select(LedgerLine).where(LedgerLine.entry_id.in_(list(entry_ids)),
                                                       LedgerLine.account_id == payable)).all():
            paid = select(PayrollLine).where(PayrollLine.run_id == run.id)
            if ln.entry_id != run.accrual_entry_id:
                paid = paid.where(PayrollLine.payment_entry_id == ln.entry_id)
            parts = payroll_service.net_by_salary_account(db, db.scalars(paid).all(),
                                                          run.branch_id)
            if to_money(sum(parts.values(), ZERO)) != to_money(Decimal(str(ln.amount))):
                print(f"  ! {run.document_number}: الصافي مختلف عن القيد {ln.entry_id} — اتساب")
                continue
            split_line(db, ln, parts, run.branch_id)
        expense = db.scalars(select(LedgerLine).where(LedgerLine.entry_id == run.accrual_entry_id,
                                                      LedgerLine.account_id == generic)).all()
        if not expense:
            continue
        split: dict[tuple, Decimal] = defaultdict(lambda: ZERO)
        for pl in db.scalars(select(PayrollLine).where(PayrollLine.run_id == run.id)):
            acc = payroll_service.salary_account_id(db, db.get(Employee, pl.employee_id),
                                                    run.branch_id)
            split[(acc, pl.cost_center_id)] += Decimal(str(pl.gross or 0))
        if to_money(sum(split.values(), ZERO)) != to_money(sum(
                (Decimal(str(x.amount)) for x in expense), ZERO)):
            print(f"  ! {run.document_number}: إجمالي السطور مختلف عن القيد — اتساب")
            continue
        statement = expense[0].statement
        for x in expense:
            db.delete(x)
        db.flush()
        for (acc, centre), amount in split.items():
            if to_money(amount):
                db.add(LedgerLine(entry_id=run.accrual_entry_id, account_id=acc,
                                  direction=Direction.debit, amount=to_money(amount),
                                  statement=statement, cost_center_id=centre))
        db.flush()
        print(f"  {run.document_number}: اتوزّع على {len(split)} حساب مرتب")


def accrue(db, wages: dict[int, Account], until: date, through: tuple | None) -> list[tuple]:
    unpaid = {(r.branch_id, (r.year, r.month)) for r in db.scalars(
        select(PayrollRun).join(PayrollLine, PayrollLine.run_id == PayrollRun.id).where(
            PayrollRun.status == PayrollRunStatus.posted, PayrollLine.paid.is_(False)))}
    grouped: dict[tuple, dict] = defaultdict(lambda: defaultdict(lambda: ZERO))
    for (branch, period, party, centre), amount in sources(db, wages, until).items():
        grouped[(branch, period)][(party, centre)] += amount
    applied: dict[int, tuple[int, int]] = {}
    for entry in db.scalars(select(LedgerEntry).where(LedgerEntry.entry_type == ENTRY_TYPE)).all():
        month = (entry.entry_date.year, entry.entry_date.month)
        applied[entry.branch_id] = max(applied.get(entry.branch_id, month), month)
        _drop_entry(db, entry.id)
    db.flush()
    report = []
    for (branch, period), parts in sorted(grouped.items()):
        total = to_money(sum(parts.values(), ZERO))
        last = through or applied.get(branch)
        if _end(period) > until or last is None or period > last or (branch, period) in unpaid:
            report.append((branch, period, total, None))
            continue
        label = f"استحقاق أجور {_label(period)}"
        lines = []
        by_party: dict[int, Decimal] = defaultdict(lambda: ZERO)
        for (party, centre), amount in parts.items():
            amount = to_money(amount)
            if amount:
                lines.append(LineInput(party, Direction.debit if amount > 0 else Direction.credit,
                                       abs(amount), statement=label, cost_center_id=centre))
                by_party[party] += amount
        lines.extend(payroll_service.wages_lines(db, by_party, branch, Direction.credit, label))
        if not lines:
            continue
        e = ledger_service.post_entry(db, entry_type=ENTRY_TYPE, actor_user_id=ACTOR,
                                      branch_id=branch, entry_date=_end(period),
                                      description=label, lines=lines)
        report.append((branch, period, total, e.id))
    return report


def balances(db, wages: dict[int, Account]) -> dict[int, Decimal]:
    out = {b: ZERO for b in wages}
    for acc_id, b in _payables(db, wages).items():
        for ln in db.scalars(select(LedgerLine).where(LedgerLine.account_id == acc_id)):
            out[b] += Decimal(str(ln.amount)) * (1 if ln.direction == Direction.credit else -1)
    return {b: to_money(v) for b, v in out.items()}


def run(execute: bool, until: date, through: tuple | None) -> None:
    db = SessionLocal()
    try:
        wages = setup(db)
        print(f"سطور صرف اتنقلت لأجور مستحقة: {move_payments(db, wages)}")
        repoint_runs(db, wages)
        for branch, period, total, entry_id in accrue(db, wages, until, through):
            note = f"قيد {entry_id}" if entry_id else "اتساب: بعد الحد أو مرتباته لم تُصرف"
            print(f"  فرع {branch} {_label(period)}: {total:>14,} — {note}")
        for b, bal in balances(db, wages).items():
            print(f"رصيد أجور مستحقة فرع {b}: {bal:,}")
        audit_service.record(db, action="payroll.wages_accrual", actor_user_id=ACTOR,
                             entity_type="account", entity_id=wages[1].id,
                             after={"until": str(until)})
        if execute:
            db.commit()
            print("اتحفظ.")
        else:
            db.rollback()
            print("تجربة فقط — أضف --yes للحفظ.")
    finally:
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="استحقاق الأجور: الصرف من أجور مستحقة وقيد استحقاق لكل شهر")
    ap.add_argument("--until", default=str(date.today()))
    ap.add_argument("--through")
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()
    through = tuple(int(x) for x in a.through.split("-")) if a.through else None
    run(a.yes, date.fromisoformat(a.until), through)


if __name__ == "__main__":
    main()
