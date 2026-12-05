from __future__ import annotations

import argparse
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import func, select

from src.core.db import SessionLocal
from src.core.money import ZERO, to_money
from src.models.employee import Employee
from src.models.hr_payroll_run import PayrollLine, PayrollRun
from src.models.ledger import Account, Direction, LedgerEntry, LedgerLine
from src.models.org import Branch
from src.models.voucher import Voucher
from src.services import audit_service, ledger_service, payroll_service, secure_hash_service

ACTOR = 1


def heads(db) -> dict[int, Account]:
    out = {}
    for b in db.scalars(select(Branch.id).order_by(Branch.id)):
        creditors = payroll_service._creditors_head(db, b)
        if creditors is None:
            continue
        acc = db.scalar(select(Account).where(Account.code == f"{creditors.code}-01"))
        if acc is not None:
            out[b] = acc
    return out


def _signed(line: LedgerLine) -> Decimal:
    return Decimal(str(line.amount)) * (1 if line.direction == Direction.credit else -1)


def balances(db, wages: dict[int, Account]) -> dict[int, tuple[Decimal, Decimal, int]]:
    out = {}
    for b, head in wages.items():
        kids = list(db.scalars(select(Account.id).where(Account.parent_id == head.id)))
        own = to_money(sum((_signed(x) for x in db.scalars(
            select(LedgerLine).where(LedgerLine.account_id == head.id))), ZERO))
        under = to_money(sum((_signed(x) for x in db.scalars(
            select(LedgerLine).where(LedgerLine.account_id.in_(kids)))), ZERO)) if kids else ZERO
        count = db.scalar(select(func.count()).select_from(LedgerLine).where(
            LedgerLine.account_id == head.id)) or 0
        out[b] = (own, under, count)
    return out


def _payroll_parts(db, rows, branch_id) -> dict[int, Decimal]:
    return payroll_service.net_by_salary_account(db, rows, branch_id)


def parts_of(db, line: LedgerLine, entry: LedgerEntry) -> dict[int, Decimal] | None:
    voucher = db.scalar(select(Voucher).where(Voucher.ledger_entry_id == entry.id))
    if voucher is not None:
        party = db.get(Account, voucher.party_account_id)
        if party is None or not party.is_salary:
            return None
        return {party.id: Decimal(str(line.amount))}
    if entry.entry_type == "wages_accrual":
        net: dict[int, Decimal] = defaultdict(lambda: ZERO)
        for x in entry.lines:
            acc = db.get(Account, x.account_id)
            if acc is not None and acc.is_salary:
                net[acc.id] += Decimal(str(x.amount)) * (
                    1 if x.direction == Direction.debit else -1)
        sign = 1 if line.direction == Direction.credit else -1
        return {k: v * sign for k, v in net.items()}
    if entry.entry_type == "payroll_accrual":
        run = db.scalar(select(PayrollRun).where(PayrollRun.accrual_entry_id == entry.id))
        if run is None:
            return None
        rows = db.scalars(select(PayrollLine).where(PayrollLine.run_id == run.id)).all()
        return _payroll_parts(db, rows, run.branch_id)
    if entry.entry_type == "payroll_payment":
        rows = db.scalars(select(PayrollLine).where(
            PayrollLine.payment_entry_id == entry.id)).all()
        if not rows:
            return None
        run = db.get(PayrollRun, rows[0].run_id)
        return _payroll_parts(db, rows, run.branch_id if run else entry.branch_id)
    return None


def split_line(db, line: LedgerLine, parts: dict[int, Decimal], branch_id) -> int:
    side = line.direction
    other = Direction.debit if side == Direction.credit else Direction.credit
    pieces = [(payroll_service.wages_payable_for(db, acc, branch_id), to_money(v))
              for acc, v in sorted(parts.items()) if to_money(v)]
    residual = line.amount_residual is not None
    for i, (acc, value) in enumerate(pieces):
        direction = side if value > 0 else other
        if i == 0:
            line.account_id, line.direction, line.amount = acc.id, direction, abs(value)
            if residual:
                line.amount_residual = abs(value)
            continue
        db.add(LedgerLine(
            entry_id=line.entry_id, account_id=acc.id, direction=direction,
            amount=abs(value), statement=line.statement, cost_center_id=line.cost_center_id,
            partner_kind=line.partner_kind, partner_id=line.partner_id,
            date_maturity=line.date_maturity,
            amount_residual=abs(value) if residual else None))
    db.flush()
    return len(pieces)


def ensure_children(db, wages: dict[int, Account], plan) -> None:
    from_lines: dict[int, set[int]] = defaultdict(set)
    for line, _entry, parts in plan:
        branch = next(b for b, a in wages.items() if a.id == line.account_id)
        from_lines[branch].update(parts)
    for b in wages:
        used = set(db.scalars(select(Employee.salary_account_id).join(
            Account, Account.id == Employee.salary_account_id).where(
            Account.branch_id == b, Account.is_salary.is_(True)))) | from_lines[b]
        for acc in db.scalars(select(Account).where(Account.id.in_(list(used))).order_by(
                Account.code)):
            payroll_service.wages_payable_for(db, acc.id, b)


def run(execute: bool) -> None:
    db = SessionLocal()
    try:
        wages = heads(db)
        before = balances(db, wages)
        rows = db.execute(
            select(LedgerLine, LedgerEntry).join(LedgerEntry, LedgerEntry.id == LedgerLine.entry_id)
            .where(LedgerLine.account_id.in_([a.id for a in wages.values()]))
            .order_by(LedgerEntry.entry_date, LedgerLine.id)).all()
        hashed = sorted({e.id for _, e in rows if secure_hash_service.is_hashed(e)})
        if hashed:
            print(f"قيود مُجزّأة على أجور مستحقة — توقف: {hashed}")
            db.rollback()
            return
        plan, missing = [], []
        for line, entry in rows:
            parts = parts_of(db, line, entry)
            total = to_money(sum(parts.values(), ZERO)) if parts else None
            if not parts or total != to_money(Decimal(str(line.amount))):
                missing.append((entry.id, entry.entry_type, line.id, line.amount, total))
            else:
                plan.append((line, entry, parts))
        if missing:
            print("سطور لم يتحدد حساب مرتبها — توقف:")
            for m in missing:
                print("  ", m)
            db.rollback()
            return
        ledger_service.audit_entries(db, sorted({e.id for _, e, _ in plan}),
                                     action="ledger_entry.rewrite", actor_user_id=ACTOR,
                                     reason="wages_payable.split")
        ensure_children(db, wages, plan)
        by_type: dict[str, int] = defaultdict(int)
        added = 0
        for line, entry, parts in plan:
            branch = next(b for b, a in wages.items() if a.id == line.account_id)
            added += split_line(db, line, parts, branch) - 1
            by_type[entry.entry_type] += 1
        for head in wages.values():
            head.is_postable = False
        db.flush()
        after = balances(db, wages)
        ok = True
        for b, head in wages.items():
            old = before[b][0] + before[b][1]
            own, under, count = after[b]
            good = count == 0 and own == ZERO and under == old
            ok = ok and good
            print(f"فرع {b} {head.code}: قبل {old:,} — بعد على الفرعية {under:,} "
                  f"وعلى الرئيسي {own:,} ({count} سطر) — {'مطابق' if good else 'غير مطابق'}")
            for kid in db.scalars(select(Account).where(Account.parent_id == head.id,
                                                         Account.salary_account_id.is_not(None))
                                  .order_by(Account.code)):
                bal = to_money(sum((_signed(x) for x in db.scalars(
                    select(LedgerLine).where(LedgerLine.account_id == kid.id))), ZERO))
                print(f"    {kid.code} {kid.name}: {bal:,}")
        print(f"سطور اتنقلت: {len(plan)} {dict(by_type)} — سطور جديدة من التقسيم: {added}")
        audit_service.record(db, action="payroll.wages_payable_split", actor_user_id=ACTOR,
                             entity_type="account", entity_id=next(iter(wages.values())).id,
                             after={"moved": len(plan), "added": added,
                                    "by_type": dict(by_type)})
        if not ok:
            print("الأرصدة غير مطابقة — لم يُحفظ شيء.")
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
    ap = argparse.ArgumentParser(description="تقسيم أجور مستحقة على حساب فرعي لكل حساب مرتب")
    ap.add_argument("--yes", action="store_true")
    run(ap.parse_args().yes)


if __name__ == "__main__":
    main()
