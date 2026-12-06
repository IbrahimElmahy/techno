from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Select, case, func, or_, select
from sqlalchemy.orm import Session

from src.core.money import ZERO, to_money
from src.lib import arabic, stock_docs
from src.models.catalog import Item, ItemKind, ItemPrice, ItemPriceHistory, PriceTier
from src.models.purchasing import PurchaseInvoice, PurchaseInvoiceLine
from src.models.sales import SalesInvoice, SalesInvoiceLine
from src.models.stock import LocationKind, StockDirection, StockMovement


class ItemProfileError(Exception):
    pass


ZERO_QTY = Decimal("0.000")


def _qty(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.001"))


def bulk_on_hand(db: Session, item_ids: list[int] | None = None, *,
                 branch_id: int | None = None) -> dict[int, Decimal]:
    signed = case(
        (StockMovement.direction == StockDirection.in_, StockMovement.quantity),
        else_=-StockMovement.quantity,
    )
    stmt = (
        select(StockMovement.item_id, func.coalesce(func.sum(signed), 0))
        .group_by(StockMovement.item_id)
    )
    if branch_id is not None:
        stmt = stmt.where(StockMovement.branch_id == branch_id)
    if item_ids is not None:
        if not item_ids:
            return {}
        stmt = stmt.where(StockMovement.item_id.in_(item_ids))
    return {iid: _qty(total) for iid, total in db.execute(stmt).all()}


def bulk_has_movement(db: Session, item_ids: list[int] | None = None) -> set[int]:
    stmt = select(StockMovement.item_id).group_by(StockMovement.item_id)
    if item_ids is not None:
        if not item_ids:
            return set()
        stmt = stmt.where(StockMovement.item_id.in_(item_ids))
    return {iid for (iid,) in db.execute(stmt).all()}


def bulk_tier_price(db: Session, item_ids: list[int], tier: PriceTier) -> dict[int, Decimal]:
    if not item_ids:
        return {}
    rows = db.execute(
        select(ItemPrice.item_id, ItemPrice.price)
        .where(ItemPrice.item_id.in_(item_ids), ItemPrice.tier == tier)
    ).all()
    return {iid: to_money(price) for iid, price in rows}


def apply_filters(
    stmt: Select,
    *,
    q: str | None = None,
    kind: str | None = None,
    category: str | list[str] | None = None,
    active: bool | None = None,
    warehouse_id: int | None = None,
) -> Select:
    if q:
        needle = f"%{arabic.bare(q)}%"
        stmt = stmt.where(or_(
            arabic.sort_key(Item.name).like(needle),
            arabic.sort_key(Item.code).like(needle),
            arabic.sort_key(Item.category).like(needle),
        ))
    if kind:
        stmt = stmt.where(Item.kind == ItemKind(kind))
    if category:
        values = [category] if isinstance(category, str) else list(category)
        stmt = (stmt.where(Item.category == values[0]) if len(values) == 1
                else stmt.where(Item.category.in_(values)))
    if active is not None:
        stmt = stmt.where(Item.active.is_(active))
    if warehouse_id is not None:
        stmt = stmt.where(Item.default_warehouse_id == warehouse_id)
    return stmt


def filter_by_stock(
    rows: list[Item], on_hand: dict[int, Decimal], stock_filter: str | None,
    moved: set[int] | None = None,
) -> list[Item]:
    if not stock_filter or stock_filter == "all":
        return rows
    def keep(i: Item) -> bool:
        q = on_hand.get(i.id, ZERO_QTY)
        if stock_filter == "in_stock":
            return q > 0
        if stock_filter == "out_of_stock":
            return q == 0
        if stock_filter == "negative":
            return q < 0
        if stock_filter == "moved":
            return i.id in (moved or set())
        return True
    return [i for i in rows if keep(i)]


@dataclass
class Profile:
    item_id: int
    on_hand: Decimal
    stock_by_location: list[dict] = field(default_factory=list)
    sold_quantity: Decimal = ZERO_QTY
    sold_value: Decimal = ZERO
    purchased_quantity: Decimal = ZERO_QTY
    purchased_value: Decimal = ZERO
    avg_sale_price: Decimal = ZERO
    avg_purchase_price: Decimal = ZERO
    sales: list[dict] = field(default_factory=list)
    purchases: list[dict] = field(default_factory=list)
    movements: list[dict] = field(default_factory=list)
    price_history: list[dict] = field(default_factory=list)
    tier_prices: list[dict] = field(default_factory=list)


def _as_date(value: date | datetime | None) -> str | None:
    if isinstance(value, datetime):
        return str(value.date())
    return str(value) if value else None


def _location_names(db: Session) -> dict[tuple[str, int], str]:
    from src.models.user import User
    from src.models.warehouse import Custody, Warehouse

    out: dict[tuple[str, int], str] = {}
    for w in db.scalars(select(Warehouse)).all():
        out[("warehouse", w.id)] = w.name
    users = {u.id: (u.full_name or u.username) for u in db.scalars(select(User)).all()}
    custodies = db.scalars(select(Custody)).all()
    per_rep: dict[int | None, int] = {}
    for c in custodies:
        per_rep[c.rep_id] = per_rep.get(c.rep_id, 0) + 1
    for c in custodies:
        label = users.get(c.rep_id or 0, f"#{c.rep_id}")
        if c.family and per_rep.get(c.rep_id, 0) > 1:
            label = f"{label} — {c.family}"
        out[("custody", c.id)] = f"عهدة {label}"
    return out


def _branch_warehouses(db: Session, branch_id: int | None) -> set[int] | None:
    if branch_id is None:
        return None
    from src.models.warehouse import Warehouse

    return {w.id for w in db.scalars(
        select(Warehouse).where((Warehouse.branch_id == branch_id)
                                | (Warehouse.branch_id.is_(None)))).all()}


def _branch_custodies(db: Session, branch_id: int | None) -> set[int] | None:
    if branch_id is None:
        return None
    from src.models.ledger import Account
    from src.models.user import User
    from src.models.warehouse import Custody

    rows = db.execute(
        select(Custody.id, User.branch_id, Account.branch_id)
        .outerjoin(User, User.id == Custody.rep_id)
        .outerjoin(Account, Account.id == Custody.account_id)).all()
    return {cid for cid, rep_branch, acc_branch in rows
            if (rep_branch if rep_branch is not None else acc_branch) == branch_id}


def _only_mine(stmt, mine: set[int] | None, held: set[int] | None = None):
    if mine is None:
        return stmt
    return stmt.where(
        ((StockMovement.location_kind == LocationKind.warehouse)
         & StockMovement.location_id.in_(mine))
        | ((StockMovement.location_kind == LocationKind.custody)
           & StockMovement.location_id.in_(held or set())))


def _doc_mine(model, branch_id: int | None):
    from sqlalchemy import true

    if branch_id is None:
        return true()
    return or_(model.branch_id == branch_id, model.branch_id.is_(None))


def _length_str(db: Session, item: Item) -> str | None:
    from src.models.catalog import ItemUnit
    from src.services import uom_service

    rows = db.scalars(select(ItemUnit).where(ItemUnit.item_id == item.id)).all()
    n = uom_service.meters_per_piece(item.unit_of_measure, rows)
    return str(n) if n is not None else None


def balance(db: Session, item_id: int, *, branch_id: int | None = None) -> dict:
    from src.models.warehouse import Custody, Warehouse

    item = db.get(Item, item_id)
    if item is None:
        raise ItemProfileError("الصنف غير موجود.")

    signed = case(
        (StockMovement.direction == StockDirection.in_, StockMovement.quantity),
        else_=-StockMovement.quantity,
    )
    mine = _branch_warehouses(db, branch_id)
    mine_custody = _branch_custodies(db, branch_id)
    held = {
        (kind if isinstance(kind, str) else kind.value, loc_id): _qty(q)
        for kind, loc_id, q in db.execute(
            _only_mine(select(StockMovement.location_kind, StockMovement.location_id,
                              func.coalesce(func.sum(signed), 0))
                       .where(StockMovement.item_id == item_id), mine, mine_custody)
            .group_by(StockMovement.location_kind, StockMovement.location_id)
        ).all()
    }
    names = _location_names(db)

    locations: list[dict] = []
    wh_stmt = select(Warehouse)
    if mine is not None:
        wh_stmt = wh_stmt.where(Warehouse.id.in_(mine))
    for w in db.scalars(wh_stmt.order_by(Warehouse.id)).all():
        locations.append({
            "kind": "warehouse", "id": w.id, "name": w.name,
            "quantity": str(held.get(("warehouse", w.id), ZERO_QTY)),
        })
    for c in db.scalars(select(Custody).order_by(Custody.id)).all():
        if mine_custody is not None and c.id not in mine_custody:
            continue
        if not c.active and not held.get(("custody", c.id)):
            continue
        locations.append({
            "kind": "custody", "id": c.id,
            "name": names.get(("custody", c.id), f"عهدة #{c.id}"),
            "quantity": str(held.get(("custody", c.id), ZERO_QTY)),
        })
    total = sum((_qty(v) for v in held.values()), ZERO_QTY)

    tiers = {
        (p.tier.value if hasattr(p.tier, "value") else str(p.tier)): str(to_money(p.price))
        for p in db.scalars(select(ItemPrice).where(ItemPrice.item_id == item_id)).all()
    }
    last_sale = db.scalar(
        select(SalesInvoiceLine.unit_price)
        .join(SalesInvoice, SalesInvoice.id == SalesInvoiceLine.invoice_id)
        .where(SalesInvoiceLine.item_id == item_id)
        .where(_doc_mine(SalesInvoice, branch_id))
        .order_by(SalesInvoice.id.desc()).limit(1)
    )
    last_purchase = db.scalar(
        select(PurchaseInvoiceLine.unit_price)
        .join(PurchaseInvoice, PurchaseInvoice.id == PurchaseInvoiceLine.invoice_id)
        .where(PurchaseInvoiceLine.item_id == item_id)
        .where(_doc_mine(PurchaseInvoice, branch_id))
        .order_by(PurchaseInvoice.id.desc()).limit(1)
    )
    bought_qty, bought_value = db.execute(
        select(func.coalesce(
                   func.sum(PurchaseInvoiceLine.quantity * PurchaseInvoiceLine.unit_factor), 0),
               func.coalesce(func.sum(PurchaseInvoiceLine.line_total), 0))
        .join(PurchaseInvoice, PurchaseInvoice.id == PurchaseInvoiceLine.invoice_id)
        .where(PurchaseInvoiceLine.item_id == item_id)
        .where(_doc_mine(PurchaseInvoice, branch_id))
    ).one()
    bought_qty = _qty(bought_qty)

    return {
        "item": {
            "id": item.id, "code": item.code, "name": item.name,
            "category": item.category, "unit_of_measure": item.unit_of_measure,
            "meters_per_piece": _length_str(db, item),
        },
        "prices": {
            "last_sale": str(to_money(last_sale)) if last_sale is not None else None,
            "last_purchase": str(to_money(last_purchase)) if last_purchase is not None else None,
            "average_cost": (str(to_money(Decimal(str(bought_value)) / bought_qty))
                             if bought_qty else None),
            "list_price": str(to_money(item.sale_price)) if item.sale_price is not None else None,
            "tiers": tiers,
        },
        "locations": locations,
        "total": str(total),
    }


def profile(db: Session, item_id: int, *, limit: int = 200,
            branch_id: int | None = None) -> Profile:
    item = db.get(Item, item_id)
    if item is None:
        raise ItemProfileError("الصنف غير موجود.")

    names = _location_names(db)
    mine = _branch_warehouses(db, branch_id)
    mine_custody = _branch_custodies(db, branch_id)

    signed = case(
        (StockMovement.direction == StockDirection.in_, StockMovement.quantity),
        else_=-StockMovement.quantity,
    )
    per_location = db.execute(
        _only_mine(select(StockMovement.location_kind, StockMovement.location_id,
                          func.coalesce(func.sum(signed), 0))
                   .where(StockMovement.item_id == item_id), mine, mine_custody)
        .group_by(StockMovement.location_kind, StockMovement.location_id)
    ).all()
    stock_rows = []
    total = ZERO_QTY
    for kind, loc_id, qty in per_location:
        k = getattr(kind, "value", str(kind))
        q = _qty(qty)
        total += q
        stock_rows.append({
            "location_kind": k,
            "location_id": loc_id,
            "location": names.get((k, loc_id), f"{k} #{loc_id}"),
            "quantity": str(q),
        })
    stock_rows.sort(key=lambda r: Decimal(r["quantity"]), reverse=True)

    sale_rows = db.execute(
        select(SalesInvoiceLine, SalesInvoice)
        .join(SalesInvoice, SalesInvoice.id == SalesInvoiceLine.invoice_id)
        .where(SalesInvoiceLine.item_id == item_id)
        .where(_doc_mine(SalesInvoice, branch_id))
        .order_by(SalesInvoice.id.desc()).limit(limit)
    ).all()
    customer_names = _customer_names(db, [inv.customer_id for _, inv in sale_rows])
    sales = [
        {
            "invoice_id": inv.id,
            "document_number": inv.document_number,
            "date": _as_date(inv.created_at),
            "party": customer_names.get(inv.customer_id, f"#{inv.customer_id}"),
            "quantity": str(ln.quantity),
            "unit": ln.unit,
            "unit_price": str(to_money(ln.unit_price)),
            "line_total": str(to_money(ln.line_total)),
            "tier": getattr(ln.price_tier, "value", ln.price_tier),
        }
        for ln, inv in sale_rows
    ]
    sold_qty, sold_value = db.execute(
        select(func.coalesce(
                   func.sum(SalesInvoiceLine.quantity * SalesInvoiceLine.unit_factor), 0),
               func.coalesce(func.sum(SalesInvoiceLine.line_total), 0))
        .join(SalesInvoice, SalesInvoice.id == SalesInvoiceLine.invoice_id)
        .where(SalesInvoiceLine.item_id == item_id)
        .where(_doc_mine(SalesInvoice, branch_id))
    ).one()

    purchase_rows = db.execute(
        select(PurchaseInvoiceLine, PurchaseInvoice)
        .join(PurchaseInvoice, PurchaseInvoice.id == PurchaseInvoiceLine.invoice_id)
        .where(PurchaseInvoiceLine.item_id == item_id)
        .where(_doc_mine(PurchaseInvoice, branch_id))
        .order_by(PurchaseInvoice.id.desc()).limit(limit)
    ).all()
    supplier_names = _supplier_names(db, [inv.supplier_id for _, inv in purchase_rows])
    purchases = [
        {
            "invoice_id": inv.id,
            "document_number": inv.document_number,
            "date": _as_date(inv.created_at),
            "party": supplier_names.get(inv.supplier_id, f"#{inv.supplier_id}"),
            "quantity": str(ln.quantity),
            "unit": ln.unit,
            "unit_price": str(to_money(ln.unit_price)),
            "line_total": str(to_money(ln.line_total)),
        }
        for ln, inv in purchase_rows
    ]
    bought_qty, bought_value = db.execute(
        select(func.coalesce(
                   func.sum(PurchaseInvoiceLine.quantity * PurchaseInvoiceLine.unit_factor), 0),
               func.coalesce(func.sum(PurchaseInvoiceLine.line_total), 0))
        .join(PurchaseInvoice, PurchaseInvoice.id == PurchaseInvoiceLine.invoice_id)
        .where(PurchaseInvoiceLine.item_id == item_id)
        .where(_doc_mine(PurchaseInvoice, branch_id))
    ).one()

    movements = [
        {
            "id": m.id,
            "date": str(m.movement_date) if m.movement_date else _as_date(m.created_at),
            "movement_type": m.movement_type,
            "movement_label": stock_docs.movement_label(m.movement_type, m.source_doc_type),
            "direction": getattr(m.direction, "value", str(m.direction)),
            "quantity": str(_qty(m.quantity)),
            "location": names.get(
                (getattr(m.location_kind, "value", str(m.location_kind)), m.location_id),
                f"#{m.location_id}"),
            "source": f"{m.source_doc_type or ''} {m.source_doc_id or ''}".strip() or "-",
            "is_reversal": m.reverses_movement_id is not None,
        }
        for m in db.scalars(
            _only_mine(select(StockMovement).where(StockMovement.item_id == item_id), mine,
                       mine_custody)
            .order_by(StockMovement.id.desc()).limit(limit)
        ).all()
    ]

    history = [
        {
            "id": h.id,
            "field": h.field,
            "old_value": str(to_money(h.old_value)) if h.old_value is not None else None,
            "new_value": str(to_money(h.new_value)) if h.new_value is not None else None,
            "changed_at": _as_date(h.changed_at),
            "actor_user_id": h.actor_user_id,
        }
        for h in db.scalars(
            select(ItemPriceHistory).where(ItemPriceHistory.item_id == item_id)
            .order_by(ItemPriceHistory.id.desc()).limit(limit)
        ).all()
    ]
    tiers = [
        {"tier": getattr(p.tier, "value", str(p.tier)), "price": str(to_money(p.price))}
        for p in db.scalars(select(ItemPrice).where(ItemPrice.item_id == item_id)).all()
    ]

    sold_qty = _qty(sold_qty)
    bought_qty = _qty(bought_qty)
    return Profile(
        item_id=item_id,
        on_hand=total,
        stock_by_location=stock_rows,
        sold_quantity=sold_qty,
        sold_value=to_money(sold_value),
        purchased_quantity=bought_qty,
        purchased_value=to_money(bought_value),
        avg_sale_price=to_money(Decimal(str(sold_value)) / sold_qty) if sold_qty else ZERO,
        avg_purchase_price=(to_money(Decimal(str(bought_value)) / bought_qty)
                            if bought_qty else ZERO),
        sales=sales,
        purchases=purchases,
        movements=movements,
        price_history=history,
        tier_prices=tiers,
    )


def _customer_names(db: Session, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    from src.models.customer import Customer

    return {i: n for i, n in db.execute(
        select(Customer.id, Customer.name).where(Customer.id.in_(set(ids)))).all()}


def _supplier_names(db: Session, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    from src.models.supplier import Supplier

    return {i: n for i, n in db.execute(
        select(Supplier.id, Supplier.name).where(Supplier.id.in_(set(ids)))).all()}


def record_price_change(
    db: Session, *, item_id: int, field_name: str, old_value, new_value, actor_user_id: int | None,
) -> None:
    old = Decimal(str(old_value)) if old_value is not None else None
    new = Decimal(str(new_value)) if new_value is not None else None
    if old == new:
        return
    db.add(ItemPriceHistory(item_id=item_id, field=field_name, old_value=old, new_value=new,
                            actor_user_id=actor_user_id))
    db.flush()
