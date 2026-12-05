from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.services.numbering import next_document_number
from src.auth.dependencies import CurrentUser, require_capability
from src.auth.rbac import CAP_SUPPLIER_READ, CAP_SUPPLIER_WRITE
from src.core.db import get_db
from src.models.contact import PhoneOwner
from src.models.ledger import Account, AccountType, Direction
from src.models.supplier import Supplier, SupplierAccount
from src.models.user import User
from src.auth import branch_scope
from src.services import (
    audit_service,
    chart_service,
    contact_service,
    ledger_service,
    supplier_profile_service,
)

router = APIRouter(tags=["suppliers"], prefix="/suppliers")


class _SupplierCard(BaseModel):
    supplier_type: str | None = None
    email: str | None = None
    tax_number: str | None = None
    commercial_register: str | None = None
    is_cash: bool | None = None


class SupplierCreate(_SupplierCard):
    name: str
    phone: str | None = None
    address: str | None = None
    branch_id: int | None = None
    governorate_id: int | None = None
    markaz: str | None = None
    phones: list[str] | None = None


class SupplierUpdate(_SupplierCard):
    name: str | None = None
    phone: str | None = None
    active: bool | None = None
    address: str | None = None
    branch_id: int | None = None
    governorate_id: int | None = None
    markaz: str | None = None
    phones: list[str] | None = None


class SupplierOut(BaseModel):
    id: int
    code: str
    name: str
    phone: str | None
    active: bool
    address: str | None = None
    branch_id: int | None = None
    governorate_id: int | None = None
    markaz: str | None = None
    phones: list[str] = []
    supplier_type: str | None = None
    email: str | None = None
    tax_number: str | None = None
    commercial_register: str | None = None
    is_cash: bool = False
    balance: Decimal | None = None


def _sup_out(s: Supplier, db: Session | None = None) -> SupplierOut:
    extra = contact_service.phone_values(db, PhoneOwner.supplier, s.id) if db is not None else []
    return SupplierOut(id=s.id, code=s.code, name=s.name, phone=s.phone, active=s.active,
                       address=s.address, branch_id=s.branch_id,
                       governorate_id=s.governorate_id, markaz=s.markaz,
                       supplier_type=s.supplier_type, email=s.email, tax_number=s.tax_number,
                       commercial_register=s.commercial_register, is_cash=s.is_cash,
                       phones=extra)


def _apply_card(s: Supplier, body: _SupplierCard) -> None:
    for field in ("supplier_type", "email", "tax_number", "commercial_register", "is_cash"):
        val = getattr(body, field)
        if val is not None:
            setattr(s, field, val)


def _delete_supplier(db: Session, s: Supplier, actor_user_id: int) -> None:
    from src.models.cheque import Cheque
    from src.models.ledger import LedgerLine
    from src.models.purchasing import PurchaseInvoice
    from src.models.voucher import Voucher

    blockers: list[str] = []
    checks = [
        ("فواتير شراء", select(func.count()).select_from(PurchaseInvoice)
         .where(PurchaseInvoice.supplier_id == s.id)),
        ("سندات", select(func.count()).select_from(Voucher)
         .where(Voucher.supplier_id == s.id)),
        ("شيكات", select(func.count()).select_from(Cheque)
         .where(Cheque.supplier_id == s.id)),
    ]
    for label, stmt in checks:
        if (db.scalar(stmt) or 0) > 0:
            blockers.append(label)

    link = db.scalar(select(SupplierAccount).where(SupplierAccount.supplier_id == s.id))
    if link is not None:
        moved = db.scalar(select(func.count()).select_from(LedgerLine)
                          .where(LedgerLine.account_id == link.account_id)) or 0
        if moved:
            blockers.append("حركات على الحساب")

    if blockers:
        raise ValueError(
            "لا يمكن حذف المورد نهائياً لوجود " + "، ".join(blockers)
            + ". يمكنك إلغاء تفعيله بدلاً من الحذف."
        )

    audit_service.record(db, action="supplier.delete", actor_user_id=actor_user_id,
                         entity_type="supplier", entity_id=s.id,
                         before={"code": s.code, "name": s.name})
    if link is not None:
        account = db.get(Account, link.account_id)
        db.delete(link)
        db.flush()
        if account is not None:
            db.delete(account)
    db.delete(s)
    db.flush()


class AccountBalanceOut(BaseModel):
    account_id: int
    balance: Decimal
    derived: bool = True


@router.get("", response_model=list[SupplierOut])
def list_suppliers(
    q: str | None = None,
    active: bool | None = None,
    balance_filter: str | None = None,
    current: CurrentUser = Depends(require_capability(CAP_SUPPLIER_READ)),
    db: Session = Depends(get_db),
) -> list[SupplierOut]:
    stmt = supplier_profile_service.apply_filters(
        branch_scope.scope(select(Supplier), Supplier, current), q=q, active=active)
    rows = list(db.scalars(stmt.order_by(Supplier.id.desc())).all())
    balances = supplier_profile_service.bulk_balances(db, [s.id for s in rows])
    rows = supplier_profile_service.filter_by_balance(rows, balances, balance_filter)
    out = []
    for s in rows:
        item = _sup_out(s, db)
        item.balance = balances.get(s.id, Decimal("0.00"))
        out.append(item)
    return out


@router.post("", response_model=SupplierOut, status_code=status.HTTP_201_CREATED)
def create_supplier(
    body: SupplierCreate,
    current: CurrentUser = Depends(require_capability(CAP_SUPPLIER_WRITE)),
    db: Session = Depends(get_db),
) -> SupplierOut:
    code = next_document_number(db, Supplier, "SUP", column=Supplier.code, width=5)
    branch_id = body.branch_id or branch_scope.user_branch(db.get(User, current.id))
    acc = Account(account_type=AccountType.supplier_payable, normal_side=Direction.credit,
                  branch_id=branch_id)
    db.add(acc)
    db.flush()
    supplier = Supplier(code=code, name=body.name, phone=body.phone,
                        address=body.address, branch_id=branch_id,
                        governorate_id=body.governorate_id, markaz=body.markaz)
    _apply_card(supplier, body)
    db.add(supplier)
    db.flush()
    sa = SupplierAccount(supplier_id=supplier.id, account_id=acc.id)
    db.add(sa)
    db.flush()
    acc.owner_ref = sa.id
    chart_service.place_party_account(db, acc, kind="supplier", name=supplier.name,
                                      code=supplier.code)
    contact_service.set_phones(db, PhoneOwner.supplier, supplier.id, body.phones)
    db.commit()
    return _sup_out(supplier, db)


def _seen(db: Session, supplier_id: int, current: CurrentUser) -> Supplier:
    s = db.scalar(branch_scope.scope(
        select(Supplier).where(Supplier.id == supplier_id), Supplier, current))
    if s is None:
        raise HTTPException(404, {"code": "not_found", "message": "Supplier not found"})
    return s


class SupplierCustomerCardOut(BaseModel):
    id: int
    name: str
    phone: str | None = None
    address: str | None = None
    branch_id: int | None = None
    created: bool = False


def _link_supplier_account(db: Session, card, supplier: Supplier) -> bool:
    from src.models.customer import CustomerAccount
    from src.services import customer_service

    if db.scalar(select(CustomerAccount.id).where(CustomerAccount.customer_id == card.id)):
        return False
    payable = db.scalar(select(SupplierAccount.account_id).where(
        SupplierAccount.supplier_id == supplier.id))
    if payable is None:
        customer_service.open_account(db, card)
    else:
        db.add(CustomerAccount(customer_id=card.id, account_id=payable))
        db.flush()
    return True


@router.post("/{supplier_id}/customer-card", response_model=SupplierCustomerCardOut)
def supplier_customer_card(
    supplier_id: int,
    current: CurrentUser = Depends(require_capability("sale.write")),
    db: Session = Depends(get_db),
) -> SupplierCustomerCardOut:
    from src.models.customer import Customer
    from src.models.org import Territory
    from src.services import customer_service

    supplier = _seen(db, supplier_id, current)
    card = db.scalar(select(Customer).where(Customer.supplier_id == supplier.id,
                                            Customer.active.is_(True)).order_by(Customer.id))
    created = False
    if card is None:
        branch_id = supplier.branch_id or current.branch_id
        territory_id = db.scalar(select(Territory.id).where(Territory.branch_id == branch_id)
                                 .order_by(Territory.id)) if branch_id else None
        territory_id = territory_id or db.scalar(select(Territory.id).order_by(Territory.id))
        if territory_id is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, {
                "code": "no_territory", "message": "لا توجد منطقة لتسجيل كارت العميل للمورد."})
        try:
            customer_service.assert_not_twin(
                db, name=supplier.name, customer_type="trader",
                branch_id=customer_service.customer_branch_id(
                    db, branch_id=branch_id, territory_id=territory_id))
        except customer_service.CustomerError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, {
                "code": "validation", "message": str(exc)}) from exc
        card = Customer(code=customer_service._next_code(db), name=supplier.name,
                        customer_type="trader", phone=supplier.phone, address=supplier.address,
                        territory_id=territory_id, branch_id=branch_id, supplier_id=supplier.id)
        db.add(card)
        db.flush()
        audit_service.record(db, action="customer.create_for_supplier", actor_user_id=current.id,
                             entity_type="customer", entity_id=card.id,
                             after={"code": card.code, "supplier_id": supplier.id,
                                    "branch_id": branch_id})
        created = True
    if _link_supplier_account(db, card, supplier) or created:
        db.commit()
    return SupplierCustomerCardOut(id=card.id, name=card.name, phone=card.phone,
                                   address=getattr(card, "address", None),
                                   branch_id=card.branch_id, created=created)


@router.post("/from-customer/{customer_id}", response_model=SupplierCustomerCardOut)
def customer_supplier_card(
    customer_id: int,
    current: CurrentUser = Depends(require_capability("purchase.write")),
    db: Session = Depends(get_db),
) -> SupplierCustomerCardOut:
    from src.models.customer import Customer
    from src.services import customer_service

    customer = db.scalar(branch_scope.scope(
        select(Customer).where(Customer.id == customer_id), Customer, current).with_for_update())
    if customer is None:
        raise HTTPException(404, {"code": "not_found", "message": "العميل غير موجود."})
    supplier = db.get(Supplier, customer.supplier_id) if customer.supplier_id else None
    created = False
    if supplier is None or not supplier.active:
        try:
            receivable = customer_service.require_account(db, customer.id)
        except customer_service.CustomerError as e:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                {"code": "no_account", "message": str(e)})
        supplier = Supplier(code=next_document_number(db, Supplier, "SUP", column=Supplier.code,
                                                      width=5),
                            name=customer.name, phone=customer.phone,
                            address=getattr(customer, "address", None),
                            branch_id=customer.branch_id)
        db.add(supplier)
        db.flush()
        db.add(SupplierAccount(supplier_id=supplier.id, account_id=receivable.account_id))
        customer.supplier_id = supplier.id
        db.flush()
        audit_service.record(db, action="supplier.create_for_customer", actor_user_id=current.id,
                             entity_type="supplier", entity_id=supplier.id,
                             after={"code": supplier.code, "customer_id": customer.id,
                                    "account_id": receivable.account_id})
        db.commit()
        created = True
    return SupplierCustomerCardOut(id=supplier.id, name=supplier.name, phone=supplier.phone,
                                   address=supplier.address, branch_id=supplier.branch_id,
                                   created=created)


@router.get("/{supplier_id}", response_model=SupplierOut)
def get_supplier(
    supplier_id: int,
    current: CurrentUser = Depends(require_capability(CAP_SUPPLIER_READ)),
    db: Session = Depends(get_db),
) -> SupplierOut:
    s = _seen(db, supplier_id, current)
    return _sup_out(s, db)


@router.patch("/{supplier_id}", response_model=SupplierOut)
def update_supplier(
    supplier_id: int,
    body: SupplierUpdate,
    current: CurrentUser = Depends(require_capability(CAP_SUPPLIER_WRITE)),
    db: Session = Depends(get_db),
) -> SupplierOut:
    s = _seen(db, supplier_id, current)
    if body.name is not None:
        s.name = body.name
    if body.phone is not None:
        s.phone = body.phone
    if body.active is not None:
        s.active = body.active
    if body.address is not None:
        s.address = body.address
    for field in ("branch_id", "governorate_id", "markaz"):
        val = getattr(body, field)
        if val is not None:
            setattr(s, field, val)
    _apply_card(s, body)
    contact_service.set_phones(db, PhoneOwner.supplier, s.id, body.phones)
    db.flush()
    audit_service.record(db, action="supplier.update", actor_user_id=current.id,
                         entity_type="supplier", entity_id=s.id)
    db.commit()
    return _sup_out(s, db)


class ProfileDocOut(BaseModel):
    id: int
    document_number: str
    doc_date: str | None = None
    amount: Decimal
    detail: str = ""


class SupplierProfileOut(BaseModel):
    supplier: SupplierOut
    account_id: int | None
    balance: Decimal
    total_purchases: Decimal
    total_returns: Decimal
    total_payments: Decimal
    invoice_count: int
    last_invoice_date: str | None = None
    purchases: list[ProfileDocOut] = []
    returns: list[ProfileDocOut] = []
    payments: list[ProfileDocOut] = []
    cheques: list[dict] = []


def _doc_out(d) -> ProfileDocOut:
    return ProfileDocOut(id=d.id, document_number=d.document_number,
                         doc_date=str(d.doc_date) if d.doc_date else None,
                         amount=d.amount, detail=d.detail)


@router.get("/{supplier_id}/profile", response_model=SupplierProfileOut)
def supplier_profile(
    supplier_id: int,
    current: CurrentUser = Depends(require_capability(CAP_SUPPLIER_READ)),
    db: Session = Depends(get_db),
) -> SupplierProfileOut:
    s = _seen(db, supplier_id, current)
    p = supplier_profile_service.profile(db, supplier_id)
    base = _sup_out(s, db)
    base.balance = p.balance
    return SupplierProfileOut(
        supplier=base, account_id=p.account_id, balance=p.balance,
        total_purchases=p.total_purchases, total_returns=p.total_returns,
        total_payments=p.total_payments, invoice_count=p.invoice_count,
        last_invoice_date=str(p.last_invoice_date) if p.last_invoice_date else None,
        purchases=[_doc_out(d) for d in p.purchases],
        returns=[_doc_out(d) for d in p.returns],
        payments=[_doc_out(d) for d in p.payments],
        cheques=p.cheques,
    )


@router.get("/{supplier_id}/records/{kind}/{record_id}")
def supplier_record_detail(
    supplier_id: int,
    kind: str,
    record_id: int,
    current: CurrentUser = Depends(require_capability(CAP_SUPPLIER_READ)),
    db: Session = Depends(get_db),
) -> dict:
    _seen(db, supplier_id, current)
    try:
        return supplier_profile_service.record_detail(db, supplier_id, kind, record_id)
    except supplier_profile_service.SupplierProfileError as exc:
        raise HTTPException(404, {"code": "not_found", "message": str(exc)}) from exc


@router.delete("/{supplier_id}", status_code=status.HTTP_204_NO_CONTENT)
def deactivate_supplier(
    supplier_id: int,
    hard: bool = False,
    current: CurrentUser = Depends(require_capability(CAP_SUPPLIER_WRITE)),
    db: Session = Depends(get_db),
) -> None:
    s = _seen(db, supplier_id, current)
    if hard:
        try:
            _delete_supplier(db, s, current.id)
        except ValueError as exc:
            raise HTTPException(409, {"code": "has_history", "message": str(exc)}) from exc
        db.commit()
        return
    s.active = False
    db.flush()
    audit_service.record(db, action="supplier.deactivate", actor_user_id=current.id,
                         entity_type="supplier", entity_id=s.id)
    db.commit()


@router.get("/{supplier_id}/account", response_model=AccountBalanceOut)
def supplier_account(
    supplier_id: int,
    current: CurrentUser = Depends(require_capability(CAP_SUPPLIER_READ)),
    db: Session = Depends(get_db),
) -> AccountBalanceOut:
    _seen(db, supplier_id, current)
    sa = db.scalar(select(SupplierAccount).where(SupplierAccount.supplier_id == supplier_id))
    if sa is None:
        raise HTTPException(404, {"code": "not_found", "message": "Supplier account not found"})
    return AccountBalanceOut(account_id=sa.account_id, balance=ledger_service.balance_of(db, sa.account_id))
