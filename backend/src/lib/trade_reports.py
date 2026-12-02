from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, cast, func, select
from sqlalchemy.orm import Session

from src.core.money import ZERO, to_money, to_qty
from src.lib import report_statement
from src.models.catalog import Item
from src.models.customer import Customer
from src.models.purchasing import (
    PurchaseInvoice,
    PurchaseInvoiceLine,
    PurchaseReturn,
    PurchaseReturnLine,
)
from src.models.lookup import LookupOption
from src.models.sales import SalesInvoice, SalesInvoiceLine, SalesReturn, SalesReturnLine
from src.models.supplier import Supplier
from src.models.warehouse import Warehouse
from src.services import lookup_service

ZERO_QTY = Decimal("0.000")

DOC_TYPES = ("sale", "sale_return", "purchase", "purchase_return")
LEVELS = ("document", "line")
GROUPS = ("none", "party", "item", "warehouse", "category", "main_category")

_PROFIT_DOCS = ("sale", "sale_return")


class TradeReportError(Exception):
    pass


def _as_date(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.fromisoformat(str(value)).date()


def _in_range(when, date_from: date | None, date_to: date | None) -> bool:
    d = _as_date(when)
    if d is None:
        return False
    if date_from and d < date_from:
        return False
    if date_to and d > date_to:
        return False
    return True


def _names(db: Session) -> tuple[dict, dict, dict, dict, dict]:
    all_items = db.scalars(select(Item)).all()
    items = {i.id: (i.code, i.name, i.unit_of_measure) for i in all_items}
    item_cats = {i.id: i.category for i in all_items}
    customers = {c.id: c.name for c in db.scalars(select(Customer)).all()}
    suppliers = {s.id: s.name for s in db.scalars(select(Supplier)).all()}
    warehouses = {w.id: w.name for w in db.scalars(select(Warehouse)).all()}
    return items, item_cats, customers, suppliers, warehouses


def _window(stmt, day, date_from, date_to):
    if date_from:
        stmt = stmt.where(day >= _as_date(date_from))
    if date_to:
        stmt = stmt.where(day <= _as_date(date_to))
    return stmt


def _spread_to_doc_net(rows: list[dict]) -> None:
    by_doc: dict[int, list[dict]] = {}
    for r in rows:
        by_doc.setdefault(r["doc_id"], []).append(r)
    for lines in by_doc.values():
        target = lines[0]["doc_net"]
        raw = sum((r["amount"] for r in lines), ZERO)
        if raw == target:
            continue
        if raw == ZERO:
            lines[-1]["amount"] = target
            continue
        left = target
        for r in lines[:-1]:
            r["amount"] = to_money(r["amount"] * target / raw)
            left -= r["amount"]
        lines[-1]["amount"] = to_money(left)


def _collect(db: Session, doc_type: str, date_from, date_to, party_id, item_id, warehouse_id,
             branch_id=None, statement: str | None = None):
    rows: list[dict] = []

    if doc_type == "sale":
        pairs = db.execute(
            _window(select(SalesInvoiceLine, SalesInvoice)
                    .join(SalesInvoice, SalesInvoice.id == SalesInvoiceLine.invoice_id),
                    func.coalesce(SalesInvoice.invoice_date,
                                  cast(SalesInvoice.created_at, Date)), date_from, date_to)
            .order_by(SalesInvoice.id)
        ).all()
        for ln, doc in pairs:
            rows.append({
                "doc_id": doc.id, "document_number": doc.document_number,
                "line_id": ln.id, "statement": report_statement.text_of(doc),
                "branch_id": getattr(doc, "branch_id", None),
                "date": _as_date(doc.invoice_date or doc.created_at),
                "party_id": doc.customer_id,
                "item_id": ln.item_id, "warehouse_id": ln.location_id or doc.origin_location_id,
                "quantity": to_qty(ln.quantity),
                "amount": to_money(ln.line_total),
                "cost": (to_money(Decimal(str(ln.unit_cost)) * Decimal(str(ln.quantity)))
                         if ln.unit_cost is not None else None),
                "doc_net": to_money(doc.net),
            })

    elif doc_type == "sale_return":
        pairs = db.execute(
            _window(select(SalesReturnLine, SalesReturn)
                    .join(SalesReturn, SalesReturn.id == SalesReturnLine.return_id)
                    .where(SalesReturn.reversed_at.is_(None)),
                    func.coalesce(SalesReturn.return_date,
                                  cast(SalesReturn.created_at, Date)), date_from, date_to)
            .order_by(SalesReturn.id)
        ).all()
        for ln, doc in pairs:
            amount = to_money(ln.line_total) if ln.line_total is not None else ZERO
            rows.append({
                "doc_id": doc.id, "document_number": doc.document_number,
                "line_id": ln.id, "statement": report_statement.text_of(doc),
                "branch_id": getattr(doc, "branch_id", None),
                "date": _as_date(doc.return_date or doc.created_at),
                "party_id": doc.customer_id,
                "item_id": ln.item_id,
                "warehouse_id": ln.location_id or doc.origin_location_id,
                "quantity": to_qty(ln.quantity),
                "amount": amount,
                "cost": (to_money(Decimal(str(ln.unit_cost)) * Decimal(str(ln.quantity)))
                         if ln.unit_cost is not None else None),
                "doc_net": to_money(doc.value),
            })

    elif doc_type == "purchase":
        pairs = db.execute(
            _window(select(PurchaseInvoiceLine, PurchaseInvoice)
                    .join(PurchaseInvoice, PurchaseInvoice.id == PurchaseInvoiceLine.invoice_id),
                    func.coalesce(PurchaseInvoice.purchase_date,
                                  cast(PurchaseInvoice.created_at, Date)), date_from, date_to)
            .order_by(PurchaseInvoice.id)
        ).all()
        for ln, doc in pairs:
            rows.append({
                "doc_id": doc.id, "document_number": doc.document_number,
                "line_id": ln.id, "statement": report_statement.text_of(doc),
                "branch_id": getattr(doc, "branch_id", None),
                "date": _as_date(doc.purchase_date or doc.created_at),
                "party_id": doc.supplier_id,
                "item_id": ln.item_id,
                "warehouse_id": ln.line_location_id or doc.location_id,
                "quantity": to_qty(ln.quantity), "amount": to_money(ln.line_total),
                "cost": None, "doc_net": to_money(doc.net or doc.total),
            })

    elif doc_type == "purchase_return":
        pairs = db.execute(
            _window(select(PurchaseReturnLine, PurchaseReturn, PurchaseInvoice)
                    .join(PurchaseReturn, PurchaseReturn.id == PurchaseReturnLine.return_id)
                    .outerjoin(PurchaseInvoice,
                               PurchaseInvoice.id == PurchaseReturn.purchase_invoice_id)
                    .where(PurchaseReturn.reversed_at.is_(None)),
                    func.coalesce(PurchaseReturn.return_date,
                                  cast(PurchaseReturn.created_at, Date)), date_from, date_to)
            .order_by(PurchaseReturn.id)
        ).all()
        for ln, doc, inv in pairs:
            rows.append({
                "doc_id": doc.id, "document_number": doc.document_number,
                "line_id": ln.id, "statement": report_statement.text_of(doc),
                "branch_id": getattr(doc, "branch_id", None),
                "date": _as_date(doc.return_date or doc.created_at),
                "party_id": doc.supplier_id or (inv.supplier_id if inv else None),
                "item_id": ln.item_id,
                "warehouse_id": (ln.line_location_id or doc.origin_location_id
                                 or (inv.location_id if inv else None)),
                "quantity": to_qty(ln.quantity), "amount": to_money(ln.line_total),
                "cost": None, "doc_net": to_money(doc.value),
            })
    else:
        raise TradeReportError(f"Unknown document type '{doc_type}'.")

    _spread_to_doc_net(rows)

    wanted = report_statement.needle(statement)
    kept = [
        r for r in rows
        if _in_range(r["date"], date_from, date_to)
        and report_statement.matches(r["statement"], wanted)
        and (party_id is None or r["party_id"] == party_id)
        and (item_id is None or r["item_id"] == item_id)
        and (warehouse_id is None or r["warehouse_id"] == warehouse_id)
        and (branch_id is None or r["branch_id"] in (branch_id, None))
    ]
    kept.sort(key=lambda r: (r["date"] is not None, r["date"] or date.min, r["doc_id"]),
              reverse=True)
    return kept


def trade(
    db: Session,
    *,
    doc_type: str = "sale",
    level: str = "document",
    group_by: str = "none",
    date_from=None,
    date_to=None,
    party_id: int | None = None,
    item_id: int | None = None,
    warehouse_id: int | None = None,
    branch_id: int | None = None,
    statement: str | None = None,
) -> dict:
    if doc_type not in DOC_TYPES:
        raise TradeReportError(f"doc_type must be one of {DOC_TYPES}.")
    if level not in LEVELS:
        raise TradeReportError(f"level must be one of {LEVELS}.")
    if group_by not in GROUPS:
        raise TradeReportError(f"group_by must be one of {GROUPS}.")

    date_from, date_to = _as_date(date_from), _as_date(date_to)
    items, item_cats, customers, suppliers, warehouses = _names(db)
    party_names = customers if doc_type.startswith("sale") else suppliers
    wants_profit = doc_type in _PROFIT_DOCS

    flat = _collect(db, doc_type, date_from, date_to, party_id, item_id, warehouse_id,
                    branch_id=branch_id, statement=statement)

    def party_label(pid):
        return party_names.get(pid, f"#{pid}")

    def item_label(iid):
        return items.get(iid, (None, f"#{iid}", None))[1]

    cat_parents: dict[str, str] = {}
    cat_labels: dict[str, str] = {}
    if group_by in ("category", "main_category"):
        cat_parents = lookup_service.parent_map(db, lookup_service.ITEM_CATEGORY)
        cat_labels = dict(db.execute(
            select(LookupOption.value, LookupOption.label)
            .where(LookupOption.category == lookup_service.ITEM_CATEGORY)).all())

    def cat_label(value):
        return "بدون فئة" if value is None else (cat_labels.get(value) or value)

    total_amount = to_money(sum((r["amount"] for r in flat), ZERO))
    total_qty = to_qty(sum((r["quantity"] for r in flat), ZERO_QTY))
    total_cost = to_money(sum((r["cost"] for r in flat if r["cost"] is not None), ZERO))
    without_cost = sum(1 for r in flat if wants_profit and r["cost"] is None)

    rows: list[dict] = []

    if group_by == "none" and level == "document":
        seen: dict[int, dict] = {}
        for r in flat:
            d = seen.setdefault(r["doc_id"], {
                "doc_id": r["doc_id"],
                "document_number": r["document_number"], "date": str(r["date"]),
                "party": party_label(r["party_id"]), "party_id": r["party_id"],
                "statement": r["statement"],
                "quantity": ZERO_QTY, "amount": ZERO, "cost": ZERO, "has_cost": True,
            })
            d["quantity"] = to_qty(d["quantity"] + r["quantity"])
            d["amount"] = to_money(d["amount"] + r["amount"])
            if r["cost"] is None:
                d["has_cost"] = False
            else:
                d["cost"] = to_money(d["cost"] + r["cost"])
        for d in seen.values():
            rows.append(_finish(d, wants_profit))

    elif group_by == "none" and level == "line":
        for r in flat:
            rows.append(_finish({
                "doc_id": r["doc_id"], "line_id": r["line_id"],
                "document_number": r["document_number"], "date": str(r["date"]),
                "party": party_label(r["party_id"]), "party_id": r["party_id"],
                "statement": r["statement"],
                "item": item_label(r["item_id"]), "item_id": r["item_id"],
                "warehouse": warehouses.get(r["warehouse_id"], f"#{r['warehouse_id']}"),
                "quantity": r["quantity"], "amount": r["amount"],
                "cost": r["cost"] if r["cost"] is not None else ZERO,
                "has_cost": r["cost"] is not None,
            }, wants_profit))

    else:
        key_of = {
            "party": lambda r: (r["party_id"], party_label(r["party_id"])),
            "item": lambda r: (r["item_id"], item_label(r["item_id"])),
            "warehouse": lambda r: (r["warehouse_id"],
                                    warehouses.get(r["warehouse_id"], f"#{r['warehouse_id']}")),
            "category": lambda r: (item_cats.get(r["item_id"]),
                                   cat_label(item_cats.get(r["item_id"]))),
            "main_category": lambda r: (
                lookup_service.root_of(cat_parents, item_cats.get(r["item_id"])),
                cat_label(lookup_service.root_of(cat_parents, item_cats.get(r["item_id"])))),
        }[group_by]
        buckets: dict = {}
        for r in flat:
            key, label = key_of(r)
            b = buckets.setdefault(key, {
                "key": key, "label": label, "quantity": ZERO_QTY, "amount": ZERO,
                "cost": ZERO, "has_cost": True, "docs": set(),
            })
            b["quantity"] = to_qty(b["quantity"] + r["quantity"])
            b["amount"] = to_money(b["amount"] + r["amount"])
            if r["cost"] is None:
                b["has_cost"] = False
            else:
                b["cost"] = to_money(b["cost"] + r["cost"])
            b["docs"].add(r["doc_id"])
        for b in buckets.values():
            b["document_count"] = len(b.pop("docs"))
            rows.append(_finish(b, wants_profit))
        rows.sort(key=lambda x: Decimal(x["amount"]), reverse=True)

    totals = {
        "quantity": str(total_qty),
        "net": str(total_amount),
        "revenue": str(total_amount),
        "cost": str(total_cost) if wants_profit else None,
        "profit": str(to_money(total_amount - total_cost)) if wants_profit else None,
        "margin_pct": (str(to_money((total_amount - total_cost) / total_amount * 100))
                       if wants_profit and total_amount else None),
        "lines_without_cost": without_cost if wants_profit else None,
        "document_count": len({r["doc_id"] for r in flat}),
    }
    return {"doc_type": doc_type, "level": level, "group_by": group_by,
            "rows": rows, "totals": totals}


def _finish(row: dict, wants_profit: bool) -> dict:
    amount = to_money(row.get("amount", ZERO))
    cost = to_money(row.get("cost", ZERO))
    has_cost = row.pop("has_cost", False)
    out = {k: (str(v) if isinstance(v, Decimal) else v) for k, v in row.items()}
    out["amount"] = str(amount)
    out["net"] = str(amount)
    out["revenue"] = str(amount)
    if wants_profit:
        out["cost"] = str(cost)
        out["profit"] = str(to_money(amount - cost))
        out["margin_pct"] = str(to_money((amount - cost) / amount * 100)) if amount else "0.00"
        out["cost_complete"] = has_cost
    else:
        out["cost"] = None
        out["profit"] = None
        out["margin_pct"] = None
    return out
