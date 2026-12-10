"""Lead ownership check (integration point with the CRM work order).

The lead aggregate lives in the CRM service, so this build ships a stub table
behind the production contract: a lead is visible only to the advisor that owns
it; a missing or soft deleted lead is a 422, somebody else's lead is a 403.
"""
from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..errors import AppError

SQL_OWNER = "select owner_id, deleted_at from lead_stub where id = :l"


def assert_lead_owned(db: Session, advisor_id, lead_id) -> None:
    row = db.execute(text(SQL_OWNER), {"l": lead_id}).first()
    if row is None or row[1] is not None:
        raise AppError(422, "LEAD_NOT_FOUND", "lead does not exist", {"lead_id": str(lead_id)})
    if str(row[0]) != str(advisor_id):
        raise AppError(403, "LEAD_NOT_OWNED", "lead belongs to another advisor",
                       {"lead_id": str(lead_id)})
