from __future__ import annotations

import argparse
from decimal import Decimal

from sqlalchemy import func, select

import src.main  # noqa: F401
from src.core.db import SessionLocal
from src.models.customer import Customer, CustomerAccount
from src.models.ledger import LedgerLine
from src.models.supplier import SupplierAccount


def _balance(db, account_id: int) -> Decimal:
    from src.models.ledger import Direction

    rows = db.execute(select(LedgerLine.direction, func.coalesce(func.sum(LedgerLine.amount), 0))
                      .where(LedgerLine.account_id == account_id)
                      .group_by(LedgerLine.direction)).all()
    total = Decimal("0")
    for direction, amount in rows:
        total += Decimal(amount) if direction == Direction.debit else -Decimal(amount)
    return total


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--customer", type=int, required=True)
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()

    db = SessionLocal()
    customer = db.get(Customer, args.customer)
    links = db.scalars(select(CustomerAccount).where(
        CustomerAccount.customer_id == customer.id).order_by(CustomerAccount.id)).all()
    payables = set(db.scalars(select(SupplierAccount.account_id).where(
        SupplierAccount.account_id.in_([link.account_id for link in links]))).all())
    shared = [link for link in links if link.account_id in payables]
    own = [link for link in links if link.account_id not in payables]
    if not shared or len(own) != 1:
        raise SystemExit(f"{customer.name}: لا يوجد حساب مورد مشترك مع حساب ذمم واحد")
    target = own[0].account_id

    before = {a: _balance(db, a) for a in [target, *[s.account_id for s in shared]]}
    grand = sum(before.values(), Decimal("0"))
    moved = []
    for link in shared:
        lines = db.scalars(select(LedgerLine).where(
            LedgerLine.account_id == link.account_id,
            LedgerLine.partner_kind == "customer",
            LedgerLine.partner_id == customer.id)).all()
        for line in lines:
            moved.append((line.entry_id, line.direction, line.amount, link.account_id))
            line.account_id = target
        db.delete(link)
    db.flush()
    after = {a: _balance(db, a) for a in before}
    if sum(after.values(), Decimal("0")) != grand:
        db.rollback()
        raise SystemExit("الإجمالي اتغير")

    print(customer.id, customer.name, "→ حساب الذمم", target)
    for entry_id, direction, amount, source in moved:
        print("  قيد", entry_id, direction, amount, "من", source)
    for a in before:
        print("  حساب", a, before[a], "→", after[a])
    if args.yes:
        db.commit()
        print("تم")
    else:
        db.rollback()
        print("تجربة — أضف --yes للتطبيق")


if __name__ == "__main__":
    main()
