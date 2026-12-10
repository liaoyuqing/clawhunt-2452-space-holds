"""quote.approved subscriber.

Contract (see docs/checks/acceptance.md):
  * one hold per approved quotation, expiring exactly at the quotation valid_until;
  * if somebody else already covers the quoted unit the hold is not created and the
    owner receives the "selected space is already held" notice instead;
  * event ids are the idempotency key (inbox_events), so a redelivery is a no-op.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..clock import utcnow
from ..config import Settings
from ..errors import AppError
from . import holds
from .notify import TPL_SELECTED_SPACE_TAKEN, DbNotifier

SQL_SEEN = "select handler_result from inbox_events where org_id = :org and event_id = :e"
SQL_INSERT_EVENT = ("insert into inbox_events(id, org_id, event_id, event_type, payload, handler_status,"
                    " handler_result) values (:id, :org, :e, :t, cast(:p as jsonb), :s, cast(:r as jsonb))")


def _aware(value) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def handle_quote_approved(db: Session, settings: Settings, *, org_id, site_id, event_id, event_type: str,
                          data: dict) -> dict:
    if event_type != "quote.approved":
        raise AppError(422, "UNSUPPORTED_EVENT", "this subscriber only handles quote.approved",
                       {"event_type": event_type})
    seen = db.execute(text(SQL_SEEN), {"org": org_id, "e": event_id}).first()
    if seen is not None:
        result = dict(seen[0] or {})
        result.update({"event_id": str(event_id), "duplicate": True, "status": "replayed"})
        return result

    quote_id = uuid.UUID(str(data["quote_id"]))
    unit_id = uuid.UUID(str(data["unit_id"]))
    lead_id = uuid.UUID(str(data["lead_id"]))
    advisor_id = uuid.UUID(str(data["advisor_id"]))
    valid_until = _aware(data["valid_until"])
    workstation_ids = [uuid.UUID(str(w)) for w in (data.get("workstation_ids") or [])]

    unit_row = db.execute(text(holds.SQL_UNIT), {"u": unit_id}).mappings().first()
    if unit_row is None:
        raise AppError(422, "UNIT_NOT_FOUND", "the quoted unit does not exist", {"unit_id": str(unit_id)})
    unit_row = dict(unit_row)
    parts, is_office = holds.resolve_parts(db, unit_row, workstation_ids)

    holds.lock_slots(db, [f"{unit_id}:{p}" for p in parts])
    now = utcnow()
    conflicts = holds.find_conflicts(db, unit_id, parts, valid_until.date(), valid_until.date(), now)
    if conflicts or valid_until <= now:
        note_id = DbNotifier(db).space_hold_taken(org_id=org_id, user_id=advisor_id, hold_ref=quote_id)
        result = {
            "event_id": str(event_id), "duplicate": False, "status": "skipped",
            "hold_id": None, "notified_user_id": str(advisor_id),
            "notification_template": TPL_SELECTED_SPACE_TAKEN,
            "notification_id": str(note_id),
            "reason": "expired_quote_window" if valid_until <= now else "space_already_held",
        }
        _remember(db, org_id=org_id, event_id=event_id, event_type=event_type, payload=data,
                  status="skipped", result=result)
        db.commit()
        return result

    hold_id = uuid.uuid4()
    day_span = max(1, (valid_until.date() - now.date()).days) if valid_until > now else 1
    db.execute(text(holds.SQL_INSERT), {
        "id": hold_id, "org": org_id, "site": site_id, "by": advisor_id, "lead": lead_id,
        "adv": advisor_id, "unit": unit_id, "part": parts[0],
        "kind": "office" if is_office else "workstation",
        "start": now, "expire": valid_until, "days": min(day_span, settings.max_hold_days),
        "source": "quote_approved", "ref": quote_id,
    })
    for part in parts:
        db.execute(text(holds.SQL_INSERT_PART), {"h": hold_id, "p": part, "source": "quote_approved"})
    result = {
        "event_id": str(event_id), "duplicate": False, "status": "created",
        "hold_id": str(hold_id), "notified_user_id": None, "notification_template": None,
        "notification_id": None, "reason": None,
    }
    _remember(db, org_id=org_id, event_id=event_id, event_type=event_type, payload=data,
              status="created", result=result)
    db.commit()
    return result


def _remember(db: Session, *, org_id, event_id, event_type: str, payload: dict, status: str,
              result: dict) -> None:
    db.execute(text(SQL_INSERT_EVENT), {
        "id": uuid.uuid4(), "org": org_id, "e": event_id, "t": event_type,
        "p": json.dumps(payload, default=str), "s": status,
        "r": json.dumps(result, default=str),
    })
