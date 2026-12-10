"""Idempotency store for POST /api/sales/space-holds."""
from __future__ import annotations

import json
import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

SQL_LOOKUP = ("select status_code, response from idempotency_keys"
              " where org_id = :org and key = :key and scope = :scope")
SQL_STORE = ("insert into idempotency_keys(id, org_id, key, scope, request_hash, status_code, response)"
             " values (:id, :org, :key, :scope, :hash, :code, cast(:body as jsonb))")


def lookup(db: Session, org_id, key: str, scope: str):
    row = db.execute(text(SQL_LOOKUP), {"org": org_id, "key": key, "scope": scope}).first()
    if row is None:
        return None
    body = row[1]
    return int(row[0]), body


def store(db: Session, org_id, key: str, scope: str, status_code: int, payload) -> None:
    body = json.dumps(payload, default=str)
    db.execute(text(SQL_STORE), {
        "id": uuid.uuid4(), "org": org_id, "key": key, "scope": scope,
        "hash": str(uuid.uuid5(uuid.NAMESPACE_URL, body)), "code": status_code, "body": body,
    })
