from __future__ import annotations

import collections
import datetime as dt
import re
import sys
from decimal import Decimal

import openpyxl
from sqlalchemy import select

from src.core.db import SessionLocal
from src.models.customer import Customer
from src.models.customer_bonus import CustomerBonusPlan

SHEET_TO_CODE = {
    "1": "A5-32", "2": "A5-1528", "3": "A5-108", "4": "A5-116", "5": "A5-158", "6": "A5-178",
    "7": "A5-420", "8": "A5-1618", "9": "A5-1595", "11": "A5-1532", "12": "A5-218",
    "13": "A5-1594", "14": "A5-89", "15": "A5-212", "16": "A5-40", "17": "A5-262",
    "18": "A5-415", "19": "A5-62", "20": "A5-1447", "21": "A5-245", "22": "A5-1498",
    "23": "A5-1580", "24": "A5-1637", "25": "A5-202", "26": "A5-368", "27": "A5-1648",
    "28": "A5-376", "29": "A5-1557", "30": "A5-1522", "31": "A5-362", "32": "A5-1658",
    "33": "A5-1662", "34": "A5-1671", "35": "A5-1673", "36": "A5-350", "37": "A5-1666",
    "39": "A5-221", "40": "A5-1680", "42": "A5-1425", "43": "A5-1668", "44": "CUST-003893",
    "45": "CUST-003904", "46": "A5-1507",
}


def _num(v) -> float:
    return float(v) if isinstance(v, (int, float)) else 0.0


def _rate(ws, col: str, rows: list[int]) -> float:
    seen = collections.Counter()
    for r in rows:
        v = ws[f"{col}{r}"].value
        if isinstance(v, str):
            m = re.search(r"\*([\d.]+)", v)
            if m:
                seen[float(m.group(1))] += 1
    return seen.most_common(1)[0][0] if seen else 0.0


def read_sheet(path: str) -> list[dict]:
    wb = openpyxl.load_workbook(path)
    wv = openpyxl.load_workbook(path, data_only=True)
    out = []
    for name, code in SHEET_TO_CODE.items():
        ws, wd = wb[name], wv[name]
        rows = range(8, ws.max_row + 1)
        poly = [r for r in rows if _num(wd[f"C{r}"].value) != 0]
        white = [r for r in rows if _num(wd[f"M{r}"].value) != 0]
        days = [wd[f"B{r}"].value for r in poly] + [wd[f"L{r}"].value for r in white]
        days = [d.date() for d in days if isinstance(d, dt.datetime) and d.year >= 2020]
        poly_pct = (_rate(ws, "D", poly) + _rate(ws, "E", poly) + _rate(ws, "F", poly)) * 100
        out.append({
            "sheet": name, "code": code,
            "poly_pct": Decimal(str(round(poly_pct, 2))),
            "white_pct": Decimal(str(round(_rate(ws, "O", white) * 100, 2))),
            "start_date": min(days) if days else dt.date(2026, 1, 1),
            "poly_paid": Decimal(str(round(_num(wd["I4"].value), 2))),
            "white_paid": Decimal(str(round(_num(wd["P4"].value), 2))),
        })
    return out


def run(path: str, *, execute: bool) -> None:
    data = read_sheet(path)
    db = SessionLocal()
    try:
        for d in data:
            customer = db.scalar(select(Customer).where(Customer.code == d["code"]))
            if customer is None:
                print(f"{d['sheet']}: {d['code']} غير موجود")
                continue
            plan = db.scalar(select(CustomerBonusPlan).where(
                CustomerBonusPlan.customer_id == customer.id))
            state = "موجود" if plan is not None else "جديد"
            print(f"{d['sheet']:>3} {customer.code:<12} {customer.name:<30} "
                  f"بولي {d['poly_pct']}% أبيض {d['white_pct']}% من {d['start_date']} "
                  f"مدفوع {d['poly_paid']} / {d['white_paid']} — {state}")
            if plan is not None:
                continue
            db.add(CustomerBonusPlan(
                customer_id=customer.id, poly_pct=d["poly_pct"], white_pct=d["white_pct"],
                start_date=d["start_date"], opening_poly_paid=d["poly_paid"],
                opening_white_paid=d["white_paid"], notes="منقول من شيت بوانص أكتوبر",
                active=True))
        if execute:
            db.commit()
            print("اتحفظ.")
    finally:
        db.rollback()
        db.close()


if __name__ == "__main__":
    run(sys.argv[1], execute="--yes" in sys.argv)
