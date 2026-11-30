from __future__ import annotations

import sys

from sqlalchemy import text

from src.core.db import SessionLocal

REP_FROM_INVOICE = """
    update sales_return sr set rep_id = si.rep_id, customer_id = coalesce(sr.customer_id, si.customer_id)
    from sales_invoice si
    where si.id = sr.sales_invoice_id and (sr.rep_id is null or sr.customer_id is null)
      and si.rep_id is not null"""

REP_FROM_CUSTOMER = """
    update sales_return sr set rep_id = c.rep_id
    from customer c
    where c.id = sr.customer_id and sr.rep_id is null and c.rep_id is not null"""

FAMILY_FROM_LEDGER = """
    with fam as (
        select d.id, min(ca.family) family
        from {table} d
        join ledger_line ll on ll.entry_id = d.ledger_entry_id
        join customer_account ca on ca.account_id = ll.account_id
        where d.family is null and ca.family is not null
        group by d.id
        having count(distinct ca.family) = 1)
    update {table} d set family = fam.family from fam where fam.id = d.id"""

COUNTS = """
    select
      (select count(*) from sales_return where rep_id is null),
      (select count(*) from sales_return where family is null),
      (select count(*) from sales_invoice where family is null)"""


def run(execute: bool) -> None:
    db = SessionLocal()
    try:
        print("قبل: مرتجع بلا مندوب / مرتجع بلا نوع / فاتورة بلا نوع =", db.execute(text(COUNTS)).one())
        n1 = db.execute(text(REP_FROM_INVOICE)).rowcount
        n2 = db.execute(text(REP_FROM_CUSTOMER)).rowcount
        n3 = db.execute(text(FAMILY_FROM_LEDGER.format(table="sales_return"))).rowcount
        n4 = db.execute(text(FAMILY_FROM_LEDGER.format(table="sales_invoice"))).rowcount
        print(f"مندوب من الفاتورة {n1} · مندوب من العميل {n2} · نوع المرتجع {n3} · نوع الفاتورة {n4}")
        print("بعد:", db.execute(text(COUNTS)).one())
        if execute:
            db.commit()
            print("اتحفظ.")
    finally:
        db.rollback()
        db.close()


if __name__ == "__main__":
    run("--yes" in sys.argv)
