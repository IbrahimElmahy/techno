from __future__ import annotations

import os
import re
import sys
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from src.core.db import SessionLocal
from src.models.catalog import Item, ItemKind, ItemPrice, PriceTier
from src.models.customer import Customer
from src.models.org import Branch, Territory
from src.models.supplier import Supplier
from src.models.warehouse import Warehouse, WarehouseType
from src.services import customer_merge_service

JUNK = re.compile(r"^[\s.\-_0-9@#*/\\]+$")

PHONE = re.compile(r"^[0-9+()\-\s]{5,}$")

TIERS = [PriceTier.commercial, PriceTier.semi_commercial, PriceTier.wholesale,
         PriceTier.semi_wholesale, PriceTier.consumer]

OTHER_PREFIXES = ("AL-", "FC-")


def mine(rows, prefix: str):
    if prefix:
        return [r for r in rows if (r.code or "").startswith(prefix)]
    return [r for r in rows if not (r.code or "").startswith(OTHER_PREFIXES)]


def _norm_rep(s: str) -> str:
    s = re.sub(r"[أإآٱ]", "ا", s or "").replace("\xa0", " ")
    return re.sub(r"\s+", "", s).strip()


def _read(path: str) -> list[list[str]]:
    if not os.path.exists(path):
        return []
    raw = open(path, "rb").read()
    txt = (raw.decode("utf-16", errors="replace")
           if raw[:2] in (b"\xff\xfe", b"\xfe\xff")
           else raw.decode("utf-8", errors="replace"))
    out = []
    for line in txt.splitlines():
        if not line.strip():
            continue
        out.append([c.strip() for c in line.split("~")])
    return out


def _money(v: str) -> Decimal:
    try:
        return Decimal((v or "0").strip() or "0")
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _clean(v: str) -> str:
    return " ".join((v or "").split())


class Report:
    def __init__(self) -> None:
        self.made: dict[str, int] = {}
        self.seen: dict[str, int] = {}
        self.skipped: list[str] = []

    def add(self, kind: str, created: bool) -> None:
        self.seen[kind] = self.seen.get(kind, 0) + 1
        if created:
            self.made[kind] = self.made.get(kind, 0) + 1

    def skip(self, why: str) -> None:
        self.skipped.append(why)

    def show(self) -> None:
        print(f"\n{'الكيان':<16}{'موجود/اتعمل':>14}{'اتعمل جديد':>12}")
        print("-" * 44)
        for k in sorted(self.seen):
            print(f"{k:<16}{self.seen[k]:>14}{self.made.get(k, 0):>12}")
        if self.skipped:
            print(f"\nاتخطّى {len(self.skipped)} صف:")
            for s in self.skipped[:15]:
                print("   ", s)
            if len(self.skipped) > 15:
                print(f"    … و{len(self.skipped) - 15} غيرهم")


def run(folder: str, *, execute: bool, branch_name: str = "", prefix: str = "") -> None:
    rep = Report()
    cats = _read(os.path.join(folder, "a5_cats.tsv"))
    items = _read(os.path.join(folder, "a5_items.tsv"))
    custs = _read(os.path.join(folder, "a5_cust.tsv"))
    misc = _read(os.path.join(folder, "a5_misc.tsv"))

    print("المصدر:")
    for name, rows in (("فئات", cats), ("أصناف", items),
                       ("عملاء", custs), ("مناطق/مخازن/موردين", misc)):
        print(f"   {name:<22}{len(rows):>6} صف")
    if not execute:
        print("\nعرض فقط — مافيش حاجة اتكتبت. أضف --yes للتنفيذ.")
        return

    db = SessionLocal()
    try:
        if branch_name:
            branch = db.scalars(select(Branch).where(Branch.name == branch_name)).first()
            if branch is None:
                raise SystemExit(f"مافيش فرع اسمه «{branch_name}».")
        else:
            branch = db.scalars(select(Branch).where(Branch.active.is_(True))
                                .order_by(Branch.id)).first()
        if branch is None:
            raise SystemExit("مافيش فرع نشط — اعمل فرع الأول.")
        print(f"\nالفرع المستهدف: {branch.name}"
              + (f" · البادئة: {prefix}" if prefix else "") + "\n")

        areas = [r for r in misc if r and r[0] == "AREA"]
        by_name = {t.name: t for t in db.scalars(
            select(Territory).where(Territory.branch_id == branch.id)).all()}

        def territory(name: str, parent: Territory | None = None) -> Territory | None:
            name = _clean(name)
            if not name or JUNK.match(name):
                return None
            t = by_name.get(name)
            if t is None:
                t = Territory(name=name, branch_id=branch.id,
                              parent_id=parent.id if parent else None)
                db.add(t)
                db.flush()
                by_name[name] = t
                rep.add("مناطق", True)
            else:
                if parent is not None and t.parent_id is None and t.id != parent.id:
                    t.parent_id = parent.id
                rep.add("مناطق", False)
            return t

        for r in areas:
            father, child = (r[2] if len(r) > 2 else ""), (r[3] if len(r) > 3 else "")
            if JUNK.match(_clean(child) or "."):
                rep.skip(f"منطقة باسم غير صالح: «{child}»")
                continue
            p = territory(father) if _clean(father) and _clean(father) != _clean(child) else None
            territory(child, p)
        db.flush()

        wh_by_name = {w.name: w for w in db.scalars(
            select(Warehouse).where(Warehouse.branch_id == branch.id)).all()}
        for r in [x for x in misc if x and x[0] == "STORE"]:
            name = _clean(r[2] if len(r) > 2 else "")
            if not name or JUNK.match(name):
                rep.skip(f"مخزن باسم غير صالح: «{name}»")
                continue
            if name in wh_by_name:
                rep.add("مخازن", False)
                continue
            w = Warehouse(name=name, warehouse_type=WarehouseType.branch,
                          branch_id=branch.id, active=True)
            db.add(w)
            wh_by_name[name] = w
            rep.add("مخازن", True)
        db.flush()

        sup_by_name = {s.name: s for s in db.scalars(select(Supplier)).all()}
        for r in [x for x in misc if x and x[0] == "SUPP"]:
            name = _clean(r[2] if len(r) > 2 else "")
            if not name or JUNK.match(name):
                rep.skip(f"مورد باسم غير صالح: «{name}»")
                continue
            if name in sup_by_name:
                rep.add("موردين", False)
                continue
            s = Supplier(code=f"{prefix}A5-{r[1]}", name=name,
                         phone=_clean(r[3])[:32] or None,
                         address=_clean(r[4])[:240] or None, active=True)
            db.add(s)
            sup_by_name[name] = s
            rep.add("موردين", True)
        db.flush()

        cat_names = {int(r[0]): _clean(r[1]) for r in cats if r and r[0].isdigit()}
        all_items = db.scalars(select(Item)).all()
        my_items = mine(all_items, prefix)
        item_by_code = {i.code: i for i in my_items if i.code}
        item_by_name = {i.name: i for i in my_items}
        from src.services.a5_item_map import A5ItemMap
        a5map = A5ItemMap(db, prefix, my_items)
        taken_codes = {i.code for i in all_items if i.code}
        for r in items:
            if len(r) < 12 or not r[0].isdigit():
                continue
            code, name = _clean(r[2]), _clean(r[3])
            if not name or JUNK.match(name):
                rep.skip(f"صنف باسم غير صالح: «{name}» (كود {code})")
                continue
            it = a5map.find(code, name)
            created = it is None
            if it is None:
                base = f"{prefix}{code}" if code else f"{prefix}A5-{r[0]}"
                use, n = base, 2
                while use in taken_codes:
                    use = f"{base}-{n}"
                    n += 1
                taken_codes.add(use)
                it = Item(code=use, name=name, kind=ItemKind.product,
                          category=cat_names.get(int(r[1] or 0)) or None,
                          unit_of_measure=_clean(r[4]) or "قطعة",
                          sale_price=_money(r[5]), active=True)
                db.add(it)
                db.flush()
                item_by_code[it.code] = it
                item_by_name[name] = it
                a5map.by_code[it.code] = it
                a5map.by_name[name] = it
            a5map.remember(code, name, it, int(r[0]))
            rep.add("أصناف", created)

            if len(r) > 14:
                disc = _money(r[14])
                if 0 <= disc <= 100 and disc != _money(str(it.default_discount_pct or 0)):
                    it.default_discount_pct = disc
                    rep.add("خصم ثابت على صنف", False)

            have = {p.tier: p for p in db.scalars(
                select(ItemPrice).where(ItemPrice.item_id == it.id)).all()}
            for idx, tier in enumerate(TIERS):
                price = _money(r[5 + idx])
                if price <= 0:
                    continue
                if tier in have:
                    have[tier].price = price
                    rep.add("شرايح أسعار", False)
                else:
                    db.add(ItemPrice(item_id=it.id, tier=tier, price=price))
                    rep.add("شرايح أسعار", True)
        db.flush()

        from src.models.role import Role, RoleName
        from src.models.user import User

        rep_role = db.scalars(select(Role).where(Role.name == RoleName.sales_rep)).first()
        default_rep = db.scalars(
            select(User).where(User.role_id == rep_role.id, User.branch_id == branch.id)
            .order_by(User.id)).first() if rep_role else None
        if default_rep is None and rep_role is not None:
            default_rep = db.scalars(select(User).where(User.role_id == rep_role.id)
                                     .order_by(User.id)).first()
        if default_rep is None:
            default_rep = db.scalars(select(User).order_by(User.id)).first()
        fallback_terr = db.scalars(select(Territory).where(
            Territory.branch_id == branch.id).order_by(Territory.id)).first()
        if fallback_terr is None:
            fallback_terr = Territory(name="غير محددة", branch_id=branch.id)
            db.add(fallback_terr)
            db.flush()
        print(f"العملاء بيتحطوا مؤقتاً على: {default_rep.username} / {fallback_terr.name}")

        rep_by_name: dict[str, int] = {}
        if rep_role:
            for u in db.scalars(select(User).where(User.role_id == rep_role.id,
                                                   User.branch_id == branch.id)).all():
                for key in filter(None, {_norm_rep(u.full_name or ""), u.username}):
                    rep_by_name[key] = u.id
        unmatched_reps: dict[str, int] = {}

        branch_custs = db.scalars(
            select(Customer).where(Customer.branch_id == branch.id)).all()
        cust_by_code = {c.code: c for c in branch_custs if c.code}
        cust_by_name = {c.name: c for c in branch_custs if c.active}
        for r in custs:
            if len(r) < 8 or not r[0].isdigit():
                continue
            name = _clean(r[1])
            if not name or JUNK.match(name):
                rep.skip(f"عميل باسم غير صالح: «{name}»")
                continue
            terr = by_name.get(_clean(r[3])) or by_name.get(_clean(r[2])) or fallback_terr
            c = cust_by_code.get(f"{prefix}A5-{r[0]}")
            if c is not None and not c.active:
                rep.add("عملاء مدموجين — اتخطّوا", False)
                continue
            if c is None:
                c = cust_by_name.get(name)
            if c is None and customer_merge_service.twin_cards(
                    db, terr.branch_id, name, cards=list(cust_by_name.values())):
                rep.add("خط لعميل موجود — مااتعملش كارت", False)
                continue
            created = c is None
            if c is None:
                c = Customer(code=f"{prefix}A5-{r[0]}", name=name, customer_type="trader",
                             rep_id=default_rep.id, territory_id=terr.id,
                             branch_id=terr.branch_id, active=True)
                db.add(c)
                cust_by_name[name] = c
                cust_by_code[c.code] = c
            if len(r) > 9 and not c.phone:
                mobile = _clean(r[9])
                if mobile and PHONE.match(mobile):
                    c.phone = mobile[:32]
            raw = _clean(r[4])
            if raw and PHONE.match(raw):
                c.phone = raw[:32]
            elif raw:
                rid = rep_by_name.get(_norm_rep(raw))
                if rid:
                    c.rep_id = rid
                    rep.add("عملاء بمندوب", True)
                else:
                    unmatched_reps[raw] = unmatched_reps.get(raw, 0) + 1
            c.address = _clean(r[5])[:240] or c.address
            if terr is not None:
                c.territory_id = terr.id
                c.branch_id = terr.branch_id
            rep.add("عملاء", created)
        db.flush()

        db.commit()
        rep.show()
        if unmatched_reps:
            print("")
            print("أسماء مناديب في a5 مالهاش حساب عندنا — العملاء دول محتاجين توزيع:")
            for nm, cnt in sorted(unmatched_reps.items(), key=lambda x: -x[1]):
                print(f"    {nm:<26}{cnt:>5} عميل")
            print("  اعمل لهم حسابات من «المستخدمين» ووزّعهم من شاشة «المناديب».")
        print("\nتم.")
    finally:
        db.close()


if __name__ == "__main__":
    args = sys.argv[1:]
    folder = "C:/pgtmp"
    if "--dir" in args:
        folder = args[args.index("--dir") + 1]
    branch = args[args.index("--branch") + 1] if "--branch" in args else ""
    prefix = args[args.index("--prefix") + 1] if "--prefix" in args else ""
    run(folder, execute="--yes" in args, branch_name=branch, prefix=prefix)
