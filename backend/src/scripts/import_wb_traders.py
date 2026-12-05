from __future__ import annotations

import csv
import os
import re
import sys
from collections import Counter

from sqlalchemy import func, select

from src.core.db import SessionLocal
from src.models.customer import Customer
from src.models.org import Branch, Governorate, Territory
from src.models.user import User
from src.scripts.wb_profile import ALIAA, WbProfile, dir_from_argv, profile_from_argv
from src.services import customer_merge_service

ALIAS: dict[str, str] = ALIAA.trader_alias


def _read(path: str) -> list[dict[str, str]]:
    if not os.path.exists(path):
        raise SystemExit(f"مافيش {path} — صدّر صفحات الملف الأول.")
    with open(path, encoding="utf-8", newline="") as fh:
        return [{k: (v or "").strip() for k, v in row.items()}
                for row in csv.DictReader(fh, delimiter="\t")]


def _norm_rep(s: str) -> str:
    s = re.sub(r"[أإآٱ]", "ا", s or "").replace("\xa0", " ")
    return re.sub(r"\s+", "", s).strip()


def run(folder: str, *, execute: bool, profile: WbProfile = ALIAA) -> None:
    alias = profile.trader_alias
    rows = _read(os.path.join(folder, "traders.tsv"))

    db = SessionLocal()
    try:
        branch = db.scalar(select(Branch).where(Branch.name == profile.branch))
        if branch is None:
            raise SystemExit(f"مافيش فرع اسمه «{profile.branch}».")
        terr = db.scalar(select(Territory).where(Territory.branch_id == branch.id)
                         .order_by(Territory.id))
        govs = {g.id for g in db.scalars(select(Governorate)).all()}
        reps = {}
        for u in db.scalars(select(User)).all():
            reps.setdefault(_norm_rep(u.full_name), u)
        by_code = {c.code: c for c in db.scalars(select(Customer)).all() if c.code}
        branch_cards = customer_merge_service.branch_cards(db, branch.id)
        new_names: list[str] = []

        made: list[tuple[str, dict[str, str], User | None]] = []
        upd: list[tuple[Customer, str, object]] = []
        notes: Counter = Counter()
        problems: list[str] = []
        seen: set[str] = set()

        for r in rows:
            rid = r.get("id", "")
            name = (r.get("clean_name") or r.get("name") or "").strip()
            if not rid or not name:
                notes["صف بلا كود أو اسم"] += 1
                continue
            if rid in seen:
                notes["كود مكرر في الملف — اتخطّى"] += 1
                continue
            seen.add(rid)

            if rid in alias:
                c = by_code.get(alias[rid])
                if c is None:
                    problems.append(f"{rid} «{name}»: مربوط بـ{alias[rid]} وهو مش موجود")
                else:
                    notes[f"مربوط بكارت موجود: {alias[rid]}"] += 1
                continue

            rep = reps.get(_norm_rep(r.get("rep_name", "")))
            if r.get("rep_name") and rep is None:
                problems.append(f"{rid} «{name}»: مندوب «{r['rep_name']}» مالوش حساب")

            gov = r.get("gov", "")
            gid = int(gov) if gov.isdigit() and int(gov) in govs else None
            if gov and gid is None:
                problems.append(f"{rid} «{name}»: محافظة «{gov}» مش في الجدول")

            code = profile.trader_prefix + rid
            c = by_code.get(code)
            if c is None:
                hits = customer_merge_service.twin_cards(db, branch.id, name, cards=branch_cards)
                if hits or any(customer_merge_service.are_twins(name, n) for n in new_names):
                    problems.append(f"{rid} «{name}»: خط لعميل له كارت بالفعل"
                                    + (f" «{hits[0][0].name}»" if hits else "")
                                    + " — مااتعملش كارت")
                    continue
                new_names.append(name)
                made.append((code, r, rep))
                continue
            notes["موجود — بيتحدّث"] += 1
            for field, val in (("rep_id", rep.id if rep else None),
                               ("governorate_id", gid),
                               ("markaz", (r.get("city") or None)),
                               ("phone", (r.get("phone") or None))):
                if val is not None and getattr(c, field) != val:
                    upd.append((c, field, val))

        print(f"صفوف الملف: {len(rows)}   ·   أكواد مميزة: {len(seen)}")
        for k, v in notes.most_common():
            print(f"   {k:<40}{v:>6}")
        print(f"\n   {'تجار هيتعملوا':<40}{len(made):>6}")
        print(f"   {'حقول هتتحدّث':<40}{len(upd):>6}")
        if made:
            print("\n   الجداد:")
            for code, r, rep in made:
                print(f"      {code:<14}{(r.get('clean_name') or r['name'])[:26]:<28}"
                      f"{(r.get('city') or '')[:12]:<14}{rep.full_name if rep else '(بلا مندوب)'}")
        if problems:
            print(f"\n⚠ محتاج مراجعة ({len(problems)}):")
            for p in problems[:20]:
                print("   ", p)
        if not execute:
            print("\nعرض فقط — مافيش حاجة اتكتبت. أضف --yes للتنفيذ.")
            return

        for c, field, val in upd:
            setattr(c, field, val)
        for code, r, rep in made:
            gov = r.get("gov", "")
            db.add(Customer(
                code=code, name=(r.get("clean_name") or r["name"])[:160],
                customer_type="trader",
                rep_id=rep.id if rep else None,
                governorate_id=int(gov) if gov.isdigit() else None,
                markaz=(r.get("city") or None),
                phone=(r.get("phone") or None),
                territory_id=terr.id if terr else None,
                branch_id=branch.id, active=True))
        db.commit()

        n = db.scalar(select(func.count()).select_from(Customer)
                      .where(Customer.code.like(f"{profile.trader_prefix}%"))) or 0
        print(f"\n✔ اتعمل {len(made)} تاجر · اتحدّث {len(upd)} حقل")
        print(f"   كروت «اضافه تجار» دلوقتي: {n}")
    finally:
        db.close()


def main() -> None:
    args = sys.argv[1:]
    profile = profile_from_argv(args)
    run(dir_from_argv(args, profile), execute="--yes" in args, profile=profile)


if __name__ == "__main__":
    main()
