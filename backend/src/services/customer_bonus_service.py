from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from src.core.money import to_money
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
        select p.customer_id, si.family, sum(si.net)
        from customer_bonus_plan p
        join sales_invoice si on si.customer_id = p.customer_id
        where si.family in (:poly, :white) and coalesce(si.is_bonus, false) = false
          and {_DAY_SI} >= p.start_date{_ids_filter('p', ids)}
        group by p.customer_id, si.family""", ids)
    for cid, fam, amt in db.execute(sales, _params(ids)):
        add(cid, fam, "sales", amt)

    returns = _bind(f"""
        select p.customer_id, {_FAM_SR}, sum(sr.value)
        from customer_bonus_plan p
        join sales_return sr on sr.customer_id = p.customer_id
        left join sales_invoice si on si.id = sr.sales_invoice_id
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
        "start_date": str(plan.start_date), "active": plan.active, "notes": plan.notes,
        "poly_pct": str(plan.poly_pct), "white_pct": str(plan.white_pct),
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
            select si.id, si.document_number, {_DAY_SI}, si.family, si.net
            from sales_invoice si
            where si.customer_id = :cid and si.family in (:poly, :white)
              and coalesce(si.is_bonus, false) = false and {_DAY_SI} >= :start"""), params):
        amount = to_money(amt or 0)
        out.append({"date": str(day), "kind": "sale", "doc_id": doc_id, "number": number,
                    "family": fam, "sales": str(amount),
                    "bonus": str(_bonus(amount, _pct(plan, fam))), "paid": "0.00", "notes": None})
    for doc_id, number, day, fam, amt in db.execute(text(f"""
            select sr.id, sr.document_number, {_DAY_SR}, {_FAM_SR}, sr.value
            from sales_return sr left join sales_invoice si on si.id = sr.sales_invoice_id
            where sr.customer_id = :cid and sr.reversed_at is null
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
              active: bool) -> CustomerBonusPlan:
    if db.get(Customer, customer_id) is None:
        raise BonusError("العميل غير موجود.")
    for v in (poly_pct, white_pct):
        if v is None or not (0 <= Decimal(str(v)) <= 100):
            raise BonusError("النسبة يجب أن تكون بين صفر و١٠٠.")
    plan = db.query(CustomerBonusPlan).filter_by(customer_id=customer_id).one_or_none()
    if plan is None:
        plan = CustomerBonusPlan(customer_id=customer_id)
        db.add(plan)
    plan.poly_pct = Decimal(str(poly_pct))
    plan.white_pct = Decimal(str(white_pct))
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
