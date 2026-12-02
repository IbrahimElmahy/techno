from __future__ import annotations

import json
import sys
from pathlib import Path

from sqlalchemy import select

from src.core.db import SessionLocal
from src.models.ledger import Account, AccountNature, AccountType, Direction
from src.models.org import Branch
from src.services.income_statement_service import norm

CHART = Path(__file__).with_name("unified_chart.json")

FACTORY_BRANCH = "السادات"

BY_NAME: dict[str, str | tuple[str, str]] = {
    "الخزينة": ("1212", "1213"),
    "البنوك": "1215",
    "العملاء": ("1221", "1222"),
    "شيكات عملاء تحت التحصيل": "1223",
    "اوراق قبض": "1223",
    "بضاعة اول المدة": ("1235", "1236"),
    "المخزون": ("1235", "1236"),
    "تحويلات مخازن فروع": "1252",
    "اعتمادات مستندية": "1238",
    "خطابات ضمان": "1243",
    "ذمم الموظفين": "124",
    "سلف العاملين": "124",
    "مدينون متنوعون": "124",
    "مراكز تشغيل": "124",
    "فروق عملة": "124",
    "خصم مؤجل بيع": "124",
    "ضريبة القيمة المضافة على المشتريات": "1244",
    "تحويلات نقدية فروع": "1251",
    "الاصول الثابتة": "111",
    "مجمع اهلاكات اصول": "112",
    "مشروعات تحت التنفيذ": ("1131", "1132"),
    "راس المال": "2111",
    "استثمار": "2111",
    "مخصصات": "2113",
    "ارباح وخسائر مرحلة": "2121",
    "ارباح وخسائر الفترة": "2122",
    "جاري الشركاء": "2123",
    "المسحوبات": "2123",
    "الموردون": ("2221", "2222"),
    "اوراق دفع": "2223",
    "مصروفات مستحقة": "2225",
    "التزامات العاملين": "2225",
    "ضرائب المبيعات": "2226",
    "ضريبة القيمة المضافة المستحقة": "2226",
    "ضرائب مستقطعة من الغير": "2227",
    "ضرائب الدخل": "2227",
    "تامينات اجتماعية - التزامات": "2228",
    "دائنون متنوعون": "222",
    "خصم مؤجل شراء": "222",
    "الحسابات الدائنه": "222",
    "تكاليف صناعية خامات": "3111",
    "اجور ومرتبات تشغيل": "3121",
    "مصروفات تشغيل": "313",
    "مصروفات تامينات": "3135",
    "اهلاكات اصول الفترة": ("3134", "3226"),
    "مصروف الاهلاك": "3226",
    "تكلفة المبيعات": ("3141", "3142"),
    "تقدير تكلفة انتاج تام": "314",
    "فروق مخزون": "3143",
    "اجور ومرتبات ادارية": "3211",
    "رواتب": "3211",
    "تامينات اجتماعية - مصروفات": "3212",
    "حصة الشركة في التامينات الاجتماعية": "3212",
    "تحت راتب م سامح": "321",
    "مصروفات عمومية": "322",
    "المصروفات الثابتة": ("313", "322"),
    "مصروفات ثابتة": ("313", "322"),
    "المصروفات المتغيرة": ("313", "322"),
    "مصروفات متغيرة": ("313", "322"),
    "المصروفات الراسمالية": "322",
    "مصروفات راسمالية": "322",
    "ضرائب مخصومة عند المنبع": "3227",
    "فروق تقريب": "322",
    "فوائد بنكية - مصروفات": "3411",
    "مصروفات بنكية": "3412",
    "المشتريات": ("3501", "3503"),
    "مصروف المشتريات": "353",
    "مردودات المشتريات": ("3511", "3512"),
    "خصم مكتسب": "3521",
    "المبيعات": ("4111", "4112"),
    "ايرادات اخرى": "412",
    "فوائد بنكية - ايراد": "412",
    "مرتجع مصروفات": "412",
    "مردودات المبيعات": ("4211", "4212"),
    "خصم مسموح به": "4311",
    "خسائر بيع اصول ثابتة": "322",
    "خسائر هبوط قيمة الاصول": "322",
    "ارباح بيع اصول ثابتة": "412",
}

BY_TYPE: dict[AccountType, str] = {
    AccountType.custody: "1214",
    AccountType.treasury: "1213",
    AccountType.customer_receivable: "1222",
    AccountType.supplier_payable: "222",
    AccountType.opening_balance_equity: "21",
    AccountType.sales_revenue: "41",
    AccountType.purchases_expense: "350",
    AccountType.loyalty_expense: "3324",
}


def _key(name: str) -> str:
    n = norm(name)
    if n.startswith(norm("جاري الشركاء")):
        return norm("جاري الشركاء")
    return n


_NAMES = {norm(k): v for k, v in BY_NAME.items()}


def target_for(acc: Account, branch: str | None) -> str | None:
    if acc.account_type != AccountType.user_defined and not acc.name:
        return BY_TYPE.get(acc.account_type)
    hit = _NAMES.get(_key(acc.name or ""))
    if hit is None:
        return BY_TYPE.get(acc.account_type)
    if isinstance(hit, tuple):
        return hit[0] if branch == FACTORY_BRANCH else hit[1]
    return hit


def run(commit: bool) -> None:
    rows = json.loads(CHART.read_text(encoding="utf-8"))
    db = SessionLocal()
    try:
        branches = dict(db.execute(select(Branch.id, Branch.name)).all())
        roots = list(db.scalars(select(Account).where(Account.parent_id.is_(None))
                                .order_by(Account.id)).all())
        plan: list[tuple[Account, str]] = []
        unmapped: list[Account] = []
        for acc in roots:
            if acc.code in {r[0] for r in rows}:
                continue
            tgt = target_for(acc, branches.get(acc.branch_id))
            if tgt is None:
                unmapped.append(acc)
            else:
                plan.append((acc, tgt))

        nodes: dict[str, Account] = {}
        created = 0
        for code, name, parent, nature, side in rows:
            node = db.scalar(select(Account).where(Account.code == code))
            if node is None:
                node = Account(account_type=AccountType.user_defined, code=code, name=name,
                               nature=AccountNature(nature), normal_side=Direction(side),
                               is_system=True, branch_id=None)
                db.add(node)
                created += 1
            elif node.nature != AccountNature(nature) or node.account_type != AccountType.user_defined:
                raise SystemExit(f"code {code} already used by account {node.id} ({node.name})")
            node.name = name
            node.parent_id = nodes[parent].id if parent else None
            db.flush()
            nodes[code] = node

        for acc, tgt in plan:
            acc.parent_id = nodes[tgt].id
        db.flush()
        parents = set(db.scalars(select(Account.parent_id).where(
            Account.parent_id.in_([n.id for n in nodes.values()]))).all())
        for node in nodes.values():
            node.is_postable = node.id not in parents
        db.flush()

        print(f"nodes created: {created} / {len(rows)}")
        print(f"roots moved: {len(plan)}")
        for acc, tgt in plan:
            print(f"  {acc.id} | {branches.get(acc.branch_id) or 'كل الفروع'} | {acc.code or ''} | "
                  f"{acc.name or acc.account_type.value} -> {tgt} {nodes[tgt].name}")
        print(f"unmapped: {len(unmapped)}")
        for acc in unmapped:
            print(f"  {acc.id} | {acc.code} | {acc.name} | {acc.account_type.value}")
        if commit:
            db.commit()
            print("COMMITTED")
        else:
            db.rollback()
            print("dry run — pass --commit to apply")
    finally:
        db.close()


if __name__ == "__main__":
    run("--commit" in sys.argv[1:])
