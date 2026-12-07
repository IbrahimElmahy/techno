from __future__ import annotations

import argparse

from sqlalchemy import select

import src.main  # noqa: F401
from src.core.db import SessionLocal
from src.models.catalog import Item


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("changes", nargs="+", help="id=code=name")
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()

    wanted = []
    for raw in args.changes:
        item_id, code, name = raw.split("=", 2)
        wanted.append((int(item_id), code.strip(), name.strip()))

    db = SessionLocal()
    ids = {i for i, _, _ in wanted}
    items = {it.id: it for it in db.scalars(select(Item).where(Item.id.in_(ids))).all()}
    missing = ids - set(items)
    if missing:
        raise SystemExit(f"أصناف غير موجودة: {sorted(missing)}")
    taken = db.scalars(select(Item.code).where(
        Item.code.in_([c for _, c, _ in wanted]), Item.id.not_in(ids))).all()
    if taken:
        raise SystemExit(f"أكواد مستخدمة لأصناف أخرى: {taken}")

    for item_id, _, _ in wanted:
        items[item_id].code = f"~R{item_id}"
    db.flush()
    for item_id, code, name in wanted:
        it = items[item_id]
        print(item_id, "→", code, "|", name)
        it.code, it.name = code, name
    db.flush()
    if args.yes:
        db.commit()
        print("تم")
    else:
        db.rollback()
        print("تجربة — أضف --yes للتطبيق")


if __name__ == "__main__":
    main()
