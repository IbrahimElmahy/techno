from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.money import ZERO, to_factor, to_money, to_qty
from src.lib import production
from src.lib.doc_order import newest_first
from src.models.bom import Bom
from src.models.catalog import Item
from src.models.manufacturing import (
    ProductionOrderReceipt,
    ProductionOrder,
    ProductionOrderMaterial,
    ProductionOrderProduct,
    ProductionState,
)
from src.models.stock import LocationKind, StockDirection
from src.models.warehouse import Warehouse
from src.services import (
    audit_service,
    costing_service,
    numbering,
    org_service,
    stock_service,
    uom_service,
)

DOC_TYPE = "production_order"
TRANSFER_DOC = "production_transfer"


class ProductionOrderError(Exception):
    pass


def _doc_number(db: Session) -> str:
    return numbering.next_document_number(db, ProductionOrder, "WO")


def _factor(db: Session, item: Item, unit: str | None) -> Decimal:
    if not unit:
        return Decimal(1)
    try:
        return Decimal(uom_service.resolve_factor(db, item, unit))
    except Exception as exc:
        raise ProductionOrderError(f"وحدة «{unit}» غير معرّفة للصنف «{item.name}».") from exc


def _warehouse(db: Session, item: Item, given: int | None) -> int:
    wid = given if given is not None else item.default_warehouse_id
    if wid is None:
        raise ProductionOrderError(f"الصنف «{item.name}» يحتاج إلى مخزن على السطر.")
    if db.get(Warehouse, int(wid)) is None:
        raise ProductionOrderError("المخزن غير موجود.")
    return int(wid)


def recipe_plan(db: Session, *, product_id: int, quantity, bom_id: int | None = None):
    bom = db.get(Bom, bom_id) if bom_id is not None else db.scalar(
        select(Bom).where(Bom.product_id == product_id, Bom.active.is_(True)))
    if bom is None:
        return []
    if bom.product_id != product_id:
        raise ProductionOrderError("هذه التركيبة لا تخص هذا المنتج.")
    scale = production.scale_factor(bom.output_quantity, quantity)
    return [(c.item_id, production.consumed_quantity(
        c.quantity, scale, getattr(c, "unit_factor", 1) or 1)) for c in bom.components]


def material_split(db: Session, order: ProductionOrder) -> list[dict]:
    if all(m.product_line_id is not None for m in order.materials):
        return []
    need: dict[int, dict[int, Decimal]] = {}
    for p in order.products:
        try:
            plan = recipe_plan(db, product_id=p.item_id, quantity=p.quantity, bom_id=p.bom_id)
        except ProductionOrderError:
            plan = recipe_plan(db, product_id=p.item_id, quantity=p.quantity)
        per: dict[int, Decimal] = {}
        for item_id, q in plan:
            per[item_id] = per.get(item_id, ZERO) + Decimal(str(q or 0))
        need[p.id] = per
    out: list[dict] = []
    for m in order.materials:
        if m.product_line_id is not None:
            continue
        weights = {pid: w[m.item_id] for pid, w in need.items() if w.get(m.item_id, ZERO) > 0}
        total = sum(weights.values(), ZERO)
        if not total:
            continue
        qty, cost = Decimal(str(m.quantity or 0)), Decimal(str(m.line_cost or 0))
        for pid, w in weights.items():
            out.append({"material_id": m.id, "product_line_id": pid,
                        "quantity": str(to_qty(qty * w / total)),
                        "line_cost": str(to_money(cost * w / total))})
    return out


def _active_bom(db: Session, *, product_id: int, bom_id=None):
    if bom_id:
        return db.get(Bom, int(bom_id))
    return db.scalars(select(Bom).where(Bom.product_id == product_id,
                                        Bom.active.is_(True))
                      .order_by(Bom.id.desc())).first()


def _build_lines(db: Session, order: ProductionOrder, products) -> None:
    if not products:
        raise ProductionOrderError("يجب أن يحتوي أمر التشغيل على منتج واحد على الأقل.")

    total_expense = ZERO
    total_plan_qty = to_qty(0)
    total_actual_qty = to_qty(0)
    total_material_qty = to_qty(0)

    for p in products:
        item = db.get(Item, int(p["item_id"]))
        if item is None:
            raise ProductionOrderError("صنف المنتج غير موجود.")
        p_unit = p.get("unit") or None
        p_factor = _factor(db, item, p_unit)
        raw_plan = p.get("planned_quantity") or p.get("quantity")
        planned = to_qty(Decimal(str(raw_plan)) * p_factor)
        actual = to_qty(Decimal(str(p.get("quantity") or raw_plan)) * p_factor)
        if actual <= to_qty(0):
            raise ProductionOrderError(f"يجب أن تكون كمية «{item.name}» أكبر من صفر.")
        p_wh = _warehouse(db, item, p.get("warehouse_id"))
        expense = to_money(p.get("expense_amount") or 0)
        if expense < ZERO:
            raise ProductionOrderError("لا يمكن أن تكون المصاريف سالبة.")
        unit_fee = to_money(p.get("unit_fee") or 0) if order.subcontractor_id else ZERO
        if unit_fee < ZERO:
            raise ProductionOrderError("لا يمكن أن تكون أجرة التشغيل سالبة.")
        if order.subcontractor_id:
            expense = to_money(actual * unit_fee)

        line = ProductionOrderProduct(
            order_id=order.id, item_id=item.id, warehouse_id=p_wh,
            planned_quantity=planned, quantity=actual, unit=p_unit, unit_factor=to_factor(p_factor),
            bom_id=p.get("bom_id"), material_cost=ZERO, expense_amount=expense,
            total_cost=ZERO, unit_cost=ZERO, unit_fee=unit_fee)
        order.products.append(line)
        db.flush()

        bom_stage: dict[int, str] = {}
        _bom = _active_bom(db, product_id=item.id, bom_id=p.get("bom_id"))
        if _bom is not None:
            bom_stage = {c.item_id: (c.stage or STAGE_PRODUCTION)
                         for c in _bom.components}

        rows = p.get("materials") or []
        if not rows:
            rows = [{"item_id": iid, "quantity": q, "planned_quantity": q} for iid, q in
                    recipe_plan(db, product_id=item.id, quantity=actual, bom_id=p.get("bom_id"))]
        if not rows:
            raise ProductionOrderError(
                f"«{item.name}» بلا خامات ولا وصفة — لا يمكن حساب التكلفة بدونها.")
        if len({int(m["item_id"]) for m in rows}) != len(rows):
            raise ProductionOrderError(f"توجد خامة متكررة تحت «{item.name}».")

        for m in rows:
            raw = db.get(Item, int(m["item_id"]))
            if raw is None:
                raise ProductionOrderError("صنف الخامة غير موجود.")
            m_unit = m.get("unit") or None
            m_factor = _factor(db, raw, m_unit)
            m_plan_raw = m.get("planned_quantity") or m.get("quantity")
            m_planned = to_qty(Decimal(str(m_plan_raw)) * m_factor)
            m_qty = to_qty(Decimal(str(m.get("quantity") or m_plan_raw)) * m_factor)
            if m_qty <= to_qty(0):
                raise ProductionOrderError(f"يجب أن تكون كمية «{raw.name}» أكبر من صفر.")
            waste = to_qty(m.get("waste_quantity") or 0)
            if waste < to_qty(0) or waste > m_qty:
                raise ProductionOrderError("يجب أن تكون كمية الهالك بين صفر والكمية المصروفة.")
            m_wh = _warehouse(db, raw, m.get("warehouse_id"))
            if order.subcontractor_id:
                wh = db.get(Warehouse, m_wh)
                if wh is not None and not wh.inventory_role:
                    raise ProductionOrderError(
                        f"حدّد حساب المخزون لمخزن «{wh.name}» من شاشة المخازن أولاً.")
            order.materials.append(ProductionOrderMaterial(
                order_id=order.id, product_line_id=line.id, item_id=raw.id,
                warehouse_id=m_wh,
                planned_quantity=m_planned, quantity=m_qty, unit=m_unit,
                unit_factor=to_factor(m_factor), unit_cost=ZERO, line_cost=ZERO,
                waste_quantity=waste,
                stage=(m.get("stage")
                       or bom_stage.get(raw.id)
                       or STAGE_PRODUCTION)))
            total_material_qty += m_qty

        total_expense += expense
        total_plan_qty += planned
        total_actual_qty += actual

    order.expense_amount = to_money(total_expense)
    order.planned_quantity = total_plan_qty
    order.product_quantity = total_actual_qty
    order.material_quantity = total_material_qty
    order.material_cost = ZERO
    order.total_cost = to_money(total_expense)
    db.flush()


def _set_subcontract(db: Session, order: ProductionOrder, header: dict) -> None:
    from src.models.supplier import Supplier

    if "subcontractor_id" in header:
        sid = header.get("subcontractor_id") or None
        if sid is not None and db.get(Supplier, int(sid)) is None:
            raise ProductionOrderError("المصنّع الخارجي غير موجود في الموردين.")
        order.subcontractor_id = int(sid) if sid is not None else None
    if "waste_allowed_pct" in header:
        pct = header.get("waste_allowed_pct")
        if pct is not None and not (ZERO <= Decimal(str(pct)) <= Decimal(100)):
            raise ProductionOrderError("نسبة الهالك المسموحة بين صفر و١٠٠.")
        order.waste_allowed_pct = pct if order.subcontractor_id else None


def excess_waste(order: ProductionOrder) -> list[dict]:
    if not order.subcontractor_id or order.waste_allowed_pct is None:
        return []
    pct = Decimal(str(order.waste_allowed_pct))
    out = []
    for m in order.materials:
        allowed = to_qty(to_qty(m.quantity) * pct / Decimal(100))
        extra = to_qty(to_qty(m.waste_quantity) - allowed)
        if extra > to_qty(0):
            out.append({"material_id": m.id, "product_line_id": m.product_line_id,
                        "item_id": m.item_id, "allowed": allowed, "excess": extra,
                        "value": to_money(extra * to_money(m.unit_cost))})
    return out


def _fee_lines(db: Session, order: ProductionOrder):
    from src.models.ledger import Direction
    from src.services import perpetual_service, supplier_service
    from src.services.ledger_service import LineInput

    done = order.state == ProductionState.done
    fee = to_money(sum((to_qty(p.received_quantity) * to_money(p.unit_fee)
                        for p in order.products), ZERO))
    charge = to_money(sum((r["value"] for r in excess_waste(order)), ZERO)) if done else ZERO
    if fee <= ZERO and charge <= ZERO:
        return []
    first = order.products[0]
    stock_acc = perpetual_service.location_account(
        db, order.branch_id, LocationKind.warehouse, first.warehouse_id)         or perpetual_service.accounts(db, order.branch_id).get("finished")
    if stock_acc is None:
        raise ProductionOrderError(
            "التصنيع الخارجي يحتاج حساب مخزون الإنتاج التام في الجرد المستمر لهذا الفرع.")
    supplier_acc = supplier_service.require_account(db, order.subcontractor_id).account_id
    doc = order.document_number
    lines = []
    if fee > ZERO:
        lines += [
            LineInput(stock_acc, Direction.debit, fee, statement=f"أجرة تشغيل خارجي — {doc}"),
            LineInput(supplier_acc, Direction.credit, fee, statement=f"أجرة تشغيل — {doc}",
                      partner_kind="supplier", partner_id=order.subcontractor_id),
        ]
    if charge > ZERO:
        lines += [
            LineInput(supplier_acc, Direction.debit, charge,
                      statement=f"هالك زائد عن المسموح — {doc}",
                      partner_kind="supplier", partner_id=order.subcontractor_id),
            LineInput(stock_acc, Direction.credit, charge,
                      statement=f"هالك زائد على المصنّع — {doc}"),
        ]
    return lines


def sync_fee(db: Session, order: ProductionOrder, actor_user_id: int) -> None:
    from src.services import ledger_service
    from src.services.document_edit_service import _drop_entry

    if order.fee_entry_id:
        entry_id = order.fee_entry_id
        order.fee_entry_id = None
        db.flush()
        _drop_entry(db, entry_id, actor_user_id=actor_user_id, reason="subcontract.sync",
                    document=f"{DOC_TYPE}:{order.id}")
    if not order.subcontractor_id or order.state == ProductionState.reversed:
        db.flush()
        return
    lines = _fee_lines(db, order)
    if not lines:
        db.flush()
        return
    days = [r.receipt_date for r in order.receipts if r.receipt_date]
    day = max(days) if days else order.production_date
    entry = ledger_service.post_entry(
        db, entry_type="subcontract", actor_user_id=actor_user_id, lines=lines,
        branch_id=order.branch_id, entry_date=day,
        description=f"تشغيل خارجي — {order.document_number}",
        partner_kind="supplier", partner_id=order.subcontractor_id)
    order.fee_entry_id = entry.id
    db.flush()


def _enforce_factory_branch(db: Session, order: ProductionOrder) -> None:
    whs = [p.warehouse_id for p in order.products] + [m.warehouse_id for m in order.materials]
    branch_id, problem = org_service.production_branch_problem(db, order.branch_id, whs)
    if problem:
        raise ProductionOrderError(problem)
    order.branch_id = branch_id


def create_order(
    db: Session,
    *,
    products,
    actor_user_id: int,
    production_date: date | None = None,
    branch_id: int | None = None,
    external_document_number: str | None = None,
    paper_number: str | None = None,
    statement1: str | None = None,
    notes: str | None = None,
    reviewed: bool = False,
    execute: bool = False,
    allow_negative: bool = False,
    subcontractor_id: int | None = None,
    waste_allowed_pct=None,
) -> ProductionOrder:
    order = ProductionOrder(
        document_number=_doc_number(db),
        production_date=production_date or date.today(), branch_id=branch_id,
        external_document_number=(external_document_number or None),
        paper_number=(paper_number or None),
        statement1=(statement1 or None), notes=(notes or None), reviewed=bool(reviewed),
        state=ProductionState.draft,
        material_cost=ZERO, expense_amount=ZERO, total_cost=ZERO,
        planned_quantity=to_qty(0), product_quantity=to_qty(0), material_quantity=to_qty(0),
        actor_user_id=actor_user_id)
    db.add(order)
    db.flush()
    _set_subcontract(db, order, {"subcontractor_id": subcontractor_id,
                                 "waste_allowed_pct": waste_allowed_pct})
    _build_lines(db, order, products)
    if order.branch_id is None and order.products and len(org_service.factory_branches(db)) != 1:
        w = db.get(Warehouse, order.products[0].warehouse_id)
        order.branch_id = w.branch_id if w is not None else None
    _enforce_factory_branch(db, order)
    audit_service.record(db, action="production_order.create", actor_user_id=actor_user_id,
                         entity_type="production_order", entity_id=order.id,
                         after={"doc": order.document_number})
    if execute:
        execute_order(db, order_id=order.id, actor_user_id=actor_user_id,
                      allow_negative=allow_negative)
    return order


def update_order(db: Session, *, order_id: int, products, actor_user_id: int, **header) -> ProductionOrder:
    order = db.get(ProductionOrder, order_id)
    if order is None:
        raise ProductionOrderError("أمر التشغيل غير موجود.")
    if order.state == ProductionState.in_progress:
        raise ProductionOrderError(
            "بدأ الأمر وصُرفت خاماته — أغلقه وسجّل الناتج، أو اعكسه وأنشئ غيره.")
    if order.state not in (ProductionState.draft, ProductionState.confirmed):
        raise ProductionOrderError("لا يمكن تعديل الأمر المنفّذ — اعكسه وأنشئ غيره.")
    for field in ("production_date", "branch_id", "external_document_number", "paper_number",
                  "statement1", "notes", "reviewed"):
        if field in header:
            setattr(order, field, header[field])
    for line in list(order.materials):
        db.delete(line)
    for line in list(order.products):
        db.delete(line)
    db.flush()
    _set_subcontract(db, order, header)
    _build_lines(db, order, products)
    _enforce_factory_branch(db, order)
    order.state = ProductionState.draft
    order.reviewed = False
    audit_service.record(db, action="production_order.update", actor_user_id=actor_user_id,
                         entity_type="production_order", entity_id=order.id)
    return order


def edit_done_order(db: Session, *, order_id: int, products, actor_user_id: int,
                    allow_negative: bool = False, **header) -> ProductionOrder:
    from sqlalchemy import delete

    from src.services.document_edit_service import _drop_stock

    order = db.get(ProductionOrder, order_id)
    if order is None:
        raise ProductionOrderError("أمر التشغيل غير موجود.")
    if order.imported_from is not None:
        return edit_imported_order(db, order=order, products=products,
                                   actor_user_id=actor_user_id,
                                   allow_negative=allow_negative, **header)
    if order.state != ProductionState.done:
        return update_order(db, order_id=order_id, products=products,
                            actor_user_id=actor_user_id, **header)
    if order.reverses_id is not None:
        raise ProductionOrderError("لا يمكن تعديل أمر التراجع.")
    if db.scalar(select(ProductionOrder.id).where(
            ProductionOrder.reverses_id == order_id)) is not None:
        raise ProductionOrderError("هذا الأمر متراجع عنه — لا يمكن تعديله.")
    before = {"products": [{"item_id": p.item_id, "quantity": str(p.quantity),
                            "warehouse_id": p.warehouse_id} for p in order.products],
              "materials": [{"item_id": m.item_id, "quantity": str(m.quantity),
                             "warehouse_id": m.warehouse_id} for m in order.materials],
              "total_cost": str(order.total_cost)}
    frozen = {m.item_id: to_money(m.unit_cost) for m in order.materials
              if to_money(m.unit_cost or 0) > ZERO}
    db.execute(delete(ProductionOrderReceipt).where(ProductionOrderReceipt.order_id == order_id))
    for line in list(order.materials):
        db.delete(line)
    for line in list(order.products):
        db.delete(line)
    db.flush()
    _drop_stock(db, source_doc_type=DOC_TYPE, source_doc_id=order_id)
    _drop_stock(db, source_doc_type=TRANSFER_DOC, source_doc_id=order_id)
    _touch_transfer(db, order_id)
    db.flush()
    db.expire(order)
    for field in ("production_date", "branch_id", "external_document_number", "paper_number",
                  "statement1", "notes"):
        if field in header and not (field in ("production_date", "branch_id")
                                    and header[field] is None):
            setattr(order, field, header[field])
    _set_subcontract(db, order, header)
    _build_lines(db, order, products)
    _enforce_factory_branch(db, order)
    order.state = ProductionState.draft
    db.flush()
    new_ids = {m.item_id for m in order.materials} - set(frozen)
    if new_ids:
        dated = costing_service.known_costs(db, new_ids, as_of=order.production_date)
        frozen.update({i: to_money(dated.get(i, ZERO)) for i in new_ids
                       if to_money(dated.get(i, ZERO)) > ZERO})
    execute_order(db, order_id=order_id, actor_user_id=actor_user_id,
                  allow_negative=allow_negative, costs=frozen)
    audit_service.record(db, action="production_order.edit", actor_user_id=actor_user_id,
                         entity_type="production_order", entity_id=order.id, before=before,
                         after={"total_cost": str(order.total_cost)})
    return order


def _qty_of(raw, factor: Decimal) -> Decimal:
    return to_qty(Decimal(str(raw)) * factor)


def edit_imported_order(db: Session, *, order: ProductionOrder, products, actor_user_id: int,
                        allow_negative: bool = False, **header) -> ProductionOrder:
    from collections import defaultdict

    from src.services import perpetual_service
    from src.services.perpetual_service import allocate

    if not products:
        raise ProductionOrderError("يجب أن يحتوي أمر التشغيل على منتج واحد على الأقل.")
    new_date = header.get("production_date") or order.production_date
    start = perpetual_service.perpetual_from(db, order.branch_id)
    if start is not None and new_date >= start:
        raise ProductionOrderError(
            f"تاريخ الأمر المنقول من a5 يجب أن يسبق بداية الجرد المستمر ({start.isoformat()}).")

    old_out: dict[tuple[int, int], Decimal] = defaultdict(lambda: to_qty(0))
    old_in: dict[tuple[int, int], Decimal] = defaultdict(lambda: to_qty(0))
    for m in order.materials:
        old_out[(m.item_id, int(m.warehouse_id))] += to_qty(m.quantity)
    for p in order.products:
        old_in[(p.item_id, int(p.warehouse_id))] += to_qty(p.quantity)
    before = {"products": [{"item_id": p.item_id, "quantity": str(p.quantity),
                            "warehouse_id": p.warehouse_id} for p in order.products],
              "materials": [{"item_id": m.item_id, "quantity": str(m.quantity),
                             "warehouse_id": m.warehouse_id} for m in order.materials],
              "total_cost": str(order.total_cost)}
    frozen = {m.item_id: to_money(m.unit_cost) for m in order.materials
              if to_money(m.unit_cost or 0) > ZERO}
    share = {p.item_id: to_money(p.material_cost or 0) / to_qty(p.quantity)
             for p in order.products if to_qty(p.quantity) > to_qty(0)
             and to_money(p.material_cost or 0) > ZERO}

    for line in list(order.materials):
        db.delete(line)
    for line in list(order.products):
        db.delete(line)
    db.flush()
    db.expire(order)
    for field in ("production_date", "external_document_number", "paper_number",
                  "statement1", "notes"):
        if field in header and not (field == "production_date" and header[field] is None):
            setattr(order, field, header[field])

    new_products: list[ProductionOrderProduct] = []
    mats: list[dict] = []
    for p in products:
        item = db.get(Item, int(p["item_id"]))
        if item is None:
            raise ProductionOrderError("صنف المنتج غير موجود.")
        p_unit = p.get("unit") or None
        p_factor = _factor(db, item, p_unit)
        qty = _qty_of(p.get("quantity") or p.get("planned_quantity") or 0, p_factor)
        if qty <= to_qty(0):
            raise ProductionOrderError(f"يجب أن تكون كمية «{item.name}» أكبر من صفر.")
        expense = to_money(p.get("expense_amount") or 0)
        if expense < ZERO:
            raise ProductionOrderError("لا يمكن أن تكون المصاريف سالبة.")
        line = ProductionOrderProduct(
            order_id=order.id, item_id=item.id, warehouse_id=_warehouse(db, item, p.get("warehouse_id")),
            planned_quantity=qty, quantity=qty, received_quantity=qty, unit=p_unit,
            unit_factor=to_factor(p_factor), bom_id=p.get("bom_id"), material_cost=ZERO,
            expense_amount=expense, total_cost=ZERO, unit_cost=ZERO, unit_fee=ZERO)
        order.products.append(line)
        new_products.append(line)
        for m in p.get("materials") or []:
            raw = db.get(Item, int(m["item_id"]))
            if raw is None:
                raise ProductionOrderError("صنف الخامة غير موجود.")
            m_unit = m.get("unit") or None
            m_qty = _qty_of(m.get("quantity") or m.get("planned_quantity") or 0,
                            _factor(db, raw, m_unit))
            if m_qty <= to_qty(0):
                raise ProductionOrderError(f"يجب أن تكون كمية «{raw.name}» أكبر من صفر.")
            waste = to_qty(m.get("waste_quantity") or 0)
            if waste < to_qty(0) or waste > m_qty:
                raise ProductionOrderError("يجب أن تكون كمية الهالك بين صفر والكمية المصروفة.")
            mats.append({"item_id": raw.id, "warehouse_id": _warehouse(db, raw, m.get("warehouse_id")),
                         "quantity": m_qty, "waste": waste})
    if not mats:
        raise ProductionOrderError("أدخل خامة واحدة على الأقل.")
    db.flush()

    new_ids = {r["item_id"] for r in mats} - set(frozen)
    if new_ids:
        dated = costing_service.known_costs(db, new_ids, as_of=order.production_date)
        frozen.update({i: to_money(dated.get(i, ZERO)) for i in new_ids})
    material_total = ZERO
    material_qty = to_qty(0)
    for row in mats:
        item_id, wh = row["item_id"], row["warehouse_id"]
        unit = to_money(frozen.get(item_id, ZERO))
        cost = production.line_cost(row["quantity"], unit)
        order.materials.append(ProductionOrderMaterial(
            order_id=order.id, product_line_id=None, item_id=item_id, warehouse_id=wh,
            planned_quantity=row["quantity"], quantity=row["quantity"], unit=None,
            unit_factor=to_factor(Decimal(1)), unit_cost=unit, line_cost=cost,
            waste_quantity=row["waste"], stage=STAGE_PRODUCTION))
        material_total += cost
        material_qty += row["quantity"]

    weights = [share.get(p.item_id, ZERO) * to_qty(p.quantity) for p in new_products]
    if sum(weights, ZERO) <= ZERO:
        weights = [Decimal(str(to_qty(p.quantity))) for p in new_products]
    for p, part in zip(new_products, allocate(to_money(material_total), weights)):
        p.material_cost = to_money(part)
        p.total_cost = to_money(p.material_cost + p.expense_amount)
        p.unit_cost = production.unit_cost(p.total_cost, p.quantity)
    order.material_cost = to_money(material_total)
    order.expense_amount = to_money(sum((p.expense_amount for p in new_products), ZERO))
    order.total_cost = to_money(order.material_cost + order.expense_amount)
    order.planned_quantity = to_qty(sum((p.quantity for p in new_products), to_qty(0)))
    order.product_quantity = order.planned_quantity
    order.material_quantity = material_qty
    order.state = ProductionState.done
    db.flush()

    new_out: dict[tuple[int, int], Decimal] = defaultdict(lambda: to_qty(0))
    new_in: dict[tuple[int, int], Decimal] = defaultdict(lambda: to_qty(0))
    for row in mats:
        new_out[(row["item_id"], row["warehouse_id"])] += row["quantity"]
    for p in new_products:
        new_in[(p.item_id, int(p.warehouse_id))] += to_qty(p.quantity)

    def post(item_id: int, wh: int, qty: Decimal, movement_type: str,
             direction: StockDirection) -> None:
        stock_service.post_movement(
            db, item_id=item_id, location_kind=LocationKind.warehouse, location_id=wh,
            movement_type=movement_type, direction=direction, quantity=qty,
            actor_user_id=actor_user_id, source_doc_type=DOC_TYPE, source_doc_id=order.id,
            allow_negative=allow_negative, movement_date=order.production_date)

    for key in set(old_in) | set(new_in):
        diff = to_qty(new_in[key] - old_in[key])
        if diff > to_qty(0):
            post(*key, diff, "production_in", StockDirection.in_)
        elif diff < to_qty(0):
            post(*key, -diff, "reverse_production_in", StockDirection.out)
    for key in set(old_out) | set(new_out):
        diff = to_qty(new_out[key] - old_out[key])
        if diff > to_qty(0):
            post(*key, diff, "consumption_out", StockDirection.out)
        elif diff < to_qty(0):
            post(*key, -diff, "reverse_consumption_out", StockDirection.in_)
    db.flush()
    audit_service.record(db, action="production_order.edit_imported", actor_user_id=actor_user_id,
                         entity_type="production_order", entity_id=order.id, before=before,
                         after={"total_cost": str(order.total_cost)})
    return order


def confirm_order(db: Session, *, order_id: int, actor_user_id: int) -> ProductionOrder:
    order = db.get(ProductionOrder, order_id)
    if order is None:
        raise ProductionOrderError("أمر التشغيل غير موجود.")
    if order.state != ProductionState.draft:
        raise ProductionOrderError("التأكيد متاح للمسودة فقط.")
    order.state = ProductionState.confirmed
    order.reviewed = True
    db.flush()
    audit_service.record(db, action="production_order.confirm", actor_user_id=actor_user_id,
                         entity_type="production_order", entity_id=order.id)
    return order


STAGE_PRODUCTION = "production"
STAGE_QUALITY = "quality"


def stage_of(material) -> str:
    return material.stage or STAGE_PRODUCTION


def pending(order: ProductionOrder, stage: str | None = None) -> list:
    return [m for m in order.materials
            if m.stock_movement_id is None
            and (stage is None or stage_of(m) == stage)]


def shortages(db: Session, rows) -> list[str]:
    need: dict[tuple[int, int], Decimal] = {}
    for m in rows:
        key = (m.item_id, int(m.warehouse_id))
        need[key] = need.get(key, ZERO) + to_qty(m.quantity)
    out = []
    for (item_id, wh_id), qty in need.items():
        have = to_qty(stock_service.on_hand(db, item_id, LocationKind.warehouse, wh_id))
        if have < qty:
            item = db.get(Item, item_id)
            wh = db.get(Warehouse, wh_id)
            out.append(f"• {item.name if item else item_id} في «{wh.name if wh else wh_id}»: "
                       f"المطلوب {qty.normalize():f} والمتاح {have.normalize():f}")
    return out


def _wip_of(db: Session, order: ProductionOrder) -> int | None:
    from src.services import perpetual_service

    if not perpetual_service.is_active(db, order.branch_id, order.production_date):
        return None
    return db.scalar(select(Warehouse.id).where(
        Warehouse.branch_id == order.branch_id, Warehouse.inventory_role == "wip",
        Warehouse.active.is_(True)).order_by(Warehouse.id).limit(1))


def _to_wip(db: Session, order: ProductionOrder, m, wip: int, actor_user_id: int,
            allow_negative: bool) -> None:
    q = to_qty(m.quantity)
    for location_id, movement_type, direction in (
            (int(m.warehouse_id), "transfer_out", StockDirection.out),
            (wip, "transfer_in", StockDirection.in_)):
        stock_service.post_movement(
            db, item_id=m.item_id, location_kind=LocationKind.warehouse,
            location_id=location_id, movement_type=movement_type, direction=direction,
            quantity=q, actor_user_id=actor_user_id, source_doc_type=TRANSFER_DOC,
            source_doc_id=order.id, allow_negative=allow_negative)


def _touch_transfer(db: Session, order_id: int) -> None:
    db.info.setdefault("inventory_touched", set()).add((TRANSFER_DOC, int(order_id)))


def _issue_materials(db: Session, order: ProductionOrder, actor_user_id: int,
                     *, stage: str | None = None, allow_negative: bool = False,
                     costs: dict[int, Decimal] | None = None) -> Decimal:
    rows = pending(order, stage)
    if not rows:
        return ZERO
    wip = _wip_of(db, order)
    missing = [] if allow_negative else shortages(db, rows)
    if missing:
        raise ProductionOrderError(
            "الخامات التالية غير كافية في مخازنها — حوّل الكمية للمخزن أو غيّر مخزن الخامة:" + chr(10)
            + chr(10).join(missing))
    costs = costs or {}
    averages = costing_service.average_cost_bulk(
        db, {m.item_id for m in rows if m.item_id not in costs})
    averages.update(costs)
    total = ZERO
    for m in rows:
        where = int(m.warehouse_id)
        if wip is not None and where != wip:
            _to_wip(db, order, m, wip, actor_user_id, allow_negative)
            where = wip
        mv = stock_service.post_movement(
            db, item_id=m.item_id, location_kind=LocationKind.warehouse,
            location_id=where, movement_type="consumption_out",
            direction=StockDirection.out, quantity=to_qty(m.quantity),
            actor_user_id=actor_user_id, source_doc_type=DOC_TYPE, source_doc_id=order.id,
            allow_negative=allow_negative)
        m.unit_cost = to_money(averages.get(m.item_id, ZERO))
        m.line_cost = production.line_cost(m.quantity, m.unit_cost)
        m.stock_movement_id = mv.id
        total += m.line_cost
    return to_money(total)


def issue_quality(db: Session, *, order_id: int, actor_user_id: int) -> ProductionOrder:
    order = db.get(ProductionOrder, order_id)
    if order is None:
        raise ProductionOrderError("أمر التشغيل غير موجود.")
    if order.imported_from is not None:
        raise ProductionOrderError("الأمر المنقول من a5 مكتمل في نظامهم.")
    if order.state != ProductionState.in_progress:
        raise ProductionOrderError("تُصرف خامات الجودة للأمر الجاري فقط.")
    if not pending(order, STAGE_QUALITY):
        raise ProductionOrderError("لا توجد خامات جودة لم تُصرف بعد في هذا الأمر.")
    order.material_cost = to_money(
        to_money(order.material_cost)
        + _issue_materials(db, order, actor_user_id, stage=STAGE_QUALITY))
    order.total_cost = to_money(order.material_cost + order.expense_amount)
    db.flush()
    audit_service.record(db, action="production_order.issue_quality",
                         actor_user_id=actor_user_id, entity_type="production_order",
                         entity_id=order.id, after={"materials": str(order.material_cost)})
    return order


def start_order(db: Session, *, order_id: int, actor_user_id: int) -> ProductionOrder:
    order = db.get(ProductionOrder, order_id)
    if order is None:
        raise ProductionOrderError("أمر التشغيل غير موجود.")
    if order.imported_from is not None:
        raise ProductionOrderError("الأمر المنقول من a5 مكتمل في نظامهم.")
    if order.state != ProductionState.confirmed:
        raise ProductionOrderError("يبدأ التشغيل من الأمر المؤكد فقط.")
    order.material_cost = _issue_materials(db, order, actor_user_id,
                                           stage=STAGE_PRODUCTION)
    order.total_cost = to_money(order.material_cost + order.expense_amount)
    order.state = ProductionState.in_progress
    db.flush()
    audit_service.record(db, action="production_order.start", actor_user_id=actor_user_id,
                         entity_type="production_order", entity_id=order.id,
                         after={"materials": str(order.material_cost)})
    return order


def receive_output(db: Session, *, order_id: int, actor_user_id: int,
                   rows: dict[int, Decimal], receipt_date=None,
                   notes: str | None = None) -> ProductionOrder:
    order = db.get(ProductionOrder, order_id)
    if order is None:
        raise ProductionOrderError("أمر التشغيل غير موجود.")
    if order.imported_from is not None:
        raise ProductionOrderError("الأمر المنقول من a5 مكتمل في نظامهم.")
    if order.state != ProductionState.in_progress:
        raise ProductionOrderError("الاستلام متاح للأمر الجاري فقط.")
    if not rows:
        raise ProductionOrderError("لم تُدخل أي كمية.")

    by_id = {p.id: p for p in order.products}
    when = receipt_date or order.production_date
    total = to_qty(0)
    for line_id, raw in rows.items():
        line = by_id.get(int(line_id))
        if line is None:
            raise ProductionOrderError("سطر المنتج غير موجود في هذا الأمر.")
        q = to_qty(Decimal(str(raw or 0)))
        if q <= to_qty(0):
            continue
        mv = stock_service.post_movement(
            db, item_id=line.item_id, location_kind=LocationKind.warehouse,
            location_id=int(line.warehouse_id), movement_type="production_in",
            direction=StockDirection.in_, quantity=q, actor_user_id=actor_user_id,
            source_doc_type=DOC_TYPE, source_doc_id=order.id, movement_date=when)
        db.add(ProductionOrderReceipt(
            order_id=order.id, product_line_id=line.id, quantity=q,
            receipt_date=when, notes=notes, stock_movement_id=mv.id,
            actor_user_id=actor_user_id))
        line.received_quantity = to_qty(to_qty(line.received_quantity) + q)
        total += q
    if total <= to_qty(0):
        raise ProductionOrderError("يجب أن تكون الكمية المستلمة أكبر من صفر.")
    db.flush()
    db.refresh(order)
    sync_fee(db, order, actor_user_id)
    audit_service.record(db, action="production_order.receive",
                         actor_user_id=actor_user_id, entity_type="production_order",
                         entity_id=order.id, after={"quantity": str(total)})
    return order


def undo_receipt(db: Session, *, order_id: int, receipt_id: int,
                 actor_user_id: int) -> ProductionOrder:
    order = db.get(ProductionOrder, order_id)
    if order is None:
        raise ProductionOrderError("أمر التشغيل غير موجود.")
    if order.state != ProductionState.in_progress:
        raise ProductionOrderError("عكس الاستلام متاح للأمر الجاري فقط.")
    rc = db.get(ProductionOrderReceipt, receipt_id)
    if rc is None or rc.order_id != order.id:
        raise ProductionOrderError("دفعة الاستلام غير موجودة في هذا الأمر.")
    if rc.stock_movement_id:
        stock_service.reverse_movement(
            db, original_id=rc.stock_movement_id, actor_user_id=actor_user_id,
            movement_type="reverse_production_in")
    line = db.get(ProductionOrderProduct, rc.product_line_id)
    if line is not None:
        left = to_qty(to_qty(line.received_quantity) - to_qty(rc.quantity))
        line.received_quantity = left if left > to_qty(0) else to_qty(0)
    db.delete(rc)
    db.flush()
    db.refresh(order)
    sync_fee(db, order, actor_user_id)
    audit_service.record(db, action="production_order.undo_receipt",
                         actor_user_id=actor_user_id, entity_type="production_order",
                         entity_id=order.id, after={"quantity": str(rc.quantity)})
    return order


def execute_order(db: Session, *, order_id: int, actor_user_id: int,
                  outputs: dict[int, Decimal] | None = None,
                  waste: dict[int, Decimal] | None = None,
                  allow_negative: bool = False,
                  costs: dict[int, Decimal] | None = None) -> ProductionOrder:
    order = db.get(ProductionOrder, order_id)
    if order is None:
        raise ProductionOrderError("أمر التشغيل غير موجود.")
    if order.imported_from is not None:
        raise ProductionOrderError("الأمر المنقول من a5 منفّذ في نظامهم — لا يمكن ترحيله مرة أخرى.")
    if order.state not in (ProductionState.draft, ProductionState.confirmed,
                           ProductionState.in_progress):
        raise ProductionOrderError("هذا الأمر مُرحّل مسبقاً.")

    if outputs:
        by_id = {p.id: p for p in order.products}
        for line_id, qty in outputs.items():
            line = by_id.get(int(line_id))
            if line is None:
                raise ProductionOrderError("سطر المنتج غير موجود في هذا الأمر.")
            q = to_qty(Decimal(str(qty)))
            if q <= to_qty(0):
                raise ProductionOrderError("يجب أن تكون الكمية الناتجة أكبر من صفر.")
            if q < to_qty(line.received_quantity):
                raise ProductionOrderError(
                    f"الناتج ({q}) أقل من المستلم فعلاً "
                    f"({to_qty(line.received_quantity)}) — اعكس دفعة الاستلام الخاطئة "
                    f"من كشف الدفعات أولاً.")
            line.quantity = q
        order.product_quantity = to_qty(sum((to_qty(p.quantity) for p in order.products),
                                            to_qty(0)))
        db.flush()
    else:
        for p_line in order.products:
            if to_qty(p_line.received_quantity) > to_qty(0):
                p_line.quantity = to_qty(p_line.received_quantity)
        order.product_quantity = to_qty(sum((to_qty(p.quantity) for p in order.products),
                                            to_qty(0)))
        db.flush()

    if waste:
        by_mid = {m.id: m for m in order.materials}
        for line_id, qty in waste.items():
            line = by_mid.get(int(line_id))
            if line is None:
                raise ProductionOrderError("سطر الخامة غير موجود في هذا الأمر.")
            w = to_qty(Decimal(str(qty or 0)))
            if w < to_qty(0) or w > to_qty(line.quantity):
                raise ProductionOrderError(
                    "يجب أن يكون الهالك بين صفر والكمية المصروفة.")
            line.waste_quantity = w
        db.flush()

    by_line: dict[int, Decimal] = {}
    _issue_materials(db, order, actor_user_id, allow_negative=allow_negative, costs=costs)
    for m in order.materials:
        if m.product_line_id is not None:
            by_line[m.product_line_id] = (
                by_line.get(m.product_line_id, ZERO) + to_money(m.line_cost))

    if order.subcontractor_id:
        charge: dict[int, Decimal] = {}
        for r in excess_waste(order):
            charge[r["product_line_id"]] = charge.get(r["product_line_id"], ZERO) + r["value"]
        for p in order.products:
            p.expense_amount = to_money(to_qty(p.quantity) * to_money(p.unit_fee)
                                        - charge.get(p.id, ZERO))
        order.expense_amount = to_money(sum((to_money(p.expense_amount)
                                             for p in order.products), ZERO))

    material_cost = ZERO
    for p in order.products:
        remaining = to_qty(to_qty(p.quantity) - to_qty(p.received_quantity))
        mv = (stock_service.post_movement(
            db, item_id=p.item_id, location_kind=LocationKind.warehouse,
            location_id=int(p.warehouse_id), movement_type="production_in",
            direction=StockDirection.in_, quantity=remaining,
            actor_user_id=actor_user_id, source_doc_type=DOC_TYPE, source_doc_id=order.id)
            if remaining > to_qty(0) else None)
        if mv is not None:
            p.stock_movement_id = mv.id
        p.received_quantity = to_qty(p.quantity)
        p.material_cost = to_money(by_line.get(p.id, ZERO))
        p.total_cost = to_money(p.material_cost + p.expense_amount)
        p.unit_cost = production.unit_cost(p.total_cost, p.quantity)
        material_cost += p.material_cost

    order.material_cost = to_money(material_cost)
    order.total_cost = to_money(material_cost + order.expense_amount)
    order.state = ProductionState.done
    db.flush()
    sync_fee(db, order, actor_user_id)
    audit_service.record(db, action="production_order.execute", actor_user_id=actor_user_id,
                         entity_type="production_order", entity_id=order.id,
                         after={"cost": str(order.total_cost)})
    return order


def list_orders(db: Session, *, search: str | None = None, branch_id: int | None = None,
                state: str | None = None, date_from=None, date_to=None,
                imported: bool | None = None, statement: str | None = None):
    stmt = select(ProductionOrder)
    if branch_id is not None:
        stmt = stmt.where(ProductionOrder.branch_id == branch_id)
    if state:
        stmt = stmt.where(ProductionOrder.state == ProductionState(state))
    if date_from is not None:
        stmt = stmt.where(ProductionOrder.production_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(ProductionOrder.production_date <= date_to)
    if imported is True:
        stmt = stmt.where(ProductionOrder.imported_from.is_not(None))
    elif imported is False:
        stmt = stmt.where(ProductionOrder.imported_from.is_(None))
    if search:
        q = f"%{search.strip()}%"
        stmt = stmt.where(ProductionOrder.document_number.ilike(q)
                          | ProductionOrder.external_document_number.ilike(q)
                          | ProductionOrder.paper_number.ilike(q)
                          | ProductionOrder.statement1.ilike(q)
                          | ProductionOrder.notes.ilike(q))
    if statement and statement.strip():
        stmt = stmt.where(ProductionOrder.statement1.ilike(f"%{statement.strip()}%"))
    return db.scalars(stmt.order_by(*newest_first(ProductionOrder, ProductionOrder.production_date))).all()


def get_order(db: Session, order_id: int) -> ProductionOrder | None:
    return db.get(ProductionOrder, order_id)


def reversed_ids(db: Session) -> set[int]:
    return {r for (r,) in db.execute(
        select(ProductionOrder.reverses_id).where(
            ProductionOrder.reverses_id.is_not(None))).all()}


def delete_draft(db: Session, *, order_id: int, actor_user_id: int) -> None:
    order = db.get(ProductionOrder, order_id)
    if order is None:
        raise ProductionOrderError("أمر التشغيل غير موجود.")
    if order.state not in (ProductionState.draft, ProductionState.confirmed):
        raise ProductionOrderError("لا يمكن حذف الأمر المنفّذ — اعكسه.")
    audit_service.record(db, action="production_order.delete", actor_user_id=actor_user_id,
                         entity_type="production_order", entity_id=order.id,
                         before={"doc": order.document_number})
    db.delete(order)
    db.flush()


def purge_order(db: Session, *, order_id: int, actor_user_id: int, pair_ok: bool = False) -> str:
    from sqlalchemy import delete

    from src.models.stock import StockMovement
    from src.services.document_edit_service import _drop_stock

    order = db.get(ProductionOrder, order_id)
    if order is None:
        raise ProductionOrderError("أمر التشغيل غير موجود.")
    if order.imported_from is not None:
        raise ProductionOrderError(
            f"{order.document_number} منقول من a5 — لا يمكن حذفه من هنا.")
    if not pair_ok and (order.reverses_id is not None or db.scalar(select(ProductionOrder.id).where(
            ProductionOrder.reverses_id == order_id)) is not None):
        raise ProductionOrderError(
            f"{order.document_number} مرتبط بأمر عكس (أو هو نفسه عكس) — احذفهما معاً بقرار.")
    doc = order.document_number
    before = {"doc": doc, "state": order.state.value if order.state else None,
              "branch_id": order.branch_id}
    if order.fee_entry_id:
        from src.services.document_edit_service import _drop_entry

        entry_id = order.fee_entry_id
        order.fee_entry_id = None
        db.flush()
        _drop_entry(db, entry_id, actor_user_id=actor_user_id, reason="production_order.purge",
                    document=f"{DOC_TYPE}:{order_id}")

    db.execute(delete(ProductionOrderReceipt).where(ProductionOrderReceipt.order_id == order_id))
    db.execute(delete(ProductionOrderMaterial).where(
        ProductionOrderMaterial.order_id == order_id))
    db.execute(delete(ProductionOrderProduct).where(
        ProductionOrderProduct.order_id == order_id))
    for doc_type in (DOC_TYPE, TRANSFER_DOC):
        db.execute(delete(StockMovement).where(
            StockMovement.source_doc_type == doc_type,
            StockMovement.source_doc_id == order_id,
            StockMovement.reverses_movement_id.is_not(None)))
        _drop_stock(db, source_doc_type=doc_type, source_doc_id=order_id)
    _touch_transfer(db, order_id)
    db.execute(delete(ProductionOrder).where(ProductionOrder.id == order_id))
    db.flush()
    db.expire_all()
    audit_service.record(db, action="production_order.purge", actor_user_id=actor_user_id,
                         entity_type="production_order", entity_id=order_id, before=before)
    return doc


def reverse_order(db: Session, *, order_id: int, actor_user_id: int) -> ProductionOrder:
    original = db.get(ProductionOrder, order_id)
    if original is None:
        raise ProductionOrderError("أمر التشغيل غير موجود.")
    if original.reverses_id is not None:
        raise ProductionOrderError("لا يمكن عكس الأمر العكسي نفسه.")
    if original.imported_from is not None:
        raise ProductionOrderError("الأمر المنقول من a5 للعرض فقط — لا يمكن عكسه من هنا.")
    if original.state not in (ProductionState.done, ProductionState.in_progress):
        raise ProductionOrderError("العكس متاح للأمر الجاري والمنفّذ — أما المسودة فتُعدَّل أو تُحذف.")
    if db.scalar(select(ProductionOrder).where(
            ProductionOrder.reverses_id == order_id)) is not None:
        raise ProductionOrderError("هذا الأمر معكوس مسبقاً.")

    rev = ProductionOrder(
        document_number=_doc_number(db), production_date=date.today(),
        branch_id=original.branch_id,
        external_document_number=original.external_document_number,
        paper_number=original.paper_number,
        statement1=f"عكس {original.document_number}", notes=original.notes,
        state=ProductionState.done,
        material_cost=original.material_cost, expense_amount=original.expense_amount,
        total_cost=original.total_cost, planned_quantity=original.planned_quantity,
        product_quantity=original.product_quantity,
        material_quantity=original.material_quantity,
        subcontractor_id=original.subcontractor_id,
        waste_allowed_pct=original.waste_allowed_pct,
        reverses_id=order_id, actor_user_id=actor_user_id)
    db.add(rev)
    db.flush()
    if original.fee_entry_id:
        from src.services import ledger_service

        rev.fee_entry_id = ledger_service.reverse_entry(
            db, original_id=original.fee_entry_id, actor_user_id=actor_user_id).id

    by_line: dict[int, int] = {}
    for p in original.products:
        mirror = (stock_service.reverse_movement(
            db, original_id=p.stock_movement_id, actor_user_id=actor_user_id,
            movement_type="reverse_production_in")
            if p.stock_movement_id else None)
        line = ProductionOrderProduct(
            order_id=rev.id, item_id=p.item_id, warehouse_id=p.warehouse_id,
            planned_quantity=p.planned_quantity, quantity=p.quantity,
            unit=p.unit, unit_factor=p.unit_factor, bom_id=p.bom_id,
            material_cost=p.material_cost, expense_amount=p.expense_amount,
            total_cost=p.total_cost, unit_cost=p.unit_cost, unit_fee=p.unit_fee,
            stock_movement_id=mirror.id if mirror else None)
        rev.products.append(line)
        db.flush()
        by_line[p.id] = line.id

    for rc in original.receipts:
        if rc.stock_movement_id:
            stock_service.reverse_movement(
                db, original_id=rc.stock_movement_id, actor_user_id=actor_user_id,
                movement_type="reverse_production_in")

    for m in original.materials:
        mirror = (stock_service.reverse_movement(
            db, original_id=m.stock_movement_id, actor_user_id=actor_user_id,
            movement_type="reverse_consumption_out")
            if m.stock_movement_id else None)
        rev.materials.append(ProductionOrderMaterial(
            order_id=rev.id, product_line_id=by_line.get(m.product_line_id),
            item_id=m.item_id, warehouse_id=m.warehouse_id,
            planned_quantity=m.planned_quantity, quantity=m.quantity,
            unit=m.unit, unit_factor=m.unit_factor, unit_cost=m.unit_cost,
            line_cost=m.line_cost, waste_quantity=m.waste_quantity, stage=m.stage,
            stock_movement_id=(mirror.id if mirror else None)))

    from src.models.stock import StockMovement

    moved = db.scalars(select(StockMovement).where(
        StockMovement.source_doc_type == TRANSFER_DOC, StockMovement.source_doc_id == order_id,
        StockMovement.reverses_movement_id.is_(None)).order_by(StockMovement.id)).all()
    for mv in moved:
        stock_service.reverse_movement(db, original_id=mv.id, actor_user_id=actor_user_id)

    original.state = ProductionState.reversed
    db.flush()
    audit_service.record(db, action="production_order.reverse", actor_user_id=actor_user_id,
                         entity_type="production_order", entity_id=rev.id,
                         before={"order": order_id})
    return rev
