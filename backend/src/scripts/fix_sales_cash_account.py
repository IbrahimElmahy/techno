from __future__ import annotations

import argparse
from collections import Counter
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import aliased

from src.core.db import SessionLocal
from src.models.ledger import Account, AccountType, Direction, LedgerLine
from src.models.sales import SalesInvoice, SalesReturn
from src.services import account_resolver, audit_service

ACTOR = 1
CASH_TYPES = (AccountType.treasury, AccountType.custody)


def _entry_cash_account(db, inv, amount, side: Direction) -> Account | None:
    if not inv.ledger_entry_id or Decimal(amount or 0) <= 0:
        return None
    lines = db.scalars(select(LedgerLine).where(LedgerLine.entry_id == inv.ledger_entry_id)).all()
    other = {ln.account_id for ln in lines if ln.direction != side}
    for ln in lines:
        if (ln.direction == side and ln.account_id not in other
                and abs(Decimal(ln.amount) - Decimal(amount)) < Decimal("0.02")):
            acc = db.get(Account, ln.account_id)
            if acc.account_type in CASH_TYPES and acc.branch_id == inv.branch_id:
                return acc
    return None


def run(execute: bool) -> None:
    db = SessionLocal()
    try:
        rows = []
        for model, amount, side in ((SalesInvoice, "cash_amount", Direction.debit),
                                    (SalesReturn, "cash_refund", Direction.credit)):
            cash = aliased(Account)
            rows += [(r, getattr(r, amount), side) for r in db.scalars(
                select(model).join(cash, cash.id == model.cash_account_id)
                .where(model.branch_id.is_not(None),
                       cash.branch_id.is_distinct_from(model.branch_id))).all()]
        fallback = {}
        stats: Counter = Counter()
        for inv, amount, side in rows:
            target = _entry_cash_account(db, inv, amount, side)
            how = f"{type(inv).__tablename__}/entry"
            if target is None:
                if inv.branch_id not in fallback:
                    fallback[inv.branch_id] = account_resolver.treasury_account(
                        db, branch_id=inv.branch_id)
                target = fallback[inv.branch_id]
                how = f"{type(inv).__tablename__}/default"
            stats[(inv.branch_id, how, target.code, target.name)] += 1
            inv.cash_account_id = target.id
        for (branch, how, code, name), n in sorted(stats.items()):
            print(f"فرع {branch} ({how}): {n} فاتورة ← {code} {name}")
        db.flush()
        audit_service.record(db, action="sales.cash_account_branch_fix", actor_user_id=ACTOR,
                             entity_type="sales_invoice", entity_id=rows[0][0].id if rows else 0,
                             after={"fixed": len(rows)})
        print(f"الإجمالي: {len(rows)}")
        if execute:
            db.commit()
            print("اتحفظ.")
        else:
            db.rollback()
            print("تجربة فقط — أضف --yes للحفظ.")
    finally:
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="تصحيح خزينة فواتير البيع المسجلة على خزينة فرع آخر")
    ap.add_argument("--yes", action="store_true")
    run(ap.parse_args().yes)


if __name__ == "__main__":
    main()
