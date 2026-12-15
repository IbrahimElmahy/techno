from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import Date, case, cast, func, select
from sqlalchemy.orm import Session

from src.core.money import ZERO, to_money, to_qty
from src.lib import report_statement
from src.models.catalog import Item
from src.models.manufacturing import (
    ManufacturingOrder, ManufacturingOrderConsumption, ProductionOrder, ProductionState,
)
from src.models.sales import SalesInvoice
from src.models.stock import LocationKind, StockDirection, StockDoc, StockMovement
from src.models.wastage import WastageDocument


def _as_date(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.fromisoformat(str(value)[:19]).date()


def bucket_key(when: datetime | date, period: str) -> str:
    d = _as_date(when)
    if period == "year":
        return f"{d.year:04d}"
    if period == "week":
        iso = d.isocalendar()
        return f"{iso[0]:04d}-W{iso[1]:02d}"
    return f"{d.year:04d}-{d.month:02d}"


def _in_range(when, date_from, date_to) -> bool:
    d = _as_date(when)
    if date_from and d < _as_date(date_from):
        return False
    if date_to and d > _as_date(date_to):
        return False
    return True


def branch_warehouse_ids(db: Session, branch_id: int | None) -> set[int] | None:
    if branch_id is None:
        return None
    from src.models.warehouse import Warehouse

    return {w.id for w in db.scalars(
        select(Warehouse).where(Warehouse.branch_id == branch_id)).all()}


def _item_names(db: Session) -> dict[int, str]:
    return {i.id: i.name for i in db.scalars(select(Item)).all()}


def _op_batches(db: Session, product_id: int | None, branch_id: int | None = None):
    from src.models.manufacturing import ManufactureOpType, ManufacturingOp

    stmt = (select(ManufacturingOp, StockMovement.movement_date, StockMovement.created_at)
            .join(StockMovement, StockMovement.id == ManufacturingOp.stock_movement_id)
            .where(ManufacturingOp.reverses_op_id.is_(None)))
    mine = branch_warehouse_ids(db, branch_id)
    if mine is not None:
        stmt = stmt.where(ManufacturingOp.location_kind == LocationKind.warehouse,
                          ManufacturingOp.location_id.in_(mine))
    batches: dict[str, dict] = {}
    for op, mv_date, mv_created in db.execute(stmt).all():
        num = op.document_number or ""
        ref = num.rsplit("-", 1)[0] if "-" in num else num
        b = batches.setdefault(ref, {
            "document_number": ref, "when": mv_date or (mv_created.date() if mv_created else None),
            "produced": ZERO, "consumed": ZERO, "product_id": None})
        if op.op_type == ManufactureOpType.produce:
            b["produced"] += to_qty(op.quantity)
            if b["product_id"] is None:
                b["product_id"] = op.item_id
        else:
            b["consumed"] += to_qty(op.quantity)
    if product_id is not None:
        batches = {k: v for k, v in batches.items() if v["product_id"] == product_id}
    return list(batches.values())


def production_consumption(db: Session, *, date_from=None, date_to=None, period="month",
                           product_id: int | None = None,
                           branch_id: int | None = None,
                           statement: str | None = None) -> dict:
    names = _item_names(db)
    wanted = report_statement.needle(statement)
    stmt = select(ManufacturingOrder).where(ManufacturingOrder.reverses_order_id.is_(None))
    if branch_id is not None:
        stmt = stmt.where((ManufacturingOrder.branch_id == branch_id)
                          | (ManufacturingOrder.branch_id.is_(None)))
    if product_id is not None:
        stmt = stmt.where(ManufacturingOrder.product_id == product_id)
    rows, buckets = [], {}
    for o in db.scalars(stmt.order_by(ManufacturingOrder.id)).all():
        when = o.production_date or o.created_at
        if not _in_range(when, date_from, date_to):
            continue
        if not report_statement.matches_obj(o, wanted):
            continue
        consumed = to_qty(sum((to_qty(c.quantity) for c in o.consumptions), ZERO))
        rows.append({
            "id": o.id, "document_number": o.document_number,
            "product_id": o.product_id, "product_name": names.get(o.product_id, ""),
            "produced_quantity": str(to_qty(o.quantity)),
            "consumed_quantity": str(consumed),
            "material_cost": str(to_money(o.material_cost)),
            "resource_cost": str(to_money(o.resource_cost)),
            "total_cost": str(to_money(o.total_cost)),
            "statement": report_statement.text_of(o),
            "created_at": str(when),
        })
        b = buckets.setdefault(bucket_key(when, period),
                               {"produced": ZERO, "consumed": ZERO, "total_cost": ZERO})
        b["produced"] += to_qty(o.quantity)
        b["consumed"] += consumed
        b["total_cost"] += to_money(o.total_cost)

    po_refs: set[str] = set()
    po = (select(ProductionOrder)
          .where(ProductionOrder.state.in_([ProductionState.done, ProductionState.in_progress]),
                 ProductionOrder.reverses_id.is_(None)))
    if branch_id is not None:
        po = po.where((ProductionOrder.branch_id == branch_id)
                      | (ProductionOrder.branch_id.is_(None)))
    for o in db.scalars(po.order_by(ProductionOrder.id)).all():
        if o.document_number.startswith("WO-A5-"):
            po_refs.add(o.document_number[len("WO-A5-"):])
        if product_id is not None and not any(p.item_id == product_id for p in o.products):
            continue
        when = o.production_date or o.created_at
        if not _in_range(when, date_from, date_to):
            continue
        if not report_statement.matches_obj(o, wanted):
            continue
        done = o.state == ProductionState.done
        issued = [m for m in o.materials if m.stock_movement_id is not None]
        produced = (to_qty(o.product_quantity) if done else
                    to_qty(sum((to_qty(p.received_quantity) for p in o.products), ZERO)))
        consumed = (to_qty(o.material_quantity) if done else
                    to_qty(sum((to_qty(m.quantity) for m in issued), ZERO)))
        mat_cost = (to_money(o.material_cost) if done else
                    to_money(sum((to_money(m.line_cost) for m in issued), ZERO)))
        res_cost = to_money(o.expense_amount) if done else ZERO
        total = to_money(o.total_cost) if done else to_money(mat_cost + res_cost)
        first = o.products[0].item_id if o.products else None
        pname = names.get(first, "") + (f" +{len(o.products) - 1}" if len(o.products) > 1 else "")
        if product_id is not None:
            lines = [p for p in o.products if p.item_id == product_id]
            ids = {p.id for p in lines}
            pool = o.materials if done else issued
            mine = (pool if len(lines) == len(o.products)
                    else [m for m in pool if m.product_line_id in ids])
            produced = to_qty(sum((to_qty(p.quantity if done else p.received_quantity)
                                   for p in lines), ZERO))
            consumed = to_qty(sum((to_qty(m.quantity) for m in mine), ZERO))
            if done:
                mat_cost = to_money(sum((to_money(p.material_cost) for p in lines), ZERO))
                res_cost = to_money(sum((to_money(p.expense_amount) for p in lines), ZERO))
                total = to_money(sum((to_money(p.total_cost) for p in lines), ZERO))
            else:
                mat_cost = to_money(sum((to_money(m.line_cost) for m in mine), ZERO))
                total = to_money(mat_cost + res_cost)
            first, pname = product_id, names.get(product_id, "")
        rows.append({
            "id": o.id, "document_number": o.document_number,
            "product_id": first, "product_name": pname,
            "produced_quantity": str(produced), "consumed_quantity": str(consumed),
            "material_cost": str(mat_cost), "resource_cost": str(res_cost),
            "total_cost": str(total),
            "statement": report_statement.text_of(o),
            "state": "منفّذ" if done else "قيد التنفيذ",
            "created_at": str(when),
        })
        b = buckets.setdefault(bucket_key(when, period),
                               {"produced": ZERO, "consumed": ZERO, "total_cost": ZERO})
        b["produced"] += produced
        b["consumed"] += consumed
        b["total_cost"] += total

    for batch in ([] if wanted else _op_batches(db, product_id, branch_id)):
        when = batch["when"]
        if batch["document_number"] in po_refs:
            continue
        if when is None or not _in_range(when, date_from, date_to):
            continue
        rows.append({
            "id": None, "document_number": batch["document_number"],
            "product_id": batch["product_id"],
            "product_name": names.get(batch["product_id"], ""),
            "produced_quantity": str(to_qty(batch["produced"])),
            "consumed_quantity": str(to_qty(batch["consumed"])),
            "material_cost": "0.00", "resource_cost": "0.00", "total_cost": "0.00",
            "statement": None, "created_at": str(when),
        })
        b = buckets.setdefault(bucket_key(when, period),
                               {"produced": ZERO, "consumed": ZERO, "total_cost": ZERO})
        b["produced"] += to_qty(batch["produced"])
        b["consumed"] += to_qty(batch["consumed"])
    rows.sort(key=lambda r: r["created_at"], reverse=True)
    return {
        "rows": rows,
        "statement_supported": (report_statement.supported(ManufacturingOrder)
                                or report_statement.supported(ProductionOrder)),
        "by_period": [{"period": k, "produced_quantity": str(to_qty(v["produced"])),
                       "consumed_quantity": str(to_qty(v["consumed"])),
                       "total_cost": str(to_money(v["total_cost"]))}
                      for k, v in sorted(buckets.items(), reverse=True)],
    }


def inventory(db: Session, *, warehouse_id: int | None = None, item_id: int | None = None,
              branch_id: int | None = None) -> dict:
    names = _item_names(db)
    prices = {i.id: (to_money(i.purchase_price) if i.purchase_price is not None else ZERO)
              for i in db.scalars(select(Item)).all()}
    signed = func.sum(case(
        (StockMovement.direction == StockDirection.in_, StockMovement.quantity),
        else_=-StockMovement.quantity,
    ))
    stmt = (select(StockMovement.item_id, StockMovement.location_id, signed)
            .where(StockMovement.location_kind == LocationKind.warehouse)
            .group_by(StockMovement.item_id, StockMovement.location_id))
    mine = branch_warehouse_ids(db, branch_id)
    if mine is not None:
        stmt = stmt.where(StockMovement.location_id.in_(mine or {-1}))
    if warehouse_id is not None:
        stmt = stmt.where(StockMovement.location_id == warehouse_id)
    if item_id is not None:
        stmt = stmt.where(StockMovement.item_id == item_id)
    rows = []
    for iid, wid, qty in db.execute(stmt).all():
        on_hand = to_qty(qty or 0)
        if on_hand == to_qty(0):
            continue
        rows.append({
            "item_id": iid, "item_name": names.get(iid, ""), "warehouse_id": wid,
            "on_hand": str(on_hand), "unit_cost": str(prices.get(iid, ZERO)),
            "value": str(to_money(on_hand * prices.get(iid, ZERO))),
        })
    rows.sort(key=lambda r: (r["warehouse_id"], r["item_name"]))
    return {"rows": rows}


def wastage(db: Session, *, date_from=None, date_to=None, item_id: int | None = None,
            warehouse_id: int | None = None, branch_id: int | None = None,
            statement: str | None = None) -> dict:
    mine = branch_warehouse_ids(db, branch_id)
    names = _item_names(db)
    prices = {i.id: (to_money(i.purchase_price) if i.purchase_price is not None else ZERO)
              for i in db.scalars(select(Item)).all()}
    wanted = report_statement.needle(statement)
    rows, total_qty, total_cost = [], ZERO, ZERO

    q = (select(ManufacturingOrderConsumption, ManufacturingOrder)
         .join(ManufacturingOrder, ManufacturingOrder.id == ManufacturingOrderConsumption.order_id)
         .where(ManufacturingOrder.reverses_order_id.is_(None)))
    for cons, order in db.execute(q).all():
        wq = to_qty(cons.waste_quantity)
        if wq <= to_qty(0):
            continue
        if item_id is not None and cons.item_id != item_id:
            continue
        if warehouse_id is not None and cons.warehouse_id != warehouse_id:
            continue
        if mine is not None and cons.warehouse_id not in mine:
            continue
        when = order.production_date or order.created_at
        if not _in_range(when, date_from, date_to):
            continue
        if not report_statement.matches_obj(order, wanted):
            continue
        cost = to_money(wq * prices.get(cons.item_id, ZERO))
        total_qty += wq
        total_cost += cost
        rows.append({"source": "manufacturing", "document_number": order.document_number,
                     "item_id": cons.item_id, "item_name": names.get(cons.item_id, ""),
                     "warehouse_id": cons.warehouse_id, "quantity": str(wq),
                     "cost": str(cost), "statement": report_statement.text_of(order),
                     "created_at": str(when)})

    for d in db.scalars(select(WastageDocument).where(WastageDocument.reverses_id.is_(None))).all():
        if item_id is not None and d.item_id != item_id:
            continue
        if warehouse_id is not None and d.warehouse_id != warehouse_id:
            continue
        if mine is not None and d.warehouse_id not in mine:
            continue
        if not _in_range(d.created_at, date_from, date_to):
            continue
        if not report_statement.matches_obj(d, wanted):
            continue
        reversed_ = db.scalar(select(WastageDocument.id).where(WastageDocument.reverses_id == d.id))
        if reversed_ is not None:
            continue
        total_qty += to_qty(d.quantity)
        total_cost += to_money(d.total_cost)
        rows.append({"source": "document", "document_number": d.document_number,
                     "item_id": d.item_id, "item_name": names.get(d.item_id, ""),
                     "warehouse_id": d.warehouse_id, "quantity": str(to_qty(d.quantity)),
                     "cost": str(to_money(d.total_cost)),
                     "statement": report_statement.text_of(d),
                     "created_at": str(d.created_at)})

    rows.sort(key=lambda r: r["created_at"], reverse=True)
    return {"rows": rows, "total_quantity": str(to_qty(total_qty)),
            "total_cost": str(to_money(total_cost)),
            "statement_supported": (report_statement.supported(ManufacturingOrder)
                                    or report_statement.supported(WastageDocument))}


def last_sold_by_item(db: Session) -> dict[int, date]:
    when = func.max(SalesInvoice.invoice_date)
    rows = db.execute(
        select(StockMovement.item_id, when)
        .join(SalesInvoice, SalesInvoice.id == StockMovement.source_doc_id)
        .where(StockMovement.source_doc_type == StockDoc.SALE,
               StockMovement.direction == StockDirection.out)
        .group_by(StockMovement.item_id)
    ).all()
    return {iid: d for iid, d in rows if d is not None}


def stagnant_stock(db: Session, *, days: int = 90, warehouse_id: int | None = None,
                   now: datetime | None = None, branch_id: int | None = None) -> dict:
    now = now or datetime.utcnow()
    cutoff = _as_date(now) - timedelta(days=days)
    names = _item_names(db)
    items = {i.id: i for i in db.scalars(select(Item)).all()}
    prices = {iid: (to_money(i.purchase_price) if i.purchase_price is not None else ZERO)
              for iid, i in items.items()}
    last_sold = last_sold_by_item(db)

    signed = func.sum(case(
        (StockMovement.direction == StockDirection.in_, StockMovement.quantity),
        else_=-StockMovement.quantity,
    ))
    on_hand_stmt = (select(StockMovement.item_id, StockMovement.location_id, signed)
                    .where(StockMovement.location_kind == LocationKind.warehouse)
                    .group_by(StockMovement.item_id, StockMovement.location_id))
    mine = branch_warehouse_ids(db, branch_id)
    if mine is not None:
        on_hand_stmt = on_hand_stmt.where(StockMovement.location_id.in_(mine or {-1}))
    if warehouse_id is not None:
        on_hand_stmt = on_hand_stmt.where(StockMovement.location_id == warehouse_id)

    rows = []
    for iid, wid, qty in db.execute(on_hand_stmt).all():
        on_hand = to_qty(qty or 0)
        if on_hand <= to_qty(0):
            continue
        sold = last_sold.get(iid)
        if sold is not None and sold >= cutoff:
            continue
        item = items.get(iid)
        rows.append({
            "item_id": iid, "item_name": names.get(iid, ""), "warehouse_id": wid,
            "category": item.category if item else None,
            "purchase_price": str(prices.get(iid, ZERO)),
            "sale_price": (str(to_money(item.sale_price))
                           if item is not None and item.sale_price is not None else None),
            "discount_pct": (str(item.default_discount_pct)
                             if item is not None and item.default_discount_pct is not None else None),
            "on_hand": str(on_hand), "last_out_date": str(sold) if sold else None,
            "value": str(to_money(on_hand * prices.get(iid, ZERO))),
        })
    rows.sort(key=lambda r: (r["last_out_date"] or "", r["item_name"]))
    return {"days": days, "as_of": str(_as_date(now)), "rows": rows,
            "item_count": len({r["item_id"] for r in rows})}


def sales(db: Session, *, date_from=None, date_to=None, period="month",
          branch_id: int | None = None, statement: str | None = None) -> dict:
    from sqlalchemy import or_

    from src.api.sales import _statement_like
    from src.models.customer import Customer
    from src.models.sales import SalesReturn

    inv_day = func.coalesce(SalesInvoice.invoice_date, cast(SalesInvoice.created_at, Date))
    inv = (select(SalesInvoice.id, SalesInvoice.document_number, SalesInvoice.customer_id,
                  Customer.name, SalesInvoice.statement1, SalesInvoice.statement2,
                  SalesInvoice.statement3, SalesInvoice.gross, SalesInvoice.net, inv_day)
           .outerjoin(Customer, Customer.id == SalesInvoice.customer_id)
           .where(or_(SalesInvoice.is_bonus.is_(None), SalesInvoice.is_bonus.is_(False))))
    ret_day = func.coalesce(SalesReturn.return_date, cast(SalesReturn.created_at, Date))
    ret = (select(ret_day, SalesReturn.value)
           .where(SalesReturn.customer_id.isnot(None), SalesReturn.reversed_at.is_(None)))
    for model, day, q in ((SalesInvoice, inv_day, "inv"), (SalesReturn, ret_day, "ret")):
        conds = []
        if branch_id is not None:
            conds.append(or_(model.branch_id == branch_id, model.branch_id.is_(None)))
        if date_from is not None:
            conds.append(day >= _as_date(date_from))
        if date_to is not None:
            conds.append(day <= _as_date(date_to))
        if (c := _statement_like(model, statement)) is not None:
            conds.append(c)
        if q == "inv":
            inv = inv.where(*conds)
        else:
            ret = ret.where(*conds)

    rows, buckets = [], {}
    gross_total = invoices_total = returns_total = ZERO

    def bucket(day):
        return buckets.setdefault(bucket_key(day, period),
                                  {"gross": ZERO, "invoices": ZERO, "returns": ZERO})

    for (iid, number, cid, cname, s1, s2, s3, gross, net, day) in db.execute(inv).all():
        gross, net = to_money(gross), to_money(net)
        gross_total += gross
        invoices_total += net
        parts = [str(s).strip() for s in (s1, s2, s3) if s and str(s).strip()]
        rows.append({"id": iid, "document_number": number, "customer_id": cid,
                     "customer_name": cname,
                     "statement": report_statement.JOINER.join(parts) or None,
                     "gross": str(gross), "net": str(net), "created_at": str(day)})
        b = bucket(day)
        b["gross"] += gross
        b["invoices"] += net
    for day, value in db.execute(ret).all():
        value = to_money(value)
        returns_total += value
        bucket(day)["returns"] += value
    rows.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
    return {
        "rows": rows, "gross_total": str(to_money(gross_total)),
        "invoices_total": str(to_money(invoices_total)),
        "returns_total": str(to_money(returns_total)),
        "net_total": str(to_money(invoices_total - returns_total)),
        "by_period": [{"period": k, "gross": str(to_money(v["gross"])),
                       "invoices": str(to_money(v["invoices"])),
                       "returns": str(to_money(v["returns"])),
                       "net": str(to_money(v["invoices"] - v["returns"]))}
                      for k, v in sorted(buckets.items(), reverse=True)],
    }


def reorder(db: Session, *, branch_id: int | None = None, include_all: bool = False) -> dict:
    signed = func.sum(case(
        (StockMovement.direction == StockDirection.in_, StockMovement.quantity),
        else_=-StockMovement.quantity,
    ))
    mine = branch_warehouse_ids(db, branch_id)
    stmt = select(StockMovement.item_id, signed).group_by(StockMovement.item_id)
    if mine is not None:
        stmt = (select(StockMovement.item_id, signed)
                .where(StockMovement.location_kind == LocationKind.warehouse,
                       StockMovement.location_id.in_(mine))
                .group_by(StockMovement.item_id))
    on_hand = {item_id: to_qty(total) for item_id, total in db.execute(stmt).all()}

    rows = []
    for item in db.scalars(
        select(Item).where(Item.active.is_(True)).order_by(Item.name)
    ).all():
        unset = item.min_stock is None and item.max_stock is None
        if unset and not include_all:
            continue
        if mine is not None and item.id not in on_hand:
            continue
        have = on_hand.get(item.id, to_qty(0))
        if item.min_stock is not None and have < to_qty(item.min_stock):
            flag = "below_min"
        elif item.max_stock is not None and have > to_qty(item.max_stock):
            flag = "above_max"
        elif not include_all:
            continue
        else:
            flag = "unset" if unset else "ok"
        rows.append({
            "item_id": item.id, "code": item.code, "name": item.name,
            "unit_of_measure": item.unit_of_measure, "category": item.category,
            "on_hand": str(have),
            "min_stock": str(to_qty(item.min_stock)) if item.min_stock is not None else None,
            "max_stock": str(to_qty(item.max_stock)) if item.max_stock is not None else None,
            "shortfall": str(to_qty(item.min_stock) - have)
                         if flag == "below_min" else None,
            "excess": str(have - to_qty(item.max_stock)) if flag == "above_max" else None,
            "flag": flag,
        })
    return {"rows": rows,
            "below_min": sum(1 for r in rows if r["flag"] == "below_min"),
            "above_max": sum(1 for r in rows if r["flag"] == "above_max")}



def reorder_alerts(db: Session, *, branch_id: int | None = None) -> dict:
    from sqlalchemy import and_, true

    from src.models.stock import ItemWarehouseLimit
    from src.models.warehouse import Warehouse

    signed = func.coalesce(func.sum(case(
        (StockMovement.direction == StockDirection.in_, StockMovement.quantity),
        else_=-StockMovement.quantity,
    )), 0)
    mine = branch_warehouse_ids(db, branch_id)
    rows = []

    by_wh = (
        select(Item.id, Item.name, Item.unit_of_measure, Warehouse.id, Warehouse.name,
               ItemWarehouseLimit.min_qty, signed)
        .select_from(ItemWarehouseLimit)
        .join(Item, Item.id == ItemWarehouseLimit.item_id)
        .join(Warehouse, Warehouse.id == ItemWarehouseLimit.warehouse_id)
        .outerjoin(StockMovement, and_(
            StockMovement.item_id == ItemWarehouseLimit.item_id,
            StockMovement.location_kind == LocationKind.warehouse,
            StockMovement.location_id == ItemWarehouseLimit.warehouse_id))
        .where(ItemWarehouseLimit.min_qty.is_not(None), Item.active.is_(True))
        .group_by(Item.id, Item.name, Item.unit_of_measure, Warehouse.id, Warehouse.name,
                  ItemWarehouseLimit.min_qty)
        .having(signed < ItemWarehouseLimit.min_qty))
    if mine is not None:
        by_wh = by_wh.where(ItemWarehouseLimit.warehouse_id.in_(mine or {-1}))
    for item_id, name, unit, wid, wname, lo, have in db.execute(by_wh).all():
        rows.append({"key": f"{item_id}-{wid}", "item_id": item_id, "name": name, "unit": unit,
                     "warehouse_id": wid, "warehouse_name": wname,
                     "on_hand": str(to_qty(have)), "min_stock": str(to_qty(lo))})

    by_item = (
        select(Item.id, Item.name, Item.unit_of_measure, Item.min_stock, signed)
        .select_from(Item)
        .outerjoin(StockMovement, and_(
            StockMovement.item_id == Item.id,
            StockMovement.location_kind == LocationKind.warehouse,
            StockMovement.location_id.in_(mine or {-1}) if mine is not None else true()))
        .where(Item.min_stock.is_not(None), Item.active.is_(True))
        .group_by(Item.id, Item.name, Item.unit_of_measure, Item.min_stock)
        .having(signed < Item.min_stock))
    if mine is not None:
        by_item = by_item.having(func.count(StockMovement.id) > 0)
    for item_id, name, unit, lo, have in db.execute(by_item).all():
        rows.append({"key": f"{item_id}", "item_id": item_id, "name": name, "unit": unit,
                     "warehouse_id": None, "warehouse_name": None,
                     "on_hand": str(to_qty(have)), "min_stock": str(to_qty(lo))})

    rows.sort(key=lambda r: (r["warehouse_name"] or "", r["name"]))
    return {"rows": rows, "count": len(rows)}



def stock_value(db: Session, *, warehouse_id: int | None = None,
                branch_id: int | None = None) -> dict:
    from src.models.catalog import ItemPrice
    from src.models.org import Branch
    from src.models.warehouse import Warehouse

    items = {i.id: i for i in db.scalars(select(Item)).all()}
    tiers: dict[int, dict[str, str]] = {}
    for iid, tier, price in db.execute(select(ItemPrice.item_id, ItemPrice.tier, ItemPrice.price)).all():
        tiers.setdefault(iid, {})[tier.value] = str(to_money(price))
    branches = {b.id: b.name for b in db.scalars(select(Branch)).all()}
    warehouses = {w.id: w for w in db.scalars(select(Warehouse)).all()}

    signed = func.sum(case(
        (StockMovement.direction == StockDirection.in_, StockMovement.quantity),
        else_=-StockMovement.quantity,
    ))
    moved = func.coalesce(StockMovement.movement_date, cast(StockMovement.created_at, Date))
    last_in = func.max(case((StockMovement.direction == StockDirection.in_, moved)))
    last_out = func.max(case((StockMovement.direction == StockDirection.out, moved)))
    stmt = (select(StockMovement.item_id, StockMovement.location_id, signed, last_in, last_out)
            .where(StockMovement.location_kind == LocationKind.warehouse)
            .group_by(StockMovement.item_id, StockMovement.location_id))
    mine = branch_warehouse_ids(db, branch_id)
    if mine is not None:
        stmt = stmt.where(StockMovement.location_id.in_(mine or {-1}))
    if warehouse_id is not None:
        stmt = stmt.where(StockMovement.location_id == warehouse_id)

    from src.services import costing_service

    hundred = to_money(100)
    rows = []
    found = db.execute(stmt).all()
    book = costing_service.cost_book(db, item_ids={r[0] for r in found} or None)
    today = date.today()
    for iid, wid, qty, d_in, d_out in found:
        on_hand = to_qty(qty or 0)
        if on_hand <= to_qty(0):
            continue
        item = items.get(iid)
        if item is None:
            continue
        wh = warehouses.get(wid)
        buy = to_money(item.purchase_price) if item.purchase_price is not None else ZERO
        disc = to_money(item.purchase_discount_pct) if item.purchase_discount_pct is not None else ZERO
        buy_net = to_money(buy * (hundred - disc) / hundred)
        sell = to_money(item.sale_price) if item.sale_price is not None else ZERO
        sale_disc = to_money(item.default_discount_pct) if item.default_discount_pct is not None else ZERO
        sell_net = to_money(sell * (hundred - sale_disc) / hundred)
        avg = book.at(iid, today)
        unit_cost = to_money(avg) if avg is not None else buy_net
        purchase_value = to_money(on_hand * unit_cost)
        sale_value = to_money(on_hand * sell)
        sale_net_value = to_money(on_hand * sell_net)
        profit = to_money(sale_net_value - purchase_value)
        t = tiers.get(iid, {})
        rows.append({
            "key": f"{iid}-{wid}", "item_id": iid, "code": item.code, "item_name": item.name,
            "category": item.category, "unit": item.unit_of_measure,
            "warehouse_id": wid, "warehouse": wh.name if wh else "",
            "branch": branches.get(wh.branch_id, "") if wh and wh.branch_id else "",
            "on_hand": str(on_hand),
            "min_stock": str(to_qty(item.min_stock)) if item.min_stock is not None else None,
            "max_stock": str(to_qty(item.max_stock)) if item.max_stock is not None else None,
            "purchase_price": str(buy), "purchase_discount_pct": str(disc),
            "purchase_net": str(buy_net), "avg_cost": str(unit_cost),
            "purchase_value": str(purchase_value),
            "sale_price": str(sell), "sale_discount_pct": str(sale_disc),
            "sale_net": str(sell_net), "sale_value": str(sale_value),
            "sale_net_value": str(sale_net_value), "profit": str(profit),
            "margin_pct": (str(to_money(profit * hundred / purchase_value))
                           if purchase_value > ZERO else None),
            "commercial": t.get("commercial"), "semi_commercial": t.get("semi_commercial"),
            "wholesale": t.get("wholesale"), "semi_wholesale": t.get("semi_wholesale"),
            "consumer": t.get("consumer"),
            "last_in": str(_as_date(d_in)) if d_in else None,
            "last_out": str(_as_date(d_out)) if d_out else None,
            "active": item.active,
        })
    rows.sort(key=lambda r: (r["category"] or "", r["item_name"], r["warehouse"]))
    return {"rows": rows}


def warehouse_reorder(db: Session, *, branch_id: int | None = None,
                      warehouse_id: int | None = None) -> dict:
    from src.models.stock import ItemWarehouseLimit
    from src.models.warehouse import Warehouse

    signed = func.sum(case(
        (StockMovement.direction == StockDirection.in_, StockMovement.quantity),
        else_=-StockMovement.quantity,
    ))
    mine = branch_warehouse_ids(db, branch_id)
    whs = {w.id: w.name for w in db.scalars(select(Warehouse)).all()
           if (mine is None or w.id in mine) and (warehouse_id is None or w.id == warehouse_id)}
    limits = {(lim.item_id, lim.warehouse_id): lim for lim in db.scalars(
        select(ItemWarehouseLimit).where(ItemWarehouseLimit.warehouse_id.in_(whs or {-1}))).all()}
    stock = {(i, w): to_qty(q) for i, w, q in db.execute(
        select(StockMovement.item_id, StockMovement.location_id, signed)
        .where(StockMovement.location_kind == LocationKind.warehouse,
               StockMovement.location_id.in_(whs or {-1}))
        .group_by(StockMovement.item_id, StockMovement.location_id)).all()}
    keys = set(limits) | (set(stock) if warehouse_id is not None else set())
    items = {i.id: i for i in db.scalars(
        select(Item).where(Item.id.in_({k[0] for k in keys} or {-1}))).all()}
    rows = []
    for item_id, wid in keys:
        item = items.get(item_id)
        if item is None or not item.active:
            continue
        lim = limits.get((item_id, wid))
        lo = to_qty(lim.min_qty) if lim is not None and lim.min_qty is not None else None
        hi = to_qty(lim.max_qty) if lim is not None and lim.max_qty is not None else None
        have = stock.get((item_id, wid), to_qty(0))
        if lo is None and hi is None:
            flag = "unset"
        elif lo is not None and have < lo:
            flag = "below_min"
        elif hi is not None and have > hi:
            flag = "above_max"
        else:
            flag = "ok"
        rows.append({
            "key": f"{item_id}-{wid}", "item_id": item_id, "code": item.code, "name": item.name,
            "unit_of_measure": item.unit_of_measure, "category": item.category,
            "warehouse_id": wid, "warehouse_name": whs.get(wid),
            "on_hand": str(have),
            "min_stock": str(lo) if lo is not None else None,
            "max_stock": str(hi) if hi is not None else None,
            "shortfall": str(lo - have) if flag == "below_min" else None,
            "excess": str(have - hi) if flag == "above_max" else None,
            "flag": flag,
        })
    rows.sort(key=lambda r: (r["warehouse_name"] or "", r["name"]))
    return {"rows": rows,
            "below_min": sum(1 for r in rows if r["flag"] == "below_min"),
            "above_max": sum(1 for r in rows if r["flag"] == "above_max")}
