"""Acceptance cases AC1..AC4, each one run for real.

AC1  two concurrent creates on the same workstation: exactly one 201, one 409
AC2  the sixth active hold of one advisor is 422 SPACE_HOLD_LIMIT
AC3  the second extension of one hold is 422 (supervisor, within 1..7 days)
AC4  with a frozen clock the expiry task turns the overdue hold into expired + notification
"""
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from tests.seed import target_schema

s = target_schema()  # DB_SCHEMA, read once the fixtures have exported it
URL = "/api/sales/space-holds"


def _payload(fx, *, workstation, lead=None, days=2, unit=None):
    return {"lead_id": str(lead or fx.lead), "unit_id": str(unit or fx.unit),
            "workstation_ids": [str(workstation)], "hold_days": days}


def test_ac1_concurrent_creates_on_one_workstation_leave_exactly_one_winner(client, headers, fx, engine):
    """Two advisors race for the same workstation; the database decides the winner."""
    target = fx.workstations[0]
    body_a = _payload(fx, workstation=target)
    body_b = _payload(fx, workstation=target, lead=fx.colleague_lead)
    barrier = threading.Barrier(2)
    results: list = []

    def run(body, user):
        barrier.wait()
        results.append(client.post(URL, headers=headers(user, "advisor"), json=body))

    threads = [threading.Thread(target=run, args=(body_a, fx.advisor)),
               threading.Thread(target=run, args=(body_b, fx.colleague))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    codes = sorted(r.status_code for r in results)
    assert len(results) == 2
    assert codes == [201, 409], [(r.status_code, r.text[:200]) for r in results]
    winner = [r for r in results if r.status_code == 201][0].json()
    loser = [r for r in results if r.status_code == 409][0].json()
    assert loser["error"]["code"] == "SPACE_HOLD_CONFLICT"
    with engine.begin() as c:
        live = c.execute(text(f"select count(*) from \"{s}\".space_holds h join \"{s}\".space_hold_parts p"
                              f" on p.hold_id = h.id where p.unit_part_id = :w and h.status = 'active'"),
                         {"w": target}).scalar_one()
        parts = c.execute(text(f"select count(*) from \"{s}\".space_hold_parts where unit_part_id = :w"),
                          {"w": target}).scalar_one()
    assert live == 1, "the partial unique index must leave exactly one live hold"
    assert parts == 1
    assert str(target) in winner["workstation_ids"]


def test_ac1_index_is_the_last_line_of_defence(engine, fx):
    """Bypassing the service, PostgreSQL itself rejects a second live hold on the slot."""
    from sqlalchemy.exc import IntegrityError

    hold = str(uuid.uuid4())
    with engine.begin() as c:
        c.execute(text(f"insert into \"{s}\".space_holds(id, org_id, site_id, created_by, lead_id, advisor_id,"
                       f" unit_id, unit_part_id, kind, start_at, expires_at, hold_days, extension_days,"
                       f" status, source) values (:i, :o, :si, :cb, :l, :a, :u, :p, 'workstation', now(),"
                       f" now() + interval '2 day', 2, 0, 'active', 'manual')"),
                  {"i": hold, "o": "3f0c1a52-0000-4000-8000-000000002452",
                   "si": "3f0c1a52-0000-4000-8000-00000000a001", "cb": fx.advisor, "l": fx.lead,
                   "a": fx.advisor, "u": fx.unit, "p": fx.workstations[6]})
    with pytest.raises(IntegrityError) as err:
        with engine.begin() as c:
            c.execute(text(f"insert into \"{s}\".space_holds(id, org_id, site_id, created_by, lead_id,"
                           f" advisor_id, unit_id, unit_part_id, kind, start_at, expires_at, hold_days,"
                           f" extension_days, status, source) values (:i, :o, :si, :cb, :l, :a, :u, :p,"
                           f" 'workstation', now(), now() + interval '2 day', 2, 0, 'active', 'manual')"),
                      {"i": str(uuid.uuid4()), "o": "3f0c1a52-0000-4000-8000-000000002452",
                       "si": "3f0c1a52-0000-4000-8000-00000000a001", "cb": fx.colleague,
                       "l": fx.colleague_lead, "a": fx.colleague, "u": fx.unit, "p": fx.workstations[6]})
    assert "uq_space_holds_active_slot" in str(err.value)


def test_ac2_sixth_active_hold_is_422_space_hold_limit(client, headers, fx):
    for ws in fx.workstations[:5]:
        r = client.post(URL, headers=headers(), json=_payload(fx, workstation=ws))
        assert r.status_code == 201, r.text
    sixth = client.post(URL, headers=headers(), json=_payload(fx, workstation=fx.workstations[5]))
    assert sixth.status_code == 422, sixth.text
    err = sixth.json()["error"]
    assert err["code"] == "SPACE_HOLD_LIMIT"
    assert err["details"] == {"limit": 5, "active": 5}
    # releasing one frees a quota slot again
    mine = client.get(f"{URL}?mine=true", headers=headers()).json()
    assert mine["total"] == 5
    released = client.post(f"{URL}/{mine['items'][0]['id']}/release", headers=headers(),
                           json={"reason": "客户取消"})
    assert released.status_code == 200
    seventh = client.post(URL, headers=headers(), json=_payload(fx, workstation=fx.workstations[5]))
    assert seventh.status_code == 201, seventh.text


def test_ac3_second_extension_is_422(client, headers, fx):
    sup = headers(fx.supervisor, "supervisor")
    hold = client.post(URL, headers=headers(), json=_payload(fx, workstation=fx.workstations[0])).json()
    first = client.post(f"{URL}/{hold['id']}/extend", headers=sup, json={"extend_days": 7})
    assert first.status_code == 200, first.text
    assert first.json()["hold"]["extension_days"] == 7
    second = client.post(f"{URL}/{hold['id']}/extend", headers=sup, json={"extend_days": 7})
    assert second.status_code == 422, second.text
    assert second.json()["error"]["code"] == "SPACE_HOLD_EXTEND_ONCE"
    assert second.json()["error"]["details"]["extension_days"] == 7


def test_ac4_expiry_job_expires_with_a_frozen_clock(client, headers, fx, engine, monkeypatch):
    """The created hold expires in N days; the job runs at a frozen instant after that."""
    created = client.post(URL, headers=headers(), json=_payload(fx, workstation=fx.workstations[0], days=2))
    assert created.status_code == 201
    hold = created.json()
    expires_at = datetime.fromisoformat(hold["expires_at"])

    # 1 second before expiry nothing happens
    monkeypatch.setenv("SPACE_HOLD_FROZEN_NOW", (expires_at - timedelta(seconds=1)).isoformat())
    early = client.post("/api/sales/jobs/space-hold-expiry", headers=headers(fx.supervisor, "supervisor"),
                        json={"limit": 100})
    assert early.status_code == 200, early.text
    assert early.json()["expired"] == 0

    # 1 second after expiry the job flips it and notifies the holder
    frozen = expires_at + timedelta(seconds=1)
    monkeypatch.setenv("SPACE_HOLD_FROZEN_NOW", frozen.isoformat())
    run = client.post("/api/sales/jobs/space-hold-expiry", headers=headers(fx.supervisor, "supervisor"),
                      json={"limit": 100})
    assert run.status_code == 200, run.text
    body = run.json()
    assert body["expired"] == 1, body
    assert body["items"][0]["hold_id"] == hold["id"]
    assert body["items"][0]["advisor_id"] == str(fx.advisor)
    ran_at = datetime.fromisoformat(body["ran_at"].replace("Z", "+00:00"))
    assert ran_at == frozen.astimezone(timezone.utc).replace(microsecond=ran_at.microsecond)

    after = client.get(f"{URL}?mine=true", headers=headers()).json()
    assert after["items"][0]["status"] == "expired"
    with engine.begin() as c:
        # the hold also leaves a 'created' notice; the expiry run must leave its own 'expired' one
        notes = c.execute(text(f"select template, to_user_id from \"{s}\".notifications"
                               f" where ref_id = :h order by created_at"), {"h": hold["id"]}).mappings().all()
    templates = [n["template"] for n in notes]
    assert templates == ["space_hold.created", "space_hold.expired"], templates
    note = notes[-1]
    assert note["template"] == "space_hold.expired"
    assert str(note["to_user_id"]) == str(fx.advisor)
    # a second run is a no-op
    again = client.post("/api/sales/jobs/space-hold-expiry", headers=headers(fx.supervisor, "supervisor"),
                        json={"limit": 100})
    assert again.json()["expired"] == 0


def test_ac4_job_requires_a_supervisor(client, headers, fx):
    r = client.post("/api/sales/jobs/space-hold-expiry", headers=headers(), json={})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "FORBIDDEN"


def test_ac4_converted_and_released_holds_are_never_expired(client, headers, fx):
    sup = headers(fx.supervisor, "supervisor")
    a = client.post(URL, headers=headers(), json=_payload(fx, workstation=fx.workstations[0])).json()
    b = client.post(URL, headers=headers(), json=_payload(fx, workstation=fx.workstations[1])).json()
    client.post(f"{URL}/{a['id']}/convert", headers=headers(), json={"contract_ref": "HT-1"})
    client.post(f"{URL}/{b['id']}/release", headers=headers(), json={"reason": "改期"})
    import os
    os.environ["SPACE_HOLD_FROZEN_NOW"] = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    try:
        run = client.post("/api/sales/jobs/space-hold-expiry", headers=sup, json={"limit": 100})
    finally:
        os.environ.pop("SPACE_HOLD_FROZEN_NOW", None)
    assert run.json()["expired"] == 0