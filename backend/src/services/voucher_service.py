from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.services import numbering

from src.core.money import ZERO, to_money
from src.models.customer import Customer, CustomerAccount
from src.services import customer_merge_service
from src.services.customer_merge_service import MergeError
from src.models.ledger import Account, AccountNature, AccountType, Direction, LedgerEntry, PartnerKind
from src.models.role import RoleName
from src.models.supplier import Supplier, SupplierAccount
from src.models.user import User
from src.models.voucher import Voucher, VoucherKind
from src.models.warehouse import Custody
from src.services import account_resolver, audit_service, ledger_service, treasury_service
from src.services.ledger_service import LineInput
from src.auth.branch_scope import branch_for

_PREFIX = {
    VoucherKind.receipt: "RCV",
    VoucherKind.payment: "PAY",
    VoucherKind.rep_handover: "HND",
    VoucherKind.expense: "EXP",
    VoucherKind.cash_transfer: "TRF",
    VoucherKind.partner_withdraw: "PWD",
    VoucherKind.partner_deposit: "PDP",
}


class VoucherError(Exception):
    pass


def _doc_number(db: Session, kind: VoucherKind) -> str:
    return numbering.next_document_number(
        db, Voucher, _PREFIX[kind], where=Voucher.kind == kind)


def _positive(amount) -> Decimal:
    value = to_money(amount)
    if value <= ZERO:
        raise VoucherError("يجب أن تكون قيمة السند أكبر من صفر.")
    return value


def _customer_account(db: Session, customer_id: int, family: str | None = None) -> CustomerAccount:
    if db.get(Customer, customer_id) is None:
        raise VoucherError("العميل غير موجود.")
    from src.services import customer_service

    try:
        acc = (customer_service.require_account(db, customer_id, family=family) if family
               else customer_merge_service.receivable_account(db, customer_id, family))
    except (MergeError, customer_service.CustomerError) as exc:
        raise VoucherError(str(exc)) from exc
    if acc is None:
        raise VoucherError("العميل ليس له حساب ذمم.")
    return acc


def _customer_accounts(db: Session, customer_id: int) -> list[CustomerAccount]:
    return list(db.scalars(select(CustomerAccount).where(
        CustomerAccount.customer_id == customer_id)).all())


def _split_across_lines(db: Session, accounts: list[CustomerAccount], amount: Decimal):
    owing = [(a, to_money(ledger_service.balance_of(db, a.account_id))) for a in accounts]
    balances = [(a, b) for a, b in owing if b > ZERO]
    total = sum((b for _, b in balances), ZERO)
    if total <= ZERO:
        main = sorted(accounts, key=lambda a: a.id)[0]
        return [(main, to_money(amount))]
    out = []
    running = ZERO
    for acc, bal in balances[:-1]:
        share = to_money(amount * bal / total)
        running += share
        out.append((acc, share))
    out.append((balances[-1][0], to_money(amount - running)))
    return [(a, v) for a, v in out if v > ZERO]


def _supplier_account(db: Session, supplier_id: int) -> SupplierAccount:
    if db.get(Supplier, supplier_id) is None:
        raise VoucherError("المورد غير موجود.")
    acc = db.scalar(select(SupplierAccount).where(SupplierAccount.supplier_id == supplier_id))
    if acc is None:
        raise VoucherError("المورد ليس له حساب ذمم.")
    return acc


def _branch_of_money(db: Session, treasury_id: int | None,
                     *account_ids: int | None) -> int | None:
    if treasury_id:
        from src.models.treasury import Treasury

        t = db.get(Treasury, treasury_id)
        if t is not None and t.branch_id:
            return t.branch_id
    for acc_id in account_ids:
        acc = db.get(Account, acc_id) if acc_id else None
        if acc is not None and acc.branch_id:
            return acc.branch_id
    return None


def _create(
    db: Session, *, kind: VoucherKind, amount: Decimal, cash_account_id: int,
    party_account_id: int, debit_account_id: int, credit_account_id: int,
    actor_user_id: int, voucher_date: date | None, description: str | None,
    reference: str | None, payment_method: str | None, entry_type: str, statement: str,
    customer_id: int | None = None, supplier_id: int | None = None,
    rep_user_id: int | None = None, reverses_id: int | None = None,
    treasury_id: int | None = None, to_treasury_id: int | None = None,
    family: str | None = None,
    credit_split: list[tuple[int, Decimal]] | None = None,
    client_uuid: str | None = None,
    cost_center_id: int | None = None,
    cost_center_distribution: dict | None = None,
    statement1: str | None = None,
    external_document_number: str | None = None,
    replacing: dict | None = None,
) -> Voucher:
    voucher = Voucher(
        document_number=_doc_number(db, kind) if replacing is None
        else replacing["document_number"], kind=kind, amount=amount,
        customer_id=customer_id, supplier_id=supplier_id, rep_user_id=rep_user_id,
        cash_account_id=cash_account_id, party_account_id=party_account_id,
        treasury_id=treasury_id, to_treasury_id=to_treasury_id,
        cost_center_id=cost_center_id,
        voucher_date=voucher_date or date.today(), payment_method=payment_method,
        reference=reference, description=description, ledger_entry_id=None,
        reverses_id=reverses_id, actor_user_id=actor_user_id, family=family,
        statement1=statement1,
        external_document_number=external_document_number,
        branch_id=branch_for(db, actor_user_id=actor_user_id)
        or _branch_of_money(db, treasury_id, cash_account_id, party_account_id),
        client_uuid=client_uuid,
    )
    if replacing is not None:
        voucher.id = replacing["id"]
        voucher.client_uuid = replacing["client_uuid"]
        voucher.created_at = replacing["created_at"]
        voucher.branch_id = replacing["branch_id"]
    db.add(voucher)
    db.flush()
    if customer_id is not None:
        v_partner_kind, v_partner_id = PartnerKind.customer, customer_id
    elif supplier_id is not None:
        v_partner_kind, v_partner_id = PartnerKind.supplier, supplier_id
    else:
        v_partner_kind, v_partner_id = None, None
    entry = ledger_service.post_entry(
        db, entry_type=entry_type, actor_user_id=actor_user_id,
        description=description or statement,
        entry_date=voucher.voucher_date,
        rep_id=rep_user_id, branch_id=voucher.branch_id,
        partner_kind=v_partner_kind, partner_id=v_partner_id,
        cost_center_id=cost_center_id,
        cost_center_distribution=cost_center_distribution,
        lines=[
            LineInput(debit_account_id, Direction.debit, amount, statement=statement),
            *(
                [LineInput(acc_id, Direction.credit, part, statement=statement)
                 for acc_id, part in credit_split]
                if credit_split
                else [LineInput(credit_account_id, Direction.credit, amount, statement=statement)]
            ),
        ],
    )
    voucher.ledger_entry_id = entry.id
    db.flush()
    if replacing is not None:
        return voucher
    audit_service.record(
        db, action=f"voucher.{kind.value}", actor_user_id=actor_user_id,
        entity_type="voucher", entity_id=voucher.id,
        after={"doc": voucher.document_number, "amount": str(amount)},
    )
    return voucher


def _cash_side(
    db: Session, *, actor_role: RoleName, actor_user_id: int, treasury_id: int | None,
    family: str | None = None, keep_cash_account_id: int | None = None,
    custody_id: int | None = None,
) -> tuple[int, int | None]:
    if custody_id is not None and actor_role != RoleName.sales_rep:
        box = db.get(Custody, custody_id)
        if box is None or box.account_id is None or box.rep_id is None:
            raise VoucherError("صندوق المندوب غير موجود.")
        if not box.active:
            raise VoucherError("صندوق المندوب موقوف.")
        return box.account_id, None
    if actor_role == RoleName.sales_rep:
        if keep_cash_account_id is not None and treasury_id is None:
            return keep_cash_account_id, None
        try:
            return account_resolver.resolve_cash_account(
                db, role=actor_role, user_id=actor_user_id, family=family).id, None
        except account_resolver.AccountResolutionError as exc:
            raise VoucherError(str(exc)) from exc
    if treasury_id is None:
        from src.models.treasury import Treasury
        from src.models.user import User

        from src.auth.branch_scope import user_branch

        own_branch = user_branch(db.get(User, actor_user_id))
        if own_branch:
            own = db.scalar(select(Treasury).where(
                Treasury.branch_id == own_branch, Treasury.active.is_(True)
            ).order_by(Treasury.id))
            if own is not None:
                return own.account_id, own.id
    treasury = treasury_service.resolve(db, treasury_id)
    return treasury.account_id, treasury.id


def _receipt_rep(
    db: Session, *, customer_id: int, actor_user_id: int, actor_role: RoleName,
    rep_user_id: int | None,
) -> int | None:
    if actor_role == RoleName.sales_rep:
        return actor_user_id
    if rep_user_id is not None:
        if db.get(User, rep_user_id) is None:
            raise VoucherError("المندوب غير موجود.")
        return rep_user_id
    customer = db.get(Customer, customer_id)
    return customer.rep_id if customer is not None else None


def _owner_of_account(db: Session, account_id: int | None) -> tuple[str, int, str | None] | None:
    if not account_id:
        return None
    sa = db.scalar(select(SupplierAccount).where(SupplierAccount.account_id == account_id))
    if sa is not None:
        return "supplier", sa.supplier_id, None
    ca = db.scalar(select(CustomerAccount).where(CustomerAccount.account_id == account_id))
    if ca is not None:
        return "customer", ca.customer_id, ca.family
    return None


def _receipt_label(db: Session, customer_id: int) -> str:
    name = getattr(db.get(Customer, customer_id), "name", None)
    return f"تحصيل من العميل {name}" if name else "تحصيل من عميل"


def create_receipt(
    db: Session, *, customer_id: int | None = None, amount, actor_user_id: int,
    actor_role: RoleName, supplier_id: int | None = None, account_id: int | None = None,
    voucher_date: date | None = None, description: str | None = None,
    reference: str | None = None, payment_method: str | None = None,
    treasury_id: int | None = None, family: str | None = None,
    on_total: bool = False, client_uuid: str | None = None,
    cost_center_id: int | None = None, statement1: str | None = None,
    external_document_number: str | None = None,
    rep_user_id: int | None = None,
    replacing: dict | None = None,
    keep_cash_account_id: int | None = None,
    custody_id: int | None = None,
) -> Voucher:
    value = _positive(amount)
    if len([x for x in (customer_id, supplier_id, account_id) if x]) != 1:
        raise VoucherError("اختر طرفاً واحداً للسند: عميل أو مورد أو حساب.")
    owner = _owner_of_account(db, account_id)
    if owner is not None:
        account_id = None
        if owner[0] == "customer":
            customer_id, family, on_total = owner[1], owner[2], False
        else:
            supplier_id = owner[1]
    if customer_id is None and custody_id is not None:
        raise VoucherError("صندوق المندوب متاح لسندات العملاء فقط.")
    if customer_id is None:
        return _party_voucher(
            db, receipt=True, value=value, supplier_id=supplier_id, account_id=account_id,
            actor_user_id=actor_user_id, actor_role=actor_role, treasury_id=treasury_id,
            voucher_date=voucher_date, description=description, reference=reference,
            payment_method=payment_method, cost_center_id=cost_center_id,
            statement1=statement1, external_document_number=external_document_number,
            replacing=replacing)
    rep_id = _receipt_rep(db, customer_id=customer_id, actor_user_id=actor_user_id,
                          actor_role=actor_role, rep_user_id=rep_user_id)
    cash_account_id, safe_id = _cash_side(
        db, actor_role=actor_role, actor_user_id=actor_user_id, treasury_id=treasury_id,
        family=family, keep_cash_account_id=keep_cash_account_id, custody_id=custody_id)
    if custody_id is not None and rep_user_id is None and actor_role != RoleName.sales_rep:
        rep_id = db.get(Custody, custody_id).rep_id

    accounts = _customer_accounts(db, customer_id)
    if on_total and family is None and len(accounts) > 1:
        parts = _split_across_lines(db, accounts, value)
        return _create(
            db, kind=VoucherKind.receipt, amount=value, cash_account_id=cash_account_id,
            party_account_id=max(parts, key=lambda p: p[1])[0].account_id,
            debit_account_id=cash_account_id,
            credit_account_id=parts[0][0].account_id, actor_user_id=actor_user_id,
            voucher_date=voucher_date, description=description, reference=reference,
            payment_method=payment_method, entry_type="receipt",
            statement=f"{_receipt_label(db, customer_id)} — على إجمالي المديونية",
            customer_id=customer_id, treasury_id=safe_id,
            credit_split=[(a.account_id, v) for a, v in parts],
            family=None,
            client_uuid=client_uuid, statement1=statement1, external_document_number=external_document_number,
            cost_center_id=cost_center_id, rep_user_id=rep_id, replacing=replacing,
        )

    party = _customer_account(db, customer_id, family)
    return _create(
        db, kind=VoucherKind.receipt, amount=value, cash_account_id=cash_account_id,
        party_account_id=party.account_id, debit_account_id=cash_account_id,
        credit_account_id=party.account_id, actor_user_id=actor_user_id,
        voucher_date=voucher_date, description=description, reference=reference,
        payment_method=payment_method, entry_type="receipt",
        statement=_receipt_label(db, customer_id) + (f" — {family}" if family else ""),
        customer_id=customer_id, treasury_id=safe_id, family=family,
        client_uuid=client_uuid, rep_user_id=rep_id,
        cost_center_id=cost_center_id, statement1=statement1, external_document_number=external_document_number,
        replacing=replacing,
    )


_CUSTOMER_ROLE = {"employee": "موظف", "internal": "فرع", "owner": "مالك"}


def _party_voucher(
    db: Session, *, receipt: bool, value: Decimal, actor_user_id: int, actor_role: RoleName,
    customer_id: int | None = None, supplier_id: int | None = None,
    account_id: int | None = None, family: str | None = None,
    treasury_id: int | None = None, voucher_date: date | None = None,
    description: str | None = None, reference: str | None = None,
    payment_method: str | None = None, cost_center_id: int | None = None,
    statement1: str | None = None, external_document_number: str | None = None,
    replacing: dict | None = None, custody_id: int | None = None,
) -> Voucher:
    given = [x for x in (customer_id, supplier_id, account_id) if x]
    if len(given) != 1:
        raise VoucherError("اختر طرفاً واحداً للسند: عميل أو مورد أو حساب.")
    party_name = ""
    if customer_id:
        cust = db.get(Customer, customer_id)
        if cust is None:
            raise VoucherError("العميل غير موجود.")
        party_account = _customer_account(db, customer_id, family).account_id
        role = _CUSTOMER_ROLE.get(str(getattr(cust.customer_type, "value", cust.customer_type)),
                                  "عميل")
        party_name = f"{role} {cust.name}"
    elif supplier_id:
        sup = db.get(Supplier, supplier_id)
        party_account = _supplier_account(db, supplier_id).account_id
        party_name = f"مورد {sup.name if sup else ''}"
    else:
        acc = db.get(Account, account_id)
        if acc is None or not acc.active:
            raise VoucherError("الحساب غير موجود.")
        if not acc.is_postable:
            raise VoucherError("لا يمكن الترحيل على حساب تجميعي — اختر حسابًا فرعيًا.")
        if acc.account_type == AccountType.treasury:
            raise VoucherError("هذا حساب خزنة — يتم النقل بين الخزن بـ«تحويل نقدي».")
        party_account = acc.id
        party_name = acc.name or acc.code or ""
    cash_account_id, safe_id = _cash_side(
        db, actor_role=actor_role, actor_user_id=actor_user_id, treasury_id=treasury_id,
        family=family, custody_id=custody_id)
    if not receipt:
        _assert_cash_available(db, cash_account_id, value)
    kind = VoucherKind.receipt if receipt else VoucherKind.payment
    return _create(
        db, kind=kind, amount=value, cash_account_id=cash_account_id,
        party_account_id=party_account,
        debit_account_id=cash_account_id if receipt else party_account,
        credit_account_id=party_account if receipt else cash_account_id,
        actor_user_id=actor_user_id, voucher_date=voucher_date,
        description=description or f"{'قبض من' if receipt else 'صرف إلى'} {party_name}".strip(),
        reference=reference, payment_method=payment_method,
        entry_type="receipt" if receipt else "payment",
        statement=f"{'قبض من' if receipt else 'صرف إلى'} {party_name}".strip(),
        customer_id=customer_id, supplier_id=supplier_id, treasury_id=safe_id,
        family=family if customer_id else None,
        cost_center_id=cost_center_id, statement1=statement1,
        external_document_number=external_document_number, replacing=replacing,
    )


def _assert_cash_available(db: Session, account_id: int, value: Decimal) -> None:
    available = ledger_service.balance_of(db, account_id)
    if value > available:
        raise VoucherError(
            f"الرصيد النقدي غير كافٍ — المتاح {available} والمطلوب صرفه {value}."
        )


def create_payment(
    db: Session, *, supplier_id: int | None = None, amount, actor_user_id: int,
    actor_role: RoleName, customer_id: int | None = None, account_id: int | None = None,
    family: str | None = None,
    voucher_date: date | None = None, description: str | None = None,
    reference: str | None = None, payment_method: str | None = None,
    treasury_id: int | None = None,
    cost_center_id: int | None = None, statement1: str | None = None,
    external_document_number: str | None = None,
    replacing: dict | None = None, custody_id: int | None = None,
) -> Voucher:
    value = _positive(amount)
    if len([x for x in (customer_id, supplier_id, account_id) if x]) != 1:
        raise VoucherError("اختر طرفاً واحداً للسند: عميل أو مورد أو حساب.")
    owner = _owner_of_account(db, account_id)
    if owner is not None:
        account_id = None
        if owner[0] == "customer":
            customer_id, family = owner[1], owner[2]
        else:
            supplier_id = owner[1]
    if supplier_id is None:
        return _party_voucher(
            db, receipt=False, value=value, customer_id=customer_id, account_id=account_id,
            family=family, actor_user_id=actor_user_id, actor_role=actor_role,
            treasury_id=treasury_id, voucher_date=voucher_date, description=description,
            reference=reference, payment_method=payment_method, cost_center_id=cost_center_id,
            statement1=statement1, external_document_number=external_document_number,
            replacing=replacing, custody_id=custody_id)
    party = _supplier_account(db, supplier_id)
    cash_account_id, safe_id = _cash_side(
        db, actor_role=actor_role, actor_user_id=actor_user_id, treasury_id=treasury_id,
        custody_id=custody_id)
    _assert_cash_available(db, cash_account_id, value)
    return _create(
        db, kind=VoucherKind.payment, amount=value, cash_account_id=cash_account_id,
        party_account_id=party.account_id, debit_account_id=party.account_id,
        credit_account_id=cash_account_id, actor_user_id=actor_user_id,
        voucher_date=voucher_date, description=description, reference=reference,
        payment_method=payment_method, entry_type="payment",
        statement=f"دفع للمورد {getattr(db.get(Supplier, supplier_id), 'name', '') or ''}".strip(),
        supplier_id=supplier_id, treasury_id=safe_id,
        cost_center_id=cost_center_id, statement1=statement1, external_document_number=external_document_number,
        replacing=replacing,
    )


def _asset_account(db: Session, fixed_asset: dict, actor_user_id: int,
                   branch_id: int | None) -> Account:
    from src.models.fixed_asset import FixedAssetCategory
    from src.services import fixed_asset_service

    if not str(fixed_asset.get("name") or "").strip():
        raise VoucherError("اسم الأصل مطلوب.")
    cat = db.get(FixedAssetCategory, fixed_asset.get("category_id") or 0)
    if cat is None:
        raise VoucherError("حدد فئة الأصل.")
    bid = branch_id or branch_for(db, actor_user_id=actor_user_id)
    asset_acc, _ = fixed_asset_service.category_accounts(db, cat, bid)
    return asset_acc


def create_expense(
    db: Session, *, expense_account_id: int | None, amount, actor_user_id: int,
    actor_role: RoleName, voucher_date: date | None = None, description: str | None = None,
    reference: str | None = None, payment_method: str | None = None,
    treasury_id: int | None = None,
    cost_center_id: int | None = None,
    cost_center_distribution: dict | None = None, statement1: str | None = None,
    external_document_number: str | None = None,
    replacing: dict | None = None,
    vehicle_id: int | None = None,
    fixed_asset: dict | None = None,
) -> Voucher:
    value = _positive(amount)
    if fixed_asset:
        account = _asset_account(db, fixed_asset, actor_user_id,
                                 replacing["branch_id"] if replacing else None)
        description = description or f"شراء أصل — {str(fixed_asset.get('name')).strip()}"
    else:
        account = db.get(Account, expense_account_id) if expense_account_id else None
        if account is None or not account.active:
            raise VoucherError("حساب المصروف غير موجود.")
        from src.services.financial_reports_service import effective_nature

        if effective_nature(account) != AccountNature.expense:
            raise VoucherError("يجب اختيار حساب من طبيعة «مصروفات».")
        if not account.is_postable:
            raise VoucherError("لا يمكن الترحيل على حساب تجميعي — اختر حسابًا فرعيًا.")
    cash_account_id, safe_id = _cash_side(
        db, actor_role=actor_role, actor_user_id=actor_user_id, treasury_id=treasury_id)
    _assert_cash_available(db, cash_account_id, value)
    from src.services.payroll_service import expense_side

    voucher = _create(
        db, kind=VoucherKind.expense, amount=value, cash_account_id=cash_account_id,
        party_account_id=account.id, debit_account_id=expense_side(db, account),
        credit_account_id=cash_account_id, actor_user_id=actor_user_id,
        voucher_date=voucher_date, description=description, reference=reference,
        payment_method=payment_method, entry_type="expense",
        statement=(f"شراء أصل — {str(fixed_asset.get('name')).strip()}" if fixed_asset
                   else f"مصروف — {account.name or account.code or ''}".strip()),
        treasury_id=safe_id,
        cost_center_id=cost_center_id,
        cost_center_distribution=cost_center_distribution, statement1=statement1,
        external_document_number=external_document_number, replacing=replacing,
    )
    voucher.vehicle_id = vehicle_id
    db.flush()
    if fixed_asset:
        from src.services import fixed_asset_service
        from src.services.fixed_asset_service import FixedAssetError

        try:
            fixed_asset_service.create_asset(
                db, name=fixed_asset.get("name"), acquisition_date=voucher.voucher_date,
                cost=value, actor_user_id=actor_user_id,
                useful_life_months=fixed_asset.get("useful_life_months"),
                salvage_value=fixed_asset.get("salvage_value") or 0,
                method=fixed_asset.get("method"), category_id=fixed_asset.get("category_id"),
                usage=fixed_asset.get("usage"), annual_rate=fixed_asset.get("annual_rate"),
                notes=fixed_asset.get("notes"), branch_id=voucher.branch_id,
                cost_center_id=cost_center_id, asset_account_id=account.id,
                source_kind="voucher", source_id=voucher.id,
            )
        except FixedAssetError as exc:
            raise VoucherError(str(exc)) from exc
    from src.services import fleet_service

    fleet_service.sync_expense_voucher(db, voucher)
    return voucher


def refunded_total(db: Session, voucher_id: int) -> Decimal:
    rows = db.execute(select(Voucher.id, Voucher.amount).where(
        Voucher.refund_of_id == voucher_id, Voucher.reverses_id.is_(None))).all()
    undone = set(db.scalars(select(Voucher.reverses_id).where(
        Voucher.reverses_id.in_([r.id for r in rows]))).all()) if rows else set()
    return sum((Decimal(r.amount) for r in rows if r.id not in undone), Decimal("0"))


def refund_expense(
    db: Session, *, voucher_id: int, amount, actor_user_id: int, actor_role: RoleName,
    voucher_date: date | None = None, treasury_id: int | None = None,
    description: str | None = None, reference: str | None = None,
    external_document_number: str | None = None,
) -> Voucher:
    from src.models.analytic import LedgerLineDistribution
    from src.models.ledger import LedgerLine

    original = db.get(Voucher, voucher_id)
    if original is None or original.kind != VoucherKind.expense:
        raise VoucherError("سند المصروف غير موجود.")
    if original.reverses_id is not None or original.refund_of_id is not None:
        raise VoucherError("لا يمكن استرداد سند عكسي أو سند استرداد.")
    if db.scalar(select(Voucher.id).where(Voucher.reverses_id == voucher_id)) is not None:
        raise VoucherError("السند معكوس بالفعل.")
    from src.services.financial_reports_service import effective_nature
    from src.services.payroll_service import expense_side

    account = db.get(Account, original.party_account_id)
    if account is None or effective_nature(account) != AccountNature.expense:
        raise VoucherError("الاسترداد لسندات المصروفات فقط — شراء الأصل يُستبعد من شاشة الأصول.")
    value = _positive(amount)
    remaining = to_money(Decimal(original.amount) - refunded_total(db, voucher_id))
    if value > remaining:
        raise VoucherError(f"المبلغ أكبر من المتبقي القابل للاسترداد ({remaining}).")
    when = voucher_date or date.today()
    if when < original.voucher_date:
        raise VoucherError("تاريخ الاسترداد قبل تاريخ المصروف.")
    if treasury_id is not None:
        cash_account_id, safe_id = _cash_side(
            db, actor_role=actor_role, actor_user_id=actor_user_id, treasury_id=treasury_id)
    else:
        cash_account_id, safe_id = original.cash_account_id, original.treasury_id
    distribution = None
    if original.ledger_entry_id:
        line = db.scalar(select(LedgerLine).where(
            LedgerLine.entry_id == original.ledger_entry_id,
            LedgerLine.account_id == expense_side(db, account)))
        if line is not None:
            distribution = {
                int(r.cost_center_id): to_money(r.percent)
                for r in db.scalars(select(LedgerLineDistribution).where(
                    LedgerLineDistribution.line_id == line.id))
            } or None
    v = _create(
        db, kind=VoucherKind.expense, amount=value, cash_account_id=cash_account_id,
        party_account_id=original.party_account_id, debit_account_id=cash_account_id,
        credit_account_id=expense_side(db, account), actor_user_id=actor_user_id,
        voucher_date=when,
        description=description or f"استرداد من {original.document_number}",
        reference=reference, payment_method=original.payment_method,
        entry_type="expense_refund",
        statement=f"استرداد مصروف — {account.name if account else ''}".strip(),
        treasury_id=safe_id, cost_center_id=original.cost_center_id,
        cost_center_distribution=distribution, statement1=original.statement1,
        external_document_number=external_document_number,
    )
    v.refund_of_id = original.id
    db.flush()
    return v


def _drop_voucher_assets(db: Session, voucher_id: int, actor_user_id: int) -> None:
    from src.services import fixed_asset_service
    from src.services.fixed_asset_service import FixedAssetError

    try:
        fixed_asset_service.detach_source(db, "voucher", voucher_id, actor_user_id)
    except FixedAssetError as exc:
        raise VoucherError(str(exc)) from exc


def create_partner_movement(
    db: Session, *, account_id: int, withdraw: bool, amount, actor_user_id: int,
    actor_role: RoleName, treasury_id: int | None = None, voucher_date: date | None = None,
    description: str | None = None, statement1: str | None = None,
    external_document_number: str | None = None,
) -> Voucher:
    value = _positive(amount)
    acc = db.get(Account, account_id)
    parent = db.get(Account, acc.parent_id) if acc is not None and acc.parent_id else None
    pname = (parent.name or "") if parent is not None else ""
    if acc is None or not acc.active or not acc.is_postable or not any(
            w in pname for w in ("جار", "رأس المال", "راس المال", "استثمار", "مسحوبات")):
        raise VoucherError("يجب أن يكون الحساب حساب شريك تحت «جارى الشركاء» أو «رأس المال» أو «المسحوبات».")
    cash_account_id, safe_id = _cash_side(
        db, actor_role=actor_role, actor_user_id=actor_user_id, treasury_id=treasury_id)
    if withdraw:
        _assert_cash_available(db, cash_account_id, value)
    kind = VoucherKind.partner_withdraw if withdraw else VoucherKind.partner_deposit
    label = "سحب شريك" if withdraw else "إيداع شريك"
    v = _create(
        db, kind=kind, amount=value, cash_account_id=cash_account_id,
        party_account_id=acc.id,
        debit_account_id=acc.id if withdraw else cash_account_id,
        credit_account_id=cash_account_id if withdraw else acc.id,
        actor_user_id=actor_user_id, voucher_date=voucher_date, description=description,
        reference=None, payment_method=None, entry_type=kind.value,
        statement=f"{label} — {acc.name or acc.code or ''} ({pname})".strip(),
        treasury_id=safe_id, statement1=statement1,
        external_document_number=external_document_number,
    )
    if v.branch_id is None and acc.branch_id is not None:
        v.branch_id = acc.branch_id
        entry = db.get(LedgerEntry, v.ledger_entry_id)
        if entry is not None and entry.branch_id is None:
            entry.branch_id = acc.branch_id
        db.flush()
    return v


def create_cash_transfer(
    db: Session, *, amount, actor_user_id: int,
    from_treasury_id: int | None = None, to_treasury_id: int | None = None,
    from_key: str | None = None, to_key: str | None = None,
    voucher_date: date | None = None, description: str | None = None,
    reference: str | None = None,
    cost_center_id: int | None = None, statement1: str | None = None,
    external_document_number: str | None = None,
) -> Voucher:
    from src.services import cash_box_service

    value = _positive(amount)
    from_key = from_key or (f"t-{from_treasury_id}" if from_treasury_id else None)
    to_key = to_key or (f"t-{to_treasury_id}" if to_treasury_id else None)
    if not from_key or not to_key:
        raise VoucherError("اختر الخزينة المحوَّل منها والمحوَّل إليها.")
    if from_key == to_key:
        raise VoucherError("لا يمكن التحويل لنفس الخزينة.")
    try:
        source = cash_box_service.resolve(db, from_key)
        dest = cash_box_service.resolve(db, to_key)
    except cash_box_service.CashBoxError as exc:
        raise VoucherError(str(exc)) from exc
    if not dest.active:
        raise VoucherError(f"«{dest.name}» موقوفة — أظهرها أولاً.")
    _assert_cash_available(db, source.account_id, value)
    auto = f"الى حـ {dest.name} من {source.name}"
    extra = (description or "").strip()
    description = f"{auto} — {extra}" if extra and extra != auto else auto
    return _create(
        db, kind=VoucherKind.cash_transfer, amount=value, cash_account_id=source.account_id,
        party_account_id=dest.account_id, debit_account_id=dest.account_id,
        credit_account_id=source.account_id, actor_user_id=actor_user_id,
        rep_user_id=source.rep_id or dest.rep_id,
        voucher_date=voucher_date, description=description, reference=reference,
        payment_method=None, entry_type="cash_transfer",
        statement=f"تحويل من {source.name} إلى {dest.name}",
        treasury_id=source.treasury_id, to_treasury_id=dest.treasury_id,
        cost_center_id=cost_center_id, statement1=statement1 or f"من {source.name} إلى {dest.name}",
        external_document_number=external_document_number,
    )


def create_handover(
    db: Session, *, rep_user_id: int, amount, actor_user_id: int,
    voucher_date: date | None = None, description: str | None = None,
    reference: str | None = None, family: str | None = None,
    cost_center_id: int | None = None, statement1: str | None = None,
    external_document_number: str | None = None,
) -> Voucher:
    value = _positive(amount)
    if db.get(User, rep_user_id) is None:
        raise VoucherError("المندوب غير موجود.")
    try:
        custody_acc = account_resolver.resolve_cash_account(
            db, role=RoleName.sales_rep, user_id=rep_user_id, family=family)
    except account_resolver.AccountResolutionError as exc:
        raise VoucherError(str(exc)) from exc
    custody = SimpleNamespace(account_id=custody_acc.id)
    held = ledger_service.balance_of(db, custody.account_id)
    if value > held:
        raise VoucherError(f"رصيد عهدة المندوب {held} — لا يمكن توريد {value}.")
    rep_user = db.get(User, rep_user_id)
    treasury = account_resolver.treasury_account(
        db, branch_id=rep_user.branch_id if rep_user is not None else None)
    return _create(
        db, kind=VoucherKind.rep_handover, amount=value, cash_account_id=treasury.id,
        party_account_id=custody.account_id, debit_account_id=treasury.id,
        credit_account_id=custody.account_id, actor_user_id=actor_user_id,
        voucher_date=voucher_date, description=description, reference=reference,
        payment_method=None, entry_type="rep_handover", statement="توريد مندوب للخزينة",
        rep_user_id=rep_user_id,
        cost_center_id=cost_center_id, statement1=statement1, external_document_number=external_document_number,
    )


def invoice_cash_accounts(db: Session, invoices, *, direction: str) -> dict[int, int]:
    from src.models.ledger import Direction, LedgerLine

    by_entry = {i.ledger_entry_id: i for i in invoices if i.ledger_entry_id}
    if not by_entry:
        return {}
    want = Direction(direction)
    out: dict[int, int] = {}
    for line in db.scalars(select(LedgerLine).where(
            LedgerLine.entry_id.in_(list(by_entry)), LedgerLine.direction == want)).all():
        inv = by_entry[line.entry_id]
        if inv.id not in out and abs(Decimal(line.amount) - Decimal(inv.cash_amount or 0)) < Decimal("0.005"):
            out[inv.id] = line.account_id
    return out


def cash_labeler(db: Session, *, treasury_ids, account_ids):
    from sqlalchemy import or_
    from src.models.treasury import Treasury

    treasury_ids = {i for i in treasury_ids if i}
    account_ids = {i for i in account_ids if i}
    by_id: dict[int, str] = {}
    by_acc: dict[int, str] = {}
    if treasury_ids or account_ids:
        for tid, name, acc in db.execute(select(Treasury.id, Treasury.name, Treasury.account_id)
                                         .where(or_(Treasury.id.in_(treasury_ids),
                                                    Treasury.account_id.in_(account_ids)))).all():
            by_id[tid] = name
            by_acc[acc] = name
    missing = account_ids - set(by_acc)
    if missing:
        by_acc.update({i: n for i, n in db.execute(
            select(Account.id, Account.name).where(Account.id.in_(missing))).all() if n})

    def label(treasury_id, account_id) -> str | None:
        return by_id.get(treasury_id) or by_acc.get(account_id)
    return label


class VoucherNotFound(VoucherError):
    pass


def replace_voucher(
    db: Session, *, voucher_id: int, kind: VoucherKind, editor_user_id: int,
    editor_role: RoleName, fields: dict,
) -> Voucher:
    from src.models.role import Role
    from src.services.document_edit_service import DocumentEditError, _drop_entry

    original = db.get(Voucher, voucher_id)
    if original is None:
        raise VoucherNotFound("السند غير موجود.")
    if original.kind != kind:
        raise VoucherError("نوع السند غير مطابق.")
    if original.reverses_id is not None:
        raise VoucherError("لا يمكن تعديل سند عكسي.")
    if db.scalar(select(Voucher.id).where(Voucher.reverses_id == voucher_id)) is not None:
        raise VoucherError("السند معكوس — لا يمكن تعديله.")
    if original.refund_of_id is not None:
        raise VoucherError("لا يمكن تعديل سند استرداد — احذفه وأنشئ غيره.")
    if db.scalar(select(Voucher.id).where(Voucher.refund_of_id == voucher_id)) is not None:
        raise VoucherError("على السند استردادات — احذفها أولًا.")

    keep = {
        "id": original.id, "document_number": original.document_number,
        "client_uuid": original.client_uuid, "created_at": original.created_at,
        "branch_id": original.branch_id,
    }
    old_amount = str(original.amount)
    old_cash = original.cash_account_id
    actor_id = original.actor_user_id
    actor = db.get(User, actor_id)
    role = db.get(Role, actor.role_id) if actor is not None else None
    actor_role = role.name if role is not None else editor_role
    if (actor_role == RoleName.sales_rep and editor_role != RoleName.sales_rep
            and (fields.get("treasury_id") is not None or fields.get("custody_id") is not None)):
        actor_role = editor_role

    _drop_voucher_assets(db, voucher_id, editor_user_id)
    entry_id = original.ledger_entry_id
    original.ledger_entry_id = None
    db.flush()
    try:
        _drop_entry(db, entry_id, actor_user_id=editor_user_id, reason="voucher.update",
                    document=keep["document_number"])
    except DocumentEditError as exc:
        raise VoucherError(str(exc)) from exc
    from src.services import fleet_service

    linked = fleet_service.detach_voucher(db, voucher_id)
    db.delete(original)
    db.flush()

    args = {k: v for k, v in fields.items() if k != "client_uuid"}
    if kind == VoucherKind.receipt:
        v = create_receipt(db, actor_user_id=actor_id, actor_role=actor_role,
                           replacing=keep, keep_cash_account_id=old_cash, **args)
    elif kind == VoucherKind.expense:
        v = create_expense(db, actor_user_id=actor_id, actor_role=actor_role,
                           replacing=keep, **args)
    else:
        v = create_payment(db, actor_user_id=actor_id, actor_role=actor_role,
                           replacing=keep, **args)
    for r in linked:
        r.voucher_id = v.id
    db.flush()
    audit_service.record(
        db, action="voucher.update", actor_user_id=editor_user_id,
        entity_type="voucher", entity_id=v.id,
        before={"doc": keep["document_number"], "amount": old_amount},
        after={"doc": v.document_number, "amount": str(v.amount)},
    )
    return v


def reverse_voucher(db: Session, *, voucher_id: int, actor_user_id: int) -> Voucher:
    original = db.get(Voucher, voucher_id)
    if original is None:
        raise VoucherError("السند غير موجود.")
    if original.reverses_id is not None:
        raise VoucherError("لا يمكن عكس سند عكسي.")
    if db.scalar(select(Voucher).where(Voucher.reverses_id == voucher_id)) is not None:
        raise VoucherError("السند معكوس بالفعل.")
    if refunded_total(db, voucher_id) > 0:
        raise VoucherError("على السند استردادات — اعكسها أولًا.")
    _drop_voucher_assets(db, voucher_id, actor_user_id)
    counter = ledger_service.reverse_entry(db, original_id=original.ledger_entry_id,
                                           actor_user_id=actor_user_id)
    mirror = Voucher(
        document_number=_doc_number(db, original.kind), kind=original.kind,
        amount=original.amount, customer_id=original.customer_id,
        supplier_id=original.supplier_id, rep_user_id=original.rep_user_id,
        cash_account_id=original.cash_account_id, party_account_id=original.party_account_id,
        treasury_id=original.treasury_id, to_treasury_id=original.to_treasury_id,
        voucher_date=date.today(), payment_method=original.payment_method,
        reference=original.reference, description=f"عكس {original.document_number}",
        statement1=getattr(original, "statement1", None),
        ledger_entry_id=counter.id, reverses_id=voucher_id, actor_user_id=actor_user_id,
        refund_of_id=original.refund_of_id,
        family=getattr(original, "family", None),
        cost_center_id=getattr(original, "cost_center_id", None),
        branch_id=getattr(original, "branch_id", None),
    )
    db.add(mirror)
    db.flush()
    from src.services import fleet_service

    for r in fleet_service._voucher_records(db, voucher_id):
        if r.from_voucher:
            db.delete(r)
    db.flush()
    audit_service.record(db, action="voucher.reverse", actor_user_id=actor_user_id,
                         entity_type="voucher", entity_id=mirror.id,
                         before={"doc": original.document_number})
    return mirror


def list_vouchers(
    db: Session, *, kind: VoucherKind | None = None, customer_id: int | None = None,
    supplier_id: int | None = None, rep_user_id: int | None = None,
    treasury_id: int | None = None,
    date_from: date | None = None, date_to: date | None = None,
    cash_account_id: int | None = None,
) -> list[Voucher]:
    stmt = select(Voucher)
    if kind is not None:
        stmt = stmt.where(Voucher.kind == kind)
    if treasury_id is not None:
        stmt = stmt.where(Voucher.treasury_id == treasury_id)
    if cash_account_id is not None:
        stmt = stmt.where(
            (Voucher.cash_account_id == cash_account_id)
            | (Voucher.kind.in_([VoucherKind.cash_transfer, VoucherKind.rep_handover])
               & (Voucher.party_account_id == cash_account_id)))
    if customer_id is not None:
        stmt = stmt.where(Voucher.customer_id == customer_id)
    if supplier_id is not None:
        stmt = stmt.where(Voucher.supplier_id == supplier_id)
    if rep_user_id is not None:
        stmt = stmt.where(Voucher.rep_user_id == rep_user_id)
    if date_from is not None:
        stmt = stmt.where(Voucher.voucher_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(Voucher.voucher_date <= date_to)
    return db.scalars(stmt.order_by(Voucher.id.desc())).all()
