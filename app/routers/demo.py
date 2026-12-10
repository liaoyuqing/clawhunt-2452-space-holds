"""Demo fixtures endpoint (off by default).

Enabled only when SPACE_HOLD_ENABLE_DEMO_SEED=1. It lets scripts/demo_flow.py create
one advisor, one lead, one workstation-area unit and six workstations on a fresh
database without hand-written SQL. Never enable it in front of real data.
"""
from __future__ import annotations

import os
import uuid
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import text

from ..db import DbSession
from ..errors import AppError
from ..schemas import ErrorEnvelope
from .common import ERRORS

demo_router = APIRouter(prefix="/api/sales/_demo", tags=["demo"])

# users may seed one lead once and several units afterwards, so every insert is idempotent
INSERT_UNIT = ("insert into space_unit_stub(id, org_id, site_id, unit_no, kind)"
               " values (:id, :org, :site, :no, 'workstation') on conflict (id) do nothing")
INSERT_CATALOG_UNIT = ("insert into space_units(id, org_id, site_id, created_by)"
                       " values (:id, :org, :site, :by) on conflict (id) do nothing")
INSERT_WS = ("insert into workstation_stub(id, unit_id, site_id, code)"
             " values (:id, :unit, :site, :code) on conflict (id) do nothing")
INSERT_LEAD = ("insert into lead_stub(id, org_id, owner_id, lead_no)"
               " values (:id, :org, :owner, :no) on conflict (id) do nothing")


class DemoSeed(BaseModel):
    org_id: uuid.UUID
    site_id: uuid.UUID
    advisor_id: uuid.UUID
    lead_id: uuid.UUID
    unit_id: uuid.UUID
    workstation_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)


DEMO_ERRORS: dict[int | str, dict[str, Any]] = {
    **ERRORS,
    403: {"model": ErrorEnvelope, "description": "demo seeding is disabled"},
}


@demo_router.post("/seed", response_model=dict, responses=DEMO_ERRORS,
                  summary="Create demo fixtures (guarded by SPACE_HOLD_ENABLE_DEMO_SEED=1)")
def seed(body: DemoSeed, db: DbSession) -> dict:
    if os.environ.get("SPACE_HOLD_ENABLE_DEMO_SEED") != "1":
        raise AppError(403, "DEMO_SEED_DISABLED",
                       "set SPACE_HOLD_ENABLE_DEMO_SEED=1 to use the demo fixtures endpoint", {})
    db.execute(text(INSERT_CATALOG_UNIT), {"id": body.unit_id, "org": body.org_id,
                                           "site": body.site_id, "by": body.advisor_id})
    db.execute(text(INSERT_UNIT), {"id": body.unit_id, "org": body.org_id, "site": body.site_id,
                                   "no": f"DEMO-{str(body.unit_id)[-4:]}"})
    for i, ws in enumerate(body.workstation_ids):
        db.execute(text(INSERT_WS), {"id": ws, "unit": body.unit_id, "site": body.site_id,
                                     "code": f"D{i + 1:02d}"})
    db.execute(text(INSERT_LEAD), {"id": body.lead_id, "org": body.org_id,
                                   "owner": body.advisor_id, "no": f"DEMO-L-{str(body.lead_id)[-4:]}"})
    db.commit()
    return {"unit_id": str(body.unit_id), "lead_id": str(body.lead_id),
            "workstation_ids": [str(w) for w in body.workstation_ids]}
