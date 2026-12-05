from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from src.models.customer import MERGED_MARK, Customer, CustomerAccount

TECHNO_PREFIX = "تكنو "
FAMILY_WHITE = "أبيض"
FAMILY_POLY = "بولي"

RENAME_TECHNO_ONLY = False


class MergeError(Exception):
    pass


@dataclass
class MergePair:
    base_name: str
    keep_customer_id: int
    keep_name: str
    merge_customer_id: int
    merge_name: str
    same_rep: bool
    family: str = FAMILY_POLY
    drop_accounts: bool = False


@dataclass
class MergePlan:
    pairs: list[MergePair] = field(default_factory=list)
    techno_only: list[tuple[int, str]] = field(default_factory=list)
    suffix_only: list[tuple[int, str]] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "pairs": [
                {"base_name": p.base_name,
                 "keep": {"id": p.keep_customer_id, "name": p.keep_name},
                 "merge": {"id": p.merge_customer_id, "name": p.merge_name},
                 "same_rep": p.same_rep, "family": p.family,
                 "drop_accounts": p.drop_accounts}
                for p in self.pairs],
            "techno_only": [{"id": i, "name": n} for i, n in self.techno_only],
            "suffix_only": [{"id": i, "name": n} for i, n in self.suffix_only],
            "skipped": [{"name": n, "reason": r} for n, r in self.skipped],
            "totals": {"pairs": len(self.pairs), "techno_only": len(self.techno_only),
                       "skipped": len(self.skipped)},
        }


def _normalise(name: str) -> str:
    return " ".join(str(name or "").split())


_AR_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه",
                          "ـ": "", "\xa0": " "})


def match_key(name: str) -> str:
    s = unicodedata.normalize("NFKC", str(name or "")).translate(_AR_FOLD)
    s = "".join(c for c in s if not ("ً" <= c <= "ْ"))
    return " ".join(s.split()).casefold()


def _digits(phone: str | None) -> str:
    d = re.sub(r"\D", "", phone or "")
    return d[-10:] if len(d) >= 8 else ""


_SUFFIX_RX = re.compile(
    r"^(?P<base>.+?)(?:\s*[-_/–—]\s*|\s+|(?=[(\[]))[(\[]?\s*"
    r"(?P<suf>بولي|بولى|أبيض|ابيض|إبيض|آبيض|وايت|white)\s*[)\]]?$", re.IGNORECASE)
_TECHNO_RX = re.compile(r"^تكنو(?:\s*[-_/–—]\s*|\s+)(?P<base>.+)$")
SUFFIX_FAMILY = {"بولي": FAMILY_POLY, "بولى": FAMILY_POLY, "أبيض": FAMILY_WHITE,
                 "ابيض": FAMILY_WHITE, "إبيض": FAMILY_WHITE, "آبيض": FAMILY_WHITE,
                 "وايت": FAMILY_WHITE, "white": FAMILY_WHITE}

NOT_TRADE_TYPES = {"plumber", "owner", "employee", "سباك"}


def twin_parts(name: str | None) -> tuple[str, str] | None:
    n = _normalise(unicodedata.normalize("NFKC", str(name or "")).replace("ـ", ""))
    if not n or MERGED_MARK in n:
        return None
    t = _TECHNO_RX.match(n)
    if t is not None:
        base = _normalise(t.group("base"))
        return (base, FAMILY_POLY) if base else None
    m = _SUFFIX_RX.match(n)
    if m is None:
        return None
    base = _normalise(m.group("base"))
    return (base, SUFFIX_FAMILY[m.group("suf").casefold()]) if base else None


def family_key(name: str | None) -> tuple[str, str | None]:
    parts = twin_parts(name)
    if parts is None:
        return match_key(name or ""), None
    return match_key(parts[0]), parts[1]


def other_family(family: str | None) -> str:
    return FAMILY_WHITE if family == FAMILY_POLY else FAMILY_POLY


def are_twins(a: str | None, b: str | None) -> bool:
    ka, fa = family_key(a)
    kb, fb = family_key(b)
    return bool(ka) and ka == kb and (fa is not None or fb is not None)


def _type_of(c: Customer) -> str:
    return str(getattr(c.customer_type, "value", c.customer_type) or "")


def branch_cards(db: Session, branch_id: int | None) -> list[Customer]:
    from sqlalchemy import func

    from src.models.org import Territory

    eff = func.coalesce(Customer.branch_id, Territory.branch_id)
    stmt = (select(Customer).outerjoin(Territory, Territory.id == Customer.territory_id)
            .where(Customer.active.is_(True)))
    stmt = stmt.where(eff.is_(None) if branch_id is None else eff == branch_id)
    return [c for c in db.scalars(stmt) if _type_of(c) not in NOT_TRADE_TYPES]


def twin_cards(db: Session, branch_id: int | None, name: str | None,
               exclude_id: int | None = None,
               cards: list[Customer] | None = None) -> list[tuple[Customer, str | None]]:
    key, fam = family_key(name)
    if not key:
        return []
    out: list[tuple[Customer, str | None]] = []
    for c in (branch_cards(db, branch_id) if cards is None else cards):
        if c.id == exclude_id or not c.active or _type_of(c) in NOT_TRADE_TYPES:
            continue
        k, f = family_key(c.name)
        if k == key and (fam is not None or f is not None):
            out.append((c, f))
    return out


def resolve_twin(hits: list[tuple[Customer, str | None]],
                 family: str | None) -> tuple[Customer, str] | None:
    if not hits:
        return None
    plain = [c for c, f in hits if f is None]
    if family is not None:
        if len(plain) == 1:
            return plain[0], family
        if not plain:
            others = {c.id: c for c, f in hits if f != family}
            if len(others) == 1:
                return next(iter(others.values())), family
        return None
    lined = {c.id: (c, f) for c, f in hits}
    if len(lined) == 1:
        c, f = next(iter(lined.values()))
        return c, other_family(f)
    return None


def find_twin(db: Session, branch_id: int | None, name: str | None,
              exclude_id: int | None = None) -> tuple[Customer, str] | None:
    return resolve_twin(twin_cards(db, branch_id, name, exclude_id), family_key(name)[1])


def link_orphan_accounts(db: Session, branch_id: int,
                         execute: bool = True) -> tuple[list[str], list[str]]:
    from src.models.ledger import Account
    from src.models.supplier import SupplierAccount

    groups = {a.id for a in db.scalars(select(Account).where(
        Account.branch_id == branch_id, Account.is_postable.is_(False)))
        if (a.name or "").strip() == "العملاء"}
    if not groups:
        return [], []
    kids: dict[int, list[Account]] = {}
    for a in db.scalars(select(Account).where(Account.parent_id.is_not(None))):
        kids.setdefault(a.parent_id, []).append(a)
    under: list[Account] = []
    todo = list(groups)
    while todo:
        for a in kids.get(todo.pop(), []):
            if a.is_postable:
                under.append(a)
            else:
                todo.append(a.id)
    taken = {x for (x,) in db.execute(select(CustomerAccount.account_id))}
    taken |= {x for (x,) in db.execute(select(SupplierAccount.account_id))}
    orphans = [a for a in under if a.id not in taken and a.active and (a.name or "").strip()]
    if not orphans:
        return [], []
    cards = branch_cards(db, branch_id)
    fams: dict[int, list[str | None]] = {}
    for cid, fam in db.execute(select(CustomerAccount.customer_id, CustomerAccount.family)):
        fams.setdefault(cid, []).append(fam)
    linked: list[str] = []
    left: list[str] = []
    for a in orphans:
        key, fam = family_key(a.name)
        same = [c for c in cards if family_key(c.name)[0] == key]
        plain = [c for c in same if family_key(c.name)[1] is None]
        if len(plain) == 1:
            card, family = plain[0], fam
        elif not plain and len(same) == 1:
            card = same[0]
            own = family_key(card.name)[1]
            family = None if fam == own else (fam or other_family(own))
        else:
            left.append(a.name)
            continue
        have = fams.get(card.id, [])
        if (family is None and have) or (family is not None and family in have):
            left.append(a.name)
            continue
        if execute:
            db.add(CustomerAccount(customer_id=card.id, account_id=a.id, family=family))
        fams.setdefault(card.id, []).append(family)
        linked.append(f"{a.name} → {card.name}" + (f" — {family}" if family else ""))
    if execute:
        db.flush()
    return linked, left


def _line_counts(db: Session, account_ids) -> dict[int, int]:
    ids = [int(i) for i in account_ids]
    if not ids:
        return {}
    return {int(a): int(n) for a, n in db.execute(text(
        "SELECT account_id, count(*) FROM ledger_line WHERE account_id = ANY(:ids) "
        "GROUP BY account_id"), {"ids": ids})}


_MERGED_RX = re.compile(re.escape(MERGED_MARK) + r"(\d+)\)")


def merged_target_id(name: str | None) -> int | None:
    m = _MERGED_RX.search(name or "")
    return int(m.group(1)) if m else None


def final_targets(customers) -> dict[int, int]:
    by_id = {c.id: c for c in customers}
    out: dict[int, int] = {}
    for c in by_id.values():
        t = merged_target_id(c.name)
        if t is None:
            continue
        seen = {c.id}
        final = None
        while t in by_id and t not in seen:
            seen.add(t)
            nxt = merged_target_id(by_id[t].name)
            if nxt is None:
                final = t
                break
            t = nxt
        if final is not None and by_id[final].active:
            out[c.id] = final
    return out


def plan(db: Session) -> MergePlan:
    out = MergePlan()
    customers = db.scalars(select(Customer).where(Customer.active.is_(True))).all()

    by_name: dict[tuple[int | None, str], list[Customer]] = {}
    for c in customers:
        by_name.setdefault((c.branch_id, match_key(c.name)), []).append(c)
    families: dict[int, list[str | None]] = {}
    for cid, fam in db.execute(select(CustomerAccount.customer_id, CustomerAccount.family)):
        families.setdefault(cid, []).append(fam)

    accounts_of: dict[int, list[int]] = {}
    for cid, aid in db.execute(select(CustomerAccount.customer_id, CustomerAccount.account_id)):
        accounts_of.setdefault(cid, []).append(aid)

    for c in customers:
        parts = twin_parts(c.name)
        if parts is None:
            if _normalise(c.name).startswith(TECHNO_PREFIX):
                out.skipped.append((c.name, "«تكنو» بلا اسم بعدها"))
            continue
        base, fam = parts
        techno = _normalise(c.name).startswith(TECHNO_PREFIX)

        candidates = [k for k in by_name.get((c.branch_id, match_key(base)), []) if k.id != c.id]
        if not candidates:
            (out.techno_only if techno else out.suffix_only).append((c.id, c.name))
            continue
        if len(candidates) > 1:
            out.skipped.append((c.name, f"«{base}» متكرر {len(candidates)} مرات — يتطلب قراراً"))
            continue

        keep = candidates[0]
        if twin_parts(keep.name) is not None:
            out.skipped.append((c.name, f"«{keep.name}» نفسه باسم خط — يتطلب قراراً"))
            continue
        p_keep, p_dupe = _digits(keep.phone), _digits(c.phone)
        if p_keep and p_dupe and p_keep != p_dupe:
            out.skipped.append(
                (c.name, f"هاتف مختلف عن «{keep.name}» ({keep.phone} / {c.phone})"))
            continue
        keep_fams, dupe_fams = families.get(keep.id, []), families.get(c.id, [])
        if len(dupe_fams) > 1 or any(f not in (None, fam) for f in dupe_fams):
            fams = " / ".join(f or "-" for f in dupe_fams)
            out.skipped.append((c.name, f"للمكرر حسابات ({fams})"))
            continue
        drop = False
        if fam in keep_fams:
            busy = sum(_line_counts(db, accounts_of.get(c.id, [])).values())
            if busy:
                out.skipped.append((c.name, f"«{keep.name}» لديه حساب {fam} بالفعل"
                                            f" وحساب المكرر عليه {busy} سطر قيد"))
                continue
            drop = True
        elif fam == FAMILY_WHITE and None in keep_fams:
            out.skipped.append((c.name, f"حساب «{keep.name}» بلا نوع — يتطلب قراراً"))
            continue
        out.pairs.append(MergePair(
            base_name=base,
            keep_customer_id=keep.id, keep_name=keep.name,
            merge_customer_id=c.id, merge_name=c.name,
            same_rep=keep.rep_id == c.rep_id,
            family=fam, drop_accounts=drop,
        ))

    out.pairs.sort(key=lambda p: p.base_name)
    out.techno_only.sort(key=lambda t: t[1])
    out.suffix_only.sort(key=lambda t: t[1])
    return out


def apply(db: Session, *, dry_run: bool = True, limit: int | None = None,
          actor_user_id: int | None = None) -> dict:
    p = plan(db)
    result = p.as_dict()
    result["applied"] = False
    result["remaining"] = len(p.pairs) + (len(p.techno_only) if RENAME_TECHNO_ONLY else 0)
    if dry_run:
        return result

    if limit is not None:
        p.pairs = p.pairs[:limit]
        p.techno_only = p.techno_only[:max(0, limit - len(p.pairs))]

    accounts_by_customer: dict[int, list[CustomerAccount]] = {}
    for acc in db.scalars(select(CustomerAccount)).all():
        accounts_by_customer.setdefault(acc.customer_id, []).append(acc)

    wanted = {pid for pair in p.pairs for pid in (pair.keep_customer_id, pair.merge_customer_id)}
    wanted.update(cid for cid, _ in p.techno_only)
    customers = {c.id: c for c in db.scalars(
        select(Customer).where(Customer.id.in_(wanted)))} if wanted else {}

    account_changes: list[dict] = []
    customer_changes: list[dict] = []
    moved: dict[int, int] = {}
    moved_family: dict[int, str] = {}
    dropped: list[CustomerAccount] = []

    for pair in p.pairs:
        keep = customers.get(pair.keep_customer_id)
        dupe = customers.get(pair.merge_customer_id)
        if keep is None or dupe is None:
            p.skipped.append((pair.merge_name, "اختفى العميل بين التخطيط والتنفيذ"))
            continue

        if pair.drop_accounts:
            dupe_accs = accounts_by_customer.get(dupe.id, [])
            if sum(_line_counts(db, [a.account_id for a in dupe_accs]).values()):
                p.skipped.append((pair.merge_name, "حساب المكرر صار عليه قيود"))
                continue
            dropped.extend(dupe_accs)
        else:
            other = FAMILY_WHITE if pair.family == FAMILY_POLY else FAMILY_POLY
            for acc in accounts_by_customer.get(keep.id, []):
                if acc.family is None:
                    account_changes.append({"id": acc.id, "customer_id": keep.id,
                                            "family": other})
            for acc in accounts_by_customer.get(dupe.id, []):
                account_changes.append({"id": acc.id, "customer_id": keep.id,
                                        "family": pair.family})

        customer_changes.append({"id": dupe.id, "active": False,
                                 "name": f"{dupe.name} {MERGED_MARK}{keep.id})"})
        moved[dupe.id] = keep.id
        moved_family[dupe.id] = pair.family

    renamed = 0
    if RENAME_TECHNO_ONLY:
        for cid, name in p.techno_only:
            c = customers.get(cid)
            if c is None:
                continue
            customer_changes.append({"id": c.id, "active": c.active,
                                     "name": _normalise(name[len(TECHNO_PREFIX):])})
            for acc in accounts_by_customer.get(c.id, []):
                if acc.family is None:
                    account_changes.append({"id": acc.id, "customer_id": c.id,
                                            "family": FAMILY_POLY})
            renamed += 1

    if dropped:
        from src.models.ledger import Account
        db.execute(update(Account).where(Account.id.in_([a.account_id for a in dropped]))
                   .values(active=False))
        for acc in dropped:
            db.delete(acc)
        db.flush()
    if account_changes:
        db.execute(update(CustomerAccount), account_changes)
        from src.models.ledger import Account

        names = {c["id"]: c for c in account_changes}
        for acc in db.scalars(select(CustomerAccount).where(
                CustomerAccount.id.in_(list(names)))):
            keep = customers.get(names[acc.id]["customer_id"])
            account = db.get(Account, acc.account_id)
            if keep is not None and account is not None:
                account.name = f"{_normalise(keep.name)} {names[acc.id]['family']}"[:160]
        db.flush()
    if customer_changes:
        db.execute(update(Customer), customer_changes)
    for dupe_id, keep_id in moved.items():
        db.execute(text(
            "UPDATE customer k SET phone = COALESCE(NULLIF(k.phone, ''), d.phone), "
            "address = COALESCE(NULLIF(k.address, ''), d.address) "
            "FROM customer d WHERE k.id = :keep AND d.id = :dupe"),
            {"keep": keep_id, "dupe": dupe_id})
    families_tagged: dict[str, int] = {}
    for fam in {f for f in moved_family.values()}:
        for k, n in tag_untagged_family(
                db, [d for d, f in moved_family.items() if f == fam], fam).items():
            families_tagged[k] = families_tagged.get(k, 0) + n
    documents_moved = _move_documents(db, moved)
    for pair in p.pairs:
        if pair.merge_customer_id in moved:
            _audit(db, actor_user_id, pair.merge_customer_id, pair.keep_customer_id,
                   pair.merge_name, pair.keep_name,
                   kind="pair-empty" if pair.drop_accounts else "pair")

    db.expire_all()
    done = p.as_dict()
    done["applied"] = True
    done["remaining"] = max(0, result["remaining"] - len(p.pairs) - renamed)
    done["merged_now"] = len(moved) + renamed
    done["accounts_closed"] = [a.account_id for a in dropped]
    done["documents_moved"] = documents_moved
    done["families_tagged"] = families_tagged
    return done


CUSTOMER_REFS: tuple[tuple[str, str, str], ...] = (
    ("sales_invoice", "customer_id", ""),
    ("sales_return", "customer_id", ""),
    ("voucher", "customer_id", ""),
    ("cheque", "customer_id", ""),
    ("trade_order", "customer_id", ""),
    ("reservation", "customer_id", ""),
    ("inspection", "customer_id", ""),
    ("inspection", "merchant_customer_id", ""),
    ("coupon", "customer_id", ""),
    ("coupon_issue", "customer_id", ""),
    ("coupon_receipt", "customer_id", ""),
    ("coupon_redemption", "customer_id", ""),
    ("point_record", "customer_id", ""),
    ("point_conversion", "customer_id", ""),
    ("customer_external_ref", "customer_id", ""),
    ("contact_phone", "owner_id", "owner_type = 'customer'"),
    ("ledger_line", "partner_id", "partner_kind = 'customer'"),
    ("ledger_entry", "partner_id", "partner_kind = 'customer' AND inalterable_hash IS NULL"),
)
DOCUMENT_TABLES = sorted({t for t, c, _ in CUSTOMER_REFS if c == "customer_id"})


def _existing_refs(db: Session) -> list[tuple[str, str, str]]:
    insp = sa_inspect(db.get_bind())
    tables = set(insp.get_table_names())
    cols: dict[str, set[str]] = {}
    out = []
    for t, c, extra in CUSTOMER_REFS:
        if t not in tables:
            continue
        if t not in cols:
            cols[t] = {x["name"] for x in insp.get_columns(t)}
        if c in cols[t]:
            out.append((t, c, extra))
    return out


def count_refs(db: Session, customer_ids) -> dict[int, dict[str, int]]:
    ids = [int(i) for i in customer_ids]
    out: dict[int, dict[str, int]] = {i: {} for i in ids}
    if not ids:
        return out
    for t, c, extra in _existing_refs(db):
        where = f"{c} = ANY(:ids)" + (f" AND {extra}" if extra else "")
        for cid, n in db.execute(text(
                f"SELECT {c}, count(*) FROM {t} WHERE {where} GROUP BY {c}"), {"ids": ids}):
            out[int(cid)][f"{t}.{c}"] = int(n)
    return out


def tag_untagged_family(db: Session, customer_ids, family: str) -> dict[str, int]:
    ids = [int(i) for i in customer_ids]
    out: dict[str, int] = {}
    if not ids:
        return out
    for t in ("sales_invoice", "sales_return"):
        n = db.execute(text(
            f"UPDATE {t} SET family = :f WHERE customer_id = ANY(:ids) AND family IS NULL"),
            {"f": family, "ids": ids}).rowcount or 0
        if n:
            out[t] = n
    return out


def _move_documents(db: Session, moved: dict[int, int]) -> dict[str, int]:
    if not moved:
        return {}
    out: dict[str, int] = {}
    for t, c, extra in _existing_refs(db):
        n = 0
        for dupe_id, keep_id in moved.items():
            res = db.execute(text(
                f"UPDATE {t} SET {c} = :keep WHERE {c} = :dupe"
                + (f" AND {extra}" if extra else "")
            ), {"keep": keep_id, "dupe": dupe_id})
            n += res.rowcount or 0
        if n:
            out[f"{t}.{c}"] = n
    return out


def _audit(db: Session, actor_user_id: int | None, dupe_id: int, keep_id: int,
           dupe_name: str, keep_name: str, *, kind: str) -> None:
    from src.services import audit_service

    audit_service.record(
        db, action="customer.merge", actor_user_id=actor_user_id,
        entity_type="customer", entity_id=dupe_id,
        before={"id": dupe_id, "name": dupe_name},
        after={"merged_into": keep_id, "keep_name": keep_name, "kind": kind})


@dataclass
class Leftover:
    dupe_id: int
    dupe_name: str
    keep_id: int | None
    keep_name: str | None
    refs: dict[str, int]
    accounts: int
    problem: str | None = None


def plan_leftovers(db: Session) -> list[Leftover]:
    customers = db.scalars(select(Customer)).all()
    by_id = {c.id: c for c in customers}
    targets = final_targets(customers)
    merged = [c for c in customers if MERGED_MARK in (c.name or "")]
    refs = count_refs(db, [c.id for c in merged])
    accs: dict[int, int] = {}
    for (cid,) in db.execute(select(CustomerAccount.customer_id).where(
            CustomerAccount.customer_id.in_([c.id for c in merged] or [0]))):
        accs[cid] = accs.get(cid, 0) + 1
    out: list[Leftover] = []
    for c in merged:
        r = {k: v for k, v in refs.get(c.id, {}).items() if v}
        if not r and not accs.get(c.id) and not c.active:
            continue
        t = targets.get(c.id)
        keep = by_id.get(t) if t else None
        problem = None
        if keep is None:
            problem = f"الهدف #{merged_target_id(c.name)} غير موجود أو غير نشط أو السلسلة مقفلة"
        elif keep.branch_id != c.branch_id:
            problem = "الهدف في فرع آخر"
        elif accs.get(c.id):
            problem = f"ما زال له {accs[c.id]} حساب ذمم — يتطلب دمجاً فعلياً"
        elif c.active:
            problem = "مُعلَّم مدموجاً لكنه ما زال نشطاً"
        out.append(Leftover(c.id, c.name, keep.id if keep else None,
                            keep.name if keep else None, r, accs.get(c.id, 0), problem))
    out.sort(key=lambda x: x.dupe_id)
    return out


def apply_leftovers(db: Session, *, actor_user_id: int | None = None,
                    dry_run: bool = True) -> dict:
    items = plan_leftovers(db)
    ok = [x for x in items if x.problem is None and x.keep_id is not None]
    result: dict = {"leftovers": len(ok),
                    "problems": [(x.dupe_id, x.dupe_name, x.problem) for x in items if x.problem]}
    if dry_run or not ok:
        result["applied"] = False
        return result
    moved = {x.dupe_id: x.keep_id for x in ok}
    poly = [x.dupe_id for x in ok if _normalise(x.dupe_name).startswith(TECHNO_PREFIX)]
    result["families_tagged"] = tag_untagged_family(db, poly, FAMILY_POLY)
    result["moved"] = _move_documents(db, moved)
    for x in ok:
        _audit(db, actor_user_id, x.dupe_id, x.keep_id, x.dupe_name, x.keep_name or "",
               kind="leftover")
    db.expire_all()
    result["applied"] = True
    return result


def receivable_account(db: Session, customer_id: int, family: str | None = None):
    rows = db.scalars(select(CustomerAccount).where(
        CustomerAccount.customer_id == customer_id)).all()
    if not rows:
        return None
    if family is not None:
        for a in rows:
            if a.family == family:
                return a
        if len(rows) == 1:
            return rows[0]
        raise MergeError(f"ليس للعميل حساب لـ«{family}»")
    if len(rows) == 1:
        return rows[0]
    for a in rows:
        if a.family is None:
            return a
    names = " / ".join(a.family or "-" for a in rows)
    raise MergeError(f"للعميل أكثر من حساب ({names}) — يجب تحديد النوع")
