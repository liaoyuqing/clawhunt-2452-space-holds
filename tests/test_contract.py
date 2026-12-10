"""Container-level contract checks: OpenAPI, migration round trip, scheduler, notifications."""
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from tests.seed import target_schema

S = target_schema()  # read when the case imports it; fixtures export DB_SCHEMA first


def _create(client, headers, fx, ws=None, **over):
    payload = {"lead_id": str(fx.lead), "unit_id": str(fx.unit),
               "workstation_ids": [str(w) for w in (ws or [fx.workstations[0]])], "hold_days": 3}
    payload.update(over)
    return client.post("/api/sales/space-holds", json=payload,
                       headers=headers(fx.advisor, "advisor"))


def test_openapi_documents_the_whole_surface(engine, fx):
    from app.main import create_app

    spec = create_app().openapi()
    paths = spec["paths"]
    for path in ("/api/sales/space-holds", "/api/sales/space-holds/{hold_id}/release",
                 "/api/sales/space-holds/{hold_id}/extend", "/api/sales/space-holds/{hold_id}/convert",
                 "/api/sales/space-holds/events/quote-approved", "/api/sales/jobs/space-hold-expiry"):
        assert path in paths, path
    create = paths["/api/sales/space-holds"]["post"]
    codes = set(create["responses"])
    assert {"201", "401", "403", "409", "422"}.issubset(codes), codes
    schema = spec["components"]["schemas"]["HoldCreate"]
    assert set(schema["required"]) == {"lead_id", "unit_id", "hold_days"}
    days = schema["properties"]["hold_days"]
    assert days["minimum"] == 1 and days["maximum"] == 7
    ext = spec["components"]["schemas"]["HoldExtend"]["properties"]["extend_days"]
    assert ext["minimum"] == 1 and ext["maximum"] == 7


def test_a_committed_openapi_file_matches_the_app(engine, fx):
    from app.main import create_app

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "openapi", "openapi.json"), encoding="utf-8") as fh:
        committed = json.load(fh)
    assert sorted(committed["paths"]) == sorted(create_app().openapi()["paths"])


def test_migration_round_trips_on_a_scratch_schema(database_url, engine):
    """upgrade head -> (again) -> downgrade base on a throwaway schema next to DB_SCHEMA."""
    from alembic import command
    from alembic.config import Config

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    scratch = f"{S}_mig"
    with engine.begin() as conn:
        conn.execute(text(f"drop schema if exists {scratch} cascade"))
        conn.execute(text(f"create schema {scratch}"))
    previous = os.environ.get("DB_SCHEMA")
    os.environ["DB_SCHEMA"] = scratch
    try:
        cfg = Config(os.path.join(root, "alembic.ini"))
        cfg.attributes["configure_logger"] = False
        command.upgrade(cfg, "head")          # runs inside the scratch schema
        command.upgrade(cfg, "head")          # second run is a no-op
        with engine.begin() as conn:
            tables = {r[0] for r in conn.execute(text(
                "select table_name from information_schema.tables where table_schema = :s"),
                {"s": scratch})}
        assert {"space_holds", "space_hold_parts", "space_leases", "notifications"}.issubset(tables)
        assert "alembic_version" in tables
        command.downgrade(cfg, "base")
        with engine.begin() as conn:
            left = {r[0] for r in conn.execute(text(
                "select table_name from information_schema.tables where table_schema = :s"),
                {"s": scratch})}
        assert "space_holds" not in left and "space_hold_parts" not in left, left
    finally:
        if previous is None:
            os.environ.pop("DB_SCHEMA", None)
        else:
            os.environ["DB_SCHEMA"] = previous
        with engine.begin() as conn:
            conn.execute(text(f"drop schema if exists {scratch} cascade"))


def test_scheduler_arms_the_same_job_every_ten_minutes(engine, fx):
    from app import scheduler

    sch = scheduler.build_scheduler()
    job = sch.get_job("space-hold-expiry")
    assert job is not None
    trigger = job.trigger
    assert str(trigger.interval) == "0:10:00", trigger
    assert job.max_instances == 1 and job.coalesce is True
    # the job body is the very function the HTTP entry point calls
    assert job.func is scheduler.run_once
    assert scheduler.INTERVAL_MINUTES == 10


def test_every_hold_event_leaves_exactly_one_notification(client, headers, fx, engine):
    created = _create(client, headers, fx)
    assert created.status_code == 201, created.text
    hold_id = created.json()["id"]
    released = client.post(f"/api/sales/space-holds/{hold_id}/release",
                           json={"reason": "客户改期"}, headers=headers(fx.advisor, "advisor"))
    assert released.status_code == 200, released.text
    second = _create(client, headers, fx, ws=[fx.workstations[1]]).json()["id"]
    converted = client.post(f"/api/sales/space-holds/{second}/convert", json={"contract_ref": f"C-{uuid.uuid4().hex[:8]}"},
                            headers=headers(fx.advisor, "advisor"))
    assert converted.status_code == 200, converted.text

    with engine.begin() as conn:
        rows = conn.execute(text(
            f"select template, to_user_id from {S}.notifications where ref_id in (:a, :b) order by created_at"),
            {"a": hold_id, "b": second}).all()
    templates = [r[0] for r in rows]
    assert templates == ["space_hold.created", "space_hold.released", "space_hold.created",
                         "space_hold.converted"], templates
    assert all(str(r[1]) == str(fx.advisor) for r in rows)


def test_expiry_holds_write_one_notification_per_expired_hold(client, headers, fx, engine):
    hold = _create(client, headers, fx, ws=[fx.workstations[2]]).json()
    with engine.begin() as conn:
        # back-date the live hold so the due query sees it as overdue by the time the job runs
        conn.execute(text(f"update {S}.space_holds"
                          f" set start_at = now() - interval '2 days',"
                          f" expires_at = now() - interval '1 second' where id = :h"), {"h": hold["id"]})
    run = client.post("/api/sales/jobs/space-hold-expiry", json={"limit": 100},
                      headers=headers(fx.supervisor, "supervisor"))
    assert run.status_code == 200, run.text
    assert run.json()["expired"] == 1
    with engine.begin() as conn:
        rows = conn.execute(text(
            f"select template, to_user_id, ref_id from {S}.notifications"
            f" where template = 'space_hold.expired'")).all()
    assert len(rows) == 1 and str(rows[0][2]) == hold["id"] and str(rows[0][1]) == str(fx.advisor)