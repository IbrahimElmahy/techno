from __future__ import annotations

import re
from decimal import Decimal

from fastapi import APIRouter, Depends, File, HTTPException, Query, status, UploadFile
from pydantic import BaseModel
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from src.auth import branch_scope
from src.lib import arabic
from src.auth.dependencies import CurrentUser, require_capability
from src.auth.rbac import (
    CAP_CATALOG_READ,
    CAP_CATALOG_WRITE,
    CAP_PRODUCT_POINTS_WRITE,
    CAP_PURCHASE_WRITE,
    CAP_SALES_READ,
    CAP_SELL_BELOW_COST,
    CAP_STOCK_READ,
    role_has_capability,
)
from src.core.db import get_db
from src.core.money import to_factor, to_money
from src.models.catalog import (
    Item,
    ItemKind,
    ItemPrice,
    ItemSerial,
    ItemUnit,
    PriceTier,
    SerialStatus,
)
from src.models.stock import LocationKind, StockMovement
from src.lib import item_card as item_card_lib
from src.services import (
    audit_service, item_branch_service, item_profile_service, lookup_service, serial_service,
    uom_service,
)
from src.services.serial_service import SerialError

router = APIRouter(tags=["catalog"], prefix="/items")


class ItemCreate(BaseModel):
    name: str
    kind: ItemKind
    unit_of_measure: str
    purchase_price: Decimal | None = None
    sale_price: Decimal | None = None
    is_serialized: bool = False
    default_warehouse_id: int | None = None
    category: str | None = None
    default_discount_pct: Decimal | None = None
    purchase_discount_pct: Decimal | None = None
    extra_discount_max_pct: Decimal | None = None
    extra_discount_enabled: bool | None = None
    min_stock: Decimal | None = None
    max_stock: Decimal | None = None
    is_perishable: bool = False
    piece_name: str | None = None
    pieces_per_unit: Decimal | None = None
    description: str | None = None
    tiers: list[dict] | None = None
    units: list[dict] | None = None
    point_value: Decimal | None = None
    meters_per_piece: Decimal | None = None


class ItemUpdate(BaseModel):
    code: str | None = None
    name: str | None = None
    purchase_price: Decimal | None = None
    sale_price: Decimal | None = None
    is_serialized: bool | None = None
    active: bool | None = None
    default_warehouse_id: int | None = None
    category: str | None = None
    default_discount_pct: Decimal | None = None
    purchase_discount_pct: Decimal | None = None
    extra_discount_max_pct: Decimal | None = None
    extra_discount_enabled: bool | None = None
    min_stock: Decimal | None = None
    max_stock: Decimal | None = None
    is_perishable: bool | None = None
    piece_name: str | None = None
    pieces_per_unit: Decimal | None = None
    description: str | None = None
    unit_of_measure: str | None = None
    meters_per_piece: Decimal | None = None


class ItemOut(BaseModel):
    id: int
    code: str
    name: str
    kind: ItemKind
    unit_of_measure: str
    purchase_price: Decimal | None
    sale_price: Decimal | None
    is_serialized: bool
    active: bool
    default_warehouse_id: int | None = None
    category: str | None = None
    default_discount_pct: Decimal | None = None
    purchase_discount_pct: Decimal | None = None
    extra_discount_max_pct: Decimal | None = None
    extra_discount_enabled: bool | None = None
    min_stock: Decimal | None = None
    max_stock: Decimal | None = None
    is_perishable: bool = False
    piece_name: str | None = None
    pieces_per_unit: Decimal | None = None
    description: str | None = None
    meters_per_piece: Decimal | None = None
    on_hand: Decimal | None = None
    consumer_price: Decimal | None = None
    tier_prices: dict[str, Decimal] = {}
    home_branch: str | None = None


def _home_branch(code: str | None) -> str | None:
    if not code or code.startswith(item_branch_service.SHARED_PREFIX):
        return None
    for name, prefix in item_branch_service.BRANCH_PREFIXES.items():
        if code.startswith(prefix):
            return name
    return "أكتوبر"


def _out(it: Item) -> ItemOut:
    return ItemOut(
        id=it.id, code=it.code, name=it.name, kind=it.kind, home_branch=_home_branch(it.code),
        unit_of_measure=it.unit_of_measure, purchase_price=it.purchase_price,
        sale_price=it.sale_price, is_serialized=it.is_serialized, active=it.active,
        default_warehouse_id=it.default_warehouse_id, category=it.category,
        default_discount_pct=it.default_discount_pct,
        purchase_discount_pct=it.purchase_discount_pct,
        extra_discount_max_pct=it.extra_discount_max_pct,
        extra_discount_enabled=it.extra_discount_enabled is True,
        min_stock=it.min_stock, max_stock=it.max_stock, is_perishable=it.is_perishable,
        piece_name=it.piece_name, pieces_per_unit=it.pieces_per_unit,
        description=it.description,
    )


_BRANCH_PREFIXES = ("FC-", "AL-", "PR-")


def _keep_branch_prefix(old: str, new: str) -> str:
    if new.startswith(_BRANCH_PREFIXES):
        return new
    for p in _BRANCH_PREFIXES:
        if (old or "").startswith(p):
            return f"{p}{new}"
    return new


def _base_code(code: str) -> str:
    for p in _BRANCH_PREFIXES:
        if (code or "").startswith(p):
            return code[len(p):]
    return code or ""


def _twins(db: Session, item: Item) -> list[Item]:
    base = _base_code(item.code)
    if not re.fullmatch(r"[A-Z]+-\d+", base):
        return []
    return db.scalars(select(Item).where(
        Item.id != item.id, Item.active.is_(True),
        Item.code.in_([base, *(f"{p}{base}" for p in _BRANCH_PREFIXES)]))).all()


_SHARED_FIELDS = ("code", "name", "category", "description", "sale_price")


def _next_code(db: Session, kind: ItemKind) -> str:
    prefix = "RM" if kind == ItemKind.raw_material else "PR"
    codes = db.scalars(select(Item.code).where(Item.code.op("~")(f"^{prefix}-[0-9]+$"))).all()
    n = max((int(c.split("-", 1)[1]) for c in codes), default=0)
    count = db.scalar(select(func.count()).select_from(Item).where(Item.kind == kind)) or 0
    return f"{prefix}-{max(n, count) + 1:06d}"


@router.get("", response_model=list[ItemOut])
def list_items(
    kind: ItemKind | None = None,
    category: str | None = None,
    q: str | None = None,
    active: bool | None = None,
    warehouse_id: int | None = None,
    branch_id: int | None = None,
    stock_filter: str | None = None,
    limit: int | None = None,
    offset: int = 0,
    current: CurrentUser = Depends(require_capability(CAP_CATALOG_READ)),
    db: Session = Depends(get_db),
) -> list[ItemOut]:
    cats: str | list[str] | None = category
    if category:
        cats = lookup_service.with_children(db, lookup_service.ITEM_CATEGORY, category)
    stmt = item_profile_service.apply_filters(
        select(Item), q=q, kind=kind.value if kind else None, category=cats,
        active=active, warehouse_id=warehouse_id,
    )
    scoped = branch_scope.visible_branch_id(current)
    wanted = scoped if scoped is not None else branch_id
    if wanted is not None:
        stmt = stmt.where(item_branch_service.belongs_to(db, wanted))
    stmt = stmt.order_by(*arabic.match_order(q, Item.name, Item.code),
                         arabic.sort_key(Item.name), Item.name)
    if limit is not None and not stock_filter:
        stmt = stmt.limit(limit).offset(offset)
    rows = list(db.scalars(stmt).all())
    on_hand = item_profile_service.bulk_on_hand(
        db, [i.id for i in rows], branch_id=branch_scope.visible_branch_id(current))
    moved = (item_profile_service.bulk_has_movement(db, [i.id for i in rows])
             if stock_filter == "moved" else None)
    rows = item_profile_service.filter_by_stock(rows, on_hand, stock_filter, moved)
    if limit is not None and stock_filter:
        rows = rows[offset:offset + limit]
    ids = [i.id for i in rows]
    consumer = item_profile_service.bulk_tier_price(db, ids, PriceTier.consumer)
    tiers: dict[int, dict[str, Decimal]] = {}
    if ids:
        for item_id, tier, price in db.execute(
            select(ItemPrice.item_id, ItemPrice.tier, ItemPrice.price)
            .where(ItemPrice.item_id.in_(ids))
        ).all():
            key = tier.value if hasattr(tier, "value") else str(tier)
            tiers.setdefault(item_id, {})[key] = Decimal(str(price))
    units_by_item: dict[int, list[ItemUnit]] = {}
    if ids:
        for u in db.scalars(select(ItemUnit).where(ItemUnit.item_id.in_(ids))).all():
            units_by_item.setdefault(u.item_id, []).append(u)
    out = []
    for i in rows:
        o = _out(i)
        o.on_hand = on_hand.get(i.id, Decimal("0.000"))
        o.consumer_price = consumer.get(i.id)
        o.tier_prices = tiers.get(i.id, {})
        o.meters_per_piece = uom_service.meters_per_piece(
            i.unit_of_measure, units_by_item.get(i.id, []))
        out.append(o)
    return out


def _length_of(db: Session, item: Item) -> Decimal | None:
    rows = db.scalars(select(ItemUnit).where(ItemUnit.item_id == item.id)).all()
    return uom_service.meters_per_piece(item.unit_of_measure, rows)


def _apply_length(db: Session, item: Item, length: Decimal | None) -> None:
    try:
        uom_service.apply_length(db, item, length)
    except uom_service.UomError as exc:
        raise HTTPException(422, {"code": "validation", "message": str(exc)}) from exc


def _apply_tiers(db: Session, item: Item, tiers: list["TierPrice"], *, actor_user_id: int) -> None:
    if item.kind != ItemKind.product:
        raise HTTPException(422, {"code": "validation", "message": "only products have sale prices"})
    for tp in tiers:
        if tp.price < 0:
            raise HTTPException(422, {"code": "validation", "message": "يجب ألا يقل السعر عن صفر."})
    for tp in tiers:
        row = db.scalar(
            select(ItemPrice).where(ItemPrice.item_id == item.id, ItemPrice.tier == tp.tier)
        )
        item_profile_service.record_price_change(
            db, item_id=item.id, field_name=tp.tier.value,
            old_value=row.price if row is not None else None,
            new_value=to_money(tp.price), actor_user_id=actor_user_id)
        if row is None:
            db.add(ItemPrice(item_id=item.id, tier=tp.tier, price=to_money(tp.price),
                             discount_pct=tp.discount_pct or 0, vat_pct=tp.vat_pct or 0))
        else:
            row.price = to_money(tp.price)
    for twin in _twins(db, item):
        if twin.kind != ItemKind.product:
            continue
        for tp in tiers:
            row = db.scalar(
                select(ItemPrice).where(ItemPrice.item_id == twin.id, ItemPrice.tier == tp.tier))
            item_profile_service.record_price_change(
                db, item_id=twin.id, field_name=tp.tier.value,
                old_value=row.price if row is not None else None,
                new_value=to_money(tp.price), actor_user_id=actor_user_id)
            if row is None:
                db.add(ItemPrice(item_id=twin.id, tier=tp.tier, price=to_money(tp.price),
                                 discount_pct=0, vat_pct=0))
            else:
                row.price = to_money(tp.price)
    db.flush()


def _apply_units(db: Session, item: Item, units: list["UnitIn"]) -> None:
    seen = {item.unit_of_measure}
    for u in units:
        u.name = (u.name or "").strip()
        if u.factor <= 0:
            raise HTTPException(422, {"code": "validation", "message": "factor must be > 0"})
        if u.name in seen:
            raise HTTPException(422, {"code": "validation",
                                      "message": f"duplicate unit name '{u.name}'"})
        seen.add(u.name)
    db.execute(delete(ItemUnit).where(ItemUnit.item_id == item.id))
    for u in units:
        db.add(ItemUnit(item_id=item.id, name=u.name, factor=to_factor(u.factor)))
    db.flush()


def _apply_point_value(db: Session, item: Item, value, *, actor_user_id: int) -> None:
    from src.models.loyalty import ProductPointValue

    if item.kind != ItemKind.product:
        raise HTTPException(422, {"code": "validation",
                                  "message": "Point values apply to products only"})
    if value < 0:
        raise HTTPException(422, {"code": "validation", "message": "يجب ألا تقل قيمة النقاط عن صفر."})
    ppv = db.scalar(select(ProductPointValue).where(ProductPointValue.item_id == item.id))
    if ppv is None:
        db.add(ProductPointValue(item_id=item.id, point_value=value, updated_by=actor_user_id))
    else:
        ppv.point_value = value
        ppv.updated_by = actor_user_id
    db.flush()


_IMPORT_HEADERS = [
    "الاسم", "الفئة", "الوحدة",
    "سعر الجملة", "سعر التجاري", "سعر نص جملة", "سعر نص تجاري",
    "سعر المستهلك", "سعر اللستة",
    "أقل مخزون", "أقصى مخزون", "ملاحظات",
]

_TIER_COLUMNS: list[tuple[str, PriceTier]] = [
    ("سعر الجملة", PriceTier.wholesale),
    ("سعر التجاري", PriceTier.commercial),
    ("سعر نص جملة", PriceTier.semi_wholesale),
    ("سعر نص تجاري", PriceTier.semi_commercial),
    ("سعر المستهلك", PriceTier.consumer),
    ("سعر اللستة", PriceTier.list_price),
]


@router.get("/min-prices", response_model=dict)
def item_min_prices(
    current: CurrentUser = Depends(require_capability(CAP_SALES_READ)),
    db: Session = Depends(get_db),
) -> dict:
    from src.services import costing_service

    ids = db.scalars(select(Item.id).where(
        Item.kind == ItemKind.product, Item.active.is_(True))).all()
    costs = costing_service.average_cost_bulk(db, ids)
    return {
        "can_sell_below_cost": current.can(CAP_SELL_BELOW_COST),
        "min_prices": {str(i): str(c) for i, c in costs.items() if c > 0},
    }


@router.get("/import-template")
def items_import_template(
    _: CurrentUser = Depends(require_capability(CAP_CATALOG_READ)),
):
    import io as _io

    import openpyxl
    from fastapi.responses import StreamingResponse

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "الأصناف"
    ws.append(_IMPORT_HEADERS)
    ws.append(["سخام 4 بوصة", "مواسير", "قطعة", 120, 135, 110, 125, 150, None, None, None, None])
    ws.append(["صنف آخر بدون أسعار اختيارية", "عدد وأدوات", "قطعة"])
    buf = _io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=items-import-template.xlsx"},
    )


def _dec(v) -> Decimal | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        d = Decimal(str(v).strip())
        return d
    except Exception:
        return None


@router.post("/import-excel")
async def import_items_excel(
    file: UploadFile = File(...),
    current: CurrentUser = Depends(require_capability(CAP_CATALOG_WRITE)),
    db: Session = Depends(get_db),
) -> dict:
    import io as _io

    import openpyxl

    raw = await file.read()
    try:
        wb = openpyxl.load_workbook(_io.BytesIO(raw), data_only=True, read_only=True)
    except Exception:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, {
            "code": "bad_file",
            "message": "الملف ليس ملف إكسل مقروءاً — نزّل القالب واملأه بالأعمدة نفسها.",
        })
    ws = wb[wb.sheetnames[0]]
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            {"code": "empty", "message": "الملف فارغ."})
    header = [(str(cell).strip() if cell is not None else "") for cell in rows[0]]
    if "الاسم" not in header:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, {
            "code": "bad_headers",
            "message": "يجب أن يكون الصف الأول عناوين الأعمدة ومن بينها عمود «الاسم» — نزّل القالب.",
        })

    def col(title: str) -> int:
        return header.index(title)

    i_name = col("الاسم")
    i_cat = header.index("الفئة") if "الفئة" in header else -1
    i_unit = header.index("الوحدة") if "الوحدة" in header else -1
    i_min = header.index("أقل مخزون") if "أقل مخزون" in header else -1
    i_max = header.index("أقصى مخزون") if "أقصى مخزون" in header else -1
    i_note = header.index("ملاحظات") if "ملاحظات" in header else -1
    tier_cols = [(header.index(t), tier) for t, tier in _TIER_COLUMNS if t in header]
    i_whole = header.index("سعر الجملة") if "سعر الجملة" in header else -1

    created = skipped = failed = 0
    errors: list[dict] = []
    for idx, r in enumerate(rows[1:], start=2):
        def cell(i: int):
            return r[i] if 0 <= i < len(r) else None

        name = str(cell(i_name)).strip() if cell(i_name) is not None else ""
        if not name:
            continue
        try:
            existing = db.scalar(select(Item).where(func.lower(Item.name) == name.lower()))
            if existing is not None:
                skipped += 1
                continue
            unit = str(cell(i_unit)).strip() if cell(i_unit) is not None and str(cell(i_unit)).strip() else "قطعة"
            sale_price = _dec(cell(i_whole)) if i_whole >= 0 else None
            item = Item(
                code=_next_code(db, ItemKind.product), name=name, kind=ItemKind.product,
                unit_of_measure=unit, sale_price=sale_price,
                category=(str(cell(i_cat)).strip() if i_cat >= 0 and cell(i_cat) is not None else None),
                min_stock=_dec(cell(i_min)) if i_min >= 0 else None,
                max_stock=_dec(cell(i_max)) if i_max >= 0 else None,
                description=(str(cell(i_note)).strip() if i_note >= 0 and cell(i_note) is not None else None),
            )
            db.add(item)
            db.flush()
            tiers = []
            for ci, tier in tier_cols:
                v = _dec(cell(ci))
                if v is not None:
                    tiers.append(TierPrice(tier=tier, price=v))
            if item.sale_price is not None and not any(t.tier == PriceTier.wholesale for t in tiers):
                tiers.append(TierPrice(tier=PriceTier.wholesale, price=item.sale_price))
            if tiers:
                _apply_tiers(db, item, tiers, actor_user_id=current.id)
            db.commit()
            created += 1
        except HTTPException as exc:
            db.rollback()
            failed += 1
            msg = (exc.detail or {}).get("message") if isinstance(exc.detail, dict) else str(exc.detail)
            errors.append({"row": idx, "name": name, "message": msg or "بيانات غير صحيحة"})
        except Exception as exc:
            db.rollback()
            failed += 1
            errors.append({"row": idx, "name": name, "message": str(exc)})
        if len(errors) >= 50:
            errors.append({"row": 0, "name": "", "message": "… وتوجد أخطاء أخرى حُذفت من العرض"})
            break
    return {"created": created, "skipped": skipped, "failed": failed, "errors": errors}


@router.post("", response_model=ItemOut, status_code=status.HTTP_201_CREATED)
def create_item(
    body: ItemCreate,
    current: CurrentUser = Depends(require_capability(CAP_CATALOG_WRITE)),
    db: Session = Depends(get_db),
) -> ItemOut:
    if body.kind == ItemKind.raw_material and body.sale_price is not None:
        raise HTTPException(422, {"code": "validation", "message": "raw material has no sale price"})
    item = Item(
        code=_next_code(db, body.kind),
        name=body.name,
        kind=body.kind,
        unit_of_measure=body.unit_of_measure,
        purchase_price=body.purchase_price,
        sale_price=body.sale_price,
        is_serialized=body.is_serialized,
        default_warehouse_id=body.default_warehouse_id, category=body.category,
        default_discount_pct=body.default_discount_pct or 0,
        purchase_discount_pct=body.purchase_discount_pct,
        extra_discount_max_pct=body.extra_discount_max_pct,
        extra_discount_enabled=body.extra_discount_enabled is True,
        min_stock=body.min_stock, max_stock=body.max_stock,
        is_perishable=body.is_perishable,
        piece_name=body.piece_name, pieces_per_unit=body.pieces_per_unit,
        description=body.description,
    )
    db.add(item)
    db.flush()

    if body.tiers:
        _apply_tiers(db, item, [TierPrice(**t) for t in body.tiers], actor_user_id=current.id)
    if body.units:
        _apply_units(db, item, [UnitIn(**u) for u in body.units])
    if body.meters_per_piece:
        _apply_length(db, item, body.meters_per_piece)
    if body.point_value is not None:
        if not current.can(CAP_PRODUCT_POINTS_WRITE):
            raise HTTPException(403, {"code": "forbidden",
                                      "message": "لا تملك صلاحية تحديد نقاط المنتج"})
        _apply_point_value(db, item, body.point_value, actor_user_id=current.id)

    db.commit()
    out = _out(item)
    out.meters_per_piece = _length_of(db, item)
    return out


class TierPrice(BaseModel):
    tier: PriceTier
    price: Decimal
    discount_pct: Decimal = Decimal("0")
    vat_pct: Decimal = Decimal("0")


class ItemPricesOut(BaseModel):
    item_id: int
    base_sale_price: Decimal | None
    tiers: list[TierPrice]


class ItemPricesSet(BaseModel):
    tiers: list[TierPrice]


def _prices_out(db: Session, item: Item) -> ItemPricesOut:
    rows = db.scalars(select(ItemPrice).where(ItemPrice.item_id == item.id)).all()
    return ItemPricesOut(
        item_id=item.id, base_sale_price=item.sale_price,
        tiers=[TierPrice(tier=r.tier, price=r.price,
                         discount_pct=getattr(r, "discount_pct", 0) or 0,
                         vat_pct=getattr(r, "vat_pct", 0) or 0) for r in rows],
    )


@router.get("/{item_id}/prices", response_model=ItemPricesOut)
def get_item_prices(
    item_id: int,
    _: CurrentUser = Depends(require_capability(CAP_CATALOG_READ)),
    db: Session = Depends(get_db),
) -> ItemPricesOut:
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(404, {"code": "not_found", "message": "Item not found"})
    return _prices_out(db, item)


class ReturnPriceOut(BaseModel):
    item_id: int
    unit_price: Decimal
    discount_pct: Decimal
    source: str


@router.get("/{item_id}/return-price", response_model=ReturnPriceOut)
def get_return_price(
    item_id: int,
    supplier_id: int | None = Query(None),
    _: CurrentUser = Depends(require_capability(CAP_CATALOG_READ)),
    db: Session = Depends(get_db),
) -> ReturnPriceOut:
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(404, {"code": "not_found", "message": "الصنف غير موجود"})

    from src.services import costing_service

    last = (costing_service.last_purchase_cost(db, item_id, supplier_id) if supplier_id else None)
    if not last:
        last = costing_service.last_purchase_cost(db, item_id)
    if last and Decimal(str(last)) > 0:
        price, source = Decimal(str(last)), "last_purchase"
    elif item.sale_price is not None and Decimal(str(item.sale_price)) > 0:
        price, source = Decimal(str(item.sale_price)), "item_price"
    else:
        price, source = Decimal("0"), "none"

    row = db.scalar(
        select(ItemPrice.discount_pct)
        .where(ItemPrice.item_id == item_id, ItemPrice.discount_pct.isnot(None))
        .limit(1)
    )
    disc = Decimal("0") if source == "last_purchase" else Decimal(str(row or 0))

    return ReturnPriceOut(item_id=item_id, unit_price=price, discount_pct=disc, source=source)


@router.put("/{item_id}/prices", response_model=ItemPricesOut)
def set_item_prices(
    item_id: int,
    body: ItemPricesSet,
    current: CurrentUser = Depends(require_capability(CAP_CATALOG_WRITE)),
    db: Session = Depends(get_db),
) -> ItemPricesOut:
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(404, {"code": "not_found", "message": "Item not found"})
    _apply_tiers(db, item, body.tiers, actor_user_id=current.id)
    db.commit()
    return _prices_out(db, item)


class UnitOut(BaseModel):
    name: str
    factor: Decimal
    is_base: bool


class ItemUnitsOut(BaseModel):
    item_id: int
    base_unit: str
    units: list[UnitOut]


class UnitIn(BaseModel):
    name: str
    factor: Decimal


class ItemUnitsSet(BaseModel):
    units: list[UnitIn]


def _units_out(db: Session, item: Item) -> ItemUnitsOut:
    rows = db.scalars(select(ItemUnit).where(ItemUnit.item_id == item.id)).all()
    units = [UnitOut(name=item.unit_of_measure, factor=Decimal("1.000"), is_base=True)]
    units += [UnitOut(name=r.name, factor=r.factor, is_base=False) for r in rows]
    return ItemUnitsOut(item_id=item.id, base_unit=item.unit_of_measure, units=units)


@router.get("/{item_id}/units", response_model=ItemUnitsOut)
def get_item_units(
    item_id: int,
    _: CurrentUser = Depends(require_capability(CAP_CATALOG_READ)),
    db: Session = Depends(get_db),
) -> ItemUnitsOut:
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(404, {"code": "not_found", "message": "Item not found"})
    return _units_out(db, item)


@router.put("/{item_id}/units", response_model=ItemUnitsOut)
def set_item_units(
    item_id: int,
    body: ItemUnitsSet,
    _: CurrentUser = Depends(require_capability(CAP_CATALOG_WRITE)),
    db: Session = Depends(get_db),
) -> ItemUnitsOut:
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(404, {"code": "not_found", "message": "Item not found"})
    _apply_units(db, item, body.units)
    db.commit()
    return _units_out(db, item)


class SerialOut(BaseModel):
    id: int
    item_id: int
    serial: str
    status: str
    location_kind: str | None
    location_id: int | None


class ReceiveSerials(BaseModel):
    location_kind: LocationKind
    location_id: int
    serials: list[str]


def _serial_out(s: ItemSerial) -> SerialOut:
    return SerialOut(
        id=s.id, item_id=s.item_id, serial=s.serial, status=s.status.value,
        location_kind=s.location_kind.value if s.location_kind else None,
        location_id=s.location_id,
    )


@router.get("/{item_id}/serials", response_model=list[SerialOut])
def list_serials(
    item_id: int,
    status_filter: str | None = Query(default=None, alias="status"),
    location_kind: LocationKind | None = None,
    location_id: int | None = None,
    current: CurrentUser = Depends(require_capability(CAP_STOCK_READ)),
    db: Session = Depends(get_db),
) -> list[SerialOut]:
    from src.api.serials import _branch_places, _in_branch

    stmt = select(ItemSerial).where(ItemSerial.item_id == item_id)
    places = _branch_places(db, current)
    if places is not None:
        stmt = stmt.where(_in_branch(ItemSerial, places, sold_col=ItemSerial.sold_invoice_id))
    if status_filter is not None:
        stmt = stmt.where(ItemSerial.status == SerialStatus(status_filter))
    if location_kind is not None:
        stmt = stmt.where(ItemSerial.location_kind == location_kind)
    if location_id is not None:
        stmt = stmt.where(ItemSerial.location_id == location_id)
    return [_serial_out(s) for s in db.scalars(stmt.order_by(ItemSerial.serial)).all()]


@router.post("/{item_id}/serials/receive", response_model=list[SerialOut],
             status_code=status.HTTP_201_CREATED)
def receive_serials(
    item_id: int,
    body: ReceiveSerials,
    current: CurrentUser = Depends(require_capability(CAP_PURCHASE_WRITE)),
    db: Session = Depends(get_db),
) -> list[SerialOut]:
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(404, {"code": "not_found", "message": "Item not found"})
    try:
        rows = serial_service.receive(
            db, item=item, location_kind=body.location_kind, location_id=body.location_id,
            serials=body.serials, actor_user_id=current.id,
        )
    except SerialError as exc:
        raise HTTPException(422, {"code": "serial_invalid", "message": str(exc)})
    db.commit()
    return [_serial_out(s) for s in rows]


class ItemProfileOut(BaseModel):
    item: ItemOut
    on_hand: Decimal
    stock_by_location: list[dict] = []
    sold_quantity: Decimal
    sold_value: Decimal
    purchased_quantity: Decimal
    purchased_value: Decimal
    avg_sale_price: Decimal
    avg_purchase_price: Decimal
    sales: list[dict] = []
    purchases: list[dict] = []
    movements: list[dict] = []
    price_history: list[dict] = []
    tier_prices: list[dict] = []


@router.get("/{item_id}/balance", response_model=dict)
def item_balance(
    item_id: int,
    current: CurrentUser = Depends(require_capability(CAP_CATALOG_READ)),
    db: Session = Depends(get_db),
) -> dict:
    try:
        return item_profile_service.balance(
            db, item_id, branch_id=branch_scope.visible_branch_id(current))
    except item_profile_service.ItemProfileError as exc:
        raise HTTPException(404, {"code": "not_found", "message": str(exc)}) from exc


@router.get("/unit-costs", response_model=dict[int, Decimal])
def item_unit_costs(
    ids: str = Query(""),
    current: CurrentUser = Depends(require_capability(CAP_CATALOG_READ)),
    db: Session = Depends(get_db),
) -> dict[int, Decimal]:
    from src.auth.rbac import CAP_MANUFACTURE_WRITE, CAP_PROFIT_VIEW
    from src.services import costing_service

    if not (current.can(CAP_PROFIT_VIEW) or current.can(CAP_MANUFACTURE_WRITE)):
        return {}
    wanted = {int(x) for x in ids.split(",") if x.strip().isdigit()}
    return costing_service.unit_cost_bulk(db, wanted) if wanted else {}


@router.get("/legacy-production/{op_id}", response_model=dict)
def legacy_production(
    op_id: int,
    current: CurrentUser = Depends(require_capability(CAP_STOCK_READ)),
    db: Session = Depends(get_db),
) -> dict:
    try:
        return item_card_lib.legacy_production(
            db, op_id, branch_id=branch_scope.visible_branch_id(current))
    except item_card_lib.ItemCardError as exc:
        raise HTTPException(404, {"code": "not_found", "message": str(exc)}) from exc


@router.get("/{item_id}/card", response_model=dict)
def item_card(
    item_id: int,
    location_kind: str | None = Query(None, description="warehouse | custody"),
    location_id: int | None = Query(None),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    movement_type: str | None = Query(None),
    direction: str | None = Query(None, description="in | out"),
    current: CurrentUser = Depends(require_capability(CAP_STOCK_READ)),
    db: Session = Depends(get_db),
) -> dict:
    try:
        return item_card_lib.card(
            db, item_id=item_id, location_kind=location_kind, location_id=location_id,
            date_from=date_from, date_to=date_to, movement_type=movement_type,
            direction=direction,
            branch_id=branch_scope.visible_branch_id(current),
        )
    except item_card_lib.ItemCardError as exc:
        raise HTTPException(404, {"code": "not_found", "message": str(exc)}) from exc


@router.get("/{item_id}/profile", response_model=ItemProfileOut)
def item_profile(
    item_id: int,
    current: CurrentUser = Depends(require_capability(CAP_CATALOG_READ)),
    db: Session = Depends(get_db),
) -> ItemProfileOut:
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(404, {"code": "not_found", "message": "Item not found"})
    try:
        p = item_profile_service.profile(
            db, item_id, branch_id=branch_scope.visible_branch_id(current))
    except item_profile_service.ItemProfileError as exc:
        raise HTTPException(404, {"code": "not_found", "message": str(exc)}) from exc
    base = _out(item)
    base.on_hand = p.on_hand
    base.meters_per_piece = _length_of(db, item)
    return ItemProfileOut(
        item=base, on_hand=p.on_hand, stock_by_location=p.stock_by_location,
        sold_quantity=p.sold_quantity, sold_value=p.sold_value,
        purchased_quantity=p.purchased_quantity, purchased_value=p.purchased_value,
        avg_sale_price=p.avg_sale_price, avg_purchase_price=p.avg_purchase_price,
        sales=p.sales, purchases=p.purchases, movements=p.movements,
        price_history=p.price_history, tier_prices=p.tier_prices,
    )


@router.get("/{item_id}", response_model=ItemOut)
def get_item(
    item_id: int,
    current: CurrentUser = Depends(require_capability(CAP_CATALOG_READ)),
    db: Session = Depends(get_db),
) -> ItemOut:
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(404, {"code": "not_found", "message": "Item not found"})
    out = _out(item)
    out.on_hand = item_profile_service.bulk_on_hand(
        db, [item_id], branch_id=branch_scope.visible_branch_id(current)).get(item_id, Decimal("0.000"))
    out.meters_per_piece = _length_of(db, item)
    return out


@router.patch("/{item_id}", response_model=ItemOut)
def update_item(
    item_id: int,
    body: ItemUpdate,
    current: CurrentUser = Depends(require_capability(CAP_CATALOG_WRITE)),
    db: Session = Depends(get_db),
) -> ItemOut:
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(404, {"code": "not_found", "message": "Item not found"})
    PRICE_FIELDS = {"purchase_price", "sale_price", "default_discount_pct"}
    CLEARABLE = {"purchase_price", "sale_price", "default_warehouse_id", "category",
                 "purchase_discount_pct", "extra_discount_max_pct",
                 "min_stock", "max_stock",
                 "piece_name", "pieces_per_unit", "description"}
    sent = body.model_fields_set
    twins = _twins(db, item) if any(f in sent for f in _SHARED_FIELDS) else []
    for field in ("code", "name", "purchase_price", "sale_price", "is_serialized", "active",
                  "default_warehouse_id", "category",
                  "default_discount_pct", "purchase_discount_pct",
                  "extra_discount_max_pct", "extra_discount_enabled",
                  "min_stock", "max_stock", "is_perishable",
                  "piece_name", "pieces_per_unit", "description"):
        if field not in sent:
            continue
        val = getattr(body, field)
        if val is None and field not in CLEARABLE:
            continue
        if field in PRICE_FIELDS:
            item_profile_service.record_price_change(
                db, item_id=item.id, field_name=field, old_value=getattr(item, field),
                new_value=val, actor_user_id=current.id)
        if field == "code" and val:
            val = _keep_branch_prefix(item.code, str(val).strip())
        setattr(item, field, val)
    if twins and "code" in sent:
        base = _base_code(item.code)
        group = {item.id, *(t.id for t in twins)}
        wanted = [_keep_branch_prefix(t.code, base) for t in twins]
        taken = db.scalar(select(Item.code).where(
            Item.code.in_([item.code, *wanted]), Item.id.not_in(group)))
        if taken:
            raise HTTPException(409, {"code": "duplicate",
                                      "message": f"الكود «{_base_code(taken)}» مستخدم لصنف آخر."})
        for t in twins:
            t.code = f"~T{t.id}"
        db.flush()
        for t, code in zip(twins, wanted, strict=True):
            t.code = code
    for t in twins:
        for field in ("name", "category", "description", "sale_price"):
            if field not in sent:
                continue
            if field == "sale_price":
                item_profile_service.record_price_change(
                    db, item_id=t.id, field_name=field, old_value=t.sale_price,
                    new_value=item.sale_price, actor_user_id=current.id)
            setattr(t, field, getattr(item, field))
    db.flush()

    old_length = _length_of(db, item)
    relabelled = False
    if "unit_of_measure" in sent and body.unit_of_measure is not None:
        label = body.unit_of_measure.strip()
        if not label:
            raise HTTPException(422, {"code": "validation", "message": "لا يمكن أن يكون اسم الوحدة فارغاً"})
        if label != item.unit_of_measure:
            if uom_service.is_meter_unit(label) == uom_service.is_meter_unit(item.unit_of_measure):
                raise HTTPException(422, {"code": "validation", "message":
                    "تصحيح الوحدة الأساسية متاح بين «متر» و«قطعة» فقط — أي تغيير آخر يغيّر معنى "
                    "رصيد الصنف كله."})
            audit_service.record(db, action="item.unit_label", actor_user_id=current.id,
                                 entity_type="item", entity_id=item.id,
                                 before={"unit_of_measure": item.unit_of_measure},
                                 after={"unit_of_measure": label})
            item.unit_of_measure = label
            relabelled = True
    if "meters_per_piece" in sent or relabelled:
        _apply_length(db, item,
                      body.meters_per_piece if "meters_per_piece" in sent else old_length)
    if relabelled and db.scalar(select(ItemUnit.id).where(
            ItemUnit.item_id == item.id, ItemUnit.name == item.unit_of_measure)):
        raise HTTPException(422, {"code": "validation",
                                  "message": f"توجد بالفعل وحدة بديلة باسم «{item.unit_of_measure}»"})
    db.commit()
    out = _out(item)
    out.meters_per_piece = _length_of(db, item)
    return out


def _delete_item(db: Session, item: Item, actor_user_id: int) -> None:
    from src.models.bom import BomComponent
    from src.models.manufacturing import ManufacturingOrder
    from src.models.purchasing import PurchaseInvoiceLine
    from src.models.sales import SalesInvoiceLine
    from src.models.stock import StockMovement

    blockers: list[str] = []
    checks = [
        ("حركات مخزون", select(func.count()).select_from(StockMovement)
         .where(StockMovement.item_id == item.id)),
        ("سطور فواتير بيع", select(func.count()).select_from(SalesInvoiceLine)
         .where(SalesInvoiceLine.item_id == item.id)),
        ("سطور فواتير شراء", select(func.count()).select_from(PurchaseInvoiceLine)
         .where(PurchaseInvoiceLine.item_id == item.id)),
        ("وصفات تصنيع", select(func.count()).select_from(BomComponent)
         .where(BomComponent.item_id == item.id)),
        ("أوامر تصنيع", select(func.count()).select_from(ManufacturingOrder)
         .where(ManufacturingOrder.product_id == item.id)),
    ]
    for label, stmt in checks:
        if (db.scalar(stmt) or 0) > 0:
            blockers.append(label)

    if blockers:
        raise ValueError(
            "لا يمكن حذف الصنف نهائياً لوجود " + "، ".join(blockers)
            + ". يمكنك إلغاء تفعيله بدلاً من الحذف."
        )

    from sqlalchemy import text as _text
    from sqlalchemy.exc import IntegrityError

    from src.models.catalog import ItemPriceHistory, ItemSerial, ItemUnit
    from src.models.loyalty import ProductPointValue

    audit_service.record(db, action="item.delete", actor_user_id=actor_user_id,
                         entity_type="item", entity_id=item.id,
                         before={"code": item.code, "name": item.name})
    for model in (ItemPrice, ItemUnit, ItemSerial, ItemPriceHistory,
                  ProductPointValue):
        db.execute(delete(model).where(model.item_id == item.id))
    db.execute(_text("DELETE FROM stock_locator WHERE item_id = :i"), {"i": item.id})
    db.delete(item)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        where = str(getattr(exc.orig, "diag", None) and exc.orig.diag.table_name or "مستند")
        raise ValueError(
            f"لا يمكن حذف الصنف نهائياً — مستخدم في ({where}). يمكنك إلغاء تفعيله بدلاً من الحذف."
        ) from exc
    db.flush()


@router.delete("/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def deactivate_item(
    item_id: int,
    hard: bool = False,
    current: CurrentUser = Depends(require_capability(CAP_CATALOG_WRITE)),
    db: Session = Depends(get_db),
) -> None:
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(404, {"code": "not_found", "message": "Item not found"})
    if hard:
        try:
            _delete_item(db, item, current.id)
        except ValueError as exc:
            raise HTTPException(409, {"code": "has_history", "message": str(exc)}) from exc
        db.commit()
        return
    item.active = False
    db.flush()
    db.commit()
