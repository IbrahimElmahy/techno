from __future__ import annotations

import json
import sys

from sqlalchemy import text

from src.core.db import SessionLocal

BACKUP = "/tmp/account-branches-20261129.json"

FIND = text("""
    select a.id, a.code, a.name, a.branch_id,
           coalesce(s.branch_id, p.branch_id) as wanted
    from account a
    join account p on p.id = a.parent_id
    left join supplier_account sa on sa.account_id = a.id
    left join supplier s on s.id = sa.supplier_id
    where p.branch_id is not null
      and a.branch_id is distinct from coalesce(s.branch_id, p.branch_id)
    order by a.id
""")


def run(*, execute: bool) -> None:
    db = SessionLocal()
    try:
        rows = [dict(r._mapping) for r in db.execute(FIND)]
        for r in rows:
            print(f"{r['id']} {r['code'] or ''} {r['name'] or ''}: {r['branch_id']} → {r['wanted']}")
        print(f"{len(rows)} حساب")
        if not execute or not rows:
            return
        with open(BACKUP, "w", encoding="utf-8") as fh:
            json.dump(rows, fh, ensure_ascii=False, default=str)
        for r in rows:
            db.execute(text("update account set branch_id = :b where id = :i"),
                       {"b": r["wanted"], "i": r["id"]})
        db.commit()
        print("اتحفظ.")
    finally:
        db.rollback()
        db.close()


if __name__ == "__main__":
    run(execute="--yes" in sys.argv)
