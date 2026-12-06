from __future__ import annotations

import argparse
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import case, delete, func, inspect, select, text, update

from src.core.db import Base, SessionLocal
from src.core.money import ZERO, to_money
from src.models.hr_payroll_run import PayrollLine, PayrollRun, PayrollRunStatus
from src.models.ledger import Account, Direction, LedgerEntry, LedgerLine
from src.models.org import Branch
from src.models.reconcile import PartialReconcile
from src.models.voucher import Voucher
from src.services import audit_service, ledger_service, payroll_service, secure_hash_service
from src.services.document_edit_service import _drop_entry

ACTOR = 1
REASON = "wages_payable.revert"
WAGES_NAME = "أجور مستحقة"


class Refused(Exception):
    pass


def _signed():
    return case((LedgerLine.direction == Direction.debit, LedgerLine.amount),
                else_=-LedgerLine.amount)


def wages_accounts(db) -> dict[int, int]:
    out: dict[int, int] = {}
    for b in db.scalars(select(Branch.id).order_by(Branch.id)):
        creditors = payroll_service._creditors_head(db, b)
        if creditors is None:
            continue
        head = db.scalar(select(Account).where(Account.code == f"{creditors.code}-01",
                                               Account.name == WAGES_NAME))
        if head is None:
            continue
        out[head.id] = b
        for kid in db.scalars(select(Account.id).where(Account.parent_id == head.id)):
            out[kid] = b
    return out


def balances(db) -> dict[int, Decimal]:
    return {a: to_money(Decimal(str(v))) for a, v in db.execute(
        select(LedgerLine.account_id, func.sum(_signed())).group_by(LedgerLine.account_id))}


def monthly(db, ids) -> dict[tuple[int, str], Decimal]:
    month = func.to_char(LedgerEntry.entry_date, "YYYY-MM")
    return {(a, m): to_money(Decimal(str(v))) for a, m, v in db.execute(
        select(LedgerLine.account_id, month, func.sum(_signed()))
        .join(LedgerEntry, LedgerEntry.id == LedgerLine.entry_id)
        .where(LedgerLine.account_id.in_(list(ids) or [-1]))
        .group_by(LedgerLine.account_id, month))}


def protected_ids(db, wages: dict[int, int]) -> set[int]:
    old = payroll_service.accounts(db)
    out = set(wages) | {a.id for a in old.values()}
    out |= set(db.scalars(select(Account.id).where(Account.is_salary.is_(True))))
    out |= set(db.scalars(select(Account.id).where(Account.name.in_(
        [payroll_service.INSURANCE_NAME, payroll_service.EMPLOYER_INSURANCE_NAME]))))
    return out


def _lines_on(db, ids) -> list[LedgerLine]:
    return db.scalars(select(LedgerLine).where(LedgerLine.account_id.in_(list(ids) or [-1]))
                      .order_by(LedgerLine.id)).all()


def drop_wages_accruals(db) -> int:
    ids = db.scalars(select(LedgerEntry.id).where(
        LedgerEntry.entry_type == "wages_accrual").order_by(LedgerEntry.id)).all()
    for i in ids:
        _drop_entry(db, i, actor_user_id=ACTOR, reason=REASON)
    db.flush()
    return len(ids)


def repoint_vouchers(db, wages: dict[int, int], salary: set[int]) -> dict[str, int]:
    rows = db.execute(
        select(LedgerLine, Voucher)
        .join(Voucher, Voucher.ledger_entry_id == LedgerLine.entry_id)
        .where(LedgerLine.account_id.in_(list(wages)))).all()
    bad = [(ln.id, v.document_number, v.party_account_id) for ln, v in rows
           if v.party_account_id not in salary]
    if bad:
        raise Refused(f"سطور سندات على أجور مستحقة وحساب السند مش حساب مرتب: {bad}")
    ledger_service.audit_entries(db, sorted({ln.entry_id for ln, _ in rows}),
                                 action="ledger_entry.rewrite", actor_user_id=ACTOR,
                                 reason=REASON)
    by_type: dict[str, int] = defaultdict(int)
    for ln, v in rows:
        ln.account_id = v.party_account_id
        by_type[v.kind.value if hasattr(v.kind, "value") else str(v.kind)] += 1
    db.flush()
    return dict(by_type)


def _account_sums(lines) -> dict[int, Decimal]:
    out: dict[int, Decimal] = defaultdict(lambda: ZERO)
    for x in lines:
        out[x.account_id] += Decimal(str(x.amount)) * (1 if x.direction == Direction.debit else -1)
    return {k: to_money(v) for k, v in out.items() if to_money(v)}


def _drop_lines(db, ids: list[int]) -> None:
    if not ids:
        return
    if db.scalar(select(PartialReconcile.id).where(
            PartialReconcile.debit_line_id.in_(ids) | PartialReconcile.credit_line_id.in_(ids))
            .limit(1)):
        raise Refused(f"سطور مسوّاة على أجور مستحقة: {ids}")
    db.execute(delete(LedgerLine).where(LedgerLine.id.in_(ids)))


def rebuild_runs(db, middle: set[int]) -> list[str]:
    report = []
    runs = db.scalars(select(PayrollRun).where(
        PayrollRun.status == PayrollRunStatus.posted,
        PayrollRun.accrual_entry_id.is_not(None)).order_by(PayrollRun.id)).all()
    for run in runs:
        accrual = db.get(LedgerEntry, run.accrual_entry_id)
        lines = db.scalars(select(PayrollLine).where(PayrollLine.run_id == run.id)).all()
        unpaid = [x for x in lines if not x.paid or x.payment_entry_id is None]
        groups: dict[int, list] = defaultdict(list)
        for x in lines:
            if x.paid and x.payment_entry_id is not None:
                groups[x.payment_entry_id].append(x)
        if unpaid:
            raise Refused(f"{run.document_number}: فيه {len(unpaid)} سطر مرحّل ومش مصروف — "
                          "قيد استحقاقهم هيتشال من غير بديل")
        a_rest = [x for x in accrual.lines if x.account_id not in middle]
        a_mid = to_money(sum((Decimal(str(x.amount)) * (1 if x.direction == Direction.credit else -1)
                              for x in accrual.lines if x.account_id in middle), ZERO))
        entries = {i: db.get(LedgerEntry, i) for i in groups}
        for e in entries.values():
            if secure_hash_service.is_hashed(e):
                raise Refused(f"قيد صرف {e.id} مُجزّأ")
        if secure_hash_service.is_hashed(accrual):
            raise Refused(f"قيد استحقاق {accrual.id} مُجزّأ")
        p_mid = to_money(sum((Decimal(str(x.amount)) * (1 if x.direction == Direction.debit else -1)
                              for e in entries.values() for x in e.lines
                              if x.account_id in middle), ZERO))
        if a_mid != p_mid:
            raise Refused(f"{run.document_number}: الوسيط في الاستحقاق {a_mid} ≠ الصرف {p_mid}")
        ledger_service.audit_entries(db, [accrual.id, *entries], action="ledger_entry.rewrite",
                                     actor_user_id=ACTOR, reason=REASON)
        if len(entries) == 1:
            (pid, payment), = entries.items()
            mid_ids = [x.id for x in payment.lines if x.account_id in middle]
            db.execute(update(LedgerLine).where(LedgerLine.id.in_([x.id for x in a_rest]))
                       .values(entry_id=pid))
            _drop_lines(db, mid_ids)
            mode = "دمج"
        else:
            expected = _account_sums(a_rest)
            got: dict[int, Decimal] = defaultdict(lambda: ZERO)
            for pid, payment in entries.items():
                cash = [x for x in payment.lines if x.account_id not in middle]
                if len(cash) != 1 or cash[0].direction != Direction.credit:
                    raise Refused(f"قيد الصرف {pid} فيه غير سطر خزينة واحد")
                new = payroll_service.payment_lines(db, run, groups[pid], cash[0].account_id,
                                                    payment.description)
                _drop_lines(db, [x.id for x in payment.lines])
                for ln in new:
                    db.add(LedgerLine(entry_id=pid, account_id=ln.account_id,
                                      direction=ln.direction, amount=to_money(ln.amount),
                                      statement=ln.statement, cost_center_id=ln.cost_center_id))
                    if ln.account_id != cash[0].account_id:
                        got[ln.account_id] += to_money(ln.amount) * (
                            1 if ln.direction == Direction.debit else -1)
            got_clean = {k: to_money(v) for k, v in got.items() if to_money(v)}
            if got_clean != expected:
                raise Refused(f"{run.document_number}: إعادة البناء مختلفة عن الاستحقاق "
                              f"{expected} ≠ {got_clean}")
            mode = f"إعادة بناء {len(entries)} قيد"
        run.accrual_entry_id = None
        db.flush()
        db.expire_all()
        _drop_entry(db, accrual.id, actor_user_id=ACTOR, reason=REASON,
                    document=run.document_number)
        db.flush()
        report.append(f"{run.document_number} فرع {run.branch_id} {run.year}-{run.month:02d}: "
                      f"{mode} — قيد الاستحقاق {accrual.id} اتشال، الصرف {sorted(entries)}")
    return report


def drop_reversed_runs(db, wages: dict[int, int]) -> list[str]:
    out = []
    for run in db.scalars(select(PayrollRun).where(
            PayrollRun.status == PayrollRunStatus.reversed,
            PayrollRun.accrual_entry_id.is_not(None))).all():
        touched = db.scalar(select(func.count()).select_from(LedgerLine).where(
            LedgerLine.entry_id.in_([run.accrual_entry_id, run.reversal_entry_id or -1]),
            LedgerLine.account_id.in_(list(wages))))
        if not touched:
            continue
        accrual_id = run.accrual_entry_id
        run.accrual_entry_id = None
        run.reversal_entry_id = None
        db.flush()
        _drop_entry(db, accrual_id, actor_user_id=ACTOR, reason=REASON,
                    document=run.document_number)
        out.append(run.document_number)
    db.flush()
    return out


def leftovers(db, wages: dict[int, int]) -> list[tuple]:
    return [(x.id, x.entry_id, db.get(LedgerEntry, x.entry_id).entry_type, x.account_id,
             x.direction.value, x.amount) for x in _lines_on(db, wages)]


def _references(db, account_id: int) -> list[str]:
    refs = []
    insp = inspect(db.get_bind())
    present = set(insp.get_table_names())
    for table in Base.metadata.tables.values():
        if table.name not in present:
            continue
        cols = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in cols and any(fk.target_fullname == "account.id"
                                        for fk in col.foreign_keys):
                n = db.execute(text(f'select count(*) from "{table.name}" where "{col.name}" = :i'),
                               {"i": account_id}).scalar()
                if n:
                    refs.append(f"{table.name}.{col.name}={n}")
    return refs


def remove_accounts(db, wages: dict[int, int]) -> list[str]:
    out = []
    heads = {a for a in wages if db.get(Account, a).parent_id not in wages}
    order = [a for a in wages if a not in heads] + list(heads)
    for acc_id in order:
        acc = db.get(Account, acc_id)
        refs = _references(db, acc_id)
        label = f"{acc.code} {acc.name}"
        if refs:
            acc.active = False
            acc.is_postable = False
            out.append(f"{label}: اتقفل ({', '.join(refs)})")
        else:
            db.delete(acc)
            db.flush()
            out.append(f"{label}: اتحذف")
    db.flush()
    return out


def unbalanced(db, ids=None) -> list[tuple]:
    q = select(LedgerLine.entry_id, func.sum(_signed())).group_by(LedgerLine.entry_id) \
        .having(func.sum(_signed()) != 0)
    if ids is not None:
        q = q.where(LedgerLine.entry_id.in_(list(ids) or [-1]))
    return [tuple(r) for r in db.execute(q).all()]


def paid_check(db, salary_by_branch: dict[int, set[int]]) -> list[tuple]:
    rows = []
    for b, ids in salary_by_branch.items():
        voucher_entries = select(Voucher.ledger_entry_id).where(
            Voucher.party_account_id.in_(list(ids)), Voucher.ledger_entry_id.is_not(None))
        cash_side = -to_money(Decimal(str(db.scalar(select(func.coalesce(func.sum(_signed()), 0))
                                                     .where(LedgerLine.entry_id.in_(voucher_entries),
                                                            LedgerLine.account_id.not_in(list(ids)))))))
        gross = to_money(Decimal(str(db.scalar(
            select(func.coalesce(func.sum(PayrollLine.gross), 0))
            .join(PayrollRun, PayrollRun.id == PayrollLine.run_id)
            .where(PayrollRun.branch_id == b, PayrollLine.paid.is_(True),
                   PayrollLine.payment_entry_id.is_not(None))))))
        pay_entries = select(PayrollLine.payment_entry_id).join(
            PayrollRun, PayrollRun.id == PayrollLine.run_id).where(
            PayrollRun.branch_id == b, PayrollLine.payment_entry_id.is_not(None))
        on_salary = to_money(Decimal(str(db.scalar(
            select(func.coalesce(func.sum(_signed()), 0)).where(
                LedgerLine.account_id.in_(list(ids)),
                LedgerLine.entry_id.in_(voucher_entries) | LedgerLine.entry_id.in_(pay_entries))))))
        rows.append((b, cash_side, gross, to_money(cash_side + gross), on_salary))
    return rows


def run(execute: bool) -> None:
    db = SessionLocal()
    try:
        wages = wages_accounts(db)
        if not wages:
            print("مافيش حساب «أجور مستحقة» — مافيش حاجة تتعمل.")
            return
        names = {a.id: f"{a.code} {a.name}" for a in db.scalars(select(Account).where(
            Account.id.in_(list(wages))))}
        print("حسابات أجور مستحقة:", ", ".join(names[a] for a in sorted(wages)))
        hashed = sorted({e for (e,) in db.execute(
            select(LedgerEntry.id).join(LedgerLine, LedgerLine.entry_id == LedgerEntry.id)
            .where(LedgerLine.account_id.in_(list(wages)),
                   LedgerEntry.inalterable_hash.is_not(None))).all()})
        if hashed:
            raise Refused(f"قيود مُجزّأة على أجور مستحقة: {hashed}")
        salary_accounts = db.scalars(select(Account).where(Account.is_salary.is_(True))
                                     .order_by(Account.branch_id, Account.code)).all()
        salary = {a.id for a in salary_accounts}
        salary_by_branch: dict[int, set[int]] = defaultdict(set)
        for a in salary_accounts:
            salary_by_branch[a.branch_id].add(a.id)
        old = payroll_service.accounts(db)
        middle = set(wages) | {old["salaries_payable"].id}
        protected = protected_ids(db, wages)

        before = balances(db)
        before_month = monthly(db, salary)
        unbalanced_before = set(unbalanced(db))
        touched = set(db.scalars(select(LedgerLine.entry_id).where(
            LedgerLine.account_id.in_(list(wages)))))

        print(f"قيود استحقاق أجور اتشالت: {drop_wages_accruals(db)}")
        print(f"سطور سندات رجعت لحساب المرتب: {repoint_vouchers(db, wages, salary)}")
        for r in rebuild_runs(db, middle):
            print("  مسير:", r)
        dropped = drop_reversed_runs(db, wages)
        if dropped:
            print("مسيرات معكوسة اتشال قيدها وعكسه:", dropped)
        rest = leftovers(db, wages)
        if rest:
            raise Refused(f"لسه فيه سطور على أجور مستحقة: {rest}")
        for line in remove_accounts(db, wages):
            print("  حساب:", line)

        after = balances(db)
        after_month = monthly(db, salary)
        ok = True
        moved = [(a, before.get(a, ZERO), after.get(a, ZERO))
                 for a in set(before) | set(after) if a not in protected
                 and before.get(a, ZERO) != after.get(a, ZERO)]
        print(f"حسابات تانية اتغير رصيدها: {len(moved)}")
        for a, x, y in moved:
            ok = False
            print(f"   ! حساب {a}: {x:,} ← {y:,}")
        wages_left = db.scalar(select(func.count()).select_from(LedgerLine).where(
            LedgerLine.account_id.in_(list(wages)))) or 0
        print(f"سطور أجور مستحقة الباقية: {wages_left}")
        ok = ok and wages_left == 0
        bad_touched = unbalanced(db, touched)
        new_bad = set(unbalanced(db)) - unbalanced_before
        print(f"قيود غير متوازنة (من اللي اتلمسوا): {bad_touched} — جديدة في الدفتر: {sorted(new_bad)}")
        ok = ok and not bad_touched and not new_bad
        if unbalanced_before:
            print(f"   (غير متوازنة من قبل التشغيل ومالهاش علاقة: {len(unbalanced_before)})")

        print("المصروف فعلاً مقابل حسابات المرتبات لكل فرع:")
        for b, vouchers, gross, total, on_salary in paid_check(db, salary_by_branch):
            good = total == on_salary
            ok = ok and good
            print(f"  فرع {b}: سندات {vouchers:,} + مسير بالإجمالي {gross:,} = {total:,} — "
                  f"على حسابات المرتبات {on_salary:,} — {'مطابق' if good else 'غير مطابق'}")

        print("حسابات المرتبات (قبل ← بعد، والفرق بالشهر):")
        for a in salary_accounts:
            x, y = before.get(a.id, ZERO), after.get(a.id, ZERO)
            print(f"  فرع {a.branch_id} {a.code} {a.name}: {x:,} ← {y:,} (فرق {to_money(y - x):,})")
            months = sorted({m for (i, m) in before_month if i == a.id}
                            | {m for (i, m) in after_month if i == a.id})
            for m in months:
                d = to_money(after_month.get((a.id, m), ZERO) - before_month.get((a.id, m), ZERO))
                if d:
                    print(f"      {m}: {before_month.get((a.id, m), ZERO):,} ← "
                          f"{after_month.get((a.id, m), ZERO):,} ({d:+,})")
        for b, ids in sorted(salary_by_branch.items()):
            x = to_money(sum((before.get(i, ZERO) for i in ids), ZERO))
            y = to_money(sum((after.get(i, ZERO) for i in ids), ZERO))
            print(f"  إجمالي مرتبات فرع {b}: {x:,} ← {y:,}")

        audit_service.record(db, action="payroll.wages_payable_revert", actor_user_id=ACTOR,
                             entity_type="account", entity_id=min(wages),
                             after={"accounts": [names[a] for a in sorted(wages)]})
        if not ok:
            print("ثابت اتكسر — لم يُحفظ شيء.")
            db.rollback()
        elif execute:
            db.commit()
            print("اتحفظ.")
        else:
            db.rollback()
            print("تجربة فقط — أضف --yes للحفظ.")
    except Refused as exc:
        db.rollback()
        print(f"توقف — لم يُحفظ شيء: {exc}")
    finally:
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="إلغاء أجور مستحقة: رجوع الصرف لحسابات المرتبات مباشرة")
    ap.add_argument("--yes", action="store_true")
    run(ap.parse_args().yes)


if __name__ == "__main__":
    main()
