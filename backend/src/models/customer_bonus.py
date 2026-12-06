from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from src.core.db import Base, BigIntPK
from src.core.money import MONEY


class CustomerBonusPlan(Base):
    __tablename__ = "customer_bonus_plan"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customer.id"), unique=True,
                                             nullable=False, index=True)
    poly_pct: Mapped[object] = mapped_column(Numeric(5, 2), nullable=False, default=0)
    white_pct: Mapped[object] = mapped_column(Numeric(5, 2), nullable=False, default=0)
    poly_parts: Mapped[str | None] = mapped_column(String(60), nullable=True)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    booked_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    opening_poly_paid: Mapped[object] = mapped_column(MONEY, nullable=False, default=0)
    opening_white_paid: Mapped[object] = mapped_column(MONEY, nullable=False, default=0)
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(),
                                                 nullable=False)
