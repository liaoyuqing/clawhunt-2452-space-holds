"""Deterministic rows for the integration cases."""
import os
import uuid

from sqlalchemy import text

ORG = uuid.UUID("3f0c1a52-0000-4000-8000-000000002452")
SITE = uuid.UUID("3f0c1a52-0000-4000-8000-00000000a001")


def target_schema() -> str:
    """Schema named by DB_SCHEMA, read at call time (the fixtures set it late)."""
    return os.environ.get("DB_SCHEMA") or "spacehold_2452"


def seed(engine, f, schema: str | None = None) -> None:
    s = f'"{schema or target_schema()}"'
    with engine.begin() as c:
        for unit_id, kind, no in ((f.unit, "workstation", "U-01"), (f.office, "office", "O-01")):
            c.execute(text(f"insert into {s}.space_units(id, org_id, site_id, created_by)"
                           f" values (:i, :o, :si, :cb)"),
                      {"i": unit_id, "o": ORG, "si": SITE, "cb": f.supervisor})
            c.execute(text(f"insert into {s}.space_unit_stub(id, org_id, site_id, unit_no, kind)"
                           f" values (:i, :o, :si, :no, :k)"),
                      {"i": unit_id, "o": ORG, "si": SITE, "no": no, "k": kind})
        for ws in f.workstations:
            c.execute(text(f"insert into {s}.workstation_stub(id, unit_id, site_id, code)"
                           f" values (:i, :u, :si, :c)"),
                      {"i": ws, "u": f.unit, "si": SITE, "c": f"W{ws.hex[:4]}"})
        for ws in f.office_workstations:
            c.execute(text(f"insert into {s}.workstation_stub(id, unit_id, site_id, code)"
                           f" values (:i, :u, :si, :c)"),
                      {"i": ws, "u": f.office, "si": SITE, "c": f"O{ws.hex[:4]}"})
        for lead, owner, no in ((f.lead, f.advisor, "L-01"), (f.colleague_lead, f.colleague, "L-02")):
            c.execute(text(f"insert into {s}.lead_stub(id, org_id, owner_id, lead_no)"
                           f" values (:i, :o, :ow, :no)"),
                      {"i": lead, "o": ORG, "ow": owner, "no": no})
