from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.services.numbering import next_document_number
from src.models.customer import Customer, CustomerAccount
from src.models.ledger import Account, AccountType, Direction
from src.services import audit_service


@dataclass
class CreateResult:
    customer: Customer
    duplicate_phone_customer_ids: list[int]


def _next_code(db: Session) -> str:
    return next_document_number(db, Customer, "CUST", column=Customer.code, width=6)


class CustomerError(Exception):
    pass


NO_RECEIVABLE_TYPES = {"plumber", "سباك"}


def _norm_type(value) -> str:
    return getattr(value, "value", value) or ""


def open_account(db: Session, customer: Customer, *, family: str | None = None) -> CustomerAccount:
    from src.models.org import Territory
    from src.services import org_service

    territory = db.get(Territory, customer.territory_id) if customer.territory_id else None
    branch_id = org_service.resolve_branch_id(
        db,
        customer.branch_id or (territory.branch_id if territory is not None else None),
    )
    account = Account(
        account_type=AccountType.customer_receivable,
        owner_ref=None,
        normal_side=Direction.debit,
        branch_id=branch_id,
    )
    db.add(account)
    db.flush()
    cust_account = CustomerAccount(
        customer_id=customer.id, account_id=account.id, family=family)
    db.add(cust_account)
    db.flush()
    account.owner_ref = cust_account.id
    from src.services import chart_service

    chart_service.place_party_account(db, account, kind="customer", name=customer.name,
                                      code=customer.code, family=family)
    db.flush()
    return cust_account


def ensure_account(db: Session, customer: Customer) -> tuple[CustomerAccount | None, bool]:
    from src.services import customer_merge_service

    try:
        acc = customer_merge_service.receivable_account(db, customer.id)
    except customer_merge_service.MergeError:
        return None, False
    if acc is not None:
        return acc, False
    return open_account(db, customer), True


def require_account(db: Session, customer_id: int, *, family: str | None = None) -> CustomerAccount:
    from src.services import customer_merge_service

    customer = db.get(Customer, customer_id)
    if customer is None:
        raise CustomerError("العميل غير موجود.")
    try:
        acc = customer_merge_service.receivable_account(db, customer_id, family)
    except customer_merge_service.MergeError:
        if not family or not _keeps_own_family_accounts(db, customer):
            raise
        return _family_account(db, customer, family)
    if acc is not None:
        if family and acc.family != family and _keeps_own_family_accounts(db, customer):
            return _family_account(db, customer, family)
        return acc
    if _norm_type(customer.customer_type) in NO_RECEIVABLE_TYPES:
        raise CustomerError(
            f"«{customer.name}» عميل من نوع «سباك» — لا يُفتح له حساب ذمم ولا يُباع له. "
            "إن كان سيشتري فغيّر نوع العميل أولاً."
        )
    if getattr(customer, "supplier_id", None):
        from src.models.supplier import SupplierAccount

        payable = db.scalar(select(SupplierAccount.account_id).where(
            SupplierAccount.supplier_id == customer.supplier_id))
        if payable is not None:
            link = CustomerAccount(customer_id=customer.id, account_id=payable)
            db.add(link)
            db.flush()
            return link
    return open_account(db, customer, family=family)


def _family_account(db: Session, customer: Customer, family: str) -> CustomerAccount:
    from src.models.ledger import LedgerLine

    for link in db.scalars(select(CustomerAccount).where(
            CustomerAccount.customer_id == customer.id,
            CustomerAccount.family.is_(None)).order_by(CustomerAccount.id)).all():
        account = db.get(Account, link.account_id)
        if account is None or account.account_type != AccountType.customer_receivable:
            continue
        shared = db.scalar(select(func.count()).select_from(CustomerAccount).where(
            CustomerAccount.account_id == link.account_id)) or 0
        used = db.scalar(select(func.count()).select_from(LedgerLine).where(
            LedgerLine.account_id == link.account_id)) or 0
        if shared != 1 or used:
            continue
        link.family = family
        account.name = f"{' '.join(customer.name.split())} {family}"[:160]
        want = f"{customer.code}-{family}"[:40]
        if account.code in (None, customer.code) and db.scalar(
                select(Account.id).where(Account.code == want)) is None:
            account.code = want
        db.flush()
        return link
    return open_account(db, customer, family=family)


def _keeps_own_family_accounts(db: Session, customer: Customer) -> bool:
    from src.models.supplier import SupplierAccount

    if _norm_type(customer.customer_type) in {"employee", "internal"}:
        return False
    if getattr(customer, "supplier_id", None):
        return False
    linked = db.scalar(select(func.count()).select_from(CustomerAccount).join(
        SupplierAccount, SupplierAccount.account_id == CustomerAccount.account_id).where(
        CustomerAccount.customer_id == customer.id))
    return not linked


AFTER_SALES_TYPES = {"plumber"}


def is_after_sales_type(customer_type) -> bool:
    return _norm_type(customer_type) in AFTER_SALES_TYPES


def assert_rep_matches_type(db: Session, *, customer_type: str, rep_id: int | None) -> None:
    if not is_after_sales_type(customer_type) or rep_id is None:
        return
    raise CustomerError(
        "العميل من نوع «سباك» لا يُسنَد إليه مندوب بيع؛ يُحدَّد له مندوب خدمة ما بعد البيع."
    )


def branch_has_reps(db: Session, branch_id: int | None) -> bool:
    from src.models.role import Role, RoleName
    from src.models.user import User

    stmt = (select(User.id).join(Role, Role.id == User.role_id)
            .where(Role.name.in_((RoleName.sales_rep, RoleName.rep_supervisor)),
                   User.active.is_(True)))
    if branch_id is not None:
        stmt = stmt.where(User.branch_id == branch_id)
    return db.scalar(stmt.limit(1)) is not None


def customer_branch_id(db: Session, *, branch_id: int | None,
                       territory_id: int | None) -> int | None:
    if branch_id is not None:
        return branch_id
    if territory_id is None:
        return None
    from src.models.org import Territory

    territory = db.get(Territory, territory_id)
    return territory.branch_id if territory is not None else None


def assert_not_twin(db: Session, *, name: str, branch_id: int | None, customer_type,
                    exclude_id: int | None = None) -> None:
    from src.services import customer_merge_service

    skip = customer_merge_service.NOT_TRADE_TYPES | NO_RECEIVABLE_TYPES
    if is_after_sales_type(customer_type) or _norm_type(customer_type) in skip:
        return

    hits = customer_merge_service.twin_cards(db, branch_id, name, exclude_id)
    if not hits:
        return
    plain = [c for c, f in hits if f is None]
    other = (plain or [c for c, _ in hits])[0]
    raise CustomerError(
        f"العميل «{other.name}» مسجَّل في الفرع نفسه، وحسابا الأبيض والبولي يُفتحان على كارت واحد؛"
        f" لا يمكن تسجيل كارت آخر باسم «{name.strip()}». افتح كارت «{other.name}» وعدّل اسمه"
        " إن لزم.")


def sync_account_names(db: Session, customer: Customer, old_name: str | None) -> None:
    old = " ".join(str(old_name or "").split())
    new = " ".join(str(customer.name or "").split())
    if not old or old == new:
        return
    for link in db.scalars(select(CustomerAccount).where(
            CustomerAccount.customer_id == customer.id)).all():
        account = db.get(Account, link.account_id)
        if account is None or account.account_type == AccountType.supplier_payable:
            continue
        shown = " ".join(str(account.name or "").split())
        fam = link.family
        if shown == old or (fam and shown == f"{old} {fam}"):
            account.name = (f"{new} {fam}" if fam else new)[:160]


def assert_service_rep(db: Session, *, service_rep_id: int, branch_id: int | None) -> None:
    from src.models.role import Role, RoleName
    from src.models.user import User

    rep = db.get(User, service_rep_id)
    role = db.get(Role, rep.role_id) if rep else None
    if rep is None or role is None or role.name != RoleName.after_sales_staff:
        raise CustomerError("مندوب الخدمة يجب أن يكون من مناديب خدمة ما بعد البيع.")
    if not rep.active:
        raise CustomerError(f"مندوب الخدمة «{rep.full_name}» موقوف.")
    if branch_id is not None and rep.branch_id is not None and rep.branch_id != branch_id:
        raise CustomerError(f"مندوب الخدمة «{rep.full_name}» ليس من فرع العميل.")


def create_customer(
    db: Session,
    *,
    name: str,
    customer_type: str,
    rep_id: int | None,
    territory_id: int,
    phone: str | None,
    actor_user_id: int,
    service_rep_id: int | None = None,
    branch_id: int | None = None,
) -> CreateResult:
    assert_rep_matches_type(db, customer_type=customer_type, rep_id=rep_id)
    if is_after_sales_type(customer_type):
        if service_rep_id is None:
            raise CustomerError("يرجى تحديد مندوب خدمة ما بعد البيع للعميل من نوع «سباك».")
    elif rep_id is None and branch_has_reps(
            db, customer_branch_id(db, branch_id=branch_id, territory_id=territory_id)):
        raise CustomerError("يرجى تحديد مندوب البيع.")
    if service_rep_id is not None:
        assert_service_rep(db, service_rep_id=service_rep_id,
                           branch_id=customer_branch_id(db, branch_id=branch_id,
                                                        territory_id=territory_id))
    assert_not_twin(db, name=name, customer_type=customer_type, branch_id=customer_branch_id(
        db, branch_id=branch_id, territory_id=territory_id))
    dup_ids: list[int] = []
    if phone:
        dup_ids = list(
            db.scalars(select(Customer.id).where(Customer.phone == phone)).all()
        )

    customer = Customer(
        code=_next_code(db),
        name=name,
        branch_id=customer_branch_id(db, branch_id=branch_id, territory_id=territory_id),
        customer_type=customer_type,
        phone=phone,
        rep_id=rep_id,
        service_rep_id=service_rep_id,
        territory_id=territory_id,
    )
    db.add(customer)
    db.flush()

    if _norm_type(customer_type) not in NO_RECEIVABLE_TYPES:
        open_account(db, customer)

    audit_service.record(
        db,
        action="customer.create",
        actor_user_id=actor_user_id,
        entity_type="customer",
        entity_id=customer.id,
        after={"code": customer.code, "rep_id": rep_id, "service_rep_id": service_rep_id,
               "territory_id": territory_id},
    )
    return CreateResult(customer=customer, duplicate_phone_customer_ids=dup_ids)


def delete_customer(db: Session, *, customer: Customer, actor_user_id: int) -> None:
    from src.models.cheque import Cheque
    from src.models.inspection import Inspection
    from src.models.ledger import LedgerLine
    from src.models.loyalty import Coupon, PointRecord
    from src.models.sales import SalesInvoice
    from src.models.voucher import Voucher

    blockers: list[str] = []
    checks = [
        ("فواتير بيع", select(func.count()).select_from(SalesInvoice)
         .where(SalesInvoice.customer_id == customer.id)),
        ("سندات", select(func.count()).select_from(Voucher)
         .where(Voucher.customer_id == customer.id)),
        ("شيكات", select(func.count()).select_from(Cheque)
         .where(Cheque.customer_id == customer.id)),
        ("معاينات", select(func.count()).select_from(Inspection)
         .where(Inspection.customer_id == customer.id)),
        ("نقاط ولاء", select(func.count()).select_from(PointRecord)
         .where(PointRecord.customer_id == customer.id)),
        ("كوبونات", select(func.count()).select_from(Coupon)
         .where(Coupon.customer_id == customer.id)),
    ]
    for label, stmt in checks:
        if (db.scalar(stmt) or 0) > 0:
            blockers.append(label)

    link = db.scalar(select(CustomerAccount).where(CustomerAccount.customer_id == customer.id))
    if link is not None:
        moved = db.scalar(select(func.count()).select_from(LedgerLine)
                          .where(LedgerLine.account_id == link.account_id)) or 0
        if moved:
            blockers.append("حركات على الحساب")

    if blockers:
        raise CustomerError(
            "لا يمكن حذف العميل نهائياً لوجود " + "، ".join(blockers)
            + ". يمكنك إلغاء تفعيله بدلاً من الحذف."
        )

    audit_service.record(
        db, action="customer.delete", actor_user_id=actor_user_id,
        entity_type="customer", entity_id=customer.id,
        before={"code": customer.code, "name": customer.name},
    )
    if link is not None:
        account = db.get(Account, link.account_id)
        db.delete(link)
        db.flush()
        if account is not None:
            db.delete(account)
    db.delete(customer)
    db.flush()


def reassign_customer(
    db: Session,
    *,
    customer: Customer,
    new_rep_id: int | None,
    new_territory_id: int,
    actor_user_id: int,
) -> Customer:
    before = {"rep_id": customer.rep_id, "territory_id": customer.territory_id}
    customer.rep_id = new_rep_id
    customer.territory_id = new_territory_id
    db.flush()
    audit_service.record(
        db,
        action="customer.reassign",
        actor_user_id=actor_user_id,
        entity_type="customer",
        entity_id=customer.id,
        before=before,
        after={"rep_id": new_rep_id, "territory_id": new_territory_id},
    )
    return customer
