"""space holds: base tables, slots, outbox and idempotency

Revision ID: 0001_space_holds
Revises:
Create Date: 2026-12-10
"""
import os
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_space_holds"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = os.environ.get("DB_SCHEMA", "public")
UUID = postgresql.UUID(as_uuid=True)
NOW = sa.text("now()")
ORIGIN_MARK = (
    "raise exception 'SH_CONFLICT: slot % already has an active hold', new.unit_part_id "
    "using errcode = '23505', constraint = 'uq_space_hold_parts_active'"
)


def upgrade() -> None:
    # ---- integration stubs owned by neighbouring work orders (lead, unit, quote, message) ----
    op.execute(f'''
        create table if not exists "{SCHEMA}".lead_stub (
            id uuid primary key,
            org_id uuid not null,
            owner_id uuid not null,
            lead_no varchar(32) not null,
            deleted_at timestamptz
        )''')
    op.execute(f'''
        create table if not exists "{SCHEMA}".space_unit_stub (
            id uuid primary key,
            org_id uuid not null,
            site_id uuid not null,
            unit_no varchar(32) not null,
            kind varchar(16) not null check (kind in ('workstation','office')),
            deleted_at timestamptz
        )''')
    op.execute(f'''
        create table if not exists "{SCHEMA}".workstation_stub (
            id uuid primary key,
            unit_id uuid not null,
            site_id uuid not null,
            code varchar(32) not null,
            deleted_at timestamptz
        )''')
    op.execute(f'''
        create table if not exists "{SCHEMA}".quote_stub (
            id uuid primary key,
            lead_id uuid not null,
            unit_id uuid not null,
            status varchar(16) not null,
            start_date date,
            valid_until timestamptz not null,
            created_at timestamptz not null default now(),
            deleted_at timestamptz
        )''')

    # ---- owned tables ----
    op.create_table(
        "space_units",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("site_id", UUID, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("created_by", UUID, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        schema=SCHEMA,
    )
    op.create_table(
        "space_holds",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("site_id", UUID, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("created_by", UUID, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("lead_id", UUID, nullable=False),
        sa.Column("advisor_id", UUID, nullable=False),
        sa.Column("unit_id", UUID, sa.ForeignKey(f"{SCHEMA}.space_units.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("unit_part_id", UUID, nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        # no server default on either column: a row that skipped the service would otherwise look
        # like a live one-day hold.
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("hold_days", sa.Integer(), nullable=False),
        sa.Column("extension_days", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("extended_at", sa.DateTime(timezone=True)),
        sa.Column("extended_by", UUID),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("source", sa.String(16), nullable=False, server_default="manual"),
        sa.Column("source_ref", UUID),
        sa.Column("released_at", sa.DateTime(timezone=True)),
        sa.Column("release_reason", sa.Text()),
        sa.Column("lock_version", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint("kind in ('workstation','office')", name="ck_space_holds_kind"),
        sa.CheckConstraint("status in ('active','released','expired','converted')", name="ck_space_holds_status"),
        sa.CheckConstraint("hold_days between 1 and 7", name="ck_space_holds_days"),
        sa.CheckConstraint("extension_days between 0 and 7", name="ck_space_holds_ext"),
        sa.CheckConstraint("expires_at > start_at", name="ck_space_holds_window"),
        schema=SCHEMA,
    )
    op.create_index("ix_space_holds_advisor_status", "space_holds", ["advisor_id", "status"], schema=SCHEMA)
    op.create_index("ix_space_holds_status_expires", "space_holds", ["status", "expires_at"], schema=SCHEMA)
    op.create_index("ix_space_holds_lead", "space_holds", ["lead_id"], schema=SCHEMA)

    op.create_table(
        "space_leases",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("site_id", UUID, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("created_by", UUID, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("lead_id", UUID, nullable=False),
        sa.Column("unit_id", UUID, sa.ForeignKey(f"{SCHEMA}.space_units.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("unit_part_id", UUID, nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.CheckConstraint("status in ('active','terminated')", name="ck_space_leases_status"),
        sa.CheckConstraint("end_date > start_date", name="ck_space_leases_window"),
        schema=SCHEMA,
    )
    op.create_index("ix_space_leases_slot_dates", "space_leases",
                    ["unit_id", "unit_part_id", "start_date", "end_date"], schema=SCHEMA)

    op.create_table(
        "quotes",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("site_id", UUID, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("created_by", UUID, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("quote_no", sa.String(32), nullable=False),
        sa.Column("lead_id", UUID, nullable=False),
        sa.Column("advisor_id", UUID, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("items", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.UniqueConstraint("quote_no", name="uq_quotes_no"),
        schema=SCHEMA,
    )

    op.create_table(
        "idempotency_keys",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("key", sa.String(128), nullable=False),
        sa.Column("scope", sa.String(64), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("response", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("org_id", "key", "scope", name="uq_idempotency_org_key"),
        schema=SCHEMA,
    )

    op.create_table(
        "inbox_events",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("event_id", UUID, nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("handler_status", sa.String(16), nullable=False),
        sa.Column("handler_result", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("org_id", "event_id", name="uq_inbox_events_event"),
        schema=SCHEMA,
    )
    op.create_index("ix_inbox_events_type", "inbox_events", ["event_type", "created_at"], schema=SCHEMA)

    op.create_table(
        "notifications",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("to_user_id", UUID, nullable=False),
        sa.Column("template", sa.String(64), nullable=False),
        sa.Column("title", sa.String(128), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("ref_type", sa.String(32), nullable=False),
        sa.Column("ref_id", UUID),
        sa.Column("payload", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        schema=SCHEMA,
    )
    op.create_index("ix_notifications_to", "notifications", ["to_user_id", "created_at"], schema=SCHEMA)

    # slot occupation: one row per workstation (or one row for a whole office)
    op.create_table(
        "space_hold_parts",
        sa.Column("hold_id", UUID, sa.ForeignKey(f"{SCHEMA}.space_holds.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("unit_part_id", UUID, primary_key=True),
        sa.Column("source", sa.String(16), nullable=False, server_default="manual"),
        schema=SCHEMA,
    )
    op.execute(f'create index ix_space_hold_parts_part on "{SCHEMA}".space_hold_parts (unit_part_id)')

    # ---- AC1 guard #1: partial unique index on the live slot (database backstop) ----
    op.execute(f'''
        create unique index uq_space_holds_active_slot
        on "{SCHEMA}".space_holds (unit_id, unit_part_id)
        where status = 'active' and deleted_at is null''')

    # ---- AC1 guard #2: the same rule across the slot fan-out, enforced in the database ----
    op.execute(f'''
        create function "{SCHEMA}".space_hold_parts_guard() returns trigger
        language plpgsql as $$
        begin
            if exists (
                select 1 from "{SCHEMA}".space_hold_parts p
                join "{SCHEMA}".space_holds h on h.id = p.hold_id
                where p.unit_part_id = new.unit_part_id and h.status = 'active' and h.deleted_at is null
            ) then
                {ORIGIN_MARK};
            end if;
            return new;
        end $$''')
    op.execute(f'''
        create trigger trg_space_hold_parts_guard before insert on "{SCHEMA}".space_hold_parts
        for each row execute function "{SCHEMA}".space_hold_parts_guard()''')


def downgrade() -> None:
    op.execute(f'drop trigger if exists trg_space_hold_parts_guard on "{SCHEMA}".space_hold_parts')
    op.execute(f'drop function if exists "{SCHEMA}".space_hold_parts_guard()')
    op.execute(f'drop index if exists "{SCHEMA}".uq_space_holds_active_slot')
    for table in ("space_hold_parts", "notifications", "inbox_events", "idempotency_keys", "quotes",
                  "space_leases", "space_holds", "space_units"):
        op.drop_table(table, schema=SCHEMA)
