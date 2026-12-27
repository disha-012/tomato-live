import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def new_id() -> str:
    return uuid.uuid4().hex


def now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True)}


class User(Base):
    __tablename__ = "tl_users"
    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    role: Mapped[str]
    email: Mapped[str | None] = mapped_column(unique=True)
    password: Mapped[str | None]
    lat: Mapped[float | None]
    lng: Mapped[float | None]


class Rider(Base):
    __tablename__ = "tl_riders"
    __table_args__ = (CheckConstraint("active_count >= 0 AND active_count <= capacity"),)
    id: Mapped[str] = mapped_column(ForeignKey("tl_users.id"), primary_key=True)
    capacity: Mapped[int] = mapped_column(default=2)
    active_count: Mapped[int] = mapped_column(default=0)


class Order(Base):
    __tablename__ = "tl_orders"
    __table_args__ = (UniqueConstraint("customer_id", "idem_key"),)
    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("tl_users.id"), index=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("tl_users.id"))
    rider_id: Mapped[str | None] = mapped_column(ForeignKey("tl_users.id"), index=True)
    status: Mapped[str] = mapped_column(default="PLACED", index=True)
    total: Mapped[float]
    items: Mapped[list] = mapped_column(JSON)
    drop_lat: Mapped[float]
    drop_lng: Mapped[float]
    idem_key: Mapped[str]
    body_hash: Mapped[str]
    paid: Mapped[bool] = mapped_column(default=False)
    prep_minutes: Mapped[int] = mapped_column(default=15)
    created_at: Mapped[datetime] = mapped_column(default=now)
    accepted_at: Mapped[datetime | None]
    ready_at: Mapped[datetime | None]
    assigned_at: Mapped[datetime | None]
    picked_up_at: Mapped[datetime | None]
    delivered_at: Mapped[datetime | None]


class Offer(Base):
    __tablename__ = "tl_offers"
    __table_args__ = (
        Index("uq_one_pending_offer", "order_id", unique=True, postgresql_where=text("status = 'PENDING'")),
        Index("ix_offer_rider", "rider_id", "status"),
    )
    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    order_id: Mapped[str] = mapped_column(ForeignKey("tl_orders.id"), index=True)
    rider_id: Mapped[str] = mapped_column(ForeignKey("tl_users.id"))
    status: Mapped[str] = mapped_column(default="PENDING")
    expires_at: Mapped[datetime]


class PaymentEvent(Base):
    __tablename__ = "tl_payment_events"
    id: Mapped[str] = mapped_column(primary_key=True)
    order_id: Mapped[str]
    received_at: Mapped[datetime] = mapped_column(default=now)
