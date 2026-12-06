from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from src.core.money import to_money
from src.lib import item_points
from src.models.customer import Customer
from src.models.customer_bonus import CustomerBonusPlan
from src.services import settlement_discount_service as discounts

POLY = "بولي"
WHITE = "أبيض"
FAMILIES = (POLY, WHITE)
ZERO = Decimal("0.00")

_DAY_SI = "coalesce(si.invoice_date, cast(si.created_at as date))"
_DAY_SR = "coalesce(sr.return_date, cast(sr.created_at as date))"
_FAM_SR = "coalesce(sr.family, si.family)"
WHITE_BONUS_CATEGORIES = ("تكنو وايت 110", "تكنو وايت 114", "تكنو جوان")
_WCATS = "(" + ", ".join(f"'{c}'" for c in WHITE_BONUS_CATEGORIES) + ")"


def _base(table: str, key: str, alias: str, amount: str, family: str) -> str:
    share = (f"coalesce((select sum(case when i.category in {_WCATS} then l.line_total else 0 end)"
             f" / nullif(sum(l.line_total), 0) from {table} l join item i on i.id = l.item_id"
             f" where l.{key} = {alias}.id), 1)")
    return f"(case when {family} = :white then {amount} * {share} else {amount} end)"


_NET_SI = _base("sales_invoice_line", "invoice_id", "si", "si.net", "si.family")
_NET_SR = _base("sales_return_line", "return_id", "sr", "sr.value", _FAM_SR)


class BonusError(Exception):
    pass


def _ids_filter(alias: str, ids: list[int] | None) -> str:
    return f" and {alias}.customer_id in :ids" if ids is not None else ""


def _bind(sql: str, ids: list[int] | None):
    stmt = text(sql)
    if ids is not None:
        stmt = stmt.bindparams(bindparam("ids", expanding=True))
    return stmt


def _params(ids: list[int] | None) -> dict:
    out = {"poly": POLY, "white": WHITE}
    if ids is not None:
        out["ids"] = ids or [0]
    return out


def _sums(db: Session, ids: list[int] | None) -> dict[tuple[int, str], dict[str, Decimal]]:
    out: dict[tuple[int, str], dict[str, Decimal]] = {}

    def add(cid, fam, key, val):
        slot = out.setdefault((cid, fam), {"sales": ZERO, "paid": ZERO})
        slot[key] += to_money(val or 0)

    sales = _bind(f"""
        select p.customer_id, si.family, sum({_NET_SI})
        from customer_bonus_plan p
        join sales_invoice si on si.customer_id = p.customer_id
        where si.family in (:poly, :white) and coalesce(si.is_bonus, false) = false
          and {_DAY_SI} >= p.start_date{_ids_filter('p', ids)}
        group by p.customer_id, si.family""", ids)
    for cid, fam, amt in db.execute(sales, _params(ids)):
        add(cid, fam, "sales", amt)

    returns = _bind(f"""
        select p.customer_id, {_FAM_SR}, sum({_NET_SR})
        from sales_return sr
        left join sales_invoice si on si.id = sr.sales_invoice_id
        join customer_bonus_plan p on p.customer_id = coalesce(sr.customer_id, si.customer_id)
        where sr.reversed_at is null and {_FAM_SR} in (:poly, :white)
          and {_DAY_SR} >= p.start_date{_ids_filter('p', ids)}
        group by p.customer_id, {_FAM_SR}""", ids)
    for cid, fam, amt in db.execute(returns, _params(ids)):
        add(cid, fam, "sales", -to_money(amt or 0))

    paid = _bind(f"""
        select sd.customer_id, sd.bonus_family, sum(sd.amount)
        from settlement_discount sd
        join customer_bonus_plan p on p.customer_id = sd.customer_id
        where sd.kind = 'allowed' and sd.bonus_family in (:poly, :white){_ids_filter('p', ids)}
        group by sd.customer_id, sd.bonus_family""", ids)
    for cid, fam, amt in db.execute(paid, _params(ids)):
        add(cid, fam, "paid", amt)
    for cid, _, _, _, _, fam, amt in _unsplit(db, ids):
        add(cid, fam, "sales", amt)
    return out


_LINE_FAMILY = {item_points.PPR: POLY, item_points.PPR_INS: POLY, item_points.DRAIN: WHITE}


def _unsplit(db: Session, ids: list[int] | None) -> list[tuple]:
    out: list[tuple] = []
    flt = " and p.customer_id in :ids" if ids is not None else ""
    queries = (
        ("sale", 1, f"""
            select p.customer_id, si.id, si.document_number, {_DAY_SI}, si.net,
                   i.category, l.line_total
            from sales_invoice si
            join customer_bonus_plan p on p.customer_id = si.customer_id
            join sales_invoice_line l on l.invoice_id = si.id
            join item i on i.id = l.item_id
            where si.family is null and coalesce(si.is_bonus, false) = false
              and {_DAY_SI} >= p.start_date{flt}"""),
        ("return", -1, f"""
            select p.customer_id, sr.id, sr.document_number, {_DAY_SR}, sr.value,
                   i.category, l.line_total
            from sales_return sr
            left join sales_invoice si on si.id = sr.sales_invoice_id
            join customer_bonus_plan p on p.customer_id = coalesce(sr.customer_id, si.customer_id)
            join sales_return_line l on l.return_id = sr.id
            join item i on i.id = l.item_id
            where sr.reversed_at is null and {_FAM_SR} is null
              and {_DAY_SR} >= p.start_date{flt}"""),
    )
    for kind, sign, sql in queries:
        docs: dict[int, dict] = {}
        for cid, doc_id, number, day, net, category, line_total in db.execute(
                _bind(sql, ids), _params(ids)):
            d = docs.setdefault(doc_id, {"cid": cid, "number": number, "day": day,
                                         "net": to_money(net or 0), "all": ZERO, "fam": {}})
            amount = to_money(line_total or 0)
            fam = _LINE_FAMILY.get(item_points.family_of(category))
            if fam:
                d["all"] += amount
                if fam != WHITE or category in WHITE_BONUS_CATEGORIES:
                    d["fam"][fam] = d["fam"].get(fam, ZERO) + amount
        for doc_id, d in docs.items():
            for fam, amount in d["fam"].items():
                share = to_money(amount * d["net"] / d["all"]) if d["all"] else ZERO
                if share:
                    out.append((d["cid"], kind, doc_id, d["number"], d["day"], fam,
                                sign * share))
    return out


def _pct(plan: CustomerBonusPlan, family: str) -> Decimal:
    return Decimal(str((plan.poly_pct if family == POLY else plan.white_pct) or 0))


def _opening(plan: CustomerBonusPlan, family: str) -> Decimal:
    return to_money((plan.opening_poly_paid if family == POLY else plan.opening_white_paid) or 0)


def _bonus(amount: Decimal, pct: Decimal) -> Decimal:
    return to_money(amount * pct / Decimal(100))


def _row(plan: CustomerBonusPlan, customer: Customer, rep: str | None,
         sums: dict) -> dict:
    row = {
        "customer_id": customer.id, "customer_code": customer.code,
        "customer_name": customer.name, "rep_name": rep,
        "phone": customer.phone, "address": customer.address,
        "start_date": str(plan.start_date), "active": plan.active, "notes": plan.notes,
        "poly_pct": str(plan.poly_pct), "white_pct": str(plan.white_pct),
        "poly_parts": (plan.poly_parts.split(",") if plan.poly_parts else [str(plan.poly_pct)]),
        "opening_poly_paid": str(to_money(plan.opening_poly_paid or 0)),
        "opening_white_paid": str(to_money(plan.opening_white_paid or 0)),
    }
    total_due = ZERO
    for fam, key in ((POLY, "poly"), (WHITE, "white")):
        s = sums.get((customer.id, fam), {"sales": ZERO, "paid": ZERO})
        bonus = _bonus(s["sales"], _pct(plan, fam))
        paid = s["paid"] + _opening(plan, fam)
        due = bonus - paid
        total_due += due
        row.update({f"{key}_sales": str(s["sales"]), f"{key}_bonus": str(bonus),
                    f"{key}_paid": str(paid), f"{key}_due": str(due)})
    row["total_sales"] = str(to_money(Decimal(row["poly_sales"]) + Decimal(row["white_sales"])))
    row["total_due"] = str(total_due)
    return row


def _plans(db: Session, branch_id: int | None, customer_id: int | None = None):
    sql = """
        select p.id, c.id, u.full_name
        from customer_bonus_plan p
        join customer c on c.id = p.customer_id
        left join "user" u on u.id = c.rep_id
        where 1 = 1"""
    params: dict = {}
    if branch_id is not None:
        sql += " and c.branch_id = :branch"
        params["branch"] = branch_id
    if customer_id is not None:
        sql += " and c.id = :cid"
        params["cid"] = customer_id
    rows = db.execute(text(sql), params).all()
    plans = {p.id: p for p in db.query(CustomerBonusPlan).filter(
        CustomerBonusPlan.id.in_([r[0] for r in rows] or [0]))}
    customers = {c.id: c for c in db.query(Customer).filter(
        Customer.id.in_([r[1] for r in rows] or [0]))}
    return [(plans[pid], customers[cid], rep) for pid, cid, rep in rows]


def summary(db: Session, *, branch_id: int | None) -> dict:
    found = _plans(db, branch_id)
    sums = _sums(db, [c.id for _, c, _ in found] if branch_id is not None else None)
    rows = [_row(p, c, rep, sums) for p, c, rep in found]
    rows.sort(key=lambda r: (not r["active"], -Decimal(r["total_due"])))
    return {"rows": rows}


def _lines(db: Session, plan: CustomerBonusPlan) -> list[dict]:
    params = {"cid": plan.customer_id, "start": plan.start_date, "poly": POLY, "white": WHITE}
    out: list[dict] = []
    for fam, label, opening in ((POLY, "بولي", _opening(plan, POLY)),
                                (WHITE, "أبيض", _opening(plan, WHITE))):
        if opening:
            out.append({"date": str(plan.start_date), "kind": "opening", "doc_id": None,
                        "number": None, "family": fam, "sales": "0.00", "bonus": "0.00",
                        "paid": str(opening), "notes": f"مدفوع سابق {label}"})
    for doc_id, number, day, fam, amt in db.execute(text(f"""
            select si.id, si.document_number, {_DAY_SI}, si.family, {_NET_SI}
            from sales_invoice si
            where si.customer_id = :cid and si.family in (:poly, :white)
              and coalesce(si.is_bonus, false) = false and {_DAY_SI} >= :start"""), params):
        amount = to_money(amt or 0)
        out.append({"date": str(day), "kind": "sale", "doc_id": doc_id, "number": number,
                    "family": fam, "sales": str(amount),
                    "bonus": str(_bonus(amount, _pct(plan, fam))), "paid": "0.00", "notes": None})
    for doc_id, number, day, fam, amt in db.execute(text(f"""
            select sr.id, sr.document_number, {_DAY_SR}, {_FAM_SR}, {_NET_SR}
            from sales_return sr left join sales_invoice si on si.id = sr.sales_invoice_id
            where coalesce(sr.customer_id, si.customer_id) = :cid and sr.reversed_at is null
              and {_FAM_SR} in (:poly, :white) and {_DAY_SR} >= :start"""), params):
        amount = -to_money(amt or 0)
        out.append({"date": str(day), "kind": "return", "doc_id": doc_id, "number": number,
                    "family": fam, "sales": str(amount),
                    "bonus": str(_bonus(amount, _pct(plan, fam))), "paid": "0.00", "notes": None})
    for doc_id, number, day, fam, amt, notes, acc in db.execute(text("""
            select sd.id, sd.document_number, sd.discount_date, sd.bonus_family, sd.amount,
                   sd.notes, a.name
            from settlement_discount sd left join account a on a.id = sd.discount_account_id
            where sd.customer_id = :cid and sd.kind = 'allowed'
              and sd.bonus_family in (:poly, :white)"""), params):
        out.append({"date": str(day), "kind": "payout", "doc_id": doc_id, "number": number,
                    "family": fam, "sales": "0.00", "bonus": "0.00",
                    "paid": str(to_money(amt or 0)), "notes": notes or acc})
    for _, kind, doc_id, number, day, fam, amount in _unsplit(db, [plan.customer_id]):
        if day < plan.start_date:
            continue
        out.append({"date": str(day), "kind": kind, "doc_id": doc_id, "number": number,
                    "family": fam, "sales": str(amount),
                    "bonus": str(_bonus(amount, _pct(plan, fam))), "paid": "0.00",
                    "notes": None})
    order = {"opening": 0, "sale": 1, "return": 2, "payout": 3}
    out.sort(key=lambda r: (r["date"], order[r["kind"]], r["number"] or ""))
    running = ZERO
    for r in out:
        running += Decimal(r["bonus"]) - Decimal(r["paid"])
        r["due"] = str(running)
    return out


def statement(db: Session, *, customer_id: int, branch_id: int | None) -> dict:
    found = _plans(db, branch_id, customer_id)
    if not found:
        raise BonusError("العميل ليس له بونص مسجّل.")
    plan, customer, rep = found[0]
    sums = _sums(db, [customer.id])
    return {"plan": _row(plan, customer, rep, sums), "lines": _lines(db, plan)}


def save_plan(db: Session, *, customer_id: int, poly_pct, white_pct, start_date: date,
              opening_poly_paid, opening_white_paid, notes: str | None,
              active: bool, poly_parts: list | None = None) -> CustomerBonusPlan:
    parts = [Decimal(str(v)) for v in (poly_parts or []) if v is not None and Decimal(str(v)) > 0]
    if parts:
        poly_pct = sum(parts, Decimal("0"))
    if db.get(Customer, customer_id) is None:
        raise BonusError("العميل غير موجود.")
    for v in (poly_pct, white_pct):
        if v is None or not (0 <= Decimal(str(v)) <= 100):
            raise BonusError("النسبة يجب أن تكون بين صفر و١٠٠.")
    plan = db.query(CustomerBonusPlan).filter_by(customer_id=customer_id).one_or_none()
    if plan is None:
        plan = CustomerBonusPlan(customer_id=customer_id, booked_from=date.today())
        db.add(plan)
    plan.poly_pct = Decimal(str(poly_pct))
    plan.white_pct = Decimal(str(white_pct))
    plan.poly_parts = ",".join(f"{v.normalize():f}" for v in parts) if len(parts) > 1 else None
    plan.start_date = start_date
    plan.opening_poly_paid = to_money(opening_poly_paid or 0)
    plan.opening_white_paid = to_money(opening_white_paid or 0)
    plan.notes = (notes or "").strip() or None
    plan.active = bool(active)
    db.flush()
    return plan


def _year(name: str) -> int:
    m = re.search(r"(\d{4})", name or "")
    return int(m.group(1)) if m else 0


def payout_accounts(db: Session, *, customer_id: int, family: str) -> dict:
    _, _, branch_id = discounts.party_branch(db, "allowed", customer_id, None, family)
    options = discounts.discount_accounts(db, "allowed", branch_id)
    word = "وايت" if family == WHITE else "تكنو"
    matched = [a for a in options if "بونص" in (a.name or "") and word in (a.name or "")]
    matched.sort(key=lambda a: (_year(a.name) != 0, -_year(a.name)))
    default = matched[0] if matched else discounts.default_account(
        db, "allowed", branch_id, None)
    return {"accounts": [{"id": a.id, "name": a.name, "code": a.code} for a in options],
            "default_id": default.id if default is not None else None}


BOOK_HEAD_NAME = "بونص مستحق للعملاء"


def _book_head(db: Session, branch_id: int | None):
    from sqlalchemy import select

    from src.models.ledger import Account, AccountNature, AccountType, Direction
    from src.services.payroll_service import _creditors_head

    head = _creditors_head(db, branch_id)
    if head is None:
        raise BonusError("لا يوجد حساب «دائنون متنوعون» في فرع العميل.")
    code = f"{head.code}-BON"
    acc = db.scalar(select(Account).where(Account.code == code))
    if acc is None:
        acc = Account(account_type=AccountType.user_defined, normal_side=Direction.credit,
                      code=code, name=BOOK_HEAD_NAME, nature=AccountNature.liability,
                      is_postable=False, is_system=True, parent_id=head.id,
                      branch_id=head.branch_id)
        db.add(acc)
        db.flush()
    return acc


def book_account(db: Session, customer: Customer, branch_id: int | None):
    from sqlalchemy import select

    from src.models.ledger import Account, AccountNature, AccountType, Direction

    head = _book_head(db, branch_id)
    code = f"{head.code}-{customer.id}"
    acc = db.scalar(select(Account).where(Account.code == code))
    if acc is None:
        acc = Account(account_type=AccountType.user_defined, normal_side=Direction.credit,
                      code=code, name=f"بونص مستحق — {customer.name}",
                      nature=AccountNature.liability, is_postable=True, is_system=True,
                      parent_id=head.id, branch_id=head.branch_id)
        db.add(acc)
        db.flush()
    return acc


def _plan_of(db: Session, customer_id: int | None) -> CustomerBonusPlan | None:
    if not customer_id:
        return None
    return db.query(CustomerBonusPlan).filter_by(customer_id=customer_id).one_or_none()


def booking_lines(db: Session, *, customer_id: int | None, family: str | None, amount,
                  day: date | None, origin_day: date | None = None,
                  reverse: bool = False, document: str | None = None,
                  lines: list | None = None) -> list:
    from src.models.ledger import Direction
    from src.services.ledger_service import LineInput

    plan = _plan_of(db, customer_id)
    if plan is None or not plan.active or plan.booked_from is None or family not in FAMILIES:
        return []
    start = max(plan.start_date, plan.booked_from)
    if (origin_day or day) is None or (origin_day or day) < start:
        return []
    base = to_money(amount or 0)
    if family == WHITE and lines:
        from src.models.catalog import Item

        total = sum((to_money(t or 0) for _, t in lines), ZERO)
        cats = {i.id: i.category for i in db.query(Item).filter(
            Item.id.in_({item_id for item_id, _ in lines})).all()}
        eligible = sum((to_money(t or 0) for item_id, t in lines
                        if cats.get(item_id) in WHITE_BONUS_CATEGORIES), ZERO)
        base = to_money(base * eligible / total) if total else base
    value = _bonus(base, _pct(plan, family))
    if value <= ZERO:
        return []
    customer = db.get(Customer, customer_id)
    options = payout_accounts(db, customer_id=customer_id, family=family)
    if not options.get("default_id"):
        raise BonusError("لا يوجد حساب بونص لهذا الخط في فرع العميل.")
    _, _, branch_id = discounts.party_branch(db, "allowed", customer_id, None, family)
    owed = book_account(db, customer, branch_id)
    label = f"بونص {family} {document or ''}".strip()
    expense_side, owed_side = ((Direction.credit, Direction.debit) if reverse
                               else (Direction.debit, Direction.credit))
    return [LineInput(options["default_id"], expense_side, value, statement=label),
            LineInput(owed.id, owed_side, value, statement=label)]


def payout_lines(db: Session, *, customer_id: int, family: str, amount, day: date | None,
                 expense_id: int, branch_id: int | None, exclude_doc_id: int | None,
                 statement: str) -> list:
    from sqlalchemy import case, func, select

    from src.models.ledger import Direction, LedgerLine
    from src.services.ledger_service import LineInput

    value = to_money(amount or 0)
    plan = _plan_of(db, customer_id)
    if plan is None or plan.booked_from is None or day is None:
        return [LineInput(expense_id, Direction.debit, value, statement=statement)]
    due = ZERO
    for ln in _lines(db, plan):
        if ln["kind"] == "payout" and ln["doc_id"] == exclude_doc_id:
            continue
        due += Decimal(ln["bonus"]) - Decimal(ln["paid"])
    owed = book_account(db, db.get(Customer, customer_id), branch_id)
    held = to_money(db.scalar(select(func.coalesce(func.sum(case(
        (LedgerLine.direction == Direction.credit, LedgerLine.amount),
        else_=-LedgerLine.amount)), 0)).where(LedgerLine.account_id == owed.id)) or 0)
    expense = min(value, max(ZERO, to_money(due - held)))
    lines = []
    if expense > ZERO:
        lines.append(LineInput(expense_id, Direction.debit, expense, statement=statement))
    if value - expense > ZERO:
        lines.append(LineInput(owed.id, Direction.debit, value - expense, statement=statement))
    return lines
