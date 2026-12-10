import os
import uuid
from datetime import date, datetime

from sqlalchemy import (
    MetaData,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _schema() -> str | None:
    # Tables live in the work-order schema named by DB_SCHEMA (set from the env).
    value = os.environ.get("DB_SCHEMA")
    return value or None


class Base(DeclarativeBase):
    # Every table is pinned to the work-order schema via __table_args__.
    metadata = MetaData(schema=None)


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _stamp_created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, default=func.now())


class SpaceHold(Base):
    """Occupancy record for one workstation (or one whole office) for one advisor."""

    __tablename__ = "space_holds"
    __table_args__ = (
        CheckConstraint("kind in ('workstation','office')", name="ck_space_holds_kind"),
        CheckConstraint(
            "status in ('active','released','expired','converted')", name="ck_space_holds_status"
        ),
        CheckConstraint("hold_days between 1 and 7", name="ck_space_holds_days"),
        CheckConstraint("extension_days between 0 and 7", name="ck_space_holds_ext"),
        CheckConstraint("expires_at > start_at", name="ck_space_holds_window"),
        Index("ix_space_holds_advisor_status", "advisor_id", "status"),
        Index("ix_space_holds_status_expires", "status", "expires_at"),
        Index("ix_space_holds_lead", "lead_id"),
        # The database-level guard for AC1: at most one live hold per slot.
        Index(
            "uq_space_holds_active_slot",
            "unit_id",
            "unit_part_id",
            postgresql_where=text("status = 'active' AND deleted_at IS NULL"),
            unique=True,
        ),
        {"schema": _schema()},
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = _stamp_created()
    created_by: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    lead_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    advisor_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    # plain uuid on purpose: the FK is created by the alembic migration
    unit_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    # workstation_id for kind=workstation, unit_id itself for kind=office
    unit_part_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    hold_days: Mapped[int] = mapped_column(Integer, nullable=False)
    extension_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    extended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    extended_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), default=None)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    source_ref: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), default=None)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    release_reason: Mapped[str | None] = mapped_column(Text, default=None)
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class SpaceLease(Base):
    """Signed tenancy coverage; a live lease blocks new holds on the same slot."""

    __tablename__ = "space_leases"
    __table_args__ = (
        CheckConstraint("status in ('active','terminated')", name="ck_space_leases_status"),
        CheckConstraint("end_date > start_date", name="ck_space_leases_window"),
        Index("ix_space_leases_slot_dates", "unit_id", "unit_part_id", "start_date", "end_date"),
        {"schema": _schema()},
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = _stamp_created()
    created_by: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    lead_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    unit_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("space_units.id", ondelete="RESTRICT"), nullable=False
    )
    unit_part_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")


class Quote(Base):
    """Mirror of the quote aggregate owned by the quote module (integration point)."""

    __tablename__ = "quotes"
    __table_args__ = (UniqueConstraint("quote_no", name="uq_quotes_no"), {"schema": _schema()})

    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = _stamp_created()
    created_by: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    quote_no: Mapped[str] = mapped_column(String(32), nullable=False)
    lead_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    advisor_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    items: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("org_id", "key", "scope", name="uq_idempotency_org_key"), {"schema": _schema()})

    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    key: Mapped[str] = mapped_column(String(128), nullable=False)
    scope: Mapped[str] = mapped_column(String(64), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    response: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _stamp_created()


class InboxEvent(Base):
    """Consumed-event ledger; the unique key makes event handling idempotent."""

    __tablename__ = "inbox_events"
    __table_args__ = (
        UniqueConstraint("org_id", "event_id", name="uq_inbox_events_event"),
        Index("ix_inbox_events_type", "event_type", "created_at"),
        {"schema": _schema()},
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    event_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    handler_status: Mapped[str] = mapped_column(String(16), nullable=False)
    handler_result: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _stamp_created()


class NotificationRecord(Base):
    """Persisted stand-in for the notification service stub (dependency is a stub)."""

    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_to", "to_user_id", "created_at"), {"schema": _schema()})

    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    to_user_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    template: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    ref_type: Mapped[str] = mapped_column(String(32), nullable=False)
    ref_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), default=None)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _stamp_created()