"""Unit and endpoint cases for hold creation, validation and the conflict rules."""
import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import text

from tests.seed import target_schema

s = target_schema()  # DB_SCHEMA, read once the fixtures have exported it
URL = "/api/sales/space-holds"


def create(client, headers, fx, *, unit=None, workstations=None, days=3, lead=None, user=None,
           role="advisor", key=None):
    url = URL if not key else f"{URL}?idempotency_key={key}"
    return client.post(url, headers=headers(user, role), json={
        "lead_id": str(lead or fx.lead),
        "unit_id": str(unit or fx.unit),
        "workstation_ids": [str(w) for w in (workstations if workstations is not None else fx.workstations[:2])],
        "hold_days": days,
    })


def test_unit_slot_lock_keys_are_stable_and_distinct():
    from app.services.holds import slot_lock_id

    a = slot_lock_id("unit:1")
    assert a == slot_lock_id("unit:1")
    assert a != slot_lock_id("unit:2")
    assert 0 <= a < 2 ** 31


def test_quote_start_date_defaults_to_today_without_a_quote(engine, fx):
    from app.services import holds

    from app.db import configure
    from app.config import Settings
    import os
    from sqlalchemy.orm import Session

    configure(Settings(database_url=os.environ["DATABASE_URL"], schema=target_schema()))
    from app.db import engine as app_engine
    from datetime import datetime, timezone

    now = datetime(2026, 5, 4, 9, 30, tzinfo=timezone.utc)
    with Session(app_engine()) as db:
        assert holds.quote_start_date(db, fx.lead, fx.unit, now) == date(2026, 5, 4)


def test_create_returns_201_and_persists_the_slots(client, headers, fx, engine):
    r = create(client, headers, fx)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "active"
    assert body["kind"] == "workstation"
    assert body["advisor_id"] == str(fx.advisor)
    assert sorted(body["workstation_ids"]) == sorted(str(w) for w in fx.workstations[:2])
    assert body["can_extend"] is True
    with engine.begin() as c:
        parts = c.execute(text(f"select unit_part_id from \"{s}\".space_hold_parts where hold_id = :h"),
                          {"h": body["id"]}).scalars().all()
        cols = c.execute(text("select column_name from information_schema.columns"
                              " where table_schema = :s and table_name = 'space_holds'"),
                         {"s": target_schema()}).scalars().all()
    assert len(parts) == 2
    for required in ("id", "org_id", "site_id", "created_at", "created_by", "updated_at", "deleted_at"):
        assert required in cols


@pytest.mark.parametrize("days", [0, 8, -1, 30])
def test_hold_days_outside_1_7_is_422(client, headers, fx, days):
    r = create(client, headers, fx, days=days)
    assert r.status_code == 422
    assert r.json()["detail"][0]["loc"][-1] == "hold_days"


def test_lead_of_somebody_else_is_403(client, headers, fx):
    r = create(client, headers, fx, lead=fx.colleague_lead)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "LEAD_NOT_OWNED"


def test_unknown_lead_is_422(client, headers, fx):
    r = create(client, headers, fx, lead=uuid.uuid4())
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "LEAD_NOT_FOUND"


def test_missing_identity_header_is_401(client, fx):
    r = client.post(URL, json={"lead_id": str(fx.lead), "unit_id": str(fx.unit),
                               "workstation_ids": [str(fx.workstations[0])], "hold_days": 2})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "UNAUTHENTICATED"


def test_workstation_area_requires_workstation_ids(client, headers, fx):
    r = create(client, headers, fx, workstations=[])
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_workstation_from_another_unit_is_422(client, headers, fx):
    r = create(client, headers, fx, workstations=[fx.office_workstations[0]])
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "WORKSTATION_NOT_FOUND"


def test_office_unit_takes_the_whole_room(client, headers, fx):
    r = create(client, headers, fx, unit=fx.office, workstations=[])
    assert r.status_code == 201, r.text
    assert r.json()["kind"] == "office"
    assert r.json()["workstation_ids"] == []
    again = create(client, headers, fx, unit=fx.office, workstations=[], user=fx.colleague,
                   lead=fx.colleague_lead)
    assert again.status_code == 409, again.text
    assert again.json()["error"]["code"] == "SPACE_HOLD_CONFLICT"


def test_office_unit_rejects_workstation_ids(client, headers, fx):
    r = create(client, headers, fx, unit=fx.office, workstations=[fx.office_workstations[0]])
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_conflict_lists_the_offending_workstations(client, headers, fx):
    first = create(client, headers, fx, workstations=fx.workstations[:2])
    assert first.status_code == 201
    r = create(client, headers, fx, workstations=[fx.workstations[1], fx.workstations[2]],
               user=fx.colleague, lead=fx.colleague_lead)
    assert r.status_code == 409, r.text
    err = r.json()["error"]
    assert err["code"] == "SPACE_HOLD_CONFLICT"
    assert err["details"]["conflicting_workstations"] == [str(fx.workstations[1])]
    assert err["details"]["conflicts"][0]["reason"] == "hold"
    assert err["details"]["window"] if "window" in err["details"] else True


def test_live_lease_on_the_quote_start_date_blocks_the_hold(client, headers, fx, engine):
    today = date.today()
    with engine.begin() as c:
        c.execute(text(f"insert into \"{s}\".space_leases(id, org_id, site_id, created_by, lead_id, unit_id,"
                       f" unit_part_id, start_date, end_date, status)"
                       f" values (:i, :o, :si, :cb, :l, :u, :p, :sd, :ed, 'active')"),
                  {"i": uuid.uuid4(), "o": "3f0c1a52-0000-4000-8000-000000002452",
                   "si": "3f0c1a52-0000-4000-8000-00000000a001", "cb": fx.supervisor,
                   "l": fx.colleague_lead, "u": fx.unit, "p": fx.workstations[3],
                   "sd": today, "ed": today + timedelta(days=30)})
    r = create(client, headers, fx, workstations=[fx.workstations[3]])
    assert r.status_code == 409, r.text
    conflict = r.json()["error"]["details"]["conflicts"][0]
    assert conflict["reason"] == "lease"
    assert conflict["workstation_id"] == str(fx.workstations[3])
    free = create(client, headers, fx, workstations=[fx.workstations[4]])
    assert free.status_code == 201


def test_terminated_lease_does_not_block(client, headers, fx, engine):
    today = date.today()
    with engine.begin() as c:
        c.execute(text(f"insert into \"{s}\".space_leases(id, org_id, site_id, created_by, lead_id, unit_id,"
                       f" unit_part_id, start_date, end_date, status)"
                       f" values (:i, :o, :si, :cb, :l, :u, :p, :sd, :ed, 'terminated')"),
                  {"i": uuid.uuid4(), "o": "3f0c1a52-0000-4000-8000-000000002452",
                   "si": "3f0c1a52-0000-4000-8000-00000000a001", "cb": fx.supervisor,
                   "l": fx.colleague_lead, "u": fx.unit, "p": fx.workstations[5],
                   "sd": today, "ed": today + timedelta(days=30)})
    assert create(client, headers, fx, workstations=[fx.workstations[5]]).status_code == 201


def test_released_hold_frees_the_workstation(client, headers, fx):
    first = create(client, headers, fx, workstations=fx.workstations[:1]).json()
    r = client.post(f"{URL}/{first['id']}/release", headers=headers(), json={"reason": "客户改期"})
    assert r.status_code == 200, r.text
    assert r.json()["hold"]["status"] == "released"
    again = create(client, headers, fx, workstations=fx.workstations[:1], user=fx.colleague,
                   lead=fx.colleague_lead)
    assert again.status_code == 201


def test_idempotency_key_replays_the_same_hold(client, headers, fx):
    a = create(client, headers, fx, key="k-1")
    b = create(client, headers, fx, key="k-1")
    assert a.status_code == 201 and b.status_code == 201
    assert a.json()["id"] == b.json()["id"]
    listed = client.get(f"{URL}?mine=true", headers=headers())
    assert listed.json()["total"] == 1