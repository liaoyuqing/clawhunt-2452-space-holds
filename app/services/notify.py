"""Notification stub.

The work order lists the notification service as a stub dependency, so this
module renders the real payloads into the notifications table instead of
calling the messaging platform.
"""
from __future__ import annotations

import json
import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

TPL_SELECTED_SPACE_TAKEN = "space_hold.selected_space_taken"
TPL_HOLD_EXPIRED = "space_hold.expired"
TPL_SPACE_HOLD_EXPIRING = "space_hold.expiring_soon"

SQL_INSERT = ("insert into notifications(id, org_id, to_user_id, template, title, body, ref_type,"
              " ref_id, payload) values (:id, :org, :to, :tpl, :title, :body, :ref_type, :ref,"
              " cast(:payload as jsonb)) returning id")


class DbNotifier:
    def __init__(self, db: Session):
        self.db = db

    def send(self, *, org_id, user_id, template: str, title: str, body: str, ref_type: str,
             ref_id=None, payload: dict | None = None) -> uuid.UUID:
        note_id = uuid.uuid4()
        self.db.execute(text(SQL_INSERT), {
            "id": note_id, "org": org_id, "to": user_id, "tpl": template, "title": title,
            "body": body, "ref_type": ref_type, "ref": ref_id, "payload": json.dumps(payload or {}),
        })
        return note_id

    def space_hold_taken(self, *, org_id, user_id, hold_ref) -> uuid.UUID:
        return self.send(
            org_id=org_id, user_id=user_id, template=TPL_SELECTED_SPACE_TAKEN,
            title="所选空间已被预留",
            body="您报价中所选的空间已被其他顾问预留，请更换工位或等待预留释放。",
            ref_type="space_hold", ref_id=hold_ref,
            payload={"reason": "SPACE_HOLD_CONFLICT"},
        )

    def space_hold_expired(self, *, org_id, user_id, hold_id, expires_at) -> uuid.UUID:
        return self.send(
            org_id=org_id, user_id=user_id, template=TPL_HOLD_EXPIRED,
            title="预留已过期",
            body="您名下的空间预留已到期自动释放，请重新发起预留或尽快签约。",
            ref_type="space_hold", ref_id=hold_id,
            payload={"expired_at": expires_at.isoformat()},
        )
