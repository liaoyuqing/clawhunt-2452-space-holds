"""quote.approved subscriber: pre-hold on approval, skip + notify when taken, replay safe."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from tests.seed import target_schema

s = target_schema()  # DB_SCHEMA, read once the fixtures have exported it
URL = "/api/sales/space-holds"
EVENT_URL = "/api/sales/space-holds/events/quote-approved"


def _event(fx, *, valid_until, unit=None, workstations=None, event_id=None, advisor=None, lead=None):
    return {
        "event_id": str(event_id or uuid.uuid4()),
        "event_type": "quote.approved",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "data": {
            "quote_id": str(fx.quote_id),
            "unit_id": str(unit or fx.unit),
            "lead_id": str(lead or fx.lead),
            "advisor_id": str(advisor or fx.advisor),
            "valid_until": valid_until.isoformat(),
            "workstation_ids": [str(w) for w in (workstations or [fx.workstations[0]])],
        },
    }


def test_quote_approved_creates_a_hold_until_valid_until(client, headers, fx):
    valid_until = (datetime.now(timezone.utc) + timedelta(days=5)).replace(microsecond=0)
    r = client.post(EVENT_URL, headers=headers(), json=_event(fx, valid_until=valid_until))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "created"
    assert body["hold_id"] is not None
    listed = client.get(f"{URL}?mine=true", headers=headers()).json()
    hold = [h for h in listed["items"] if h["id"] == body["hold_id"]][0]
    assert datetime.fromisoformat(hold["expires_at"]) == valid_until
    assert hold["source"] == "quote_approved"


def test_taken_space_is_skipped_and_the_owner_is_notified(client, headers, fx):
    first = client.post(URL, headers=headers(), json={
        "lead_id": str(fx.lead), "unit_id": str(fx.unit),
        "workstation_ids": [str(fx.workstations[0])], "hold_days": 5})
    assert first.status_code == 201
    valid_until = datetime.now(timezone.utc) + timedelta(days=5)
    r = client.post(EVENT_URL, headers=headers(fx.colleague, "advisor"),
                    json=_event(fx, valid_until=valid_until, advisor=fx.colleague, lead=fx.colleague_lead))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "skipped"
    assert body["hold_id"] is None
    assert body["notification_template"] == "space_hold.selected_space_taken"
    assert body["notified_user_id"] == str(fx.colleague)
    assert body["reason"] == "space_already_held"


def test_replayed_event_does_not_create_a_second_hold(client, headers, fx):
    event = _event(fx, valid_until=datetime.now(timezone.utc) + timedelta(days=3))
    a = client.post(EVENT_URL, headers=headers(), json=event)
    b = client.post(EVENT_URL, headers=headers(), json=event)
    assert a.json()["status"] == "created"
    assert b.json()["status"] == "replayed"
    assert b.json()["duplicate"] is True
    assert b.json()["hold_id"] == a.json()["hold_id"]
    listed = client.get(f"{URL}?mine=true", headers=headers()).json()
    assert listed["total"] == 1


def test_expired_quote_window_notifies_instead_of_holding(client, headers, fx):
    r = client.post(EVENT_URL, headers=headers(),
                    json=_event(fx, valid_until=datetime.now(timezone.utc) - timedelta(hours=1)))
    assert r.status_code == 200
    assert r.json()["status"] == "skipped"
    assert r.json()["reason"] == "expired_quote_window"


def test_other_event_types_are_rejected(client, headers, fx):
    event = _event(fx, valid_until=datetime.now(timezone.utc) + timedelta(days=3))
    event["event_type"] = "quote.rejected"
    r = client.post(EVENT_URL, headers=headers(), json=event)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "UNSUPPORTED_EVENT"