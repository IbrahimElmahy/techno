from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.db import Base, BigIntPK
from src.core.money import QTY
from src.models.loyalty import POINTS


class GiftIssue(Base):
    __tablename__ = "gift_issue"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    document_number: Mapped[str] = mapped_column(String(24), unique=True, nullable=False)
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("branch.id"), nullable=True,
                                                  index=True)
    issue_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouse.id"), nullable=False)
    technician_customer_id: Mapped[int] = mapped_column(
        ForeignKey("customer.id"), nullable=False, index=True)
    points: Mapped[object] = mapped_column(POINTS, nullable=False, default=0)
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    cancelled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    actor_user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False)

    lines: Mapped[list[GiftIssueLine]] = relationship(
        back_populates="issue", cascade="all, delete-orphan", order_by="GiftIssueLine.id")


class GiftIssueLine(Base):
    __tablename__ = "gift_issue_line"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    issue_id: Mapped[int] = mapped_column(ForeignKey("gift_issue.id"), nullable=False,
                                          index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"), nullable=False)
    quantity: Mapped[object] = mapped_column(QTY, nullable=False)
    stock_movement_id: Mapped[int | None] = mapped_column(
        ForeignKey("stock_movement.id"), nullable=True)

    issue: Mapped[GiftIssue] = relationship(back_populates="lines")
