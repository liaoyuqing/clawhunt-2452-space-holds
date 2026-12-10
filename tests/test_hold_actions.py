"""Release, extend, convert and the caller list."""
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from tests.seed import target_schema

s = target_schema()  # DB_SCHEMA, read once the fixtures have exported it
URL = "/api/sales/space-holds"


def make_hold(client, headers, fx, *, workstations=None, days=2, user=None, lead=None, unit=None):
    r = client.post(URL, headers=headers(user, "advisor"), json={
        "lead_id": str(lead or fx.lead), "unit_id": str(unit or fx.unit),
        "workstation_ids": [str(w) for w in (workstations if workstations is not None else fx.workstations[:1])],
        "hold_days": days})
    assert r.status_code == 201, r.text
    return r.json()


def test_release_needs_a_reason(client, headers, fx):
    hold = make_hold(client, headers, fx)
    whitespace = client.post(f"{URL}/{hold['id']}/release", headers=headers(), json={"reason": "  "})
    assert whitespace.status_code == 422
    assert whitespace.json()["error"]["code"] == "VALIDATION_ERROR"
    # an empty string is stopped earlier by the schema itself
    empty = client.post(f"{URL}/{hold['id']}/release", headers=headers(), json={"reason": ""})
    assert empty.status_code == 422
    missing = client.post(f"{URL}/{hold['id']}/release", headers=headers(), json={})
    assert missing.status_code == 422


def test_only_holder_or_supervisor_can_release(client, headers, fx):
    hold = make_hold(client, headers, fx)
    denied = client.post(f"{URL}/{hold['id']}/release", headers=headers(fx.colleague),
                         json={"reason": "抢单"})
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "FORBIDDEN"
    ok = client.post(f"{URL}/{hold['id']}/release", headers=headers(fx.supervisor, "supervisor"),
                     json={"reason": "主管代为释放"})
    assert ok.status_code == 200
    assert ok.json()["hold"]["status"] == "released"
    assert ok.json()["hold"]["release_reason"] == "主管代为释放"


def test_release_twice_is_409(client, headers, fx):
    hold = make_hold(client, headers, fx)
    assert client.post(f"{URL}/{hold['id']}/release", headers=headers(),
                       json={"reason": "改期"}).status_code == 200
    again = client.post(f"{URL}/{hold['id']}/release", headers=headers(), json={"reason": "改期"})
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "SPACE_HOLD_NOT_ACTIVE"


def test_extend_is_supervisor_only(client, headers, fx):
    hold = make_hold(client, headers, fx)
    denied = client.post(f"{URL}/{hold['id']}/extend", headers=headers(), json={"extend_days": 3})
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "FORBIDDEN"


@pytest.mark.parametrize("days", [0, 8, 30])
def test_extend_days_outside_1_7_is_422(client, headers, fx, days):
    hold = make_hold(client, headers, fx)
    r = client.post(f"{URL}/{hold['id']}/extend", headers=headers(fx.supervisor, "supervisor"),
                    json={"extend_days": days})
    assert r.status_code == 422
    assert r.json()["detail"][0]["loc"][-1] == "extend_days"


def test_extend_moves_expires_at_by_exactly_the_days(client, headers, fx):
    hold = make_hold(client, headers, fx, days=2)
    r = client.post(f"{URL}/{hold['id']}/extend", headers=headers(fx.supervisor, "supervisor"),
                    json={"extend_days": 5})
    assert r.status_code == 200, r.text
    body = r.json()["hold"]
    before = datetime.fromisoformat(hold["expires_at"])
    after = datetime.fromisoformat(body["expires_at"])
    assert after - before == timedelta(days=5)
    assert body["extension_days"] == 5
    assert body["can_extend"] is False


def test_convert_marks_the_hold(client, headers, fx):
    hold = make_hold(client, headers, fx)
    r = client.post(f"{URL}/{hold['id']}/convert", headers=headers(), json={"contract_ref": "HT-2026-001"})
    assert r.status_code == 200
    assert r.json()["hold"]["status"] == "converted"
    assert r.json()["already_converted"] is False
    again = client.post(f"{URL}/{hold['id']}/convert", headers=headers(), json={"contract_ref": "HT-2026-001"})
    assert again.json()["already_converted"] is True


def test_list_returns_only_my_holds(client, headers, fx):
    make_hold(client, headers, fx, workstations=[fx.workstations[0]])
    make_hold(client, headers, fx, workstations=[fx.workstations[1]])
    other = client.post(URL, headers=headers(fx.colleague, "advisor"), json={
        "lead_id": str(fx.colleague_lead), "unit_id": str(fx.unit),
        "workstation_ids": [str(fx.workstations[2])], "hold_days": 1})
    assert other.status_code == 201
    mine = client.get(f"{URL}?mine=true", headers=headers()).json()
    assert mine["total"] == 2
    assert all(item["advisor_id"] == str(fx.advisor) for item in mine["items"])
    assert client.get(f"{URL}?mine=false", headers=headers()).status_code == 422
    filtered = client.get(f"{URL}?mine=true&status=released", headers=headers()).json()
    assert filtered["total"] == 0


def test_unknown_hold_is_404(client, headers, fx):
    r = client.post(f"{URL}/{uuid.uuid4()}/release", headers=headers(), json={"reason": "改期"})
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "SPACE_HOLD_NOT_FOUND"