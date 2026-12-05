from __future__ import annotations

from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, and_, case, cast, func, or_, select
from sqlalchemy.orm import Session

from src.core.money import ZERO, to_money, to_qty
from src.models.customer import Customer
from src.models.employee import Employee
from src.models.hr_advance import (
    AdjustmentBasis,
    AdjustmentKind,
    AdjustmentStatus,
    PayrollAdjustment,
)
from src.models.hr_attendance import AttendanceDay, AttendanceStatus
from src.models.hr_leave import LeaveRequest, LeaveStatus, LeaveType
from src.models.hr_payroll import (
    AbsenceBasis,
    ComponentKind,
    EmployeeSalary,
    EmployeeSalaryLine,
    SalaryComponent,
)
from src.models.hr_payroll_run import (
    DetailKind,
    DetailSource,
    PayrollLine,
    PayrollLineDetail,
    PayrollRun,
    PayrollRunStatus,
)
from src.models.hr_salary import (
    CommissionBasis,
    CommissionPool,
    CommissionPoolAmount,
    EmployeeCommissionRule,
)
from src.models.ledger import Direction
from src.models.sales import SalesInvoice, SalesReturn
from src.models.voucher import Voucher, VoucherKind
from src.services import (
    advance_service,
    audit_service,
    insurance_service,
    ledger_service,
    numbering,
    payroll_service,
)
from src.services import payroll_setup_service as setup
from src.services.ledger_service import LineInput

STATUS_LABELS = {
    PayrollRunStatus.draft: "مسودة",
    PayrollRunStatus.closed: "مسودة",
    PayrollRunStatus.posted: "مرحّل",
    PayrollRunStatus.reversed: "ملغى",
}

BASIS_LABELS = {
    CommissionBasis.sales: "المبيعات",
    CommissionBasis.collections: "التحصيلات",
    CommissionBasis.pool: "تحصيل الجهات",
    CommissionBasis.care: "خدمة العملاء",
}


class SalaryError(Exception):
    pass


def _d(v) -> Decimal:
    return Decimal(str(v if v is not None else 0))


def _month_end(year: int, month: int) -> date:
    return date(year, month, monthrange(year, month)[1])


def _check_month(year: int, month: int) -> None:
    if not 1 <= int(month) <= 12 or int(year) < 2000:
        raise SalaryError("الشهر غير صحيح.")


def sales_of(db: Session, user_id: int, d1: date, d2: date) -> Decimal:
    total = ZERO
    day = func.coalesce(SalesInvoice.invoice_date, cast(SalesInvoice.created_at, Date))
    cond = or_(SalesInvoice.rep_id == user_id,
               and_(SalesInvoice.rep_id.is_(None), Customer.rep_id == user_id))
    for (net,) in db.execute(
        select(SalesInvoice.net)
        .outerjoin(Customer, Customer.id == SalesInvoice.customer_id)
        .where(or_(SalesInvoice.is_bonus.is_(None), SalesInvoice.is_bonus.is_(False)),
               day >= d1, day <= d2, cond)
    ).all():
        total += _d(net)
    rday = func.coalesce(SalesReturn.return_date, cast(SalesReturn.created_at, Date))
    rcond = or_(SalesReturn.rep_id == user_id,
                and_(SalesReturn.rep_id.is_(None), Customer.rep_id == user_id))
    for (value,) in db.execute(
        select(SalesReturn.value)
        .outerjoin(Customer, Customer.id == SalesReturn.customer_id)
        .where(SalesReturn.reversed_at.is_(None), rday >= d1, rday <= d2, rcond)
    ).all():
        total -= _d(value)
    return to_money(total)


def collections_of(db: Session, user_id: int, d1: date, d2: date) -> Decimal:
    total = ZERO
    day = func.coalesce(SalesInvoice.invoice_date, cast(SalesInvoice.created_at, Date))
    cond = or_(SalesInvoice.rep_id == user_id,
               and_(SalesInvoice.rep_id.is_(None), Customer.rep_id == user_id))
    for (cash,) in db.execute(
        select(SalesInvoice.cash_amount)
        .outerjoin(Customer, Customer.id == SalesInvoice.customer_id)
        .where(SalesInvoice.cash_amount > 0,
               or_(SalesInvoice.is_bonus.is_(None), SalesInvoice.is_bonus.is_(False)),
               day >= d1, day <= d2, cond)
    ).all():
        total += _d(cash)
    vcond = or_(
        Voucher.rep_user_id == user_id,
        and_(Voucher.rep_user_id.is_(None), Voucher.actor_user_id == user_id),
        and_(Voucher.rep_user_id.is_(None), Customer.rep_id == user_id),
    )
    for amount, reverses_id in db.execute(
        select(Voucher.amount, Voucher.reverses_id)
        .join(Customer, Customer.id == Voucher.customer_id)
        .where(Voucher.kind == VoucherKind.receipt, Voucher.voucher_date >= d1,
               Voucher.voucher_date <= d2, vcond)
    ).all():
        total += -_d(amount) if reverses_id is not None else _d(amount)
    return to_money(total)


def rules_of(db: Session, employee_id: int) -> list[EmployeeCommissionRule]:
    return db.scalars(select(EmployeeCommissionRule).where(
        EmployeeCommissionRule.employee_id == employee_id,
        EmployeeCommissionRule.active.is_(True)).order_by(EmployeeCommissionRule.id)).all()


def _pool_ids(text: str | None) -> list[int]:
    return [int(x) for x in (text or "").split(",") if x.strip().isdigit()]


def _rule_out(r: EmployeeCommissionRule, pool_names: dict | None = None) -> dict:
    ids = _pool_ids(r.pools)
    return {"id": r.id, "basis": r.basis.value, "basis_label": BASIS_LABELS[r.basis],
            "pct": str(r.pct), "white_pct": str(r.white_pct) if r.white_pct is not None else None,
            "pools": ids, "pool_names": [(pool_names or {}).get(i, "") for i in ids],
            "split": r.split or 1, "notes": r.notes,
            "inspection_rate": str(r.inspection_rate) if r.inspection_rate is not None else None,
            "plumber_rate": str(r.plumber_rate) if r.plumber_rate is not None else None,
            "all_techs": bool(r.all_techs)}


def _pool_names(db: Session, rules: list[EmployeeCommissionRule]) -> dict:
    ids = {i for r in rules for i in _pool_ids(r.pools)}
    if not ids:
        return {}
    return dict(db.execute(select(CommissionPool.id, CommissionPool.name)
                           .where(CommissionPool.id.in_(ids))).all())


def _rules_out(db: Session, employee_id: int) -> list[dict]:
    rules = rules_of(db, employee_id)
    names = _pool_names(db, rules)
    return [_rule_out(r, names) for r in rules]


POLY, WHITE = "بولي", "أبيض"


def rep_collections(db: Session, user_id: int, year: int, month: int) -> dict:
    out = {"poly": ZERO, "white": ZERO, "other": ZERO}
    for d in rep_collection_docs(db, user_id, year, month):
        out[d["bucket"]] += _d(d["amount"])
    return {k: to_money(v) for k, v in out.items()}


def rep_collection_docs(db: Session, user_id: int, year: int, month: int) -> list[dict]:
    from src.models.customer import CustomerAccount

    d1, d2 = date(year, month, 1), _month_end(year, month)
    single = (select(CustomerAccount.customer_id.label("cid"),
                     func.min(CustomerAccount.family).label("fam"))
              .where(CustomerAccount.family.is_not(None))
              .group_by(CustomerAccount.customer_id)
              .having(func.count(func.distinct(CustomerAccount.family)) == 1).subquery())
    docs: list[dict] = []

    def add(kind, number, day_, customer, fam, value):
        bucket = "poly" if fam == POLY else "white" if fam == WHITE else "other"
        docs.append({"kind": kind, "number": number, "date": str(day_) if day_ else None,
                     "customer": customer, "family": fam if bucket != "other" else None,
                     "bucket": bucket, "amount": str(to_money(_d(value)))})

    day = func.coalesce(SalesInvoice.invoice_date, cast(SalesInvoice.created_at, Date))
    for number, inv_day, customer, fam, own, cash in db.execute(
        select(SalesInvoice.document_number, day, Customer.name, SalesInvoice.family,
               single.c.fam, SalesInvoice.cash_amount)
        .outerjoin(Customer, Customer.id == SalesInvoice.customer_id)
        .outerjoin(single, single.c.cid == SalesInvoice.customer_id)
        .where(SalesInvoice.cash_amount > 0,
               or_(SalesInvoice.is_bonus.is_(None), SalesInvoice.is_bonus.is_(False)),
               day >= d1, day <= d2,
               or_(SalesInvoice.rep_id == user_id,
                   and_(SalesInvoice.rep_id.is_(None), Customer.rep_id == user_id)))
    ).all():
        add("فاتورة", number, inv_day, customer, fam or own, cash)

    staff = select(Employee.receivable_account_id).where(
        Employee.receivable_account_id.is_not(None))
    for number, v_day, customer, fam, acc_fam, own, amount, reverses_id in db.execute(
        select(Voucher.document_number, Voucher.voucher_date, Customer.name, Voucher.family,
               CustomerAccount.family, single.c.fam, Voucher.amount, Voucher.reverses_id)
        .join(Customer, Customer.id == Voucher.customer_id)
        .outerjoin(CustomerAccount, CustomerAccount.account_id == Voucher.party_account_id)
        .outerjoin(single, single.c.cid == Voucher.customer_id)
        .where(Voucher.kind == VoucherKind.receipt, Voucher.voucher_date >= d1,
               Voucher.voucher_date <= d2, Voucher.party_account_id.not_in(staff),
               or_(Voucher.rep_user_id == user_id,
                   and_(Voucher.rep_user_id.is_(None), Customer.rep_id == user_id)))
    ).all():
        add("سند قبض", number, v_day, customer, fam or acc_fam or own,
            -_d(amount) if reverses_id is not None else amount)
    docs.sort(key=lambda d: (d["date"] or "", d["number"] or ""))
    return docs


def _stored(db: Session, pool_id: int, year: int, month: int) -> CommissionPoolAmount | None:
    return db.scalar(select(CommissionPoolAmount).where(
        CommissionPoolAmount.pool_id == pool_id, CommissionPoolAmount.year == year,
        CommissionPoolAmount.month == month))


def _pool_values(db: Session, pool: CommissionPool, year: int, month: int) -> dict:
    a = _stored(db, pool.id, year, month)
    if pool.rep_user_id and not (a and a.manual):
        return rep_collections(db, pool.rep_user_id, year, month)
    return {"poly": _d(a.poly) if a else ZERO, "white": _d(a.white) if a else ZERO,
            "other": ZERO}


def _pool_amounts(db: Session, ids: list[int], year: int, month: int
                  ) -> tuple[Decimal, Decimal, Decimal]:
    poly = white = other = ZERO
    for pool in db.scalars(select(CommissionPool).where(CommissionPool.id.in_(ids or [-1]))).all():
        v = _pool_values(db, pool, year, month)
        poly += v["poly"]
        white += v["white"]
        other += v["other"]
    return poly, white, other


def _pool_label(r: EmployeeCommissionRule, names: dict) -> str:
    white = _d(r.white_pct) if r.white_pct is not None else _d(r.pct)
    rate = (f"{_d(r.pct).normalize()}٪" if white == _d(r.pct)
            else f"{_d(r.pct).normalize()}٪ بولي و{white.normalize()}٪ أبيض")
    where = "، ".join(names.get(i, "") for i in _pool_ids(r.pools))
    tail = f" ÷ {r.split}" if (r.split or 1) > 1 else ""
    return f"عمولة {rate} من تحصيل {where}{tail}"


def _plumber_key(phone, name) -> str | None:
    p = "".join(ch for ch in (phone or "") if ch.isdigit())[-10:]
    if p:
        return f"p:{p}"
    n = " ".join((name or "").split())
    return f"n:{n}" if n else None


def care_stats(db: Session, user_ids, d1: date, d2: date) -> dict[int, dict]:
    from src.models.coupon_receipt import CouponReceipt, receipt_counted
    from src.models.inspection import Inspection, InspectionStatus, VisitKind

    users = {u for u in user_ids if u}
    out: dict[int, dict] = {u: {"inspections": 0, "plumbers": set()} for u in users}
    if not users:
        return out
    cday = func.coalesce(CouponReceipt.received_date, cast(CouponReceipt.created_at, Date))
    for uid, notes, cust_id, name, phone, ctype in db.execute(
        select(CouponReceipt.rep_user_id, CouponReceipt.notes, Customer.id, Customer.name,
               Customer.phone, Customer.customer_type)
        .outerjoin(Customer, Customer.id == CouponReceipt.customer_id)
        .where(CouponReceipt.rep_user_id.in_(users), receipt_counted(),
               cday >= d1, cday <= d2)
    ).all():
        key = None
        if cust_id is not None and (ctype or "") == "plumber":
            key = _plumber_key(phone, name)
        elif cust_id is None and notes and "الفني:" in notes:
            key = _plumber_key(None, notes.split("الفني:", 1)[1].split("\n")[0])
        if key:
            out[uid]["plumbers"].add(key)
    for uid, name, phone in db.execute(
        select(Inspection.rep_user_id, Inspection.technician_name, Inspection.technician_phone)
        .where(Inspection.rep_user_id.in_(users),
               Inspection.visit_kind == VisitKind.technician,
               Inspection.status == InspectionStatus.accepted,
               Inspection.inspection_date >= d1, Inspection.inspection_date <= d2)
    ).all():
        out[uid]["inspections"] += 1
        key = _plumber_key(phone, name)
        if key:
            out[uid]["plumbers"].add(key)
    return out


def care_counts(db: Session, employee: Employee, rule: EmployeeCommissionRule,
                d1: date, d2: date) -> tuple[int, int]:
    if not rule.all_techs:
        if employee.user_id is None:
            return 0, 0
        st = care_stats(db, [employee.user_id], d1, d2)[employee.user_id]
        return st["inspections"], len(st["plumbers"])
    team = db.scalars(select(Employee.user_id).join(
        EmployeeCommissionRule, EmployeeCommissionRule.employee_id == Employee.id).where(
        Employee.branch_id == employee.branch_id, Employee.active.is_(True),
        Employee.user_id.is_not(None), EmployeeCommissionRule.active.is_(True),
        EmployeeCommissionRule.basis == CommissionBasis.care,
        EmployeeCommissionRule.all_techs.is_(False))).all()
    users = set(team) | ({employee.user_id} if employee.user_id else set())
    stats = care_stats(db, users, d1, d2)
    return sum(s["inspections"] for s in stats.values()), 0


def collection_month(year: int, month: int) -> tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


def commission_preview(db: Session, employee: Employee, year: int, month: int) -> list[dict]:
    year, month = collection_month(year, month)
    d1, d2 = date(year, month, 1), _month_end(year, month)
    out = []
    rules = rules_of(db, employee.id)
    names = _pool_names(db, rules)
    for r in rules:
        if r.basis == CommissionBasis.pool:
            poly, white, other = _pool_amounts(db, _pool_ids(r.pools), year, month)
            wp = _d(r.white_pct) if r.white_pct is not None else _d(r.pct)
            amount = to_money((poly * _d(r.pct) + (white + other) * wp) / Decimal("100")
                              / Decimal(r.split or 1))
            out.append({**_rule_out(r, names), "base": str(to_money(poly + white + other)),
                        "poly": str(poly), "white": str(white), "other": str(other),
                        "amount": str(amount), "label": _pool_label(r, names)[:120]})
            continue
        if r.basis == CommissionBasis.care:
            insp, plumbers = care_counts(db, employee, r, d1, d2)
            irate, prate = _d(r.inspection_rate), _d(r.plumber_rate)
            amount = to_money(Decimal(insp) * irate + Decimal(plumbers) * prate)
            parts = [f"معاينات {insp} × {to_money(irate)}"] if irate else []
            if prate:
                parts.append(f"فنيون {plumbers} × {to_money(prate)}")
            out.append({**_rule_out(r), "base": str(insp), "inspections": insp,
                        "plumbers": plumbers, "amount": str(amount),
                        "label": ("خدمة العملاء: " + " + ".join(parts))[:120]})
            continue
        if employee.user_id is None:
            base = None
        elif r.basis == CommissionBasis.sales:
            base = sales_of(db, employee.user_id, d1, d2)
        else:
            base = collections_of(db, employee.user_id, d1, d2)
        amount = to_money(base * _d(r.pct) / Decimal("100")) if base is not None else ZERO
        out.append({**_rule_out(r), "base": str(base) if base is not None else None,
                    "amount": str(amount),
                    "label": f"عمولة {r.pct}٪ من {BASIS_LABELS[r.basis]}"[:120]})
    return out


def _components(db: Session, salary: EmployeeSalary | None) -> list[dict]:
    if salary is None:
        return []
    basic = _d(salary.basic)
    out = []
    for line, comp in db.execute(
        select(EmployeeSalaryLine, SalaryComponent)
        .join(SalaryComponent, SalaryComponent.id == EmployeeSalaryLine.component_id)
        .where(EmployeeSalaryLine.salary_id == salary.id)
        .order_by(SalaryComponent.sort_order, SalaryComponent.id)
    ).all():
        amount = (to_money(basic * _d(line.pct) / Decimal("100")) if line.pct is not None
                  else to_money(_d(line.amount)))
        out.append({"component_id": comp.id, "name": comp.name, "kind": comp.kind.value,
                    "amount": str(amount), "in_daily_rate": bool(comp.in_daily_rate)})
    return out


def _card_summary(db: Session, emp: Employee, day: date) -> dict:
    salary = setup.salary_on(db, emp.id, day)
    items = _components(db, salary)
    ins = insurance_service.amount_on(db, emp.id, day)
    return {
        "has_card": salary is not None,
        "effective_from": str(salary.effective_from) if salary else None,
        "basic": str(salary.basic) if salary else None,
        "earnings": str(to_money(sum((_d(i["amount"]) for i in items
                                       if i["kind"] == "earning"), ZERO))),
        "deductions": str(to_money(sum((_d(i["amount"]) for i in items
                                         if i["kind"] == "deduction"), ZERO))),
        "insurance": str(ins.amount) if ins else None,
        "rules": _rules_out(db, emp.id),
        "linked_user": emp.user_id is not None,
        "items": items,
    }


def roster(db: Session, employees: list[Employee], day: date) -> list[dict]:
    return [{
        "employee_id": e.id, "code": e.code, "name": e.name, "active": e.active,
        "branch_id": e.branch_id, "job_title_id": e.job_title_id,
        **_card_summary(db, e, day),
    } for e in employees]


def card(db: Session, employee: Employee) -> dict:
    today = date.today()
    versions = db.scalars(select(EmployeeSalary).where(
        EmployeeSalary.employee_id == employee.id)
        .order_by(EmployeeSalary.effective_from.desc())).all()
    current = setup.salary_on(db, employee.id, today) or (versions[-1] if versions else None)
    months = []
    for line, run in db.execute(
        select(PayrollLine, PayrollRun)
        .join(PayrollRun, PayrollRun.id == PayrollLine.run_id)
        .where(PayrollLine.employee_id == employee.id)
        .order_by(PayrollRun.year.desc(), PayrollRun.month.desc(), PayrollRun.reversal_seq.desc())
    ).all():
        months.append({
            "run_id": run.id, "year": run.year, "month": run.month,
            "status": run.status.value, "status_label": STATUS_LABELS[run.status],
            "gross": str(to_money(_d(line.basic) + _d(line.allowances))), "net": str(line.net),
            "insurance": str(line.insurance_employee), "paid": bool(line.paid),
        })
    from src.models.ledger import Account

    salary_accounts = db.scalars(select(Account).where(
        Account.is_salary.is_(True), Account.is_postable.is_(True), Account.active.is_(True),
        Account.branch_id == employee.branch_id).order_by(Account.code)).all()         if employee.branch_id else []
    return {
        "employee": {"id": employee.id, "code": employee.code, "name": employee.name,
                     "branch_id": employee.branch_id, "linked_user": employee.user_id is not None},
        "salary_account_id": payroll_service.salary_account_id(db, employee, employee.branch_id),
        "salary_accounts": [{"id": a.id, "name": a.name, "code": a.code}
                            for a in salary_accounts],
        "current": {
            "effective_from": str(current.effective_from) if current else None,
            "basic": str(current.basic) if current else "0",
            "items": _components(db, current),
            "notes": current.notes if current else None,
        },
        "insurance": str(getattr(insurance_service.amount_on(db, employee.id, today),
                                 "amount", "0") or "0"),
        "rules": _rules_out(db, employee.id),
        "versions": [{
            "id": v.id, "effective_from": str(v.effective_from), "basic": str(v.basic),
            "items": _components(db, v), "locked": setup.used_by_posted_run(db, v),
        } for v in versions],
        "insurance_history": insurance_service.history(db, employee.id),
        "months": months,
    }


def _component_for(db: Session, name: str, kind: ComponentKind, actor_user_id: int):
    clean = (name or "").strip()
    if not clean:
        raise SalaryError("اكتب اسم البند.")
    comp = db.scalar(select(SalaryComponent).where(SalaryComponent.name == clean))
    if comp is None:
        return setup.create_component(db, name=clean, kind=kind, actor_user_id=actor_user_id)
    if comp.kind != kind:
        raise SalaryError(f"البند «{clean}» مسجّل {'إضافة' if comp.kind == ComponentKind.earning else 'خصماً'} — غيّر الاسم.")
    if not comp.active:
        comp.active = True
    return comp


def save_card(
    db: Session, *, employee: Employee, effective_from: date, basic, items: list[dict],
    insurance, rules: list[dict], actor_user_id: int, notes: str | None = None,
    salary_account_id: int | None = None,
) -> dict:
    if salary_account_id is not None:
        from src.models.ledger import Account

        acc = db.get(Account, salary_account_id)
        if acc is None or not acc.is_salary or acc.branch_id != employee.branch_id:
            raise SalaryError("حساب المرتب غير صالح لفرع الموظف.")
        employee.salary_account_id = acc.id
    value = to_money(_d(basic))
    if value < 0:
        raise SalaryError("لا يمكن أن يكون الأساسي سالباً.")
    lines = []
    seen: set[int] = set()
    for it in items or []:
        amount = to_money(_d(it.get("amount")))
        if amount <= 0 and not (it.get("name") or "").strip():
            continue
        kind = ComponentKind.deduction if it.get("kind") == "deduction" else ComponentKind.earning
        comp = _component_for(db, it.get("name") or "", kind, actor_user_id)
        if comp.id in seen:
            raise SalaryError(f"البند «{comp.name}» مكرر.")
        seen.add(comp.id)
        lines.append({"component_id": comp.id, "amount": amount})
    try:
        setup.set_salary(db, employee_id=employee.id, effective_from=effective_from,
                         basic=value, lines=lines, notes=notes, actor_user_id=actor_user_id)
    except setup.PayrollSetupError as exc:
        raise SalaryError(str(exc)) from exc

    ins_value = to_money(_d(insurance))
    current_ins = insurance_service.amount_on(db, employee.id, effective_from)
    if current_ins is None and ins_value > 0 or (
            current_ins is not None and to_money(_d(current_ins.amount)) != ins_value):
        try:
            insurance_service.set_amount(db, employee_id=employee.id,
                                         effective_from=effective_from, amount=ins_value,
                                         actor_user_id=actor_user_id)
        except insurance_service.InsuranceError as exc:
            raise SalaryError(str(exc)) from exc

    save_rules(db, employee=employee, rules=rules, actor_user_id=actor_user_id)
    db.flush()
    return card(db, employee)


def delete_card(db: Session, *, employee: Employee, actor_user_id: int) -> None:
    from src.models.hr_payroll import EmployeeInsurance

    posted = db.scalar(
        select(func.count()).select_from(PayrollLine)
        .join(PayrollRun, PayrollRun.id == PayrollLine.run_id)
        .where(PayrollLine.employee_id == employee.id,
               PayrollRun.status == PayrollRunStatus.posted)) or 0
    if posted:
        raise SalaryError("كارت المرتب عليه مرتبات مُرحّلة، فلا يمكن حذفه. "
                          "ألغِ ترحيل تلك الشهور أولاً، أو أوقف الموظف بدلاً من الحذف.")
    versions = db.scalars(select(EmployeeSalary).where(
        EmployeeSalary.employee_id == employee.id)).all()
    insurance = db.scalars(select(EmployeeInsurance).where(
        EmployeeInsurance.employee_id == employee.id)).all()
    rules = db.scalars(select(EmployeeCommissionRule).where(
        EmployeeCommissionRule.employee_id == employee.id)).all()
    if not (versions or insurance or rules):
        raise SalaryError("لا يوجد كارت مرتب لهذا الموظف.")
    touched = set()
    for line in db.scalars(select(PayrollLine).join(PayrollRun, PayrollRun.id == PayrollLine.run_id)
                           .where(PayrollLine.employee_id == employee.id,
                                  PayrollRun.status == PayrollRunStatus.draft)).all():
        touched.add(line.run_id)
        _wipe_line(db, line)
    for run_id in touched:
        _refresh_totals(db, db.get(PayrollRun, run_id))
    if versions:
        for ln in db.scalars(select(EmployeeSalaryLine).where(
                EmployeeSalaryLine.salary_id.in_([v.id for v in versions]))).all():
            db.delete(ln)
        db.flush()
    for row in [*versions, *insurance, *rules]:
        db.delete(row)
    db.flush()
    audit_service.record(
        db, action="salary.card_delete", actor_user_id=actor_user_id,
        entity_type="employee", entity_id=employee.id,
        before={"name": employee.name, "versions": [
            {"effective_from": str(v.effective_from), "basic": str(v.basic)} for v in versions],
            "insurance": [str(i.amount) for i in insurance], "rules": len(rules),
            "draft_runs": sorted(touched)},
    )


def _rule_key(basis, pct, white, pools, split, note, care=None) -> str:
    extra = f":{care[0]}:{care[1]}:{int(care[2])}" if care else ""
    return f"{basis.value}:{pct}:{white}:{pools}:{split}:{note or ''}{extra}"


def save_rules(db: Session, *, employee: Employee, rules: list[dict], actor_user_id: int) -> None:
    wanted = []
    for r in rules or []:
        pct = _d(r.get("pct"))
        white = _d(r.get("white_pct")) if r.get("white_pct") not in (None, "") else None
        try:
            basis = CommissionBasis(r.get("basis") or "sales")
        except ValueError as exc:
            raise SalaryError("أساس العمولة غير صحيح.") from exc
        if basis == CommissionBasis.care:
            irate = to_money(_d(r.get("inspection_rate")))
            prate = to_money(_d(r.get("plumber_rate")))
            if irate < 0 or prate < 0:
                raise SalaryError("لا يمكن إدخال قيمة سالبة.")
            if irate <= 0 and prate <= 0:
                continue
            wanted.append((basis, ZERO, None, None, 1,
                           (r.get("notes") or "").strip()[:200] or None,
                           (irate, prate, bool(r.get("all_techs")))))
            continue
        if pct <= 0 and not white:
            continue
        if pct > 100 or (white or ZERO) > 100 or pct < 0 or (white or ZERO) < 0:
            raise SalaryError("نسبة العمولة لا تتجاوز 100٪.")
        pools = None
        split = 1
        if basis == CommissionBasis.pool:
            ids = sorted({int(x) for x in (r.get("pools") or []) if str(x).isdigit()})
            if not ids:
                raise SalaryError("اختر جهة التحصيل التي تُحسب منها العمولة.")
            found = db.scalars(select(CommissionPool.id).where(
                CommissionPool.id.in_(ids), CommissionPool.active.is_(True))).all()
            if len(found) != len(ids):
                raise SalaryError("جهة التحصيل غير موجودة.")
            pools = ",".join(str(i) for i in ids)
            split = int(r.get("split") or 1)
            if split < 1:
                raise SalaryError("عدد التقسيم لا يقل عن واحد.")
        else:
            white = None
        wanted.append((basis, pct, white, pools, split,
                       (r.get("notes") or "").strip()[:200] or None, None))
    if any(w[0] != CommissionBasis.pool for w in wanted) and employee.user_id is None:
        raise SalaryError("الموظف غير مربوط بحساب مستخدم أو مندوب، فلا يمكن حساب عمولته من البيع.")
    old = rules_of(db, employee.id)
    before = [_rule_key(r.basis, _d(r.pct), _d(r.white_pct) if r.white_pct is not None else None,
                        r.pools, r.split or 1, r.notes,
                        (to_money(_d(r.inspection_rate)), to_money(_d(r.plumber_rate)),
                         bool(r.all_techs)) if r.basis == CommissionBasis.care else None)
              for r in old]
    after = [_rule_key(*w) for w in wanted]
    if before == after:
        return
    for r in old:
        r.active = False
    for basis, pct, white, pools, split, note, care in wanted:
        db.add(EmployeeCommissionRule(employee_id=employee.id, basis=basis, pct=pct,
                                      white_pct=white, pools=pools, split=split,
                                      inspection_rate=care[0] if care else None,
                                      plumber_rate=care[1] if care else None,
                                      all_techs=care[2] if care else False,
                                      notes=note, actor_user_id=actor_user_id))
    db.flush()
    audit_service.record(
        db, action="employee_commission.set", actor_user_id=actor_user_id,
        entity_type="employee", entity_id=employee.id,
        before={"rules": before}, after={"rules": after},
    )


def _runs_of(db: Session, branch_id: int, year: int, month: int) -> list[PayrollRun]:
    return db.scalars(select(PayrollRun).where(
        PayrollRun.year == year, PayrollRun.month == month,
        PayrollRun.branch_id == branch_id).order_by(PayrollRun.reversal_seq.desc())).all()


def current_run(db: Session, *, branch_id: int, year: int, month: int) -> PayrollRun | None:
    runs = _runs_of(db, branch_id, year, month)
    return next((r for r in runs if r.status != PayrollRunStatus.reversed), None)


def _absent_days(db: Session, employee_id: int, year: int, month: int) -> Decimal:
    first, last = date(year, month, 1), _month_end(year, month)
    n = db.scalar(select(func.count()).select_from(AttendanceDay).where(
        AttendanceDay.employee_id == employee_id,
        AttendanceDay.work_date >= first, AttendanceDay.work_date <= last,
        AttendanceDay.status == AttendanceStatus.absent)) or 0
    return to_qty(Decimal(n))


_MANUAL = ("commission_override", "absent_override", "extra_earning", "extra_deduction", "notes",
           "overtime_hours", "extra_days", "transport", "dues_deduction", "absent_hours")
_SIGNED = {"overtime_hours"}


def _wipe_line(db: Session, line: PayrollLine) -> None:
    for d in db.scalars(select(PayrollLineDetail).where(
            PayrollLineDetail.line_id == line.id)).all():
        db.delete(d)
    db.flush()
    db.delete(line)
    db.flush()


def _build_line(db: Session, run: PayrollRun, emp: Employee, manual: dict) -> PayrollLine | None:
    period_end = _month_end(run.year, run.month)
    salary = setup.salary_on(db, emp.id, period_end)
    if salary is None:
        return None
    cfg = setup.settings(db)
    per_month = Decimal(cfg.days_per_month or 30)
    hours = _d(cfg.hours_per_day) or Decimal(8)

    basic = to_money(_d(salary.basic))
    details: list[dict] = []
    earn_items = ZERO
    day_items = ZERO
    card_deductions = ZERO
    for it in _components(db, salary):
        amount = _d(it["amount"])
        if not amount:
            continue
        if it["kind"] == "earning":
            earn_items += amount
            if it.get("in_daily_rate"):
                day_items += amount
            details.append(dict(source=DetailSource.component, component_id=it["component_id"],
                                label=it["name"][:120], kind=DetailKind.earning, amount=amount))
        else:
            card_deductions += amount
            details.append(dict(source=DetailSource.component, component_id=it["component_id"],
                                label=it["name"][:120], kind=DetailKind.deduction, amount=amount))
    earn_items = to_money(earn_items)

    daily_base = basic + (day_items if cfg.absence_basis == AbsenceBasis.gross else ZERO)
    daily = daily_base / per_month if per_month else ZERO
    month_hours = Decimal(cfg.hours_per_month or 0)
    hourly = daily_base / month_hours if month_hours else daily / hours
    ot_factor = (_d(cfg.overtime_normal_pct) / Decimal("100")) if cfg.overtime_normal_pct else Decimal(1)

    ot_hours = to_qty(_d(manual.get("overtime_hours")))
    if ot_hours < 0:
        ot_factor = (_d(cfg.shortage_pct) / Decimal("100")) if cfg.shortage_pct else Decimal(1)
    ot_amount = to_money(ot_hours * hourly * ot_factor) if ot_hours else ZERO
    if ot_amount > 0:
        details.append(dict(source=DetailSource.overtime, label="ساعات إضافي",
                            kind=DetailKind.earning, quantity=ot_hours, amount=ot_amount))
    elif ot_amount < 0:
        details.append(dict(source=DetailSource.overtime, label="عجز ساعات",
                            kind=DetailKind.deduction, quantity=-ot_hours, amount=-ot_amount))
    absent_hours = to_qty(_d(manual.get("absent_hours")))
    shortage_factor = (_d(cfg.shortage_pct) / Decimal("100")) if cfg.shortage_pct else Decimal(1)
    absent_hours_amount = to_money(absent_hours * hourly * shortage_factor) if absent_hours else ZERO
    if absent_hours_amount:
        details.append(dict(source=DetailSource.absence, label="ساعات غياب",
                            kind=DetailKind.deduction, quantity=absent_hours,
                            amount=absent_hours_amount))
    extra_days = to_qty(_d(manual.get("extra_days")))
    extra_days_amount = to_money(extra_days * daily) if extra_days else ZERO
    if extra_days_amount:
        details.append(dict(source=DetailSource.overtime, label="أيام إضافي",
                            kind=DetailKind.earning, quantity=extra_days, amount=extra_days_amount))
    transport = to_money(_d(manual.get("transport")))
    if transport:
        details.append(dict(source=DetailSource.manual, label="انتقالات",
                            kind=DetailKind.earning, amount=transport))

    att_days = _absent_days(db, emp.id, run.year, run.month)
    days = to_qty(_d(manual.get("absent_override"))) if manual.get("absent_override") is not None \
        else att_days
    absence = to_money(daily * days)
    if absence:
        details.append(dict(source=DetailSource.absence, label="غياب", kind=DetailKind.deduction,
                            quantity=days, amount=absence))
    unpaid_days = unpaid_leave_days(db, emp.id, run.year, run.month)
    unpaid = to_money(daily * unpaid_days)
    if unpaid:
        details.append(dict(source=DetailSource.absence, label="إجازة بدون أجر",
                            kind=DetailKind.deduction, quantity=unpaid_days, amount=unpaid))
        absence = to_money(absence + unpaid)

    preview = commission_preview(db, emp, run.year, run.month)
    computed = to_money(sum((_d(p["amount"]) for p in preview), ZERO))
    base = to_money(sum((_d(p["base"]) for p in preview if p["base"] is not None), ZERO))
    if manual.get("commission_override") is not None:
        commission = to_money(_d(manual["commission_override"]))
        if commission:
            details.append(dict(source=DetailSource.commission, label="عمولة (يدوي)",
                                kind=DetailKind.earning, amount=commission))
    else:
        commission = computed
        for p in preview:
            if _d(p["amount"]):
                details.append(dict(
                    source=DetailSource.commission, label=p["label"],
                    kind=DetailKind.earning, quantity=_d(p["base"]), amount=_d(p["amount"])))

    bonuses = penalties = other_earn = other_ded = ZERO
    for adj in advance_service.adjustments_in(db, employee_id=emp.id, year=run.year,
                                              month=run.month):
        if adj.basis == AdjustmentBasis.days:
            amount = to_money(_d(adj.quantity) * daily)
        elif adj.basis == AdjustmentBasis.hours:
            amount = to_money(_d(adj.quantity) * hourly)
        else:
            amount = to_money(_d(adj.amount))
        if not amount:
            continue
        label = (adj.reason or {
            AdjustmentKind.bonus: "مكافأة", AdjustmentKind.penalty: "جزاء",
            AdjustmentKind.other_earning: "إضافة", AdjustmentKind.other_deduction: "خصم",
        }[adj.kind])[:120]
        if adj.kind == AdjustmentKind.bonus:
            bonuses += amount
            details.append(dict(source=DetailSource.bonus, ref_id=adj.id, label=label,
                                kind=DetailKind.earning, amount=amount))
        elif adj.kind == AdjustmentKind.other_earning:
            other_earn += amount
            details.append(dict(source=DetailSource.bonus, ref_id=adj.id, label=label,
                                kind=DetailKind.earning, amount=amount))
        elif adj.kind == AdjustmentKind.penalty:
            penalties += amount
            details.append(dict(source=DetailSource.penalty, ref_id=adj.id, label=label,
                                kind=DetailKind.deduction, amount=amount))
        else:
            other_ded += amount
            details.append(dict(source=DetailSource.penalty, ref_id=adj.id, label=label,
                                kind=DetailKind.deduction, amount=amount))

    extra_earning = to_money(_d(manual.get("extra_earning")))
    extra_deduction = to_money(_d(manual.get("extra_deduction")))
    if extra_earning:
        details.append(dict(source=DetailSource.manual, label="حافز",
                            kind=DetailKind.earning, amount=extra_earning))
    if extra_deduction:
        details.append(dict(source=DetailSource.manual, label="خصم يدوي",
                            kind=DetailKind.deduction, amount=extra_deduction))
    dues = to_money(_d(manual.get("dues_deduction")))
    if dues:
        if emp.receivable_account_id is None:
            raise SalaryError(f"«{emp.name}» ليس له حساب ذمة، فلا يمكن الخصم من مستحقاته.")
        details.append(dict(source=DetailSource.manual, label="خصم من المستحقات",
                            kind=DetailKind.deduction, amount=dues))

    advances = to_money(sum((_d(p.amount) for p in advance_service.due_in(
        db, employee_id=emp.id, year=run.year, month=run.month)), ZERO))
    if advances:
        details.append(dict(source=DetailSource.advance, label="قسط سلفة",
                            kind=DetailKind.deduction, amount=advances))

    ins_row = insurance_service.amount_on(db, emp.id, period_end)
    insurance = to_money(_d(ins_row.amount)) if ins_row else ZERO
    if insurance:
        details.append(dict(source=DetailSource.insurance, label="تأمينات",
                            kind=DetailKind.deduction, amount=insurance))

    shortage = to_money((-ot_amount if ot_amount < 0 else ZERO) + absent_hours_amount)
    earnings = to_money(basic + earn_items + commission + bonuses + other_earn + extra_earning
                        + (ot_amount if ot_amount > 0 else ZERO) + extra_days_amount + transport)
    reduce = to_money(absence + card_deductions + other_ded + extra_deduction + shortage)
    gross = to_money(earnings - reduce)
    net = to_money(gross - penalties - advances - insurance - dues)

    line = PayrollLine(
        run_id=run.id, employee_id=emp.id,
        department_id=emp.department_id, job_title_id=emp.job_title_id,
        cost_center_id=payroll_service._cost_center_of(db, emp),
        basic=basic, allowances=to_money(earnings - basic), gross=gross,
        days_in_month=int(per_month), days_absent=days,
        absence_deduction=absence, penalty_amount=penalties,
        bonus_amount=to_money(bonuses + other_earn),
        insurance_employee=insurance, advance_deduction=advances,
        other_deductions=to_money(card_deductions + other_ded + extra_deduction + shortage),
        overtime_hours=ot_hours, overtime_amount=ot_amount, extra_days=extra_days or None,
        extra_days_amount=extra_days_amount or None, transport=transport or None,
        absent_hours=absent_hours or None,
        daily_rate=to_money(daily),
        total_deductions=to_money(reduce + penalties + advances + insurance + dues),
        net=net, has_attendance=att_days > 0,
        commission=commission, commission_base=base,
        commission_override=manual.get("commission_override"),
        absent_override=manual.get("absent_override"),
        extra_earning=extra_earning or None, extra_deduction=extra_deduction or None,
        dues_deduction=dues or None,
        notes=manual.get("notes"),
    )
    db.add(line)
    db.flush()
    for d in details:
        db.add(PayrollLineDetail(line_id=line.id, **d))
    db.flush()
    return line


def _refresh_totals(db: Session, run: PayrollRun) -> None:
    rows = db.scalars(select(PayrollLine).where(PayrollLine.run_id == run.id)).all()

    def tot(f):
        return to_money(sum((_d(getattr(x, f)) for x in rows), ZERO))

    run.earnings = to_money(sum((_d(x.basic) + _d(x.allowances) for x in rows), ZERO))
    run.gross = tot("gross")
    run.absence_deduction = tot("absence_deduction")
    run.bonuses = tot("bonus_amount")
    run.penalties = tot("penalty_amount")
    run.insurance_employee = tot("insurance_employee")
    run.insurance_employer = ZERO
    run.tax = ZERO
    run.advances = tot("advance_deduction")
    run.other_deductions = tot("other_deductions")
    run.total_deductions = tot("total_deductions")
    run.net = tot("net")
    db.flush()


def _manual_of(line: PayrollLine) -> dict:
    return {k: getattr(line, k) for k in _MANUAL}


def calculate(db: Session, *, branch_id: int, year: int, month: int,
              actor_user_id: int) -> PayrollRun:
    _check_month(year, month)
    runs = _runs_of(db, branch_id, year, month)
    live = next((r for r in runs if r.status != PayrollRunStatus.reversed), None)
    if live is not None and live.status == PayrollRunStatus.posted:
        raise SalaryError("مرتبات هذا الشهر مُرحّلة — ألغِ الترحيل أولاً إن أردت التعديل.")

    source = live or next((r for r in runs if r.status == PayrollRunStatus.reversed), None)
    manual: dict[int, dict] = {}
    excluded = _excluded(source)
    if source is not None:
        for line in db.scalars(select(PayrollLine).where(PayrollLine.run_id == source.id)).all():
            manual[line.employee_id] = _manual_of(line)

    if live is None:
        run = PayrollRun(
            document_number=numbering.next_document_number(db, PayrollRun, "PR"),
            year=year, month=month, branch_id=branch_id,
            reversal_seq=(runs[0].reversal_seq + 1) if runs else 0,
            status=PayrollRunStatus.draft, actor_user_id=actor_user_id,
        )
        db.add(run)
        db.flush()
    else:
        run = live
        run.status = PayrollRunStatus.draft
        for line in db.scalars(select(PayrollLine).where(PayrollLine.run_id == run.id)).all():
            _wipe_line(db, line)

    run.excluded_employees = _excluded_text(excluded)
    employees = db.scalars(select(Employee).where(
        Employee.branch_id == branch_id, Employee.active.is_(True)).order_by(Employee.name)).all()
    count = 0
    for emp in employees:
        if emp.id in excluded:
            continue
        if _build_line(db, run, emp, manual.get(emp.id, {})) is not None:
            count += 1
    _refresh_totals(db, run)
    audit_service.record(db, action="salary.calculate", actor_user_id=actor_user_id,
                         entity_type="payroll_run", entity_id=run.id,
                         after={"period": f"{year}-{month:02d}", "employees": count,
                                "net": str(run.net)})
    return run


def _excluded(run: PayrollRun | None) -> set[int]:
    if run is None or not run.excluded_employees:
        return set()
    return {int(x) for x in run.excluded_employees.split(",") if x.strip().isdigit()}


def _excluded_text(ids: set[int]) -> str | None:
    return ",".join(str(i) for i in sorted(ids))[:2000] or None


def _draft(db: Session, run_id: int) -> PayrollRun:
    run = db.get(PayrollRun, run_id)
    if run is None:
        raise SalaryError("مرتبات الشهر غير موجودة.")
    if run.status == PayrollRunStatus.posted:
        raise SalaryError("مرتبات هذا الشهر مُرحّلة — ألغِ الترحيل أولاً.")
    if run.status == PayrollRunStatus.reversed:
        raise SalaryError("هذه النسخة ملغاة — احسب الشهر من جديد.")
    return run


def update_line(db: Session, *, run_id: int, employee_id: int, fields: dict,
                actor_user_id: int) -> PayrollLine:
    run = _draft(db, run_id)
    line = db.scalar(select(PayrollLine).where(
        PayrollLine.run_id == run.id, PayrollLine.employee_id == employee_id))
    if line is None:
        raise SalaryError("الموظف غير موجود في مرتبات هذا الشهر.")
    emp = db.get(Employee, employee_id)
    manual = _manual_of(line)
    for k in _MANUAL:
        if k in fields:
            v = fields[k]
            if k == "notes":
                manual[k] = (v or "").strip()[:300] or None
            elif v in (None, ""):
                manual[k] = None
            else:
                num = _d(v)
                if num < 0 and k not in _SIGNED:
                    raise SalaryError("لا يمكن إدخال قيمة سالبة.")
                manual[k] = num
    _wipe_line(db, line)
    new = _build_line(db, run, emp, manual)
    if new is None:
        raise SalaryError("لا يوجد كارت مرتب ساري لهذا الموظف في هذا الشهر.")
    _refresh_totals(db, run)
    audit_service.record(db, action="salary.line_update", actor_user_id=actor_user_id,
                         entity_type="payroll_run", entity_id=run.id,
                         after={"employee_id": employee_id,
                                **{k: (str(v) if v is not None else None)
                                   for k, v in manual.items()}})
    return new


def remove_line(db: Session, *, run_id: int, employee_id: int, actor_user_id: int) -> None:
    run = _draft(db, run_id)
    line = db.scalar(select(PayrollLine).where(
        PayrollLine.run_id == run.id, PayrollLine.employee_id == employee_id))
    if line is None:
        raise SalaryError("الموظف غير موجود في مرتبات هذا الشهر.")
    _wipe_line(db, line)
    run.excluded_employees = _excluded_text(_excluded(run) | {employee_id})
    _refresh_totals(db, run)
    audit_service.record(db, action="salary.line_remove", actor_user_id=actor_user_id,
                         entity_type="payroll_run", entity_id=run.id,
                         after={"employee_id": employee_id})


def add_line(db: Session, *, run_id: int, employee_id: int, actor_user_id: int) -> PayrollLine:
    run = _draft(db, run_id)
    emp = db.get(Employee, employee_id)
    if emp is None or emp.branch_id != run.branch_id:
        raise SalaryError("الموظف غير موجود في هذا الفرع.")
    if db.scalar(select(PayrollLine).where(
            PayrollLine.run_id == run.id, PayrollLine.employee_id == employee_id)):
        raise SalaryError("الموظف موجود بالفعل في مرتبات هذا الشهر.")
    line = _build_line(db, run, emp, {})
    if line is None:
        raise SalaryError("لا يوجد كارت مرتب ساري لهذا الموظف في هذا الشهر — أنشئ كارته أولاً.")
    run.excluded_employees = _excluded_text(_excluded(run) - {employee_id})
    _refresh_totals(db, run)
    audit_service.record(db, action="salary.line_add", actor_user_id=actor_user_id,
                         entity_type="payroll_run", entity_id=run.id,
                         after={"employee_id": employee_id})
    return line


def post(db: Session, *, run_id: int, actor_user_id: int) -> dict:
    run = _draft(db, run_id)
    negative = db.scalar(select(func.count()).select_from(PayrollLine).where(
        PayrollLine.run_id == run.id, PayrollLine.net < 0)) or 0
    if negative:
        raise SalaryError(f"يوجد {negative} موظف صافي مرتبهم بالسالب — راجعهم قبل الترحيل.")
    try:
        return payroll_service.post_run(db, run_id=run.id, actor_user_id=actor_user_id)
    except payroll_service.PayrollError as exc:
        raise SalaryError(str(exc)) from exc


def unpost(db: Session, *, run_id: int, actor_user_id: int) -> PayrollRun:
    try:
        payroll_service.reverse_run(db, run_id=run_id, actor_user_id=actor_user_id)
    except payroll_service.PayrollError as exc:
        raise SalaryError(str(exc)) from exc
    old = db.get(PayrollRun, run_id)
    return calculate(db, branch_id=old.branch_id, year=old.year, month=old.month,
                     actor_user_id=actor_user_id)


def pay(db: Session, *, run_id: int, actor_user_id: int, treasury_id: int | None = None,
        pay_date: date | None = None, employee_ids: list[int] | None = None) -> dict:
    run = db.get(PayrollRun, run_id)
    if run is None:
        raise SalaryError("مرتبات الشهر غير موجودة.")
    if run.status != PayrollRunStatus.posted:
        raise SalaryError("رحّل مرتبات الشهر أولاً ثم اصرفها.")
    stmt = select(PayrollLine).where(PayrollLine.run_id == run.id, PayrollLine.paid.is_(False))
    if employee_ids:
        stmt = stmt.where(PayrollLine.employee_id.in_(employee_ids))
    lines = db.scalars(stmt).all()
    if not lines:
        raise SalaryError("لا توجد مرتبات غير مصروفة.")
    total = to_money(sum((_d(x.net) for x in lines), ZERO))
    if total <= ZERO:
        raise SalaryError("لا يوجد صافٍ مستحق للصرف.")
    cash_account_id, _ = payroll_service._cash_side(db, treasury_id, run.branch_id)
    label = f"صرف مرتبات {run.year}-{run.month:02d}"
    if len(lines) == 1:
        emp = db.get(Employee, lines[0].employee_id)
        label = f"{label} — {emp.name if emp else ''}"
    entry = ledger_service.post_entry(
        db, entry_type="payroll_payment", actor_user_id=actor_user_id,
        entry_date=pay_date or date.today(), branch_id=run.branch_id, description=label,
        lines=[*payroll_service.wages_lines(
                   db, payroll_service.net_by_salary_account(db, lines, run.branch_id),
                   run.branch_id, Direction.debit, label),
               LineInput(cash_account_id, Direction.credit, total, statement=label)],
    )
    for line in lines:
        line.paid = True
        line.payment_entry_id = entry.id
        line.paid_at = datetime.now()
    db.flush()
    audit_service.record(db, action="salary.pay", actor_user_id=actor_user_id,
                         entity_type="payroll_run", entity_id=run.id,
                         after={"paid": len(lines), "total": str(total),
                                "ledger_entry_id": entry.id})
    insurance = to_money(sum((_d(x.insurance_employee) for x in lines), ZERO))
    if insurance > ZERO:
        remit = payroll_service.remit(
            db, kind="insurance", amount=insurance, remit_date=pay_date or date.today(),
            actor_user_id=actor_user_id, branch_id=run.branch_id, treasury_id=treasury_id,
            notes=f"تأمينات مرتبات {run.year}-{run.month:02d}")
        remit.payment_entry_id = entry.id
        db.flush()
    return {"paid": len(lines), "total": str(total), "ledger_entry_id": entry.id,
            "insurance": str(insurance)}


def unpay(db: Session, *, run_id: int, employee_id: int, actor_user_id: int) -> int:
    line = db.scalar(select(PayrollLine).where(
        PayrollLine.run_id == run_id, PayrollLine.employee_id == employee_id))
    if line is None:
        raise SalaryError("الموظف غير موجود في مرتبات هذا الشهر.")
    if not line.paid or line.payment_entry_id is None:
        raise SalaryError("مرتب هذا الموظف غير مصروف.")
    entry_id = line.payment_entry_id
    from src.models.hr_payroll_run import PayrollRemittance

    for remit in db.scalars(select(PayrollRemittance).where(
            PayrollRemittance.payment_entry_id == entry_id)).all():
        payroll_service.delete_remittance(db, remittance_id=remit.id,
                                          actor_user_id=actor_user_id, force=True)
    reversal = ledger_service.reverse_entry(db, original_id=entry_id, actor_user_id=actor_user_id)
    affected = db.scalars(select(PayrollLine).where(
        PayrollLine.payment_entry_id == entry_id)).all()
    for x in affected:
        x.paid = False
        x.payment_entry_id = None
        x.paid_at = None
    db.flush()
    audit_service.record(db, action="salary.unpay", actor_user_id=actor_user_id,
                         entity_type="payroll_run", entity_id=run_id,
                         after={"employees": [x.employee_id for x in affected],
                                "reversal_entry_id": reversal.id})
    return len(affected)


def delete_draft(db: Session, *, run_id: int, actor_user_id: int) -> None:
    run = _draft(db, run_id)
    number = run.document_number
    for line in db.scalars(select(PayrollLine).where(PayrollLine.run_id == run.id)).all():
        _wipe_line(db, line)
    db.delete(run)
    db.flush()
    audit_service.record(db, action="salary.delete", actor_user_id=actor_user_id,
                         entity_type="payroll_run", entity_id=run_id,
                         before={"document_number": number})


def _other_earning_ids(db: Session, details) -> set[int]:
    refs = {d.ref_id for d in details if d.source == DetailSource.bonus and d.ref_id}
    if not refs:
        return set()
    return set(db.scalars(select(PayrollAdjustment.id).where(
        PayrollAdjustment.id.in_(refs),
        PayrollAdjustment.kind == AdjustmentKind.other_earning)).all())


def _line_out(line: PayrollLine, emp: Employee | None, details: list[PayrollLineDetail],
              names: dict | None = None) -> dict:
    def s(v):
        return str(v) if v is not None else None
    names = names or {}
    ot_pos = _d(line.overtime_amount) if _d(line.overtime_amount) > 0 else ZERO
    oe_ids = names.get(("oe",)) or set()
    additions = to_money(sum((_d(d.amount) for d in details if d.source == DetailSource.bonus
                              and d.ref_id in oe_ids), ZERO))
    return {
        "line_id": line.id, "employee_id": line.employee_id,
        "code": emp.code if emp else None, "name": emp.name if emp else None,
        "department_id": line.department_id,
        "department": names.get(("d", line.department_id)),
        "job_title": names.get(("j", line.job_title_id)),
        "basic": s(line.basic),
        "allowances": s(to_money(_d(line.allowances) - _d(line.commission)
                                 - _d(line.bonus_amount) - _d(line.extra_earning)
                                 - ot_pos - _d(line.extra_days_amount) - _d(line.transport))),
        "daily_rate": s(line.daily_rate),
        "hourly_rate": s(to_money(_d(line.daily_rate) * Decimal(line.days_in_month or 30)
                                  / Decimal(names.get(("cfg", "month_hours")) or 240)))
        if line.daily_rate is not None else None,
        "absent_hours": s(line.absent_hours),
        "overtime_hours": s(line.overtime_hours if _d(line.overtime_hours) else None),
        "overtime_amount": s(line.overtime_amount),
        "extra_days": s(line.extra_days), "extra_days_amount": s(line.extra_days_amount),
        "transport": s(line.transport), "incentive": s(line.extra_earning),
        "days_in_month": line.days_in_month,
        "days_present": s(to_qty(Decimal(line.days_in_month or 30) - _d(line.days_absent))),
        "commission": s(line.commission or ZERO), "commission_base": s(line.commission_base),
        "commission_override": s(line.commission_override),
        "bonuses": s(to_money(_d(line.bonus_amount) - additions)),
        "additions": s(additions),
        "earnings": s(to_money(_d(line.basic) + _d(line.allowances))),
        "days_absent": s(line.days_absent), "absent_override": s(line.absent_override),
        "absence": s(line.absence_deduction), "penalties": s(line.penalty_amount),
        "advances": s(line.advance_deduction), "insurance": s(line.insurance_employee),
        "other_deductions": s(line.other_deductions),
        "total_deductions": s(line.total_deductions), "net": s(line.net),
        "extra_earning": s(line.extra_earning), "extra_deduction": s(line.extra_deduction),
        "dues_deduction": s(line.dues_deduction),
        "dues_balance": s(names.get(("dues", line.employee_id))),
        "notes": line.notes, "paid": bool(line.paid), "paid_at": line.paid_at,
        "components": {str(d.component_id): s(d.amount) for d in details
                       if d.source == DetailSource.component and d.kind == DetailKind.earning
                       and d.component_id is not None},
        "component_names": {str(d.component_id): d.label for d in details
                            if d.source == DetailSource.component and d.kind == DetailKind.earning
                            and d.component_id is not None},
        "overtime_plus": s(ot_pos),
        "shortage_hours": s(line.absent_hours if _d(line.absent_hours) else
                            (-_d(line.overtime_hours) if _d(line.overtime_hours) < 0 else None)),
        "shortage_amount": s(to_money(sum((_d(d.amount) for d in details if d.kind == DetailKind.deduction
                                           and (d.source == DetailSource.overtime
                                                or (d.source == DetailSource.absence
                                                    and d.label == "ساعات غياب"))), ZERO))),
        "card_deductions": s(to_money(sum((_d(d.amount) for d in details
                                           if d.source == DetailSource.component
                                           and d.kind == DetailKind.deduction), ZERO))),
        "details": [{"source": d.source.value, "label": d.label, "kind": d.kind.value,
                     "quantity": s(d.quantity), "amount": s(d.amount)} for d in details],
    }


def employee_dues(db: Session, employees) -> dict:
    from src.models.ledger import LedgerEntry, LedgerLine

    acc_of = {e.receivable_account_id: e.id for e in employees if e.receivable_account_id}
    if not acc_of:
        return {}
    signed = case((LedgerLine.direction == Direction.debit, LedgerLine.amount),
                  else_=-LedgerLine.amount)
    rows = db.execute(select(LedgerLine.account_id, func.sum(signed))
                      .join(LedgerEntry, LedgerEntry.id == LedgerLine.entry_id)
                      .where(LedgerLine.account_id.in_(list(acc_of)), ledger_service.is_posted_sql())
                      .group_by(LedgerLine.account_id)).all()
    return {("dues", acc_of[a]): to_money(_d(b)) for a, b in rows}


def month_out(db: Session, *, branch_id: int, year: int, month: int) -> dict:
    run = current_run(db, branch_id=branch_id, year=year, month=month)
    period_end = _month_end(year, month)
    if run is None:
        missing = db.scalars(select(Employee).where(
            Employee.branch_id == branch_id, Employee.active.is_(True))).all()
        return {"run": None, "lines": [], "branch_id": branch_id, "year": year, "month": month,
                "addable": [],
                "without_card": [{"employee_id": e.id, "name": e.name} for e in missing
                                 if setup.salary_on(db, e.id, period_end) is None]}
    lines = db.scalars(select(PayrollLine).where(PayrollLine.run_id == run.id)).all()
    emps = {e.id: e for e in db.scalars(select(Employee).where(
        Employee.id.in_([x.employee_id for x in lines] or [-1]))).all()}
    details: dict[int, list] = defaultdict(list)
    for d in db.scalars(select(PayrollLineDetail).where(
            PayrollLineDetail.line_id.in_([x.id for x in lines] or [-1]))
            .order_by(PayrollLineDetail.id)).all():
        details[d.line_id].append(d)
    from src.models.employee import JobTitle
    from src.models.hr_org import Department

    names = {("d", i): n for i, n in db.execute(select(Department.id, Department.name)).all()}
    names.update({("j", i): n for i, n in db.execute(select(JobTitle.id, JobTitle.name)).all()})
    names.update(employee_dues(db, emps.values()))
    cfg = setup.settings(db)
    names[("cfg", "month_hours")] = (cfg.hours_per_month
                                     or int(Decimal(cfg.days_per_month or 30) * (_d(cfg.hours_per_day) or 8)))
    names[("oe",)] = _other_earning_ids(db, [d for x in lines for d in details[x.id]])
    rows = sorted((_line_out(x, emps.get(x.employee_id), details[x.id], names) for x in lines),
                  key=lambda r: r["name"] or "")
    in_run = {x.employee_id for x in lines}
    outside = [e for e in db.scalars(select(Employee).where(
        Employee.branch_id == branch_id, Employee.active.is_(True))
        .order_by(Employee.name)).all() if e.id not in in_run]
    with_card = {e.id for e in outside if setup.salary_on(db, e.id, period_end) is not None}
    without = [e for e in outside if e.id not in with_card]
    addable = [e for e in outside if e.id in with_card]
    return {
        "run": {"id": run.id, "document_number": run.document_number, "year": run.year,
                "month": run.month, "status": run.status.value,
                "status_label": STATUS_LABELS[run.status], "net": str(run.net),
                "posted_at": run.posted_at, "accrual_entry_id": run.accrual_entry_id},
        "lines": rows, "branch_id": branch_id, "year": year, "month": month,
        "without_card": [{"employee_id": e.id, "name": e.name} for e in without],
        "addable": [{"employee_id": e.id, "name": e.name} for e in addable],
    }


def payslip(db: Session, *, run_id: int, employee_id: int) -> dict:
    run = db.get(PayrollRun, run_id)
    line = db.scalar(select(PayrollLine).where(
        PayrollLine.run_id == run_id, PayrollLine.employee_id == employee_id)) if run else None
    if line is None:
        raise SalaryError("قسيمة المرتب غير موجودة.")
    emp = db.get(Employee, employee_id)
    details = db.scalars(select(PayrollLineDetail).where(
        PayrollLineDetail.line_id == line.id).order_by(PayrollLineDetail.id)).all()
    return {"run": {"document_number": run.document_number, "year": run.year,
                    "month": run.month, "status": run.status.value,
                    "status_label": STATUS_LABELS[run.status]},
            "line": _line_out(line, emp, details, {("oe",): _other_earning_ids(db, details)})}


PAID_LEAVE = ("LV-PAID", "إجازة مدفوعة")
UNPAID_LEAVE = ("LV-UNPAID", "إجازة بدون أجر")

ADJ_LABELS = {
    AdjustmentKind.penalty: "جزاء",
    AdjustmentKind.other_deduction: "خصم",
    AdjustmentKind.bonus: "مكافأة",
    AdjustmentKind.other_earning: "إضافة",
}


def _months_between(d1: date, d2: date) -> list[tuple[int, int]]:
    out, y, m = [], d1.year, d1.month
    while (y, m) <= (d2.year, d2.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _check_open(db: Session, emp: Employee, months: list[tuple[int, int]]) -> None:
    for year, month in months:
        run = current_run(db, branch_id=emp.branch_id, year=year, month=month) \
            if emp.branch_id else None
        if run is not None and run.status == PayrollRunStatus.posted:
            raise SalaryError(
                f"مرتبات {year}-{month:02d} مُرحّلة — ألغِ الترحيل أولاً ثم عدّل.")


def _refresh_employee(db: Session, emp: Employee, months: list[tuple[int, int]]) -> None:
    for year, month in months:
        run = current_run(db, branch_id=emp.branch_id, year=year, month=month) \
            if emp.branch_id else None
        if run is None or run.status not in (PayrollRunStatus.draft, PayrollRunStatus.closed):
            continue
        line = db.scalar(select(PayrollLine).where(
            PayrollLine.run_id == run.id, PayrollLine.employee_id == emp.id))
        if line is None:
            continue
        manual = _manual_of(line)
        _wipe_line(db, line)
        _build_line(db, run, emp, manual)
        _refresh_totals(db, run)


def _adj_out(db: Session, r: PayrollAdjustment, emp: Employee | None = None) -> dict:
    emp = emp or db.get(Employee, r.employee_id)
    return {
        "id": r.id, "document_number": r.document_number, "employee_id": r.employee_id,
        "name": emp.name if emp else None, "branch_id": emp.branch_id if emp else None,
        "kind": r.kind.value, "kind_label": ADJ_LABELS[r.kind], "basis": r.basis.value,
        "quantity": str(r.quantity) if r.quantity is not None else None,
        "amount": str(r.amount), "year": r.year, "month": r.month, "reason": r.reason,
        "applied": r.payroll_line_id is not None, "created_at": r.created_at,
    }


def list_adjustments(db: Session, *, employee_ids: list[int], year: int | None,
                     month: int | None) -> list[dict]:
    stmt = select(PayrollAdjustment).where(
        PayrollAdjustment.employee_id.in_(employee_ids or [-1]),
        PayrollAdjustment.status != AdjustmentStatus.cancelled)
    if year:
        stmt = stmt.where(PayrollAdjustment.year == year)
    if month:
        stmt = stmt.where(PayrollAdjustment.month == month)
    rows = db.scalars(stmt.order_by(PayrollAdjustment.id.desc())).all()
    emps = {e.id: e for e in db.scalars(select(Employee).where(
        Employee.id.in_([r.employee_id for r in rows] or [-1]))).all()}
    return [_adj_out(db, r, emps.get(r.employee_id)) for r in rows]


def _adj_values(data: dict) -> dict:
    try:
        kind = AdjustmentKind(data.get("kind") or "penalty")
        basis = AdjustmentBasis(data.get("basis") or "amount")
    except ValueError as exc:
        raise SalaryError("نوع الحركة غير صحيح.") from exc
    year, month = int(data.get("year") or 0), int(data.get("month") or 0)
    _check_month(year, month)
    amount = to_money(_d(data.get("amount")))
    qty = _d(data.get("quantity"))
    if basis == AdjustmentBasis.amount and amount <= 0:
        raise SalaryError("أدخل المبلغ.")
    if basis != AdjustmentBasis.amount and qty <= 0:
        raise SalaryError("أدخل عدد الأيام أو الساعات.")
    return {"kind": kind, "basis": basis, "year": year, "month": month,
            "amount": amount if basis == AdjustmentBasis.amount else ZERO,
            "quantity": qty if basis != AdjustmentBasis.amount else None,
            "reason": (data.get("reason") or "").strip()[:300] or None}


def save_adjustment(db: Session, *, emp: Employee, data: dict, actor_user_id: int,
                    adjustment_id: int | None = None) -> dict:
    v = _adj_values(data)
    months = [(v["year"], v["month"])]
    row = None
    old_emp = None
    if adjustment_id is not None:
        row = db.get(PayrollAdjustment, adjustment_id)
        if row is None or row.status == AdjustmentStatus.cancelled:
            raise SalaryError("الحركة غير موجودة.")
        if row.payroll_line_id is not None:
            raise SalaryError("هذه الحركة مُرحّلة في مرتبات الشهر — ألغِ الترحيل أولاً.")
        months.append((row.year, row.month))
        if row.employee_id != emp.id:
            old_emp = db.get(Employee, row.employee_id)
            if old_emp is not None:
                _check_open(db, old_emp, [(row.year, row.month)])
    _check_open(db, emp, months)
    if row is None:
        row = PayrollAdjustment(
            document_number=numbering.next_document_number(db, PayrollAdjustment, "ADJ"),
            employee_id=emp.id, actor_user_id=actor_user_id,
            approved_by_user_id=actor_user_id, status=AdjustmentStatus.approved, **v)
        db.add(row)
    else:
        row.employee_id = emp.id
        for k, val in v.items():
            setattr(row, k, val)
    db.flush()
    _refresh_employee(db, emp, months)
    if old_emp is not None:
        _refresh_employee(db, old_emp, months)
    audit_service.record(db, action="adjustment.save", actor_user_id=actor_user_id,
                         entity_type="payroll_adjustment", entity_id=row.id,
                         after={"employee_id": emp.id, "kind": v["kind"].value,
                                "amount": str(v["amount"]), "quantity": str(v["quantity"]),
                                "period": f"{v['year']}-{v['month']:02d}"})
    return _adj_out(db, row, emp)


def delete_adjustment(db: Session, *, adjustment_id: int, actor_user_id: int) -> None:
    row = db.get(PayrollAdjustment, adjustment_id)
    if row is None or row.status == AdjustmentStatus.cancelled:
        raise SalaryError("الحركة غير موجودة.")
    if row.payroll_line_id is not None:
        raise SalaryError("هذه الحركة مُرحّلة في مرتبات الشهر — ألغِ الترحيل أولاً.")
    emp = db.get(Employee, row.employee_id)
    _check_open(db, emp, [(row.year, row.month)])
    row.status = AdjustmentStatus.cancelled
    db.flush()
    _refresh_employee(db, emp, [(row.year, row.month)])
    audit_service.record(db, action="adjustment.cancel", actor_user_id=actor_user_id,
                         entity_type="payroll_adjustment", entity_id=row.id,
                         after={"status": "cancelled"})


def _leave_type(db: Session, paid: bool) -> LeaveType:
    code, name = PAID_LEAVE if paid else UNPAID_LEAVE
    kind = db.scalar(select(LeaveType).where(LeaveType.code == code))
    if kind is None:
        kind = db.scalar(select(LeaveType).where(LeaveType.name == name))
    if kind is None:
        kind = LeaveType(code=code, name=name)
        db.add(kind)
    kind.paid = paid
    kind.deducts_salary = not paid
    kind.affects_balance = False
    kind.requires_approval = False
    kind.counts_weekend = False
    kind.active = True
    db.flush()
    return kind


def unpaid_leave_days(db: Session, employee_id: int, year: int, month: int) -> Decimal:
    from src.services import leave_service

    first, last = date(year, month, 1), _month_end(year, month)
    total = ZERO
    for req, kind in db.execute(
        select(LeaveRequest, LeaveType)
        .join(LeaveType, LeaveType.id == LeaveRequest.leave_type_id)
        .where(LeaveRequest.employee_id == employee_id,
               LeaveRequest.status == LeaveStatus.approved,
               LeaveType.deducts_salary.is_(True),
               LeaveRequest.date_from <= last, LeaveRequest.date_to >= first)
    ).all():
        try:
            total += leave_service.working_days(
                db, employee_id=employee_id, date_from=max(req.date_from, first),
                date_to=min(req.date_to, last), counts_weekend=kind.counts_weekend)
        except leave_service.LeaveError:
            continue
    return to_qty(total)


def _leave_out(req: LeaveRequest, kind: LeaveType | None, emp: Employee | None) -> dict:
    return {
        "id": req.id, "document_number": req.document_number, "employee_id": req.employee_id,
        "name": emp.name if emp else None, "branch_id": emp.branch_id if emp else None,
        "paid": not (kind.deducts_salary if kind else False),
        "type_name": kind.name if kind else None,
        "date_from": str(req.date_from), "date_to": str(req.date_to), "days": str(req.days),
        "reason": req.reason, "status": req.status.value,
    }


def list_leaves(db: Session, *, employee_ids: list[int], year: int | None,
                month: int | None) -> list[dict]:
    stmt = (select(LeaveRequest, LeaveType)
            .outerjoin(LeaveType, LeaveType.id == LeaveRequest.leave_type_id)
            .where(LeaveRequest.employee_id.in_(employee_ids or [-1]),
                   LeaveRequest.status.in_([LeaveStatus.approved, LeaveStatus.submitted])))
    if year and month:
        stmt = stmt.where(LeaveRequest.date_from <= _month_end(year, month),
                          LeaveRequest.date_to >= date(year, month, 1))
    rows = db.execute(stmt.order_by(LeaveRequest.date_from.desc())).all()
    emps = {e.id: e for e in db.scalars(select(Employee).where(
        Employee.id.in_([r.employee_id for r, _ in rows] or [-1]))).all()}
    return [_leave_out(r, k, emps.get(r.employee_id)) for r, k in rows]


def save_leave(db: Session, *, emp: Employee, paid: bool, date_from: date, date_to: date,
               reason: str | None, actor_user_id: int, leave_id: int | None = None) -> dict:
    from src.services import leave_service

    if date_to < date_from:
        raise SalaryError("تاريخ النهاية قبل البداية.")
    months = _months_between(date_from, date_to)
    old = old_emp = None
    old_months: list[tuple[int, int]] = []
    if leave_id is not None:
        old = db.get(LeaveRequest, leave_id)
        if old is None or old.status in (LeaveStatus.cancelled, LeaveStatus.rejected):
            raise SalaryError("الإجازة غير موجودة.")
        old_emp = db.get(Employee, old.employee_id)
        old_months = _months_between(old.date_from, old.date_to)
        _check_open(db, old_emp, old_months)
    _check_open(db, emp, months)
    try:
        if old is not None:
            leave_service.cancel(db, request_id=old.id, actor_user_id=actor_user_id)
        row = leave_service.request(
            db, employee_id=emp.id, leave_type_id=_leave_type(db, paid).id,
            date_from=date_from, date_to=date_to, actor_user_id=actor_user_id,
            reason=(reason or "").strip()[:300] or None)
    except leave_service.LeaveError as exc:
        raise SalaryError(str(exc)) from exc
    _refresh_employee(db, emp, months)
    if old_emp is not None:
        _refresh_employee(db, old_emp, old_months)
    return _leave_out(row, db.get(LeaveType, row.leave_type_id), emp)


def delete_leave(db: Session, *, leave_id: int, actor_user_id: int) -> None:
    from src.services import leave_service

    row = db.get(LeaveRequest, leave_id)
    if row is None or row.status in (LeaveStatus.cancelled, LeaveStatus.rejected):
        raise SalaryError("الإجازة غير موجودة.")
    emp = db.get(Employee, row.employee_id)
    months = _months_between(row.date_from, row.date_to)
    _check_open(db, emp, months)
    try:
        leave_service.cancel(db, request_id=row.id, actor_user_id=actor_user_id)
    except leave_service.LeaveError as exc:
        raise SalaryError(str(exc)) from exc
    _refresh_employee(db, emp, months)


def pools_of(db: Session, *, branch_id: int, year: int, month: int) -> list[dict]:
    year, month = collection_month(year, month)
    pools = db.scalars(select(CommissionPool).where(
        CommissionPool.branch_id == branch_id, CommissionPool.active.is_(True))
        .order_by(CommissionPool.sort_order, CommissionPool.id)).all()
    out = []
    for p in pools:
        v = _pool_values(db, p, year, month)
        a = _stored(db, p.id, year, month)
        manual = bool(p.rep_user_id and a and a.manual)
        auto = rep_collections(db, p.rep_user_id, year, month) if manual else None
        out.append({"id": p.id, "name": p.name, "rep_user_id": p.rep_user_id, "manual": manual,
                    "poly": str(v["poly"]), "white": str(v["white"]), "other": str(v["other"]),
                    "total": str(to_money(v["poly"] + v["white"] + v["other"])),
                    "auto": {k: str(x) for k, x in auto.items()} if auto else None})
    return out


def pool_documents(db: Session, *, pool_id: int, branch_id: int, year: int, month: int) -> list:
    year, month = collection_month(year, month)
    pool = db.get(CommissionPool, pool_id)
    if pool is None or pool.branch_id != branch_id:
        raise SalaryError("الجهة غير موجودة.")
    if not pool.rep_user_id:
        return []
    return rep_collection_docs(db, pool.rep_user_id, year, month)


def care_rows(db: Session, *, branch_id: int, year: int, month: int) -> list[dict]:
    out = []
    for emp, rule in db.execute(
        select(Employee, EmployeeCommissionRule)
        .join(EmployeeCommissionRule, EmployeeCommissionRule.employee_id == Employee.id)
        .where(Employee.branch_id == branch_id, Employee.active.is_(True),
               EmployeeCommissionRule.active.is_(True),
               EmployeeCommissionRule.basis == CommissionBasis.care)
        .order_by(EmployeeCommissionRule.all_techs, Employee.name)
    ).all():
        part = next((p for p in commission_preview(db, emp, year, month)
                     if p["id"] == rule.id), {})
        out.append({"employee_id": emp.id, "name": emp.name,
                    "inspection_rate": str(rule.inspection_rate or 0),
                    "plumber_rate": str(rule.plumber_rate or 0),
                    "all_techs": bool(rule.all_techs),
                    "inspections": part.get("inspections", 0), "plumbers": part.get("plumbers", 0),
                    "amount": part.get("amount", "0")})
    return out


def save_care_rates(db: Session, *, branch_id: int, year: int, month: int, rows: list[dict],
                    actor_user_id: int) -> None:
    _check_month(year, month)
    run = current_run(db, branch_id=branch_id, year=year, month=month)
    if run is not None and run.status == PayrollRunStatus.posted:
        raise SalaryError("مرتبات هذا الشهر مُرحّلة — ألغِ الترحيل أولاً.")
    for row in rows or []:
        emp = db.get(Employee, int(row.get("employee_id") or 0))
        if emp is None or emp.branch_id != branch_id:
            raise SalaryError("الموظف غير موجود.")
        rules = [_rule_out(r) for r in rules_of(db, emp.id)]
        care = next((r for r in rules if r["basis"] == CommissionBasis.care.value), None)
        if care is None:
            raise SalaryError(f"«{emp.name}» ليس له عمولة خدمة عملاء.")
        care["inspection_rate"] = row.get("inspection_rate")
        care["plumber_rate"] = row.get("plumber_rate")
        save_rules(db, employee=emp, rules=rules, actor_user_id=actor_user_id)
    db.flush()
    if run is not None:
        calculate(db, branch_id=branch_id, year=year, month=month, actor_user_id=actor_user_id)


def pool_reps(db: Session, branch_id: int) -> list[dict]:
    from src.models.user import User

    users = db.scalars(select(User).where(User.active.is_(True)).order_by(User.full_name)).all()
    return [{"id": u.id, "name": u.full_name or u.username} for u in users
            if u.branch_id == branch_id or str(branch_id) in (u.branch_ids or "").split(",")]


def _pool_users(db: Session, pool_id: int) -> list[str]:
    names = []
    for r, emp in db.execute(select(EmployeeCommissionRule, Employee)
                             .join(Employee, Employee.id == EmployeeCommissionRule.employee_id)
                             .where(EmployeeCommissionRule.active.is_(True),
                                    EmployeeCommissionRule.basis == CommissionBasis.pool)).all():
        if pool_id in _pool_ids(r.pools):
            names.append(emp.name)
    return names


def save_pools(db: Session, *, branch_id: int, year: int, month: int, rows: list[dict],
               actor_user_id: int) -> None:
    _check_month(year, month)
    cy, cm = collection_month(year, month)
    run = current_run(db, branch_id=branch_id, year=year, month=month)
    if run is not None and run.status == PayrollRunStatus.posted:
        raise SalaryError("مرتبات هذا الشهر مُرحّلة — ألغِ الترحيل أولاً.")
    existing = {p.id: p for p in db.scalars(select(CommissionPool).where(
        CommissionPool.branch_id == branch_id, CommissionPool.active.is_(True))).all()}
    keep: set[int] = set()
    seen: set[str] = set()
    for order, row in enumerate(rows or []):
        name = (row.get("name") or "").strip()[:80]
        if not name:
            raise SalaryError("اكتب اسم الجهة.")
        if name in seen:
            raise SalaryError(f"الجهة «{name}» مكررة.")
        seen.add(name)
        poly, white = to_money(_d(row.get("poly"))), to_money(_d(row.get("white")))
        if poly < 0 or white < 0:
            raise SalaryError("لا يمكن إدخال قيمة سالبة.")
        pid = row.get("id")
        rep = int(row["rep_user_id"]) if row.get("rep_user_id") else None
        pool = existing.get(int(pid)) if pid else None
        if pool is None:
            pool = CommissionPool(branch_id=branch_id, name=name, sort_order=order,
                                  rep_user_id=rep)
            db.add(pool)
            db.flush()
        else:
            pool.name = name
            pool.sort_order = order
            pool.rep_user_id = rep
        keep.add(pool.id)
        manual = bool(row.get("manual")) if rep else False
        amount = _stored(db, pool.id, cy, cm)
        if rep and not manual:
            if amount is not None:
                amount.manual = False
            continue
        if amount is None:
            db.add(CommissionPoolAmount(pool_id=pool.id, year=cy, month=cm, poly=poly,
                                        white=white, manual=manual, actor_user_id=actor_user_id))
        else:
            amount.poly, amount.white, amount.actor_user_id = poly, white, actor_user_id
            amount.manual = manual
    for pid, pool in existing.items():
        if pid in keep:
            continue
        users = _pool_users(db, pid)
        if users:
            raise SalaryError(f"لا يمكن حذف «{pool.name}» — عليها عمولة {'، '.join(users)}.")
        pool.active = False
    db.flush()
    audit_service.record(db, action="commission_pool.save", actor_user_id=actor_user_id,
                         entity_type="branch", entity_id=branch_id,
                         after={"period": f"{year}-{month:02d}",
                                "rows": [{"name": r.get("name"), "poly": str(r.get("poly")),
                                          "white": str(r.get("white"))} for r in rows or []]})
    if run is not None:
        calculate(db, branch_id=branch_id, year=year, month=month, actor_user_id=actor_user_id)
