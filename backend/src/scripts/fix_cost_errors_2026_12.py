from __future__ import annotations

import sys
from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from src.core.db import SessionLocal
from src.core.money import ZERO, to_money
from src.models.catalog import Item
from src.models.ledger import Direction
from src.models.manufacturing import ProductionOrder
from src.models.sales import SalesInvoice, SalesInvoiceLine, SalesReturn, SalesReturnLine
from src.models.stock import ItemCostReset, StockMovement
from src.models.stock_permit import StockPermit, StockPermitLine
from src.services import (
    audit_service, costing_service, ledger_service, perpetual_service,
)
from src.services import manufacturing_production_service as mps
from src.services.ledger_service import LineInput

ORDER = "WO-000019"
MATERIAL = "FC-N-11029"
RIGHT_QTY = Decimal("249")
PRODUCT = "FC-P-01168"

PERMIT = "ADD-000020"
METER = "AL-H-05027"
METER_COST = Decimal("147.50")
METER_FROM = date(2026, 11, 1)

ACTOR = 1


def _payload(order: ProductionOrder, fix_item: int) -> list[dict]:
    out = []
    for p in order.products:
        pf = Decimal(str(p.unit_factor or 1)) or Decimal(1)
        mats = []
        for m in order.materials:
            if m.product_line_id != p.id:
                continue
            mf = Decimal(str(m.unit_factor or 1)) or Decimal(1)
            qty = Decimal(str(m.quantity)) / mf
            planned = Decimal(str(m.planned_quantity or m.quantity)) / mf
            if m.item_id == fix_item:
                qty = planned = RIGHT_QTY / mf
            mats.append({"item_id": m.item_id, "quantity": str(qty),
                         "planned_quantity": str(planned), "unit": m.unit,
                         "warehouse_id": m.warehouse_id,
                         "waste_quantity": str(m.waste_quantity or 0), "stage": m.stage})
        out.append({"item_id": p.item_id, "quantity": str(Decimal(str(p.quantity)) / pf),
                    "planned_quantity": str(Decimal(str(p.planned_quantity or p.quantity)) / pf),
                    "unit": p.unit, "warehouse_id": p.warehouse_id, "bom_id": p.bom_id,
                    "expense_amount": str(p.expense_amount or 0), "materials": mats})
    return out


def _refreeze(db, item_id: int, since: date) -> list[tuple]:
    changed = []
    for head, line, fk, day_col in (
            (SalesInvoice, SalesInvoiceLine, "invoice_id", SalesInvoice.invoice_date),
            (SalesReturn, SalesReturnLine, "return_id", SalesReturn.return_date)):
        rows = db.execute(select(line, head).join(head, head.id == getattr(line, fk))
                          .where(line.item_id == item_id, day_col >= since)).all()
        for ln, doc in rows:
            day = doc.invoice_date if head is SalesInvoice else doc.return_date
            base = costing_service.known_cost(db, item_id, as_of=day)
            if base is None:
                continue
            new = to_money(Decimal(str(base)) * Decimal(str(ln.unit_factor or 1)))
            old = to_money(ln.unit_cost) if ln.unit_cost is not None else None
            if old is not None and new and Decimal("0.5") <= old / new <= 2:
                continue
            ln.unit_cost = new
            changed.append((head.__name__, doc.document_number, doc.branch_id, day,
                            Decimal(str(ln.quantity)), old, new, ln))
    return changed


def run(execute: bool) -> None:
    db = SessionLocal()
    try:
        order = db.scalar(select(ProductionOrder).where(ProductionOrder.document_number == ORDER))
        material = db.scalar(select(Item).where(Item.code == MATERIAL))
        product = db.scalar(select(Item).where(Item.code == PRODUCT))
        before_cost = to_money(order.total_cost)
        before_unit = costing_service.known_cost(db, product.id, as_of=date(2026, 10, 31))
        mps.edit_done_order(db, order_id=order.id, products=_payload(order, material.id),
                            actor_user_id=ACTOR, allow_negative=True)
        db.flush()
        after_unit = costing_service.known_cost(db, product.id, as_of=date(2026, 10, 31))
        print(f"{ORDER}: إجمالي التكلفة {before_cost} ← {to_money(order.total_cost)}")
        print(f"  تكلفة {PRODUCT} يوم ٣١/١٠: {before_unit} ← {after_unit}")

        meter = db.scalar(select(Item).where(Item.code == METER))
        before_meter = costing_service.known_cost(db, meter.id, as_of=date(2026, 11, 30))
        db.add(ItemCostReset(item_id=meter.id, effective_date=METER_FROM, unit_cost=METER_COST,
                             note="آخر سعر شراء في a5 — المشتريات مسجلة «١» بمبلغ إجمالي",
                             actor_user_id=ACTOR))
        permit = db.scalar(select(StockPermit).where(StockPermit.document_number == PERMIT))
        for ln in db.scalars(select(StockPermitLine).where(
                StockPermitLine.permit_id == permit.id, StockPermitLine.item_id == meter.id)):
            ln.unit_cost = METER_COST
            ln.line_cost = to_money(METER_COST * Decimal(str(ln.quantity)))
            if ln.stock_movement_id:
                mv = db.get(StockMovement, ln.stock_movement_id)
                if mv is not None and mv.unit_cost is not None:
                    mv.unit_cost = METER_COST
        db.flush()
        permit.total_cost = to_money(sum((Decimal(str(x.line_cost)) for x in db.scalars(
            select(StockPermitLine).where(StockPermitLine.permit_id == permit.id))), ZERO))
        after_meter = costing_service.known_cost(db, meter.id, as_of=date(2026, 11, 30))
        print(f"{METER}: تكلفة ٣٠/١١ {before_meter} ← {after_meter} · {PERMIT} = {permit.total_cost}")

        changed = _refreeze(db, product.id, order.production_date)
        changed += _refreeze(db, meter.id, METER_FROM)
        db.flush()
        posted: dict[tuple[int, int], Decimal] = defaultdict(lambda: ZERO)
        for kind, number, branch_id, day, qty, old, new, ln in changed:
            print(f"  {kind:<12} {number:<16} {day} كمية {qty} تكلفة {old} ← {new}")
            if kind != "SalesInvoice" or old is None:
                continue
            if not perpetual_service.is_active(db, branch_id, day):
                continue
            acc = perpetual_service.location_account(db, branch_id, ln.location_kind,
                                                     ln.location_id) \
                or perpetual_service.accounts(db, branch_id).get("finished")
            posted[(branch_id, acc)] += to_money((old - new) * qty)
        entries = []
        for (branch_id, acc), diff in posted.items():
            diff = to_money(diff)
            if diff == ZERO:
                continue
            cogs = perpetual_service.accounts(db, branch_id)["cogs"]
            text_ = f"تصحيح تكلفة المبيعات بعد تعديل {ORDER} (صرف ٢٤٩ بدل ٢٠٤٩ زي a5)"
            stock_dir, cogs_dir = ((Direction.debit, Direction.credit) if diff > 0
                                   else (Direction.credit, Direction.debit))
            e = ledger_service.post_entry(
                db, entry_type="journal", actor_user_id=ACTOR, branch_id=branch_id,
                entry_date=date(2026, 11, 30), description=text_,
                lines=[LineInput(acc, stock_dir, abs(diff), statement=text_),
                       LineInput(cogs, cogs_dir, abs(diff), statement=text_)])
            entries.append(e.id)
            print(f"قيد تصحيح {e.id}: فرع {branch_id} مبلغ {diff}")
        audit_service.record(db, action="cost.fix_2026_12", actor_user_id=ACTOR,
                             entity_type="production_order", entity_id=order.id,
                             after={"order": ORDER, "material_qty": str(RIGHT_QTY),
                                    "meter_cost": str(METER_COST), "permit": PERMIT,
                                    "lines": len(changed), "entries": entries})
        if execute:
            db.commit()
            print("اتحفظ.")
        else:
            db.rollback()
            print("تجربة فقط — أضف --yes للحفظ.")
    finally:
        db.close()




OPENING_DAY = date(2026, 10, 31)
OPENING_DELTA = Decimal("194536.25")


def opening(execute: bool) -> None:
    from src.models.ledger import Account

    db = SessionLocal()
    try:
        code = {c: db.scalar(select(Account.id).where(Account.code == c))
                for c in ("FC-INV-FIN", "FC-INV-OPN", "FC-A5S-2")}
        text_ = f"تصحيح رصيد مخزون بداية الجرد المستمر بعد تعديل {ORDER} (صرف ٢٤٩ بدل ٢٠٤٩ زي a5)"
        e = ledger_service.post_entry(
            db, entry_type="journal", actor_user_id=ACTOR, branch_id=3, entry_date=OPENING_DAY,
            description=text_, lines=[
                LineInput(code["FC-INV-FIN"], Direction.debit, OPENING_DELTA, statement=text_),
                LineInput(code["FC-INV-OPN"], Direction.credit, OPENING_DELTA, statement=text_),
                LineInput(code["FC-INV-OPN"], Direction.debit, OPENING_DELTA, statement=text_),
                LineInput(code["FC-A5S-2"], Direction.credit, OPENING_DELTA, statement=text_)])
        print(f"قيد {e.id} بتاريخ {OPENING_DAY}: {OPENING_DELTA}")
        if execute:
            db.commit()
            print("اتحفظ.")
        else:
            db.rollback()
            print("تجربة فقط — أضف --yes للحفظ.")
    finally:
        db.close()


if __name__ == "__main__":
    if "--opening" in sys.argv[1:]:
        opening("--yes" in sys.argv[1:])
    else:
        run("--yes" in sys.argv[1:])
