from __future__ import annotations

import sys

from sqlalchemy import text

from src.core.db import SessionLocal
from src.lib import item_points

POLY, WHITE = "بولي", "أبيض"
_FAMILY = {item_points.PPR: POLY, item_points.PPR_INS: POLY, item_points.DRAIN: WHITE}

REP_FROM_INVOICE = """
    update sales_return sr
    set rep_id = si.rep_id, customer_id = coalesce(sr.customer_id, si.customer_id)
    from sales_invoice si
    where si.id = sr.sales_invoice_id and (sr.rep_id is null or sr.customer_id is null)
      and si.rep_id is not null"""

REP_FROM_CUSTOMER = """
    update sales_return sr set rep_id = c.rep_id
    from customer c
    where c.id = sr.customer_id and sr.rep_id is null and c.rep_id is not null"""

LINES = """
    select d.id, i.category, l.line_total
    from {table} d
    join {line} l on l.{fk} = d.id
    join item i on i.id = l.item_id
    where d.family is null and d.branch_id in (
        select distinct branch_id from sales_invoice where family is not null)"""

COUNTS = """
    select
      (select count(*) from sales_return where rep_id is null),
      (select count(*) from sales_return where family is null),
      (select count(*) from sales_invoice where family is null)"""


def _families(db, table: str, line: str, fk: str) -> dict[str, list[int]]:
    seen: dict[int, set[str]] = {}
    for doc_id, category, _ in db.execute(text(LINES.format(table=table, line=line, fk=fk))):
        fam = _FAMILY.get(item_points.family_of(category))
        bucket = seen.setdefault(doc_id, set())
        if fam:
            bucket.add(fam)
    out: dict[str, list[int]] = {POLY: [], WHITE: []}
    for doc_id, fams in seen.items():
        if len(fams) == 1:
            out[next(iter(fams))].append(doc_id)
    return out


def run(execute: bool) -> None:
    db = SessionLocal()
    try:
        print("قبل: مرتجع بلا مندوب / مرتجع بلا نوع / فاتورة بلا نوع =",
              db.execute(text(COUNTS)).one())
        n1 = db.execute(text(REP_FROM_INVOICE)).rowcount
        n2 = db.execute(text(REP_FROM_CUSTOMER)).rowcount
        print(f"مندوب من الفاتورة {n1} · مندوب من العميل {n2}")
        for table, line, fk in (("sales_invoice", "sales_invoice_line", "invoice_id"),
                                ("sales_return", "sales_return_line", "return_id")):
            for fam, ids in _families(db, table, line, fk).items():
                if ids:
                    db.execute(text(f"update {table} set family = :f where id = any(:ids)"),
                               {"f": fam, "ids": ids})
                print(f"{table}: {fam} {len(ids)}")
        print("بعد:", db.execute(text(COUNTS)).one())
        if execute:
            db.commit()
            print("اتحفظ.")
    finally:
        db.rollback()
        db.close()


if __name__ == "__main__":
    run("--yes" in sys.argv)
