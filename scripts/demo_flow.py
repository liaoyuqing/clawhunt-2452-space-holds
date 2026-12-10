"""End-to-end demo against a running instance.

Usage:
    SPACE_HOLD_BASE_URL=http://127.0.0.1:8000 python scripts/demo_flow.py

Walks the whole order once: create -> conflict -> quota -> release -> extend (twice)
-> quote.approved (created + skip) -> expiry with a frozen clock. Every step prints
the status code and the key fields so the output can be pasted into evidence.
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

import httpx

BASE = os.environ.get("SPACE_HOLD_BASE_URL", "http://127.0.0.1:8000")
DAYS = int(os.environ.get("SPACE_HOLD_DEMO_DAYS", "1"))
ORG = "3f0c1a52-0000-4000-8000-000000002452"
SITE = "3f0c1a52-0000-4000-8000-00000000a001"


def show(step: str, r: httpx.Response, *keys: str, expect=None) -> dict:
    body = r.json() if r.content else {}
    picked = {k: body.get(k) for k in keys} if keys else body
    print(f"{step:<34} {r.status_code}  {json.dumps(picked, ensure_ascii=False, default=str)[:220]}")
    if expect is not None and r.status_code == expect[0]:
        return body
    if r.status_code >= 400:
        raise SystemExit(f"{step} failed with {r.status_code}: {r.text[:500]}")
    return body


class Aged:
    """Demo aid: moves one hold's expires_at behind start_at so the sweep finds it due."""

    def __init__(self) -> None:
        self.dsn = os.environ.get("SPACE_HOLD_DATABASE_URL")

    def explicitly(self, hold_id: str) -> None:
        if not self.dsn:
            print("aged hold (skipped: SPACE_HOLD_DATABASE_URL not set)")
            return
        from sqlalchemy import create_engine, text
        engine = create_engine(self.dsn, connect_args={
            "options": f"-c search_path={os.environ.get('SPACE_HOLD_DB_SCHEMA', 'public')},public"})
        with engine.begin() as cn:
            cn.execute(text("update space_holds set expires_at = start_at + interval '1 second'"
                            " where id = :h"), {"h": hold_id})
        print(f"aged hold {hold_id}")


def main() -> int:
    advisor = str(uuid.uuid4())
    supervisor = str(uuid.uuid4())
    lead = str(uuid.uuid4())
    unit = str(uuid.uuid4())
    ws = [str(uuid.uuid4()) for _ in range(6)]
    h = {"X-User-Id": advisor, "X-User-Role": "advisor"}
    sup = {"X-User-Id": supervisor, "X-User-Role": "supervisor"}

    with httpx.Client(base_url=BASE, timeout=30) as c:
        print(show("healthz", c.get("/healthz")))
        print(show("seed fixtures", c.post("/api/sales/_demo/seed", json={
            "org_id": ORG, "site_id": SITE, "advisor_id": advisor, "lead_id": lead,
            "unit_id": unit, "workstation_ids": ws}), "lead_id", "unit_id"))

        # Fills use 1 day: shorter than the 3-day first hold, so no window overlaps and the only
        # rule left for the sixth request to trip is the 5-active quota.
        # a second batch of workstations on the same area: same unit row, extra slots
        ws2 = [str(uuid.uuid4()) for _ in range(4)]
        print(show("seed second batch", c.post("/api/sales/_demo/seed", json={
            "org_id": ORG, "site_id": SITE, "advisor_id": advisor, "lead_id": lead,
            "unit_id": unit, "workstation_ids": ws2}), "unit_id"))
        create = {"lead_id": lead, "unit_id": unit, "workstation_ids": ws[:2], "hold_days": 3}
        first = show("create hold", c.post("/api/sales/space-holds", headers=h, json=create), "id", "status", "expires_at")
        show("same slot again", c.post("/api/sales/space-holds", headers=h,
                                       json={**create, "workstation_ids": [ws[1]]}), "error", expect=(409,))
        # ws[2..5] stay free, so fills #2-#5 differ from the first hold both in slot and in quota use
        for i in range(2, 6):
            # a fresh slot per fill: overlapping windows on a shared slot would be a conflict, not quota
            show(f"quota fill #{i}", c.post("/api/sales/space-holds", headers=h,
                                            json={**create, "workstation_ids": [ws[i]], "hold_days": 1}),
                 "id", "status")
        # fresh slots on a second unit: the only reason left to say no is the 5-active quota
        show("sixth hold (free slot) -> quota", c.post("/api/sales/space-holds", headers=h,
                                                       json={**create, "workstation_ids": [ws2[2]],
                                                             "hold_days": 1}),
             "error", expect=(422,))
        # two live holds come back: one keeps its slot and will be released later, one is re-made
        show("release", c.post(f"/api/sales/space-holds/{first['id']}/release", headers=h,
                               json={"reason": "客户改期"}), "hold", "status")
        hold3 = [h_ for h_ in c.get("/api/sales/space-holds?mine=true&status=active",
                                    headers=h).json()["items"] if str(ws[2]) in h_["workstation_ids"]][0]["id"]
        hold2 = show("create again", c.post("/api/sales/space-holds", headers=h,
                                             json={**create, "workstation_ids": [ws2[3]], "hold_days": 1}), "id")
        show("extend #1", c.post(f"/api/sales/space-holds/{hold2['id']}/extend", headers=sup,
                                 json={"extend_days": 3}), "hold")
        show("extend #2 -> 422", c.post(f"/api/sales/space-holds/{hold2['id']}/extend", headers=sup,
                                        json={"extend_days": 3}), "error", expect=(422,))
        valid_until = datetime.now(timezone.utc) + timedelta(days=3)
        offset = int(os.environ.get("SPACE_HOLD_DEMO_VALID_HOURS", "0"))
        event = {
            "event_id": str(uuid.uuid4()), "event_type": "quote.approved",
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "data": {"quote_id": str(uuid.uuid4()), "unit_id": unit, "lead_id": lead,
                     "advisor_id": advisor,
                     "valid_until": (valid_until + timedelta(hours=offset)).isoformat(),
                     "workstation_ids": ws[1:]},
        }
        show("quote.approved on a taken slot", c.post("/api/sales/space-holds/events/quote-approved",
                                                      headers=h, json=event), "status", "reason",
             "notification_template")
        show("quote.approved replay", c.post("/api/sales/space-holds/events/quote-approved",
                                             headers=h, json=event), "status", "duplicate")
        # quote.approved on an untouched workstation: a reservation appears, ending at the quote's
        # valid_until rather than a whole-day span
        show("quote.approved on a free slot", c.post("/api/sales/space-holds/events/quote-approved",
                                                     headers=h, json={
            **event, "event_id": str(uuid.uuid4()), "event_type": "quote.approved",
            "data": {**event["data"], "quote_id": str(uuid.uuid4()),
                     "valid_until": (valid_until + timedelta(hours=offset + 1)).isoformat(),
                     "workstation_ids": [ws2[1]]}}), "status", "reason", "hold_id",
             "notification_template")
        # nothing is due yet: the sweep reports zero instead of touching live holds
        show("expiry tick (nothing due)", c.post("/api/sales/jobs/space-hold-expiry", headers=sup,
                                                 json={"limit": 50}), "ran_at", "scanned", "expired")
        # pull one hold's deadline into the past so the sweep has something genuinely due
        Aged().explicitly(hold2["id"])
        show("expiry tick (one hold due)", c.post("/api/sales/jobs/space-hold-expiry", headers=sup,
                                                  json={"limit": 50}), "ran_at", "scanned", "expired")
        # the expired hold was the 5th: its slot and its quota both came back, but the advisor still
        # has five live holds, so the cap (not the slot) refuses this one
        show("quota still full after expiry", c.post("/api/sales/space-holds", headers=h,
                                                     json={**create, "workstation_ids": [ws2[0]],
                                                           "hold_days": 1}), "error", expect=(422,))
        # releasing any live hold gives back one quota point and one slot, both reusable at once
        live = c.get("/api/sales/space-holds?mine=true&status=active", headers=h).json()
        print(f"{'active after expiry':<34} {live['total']}")
        show("release a live hold", c.post(f"/api/sales/space-holds/{hold3}/release", headers=h,
                                           json={"reason": "客户改期，转租他处"}), "hold")
        show("reuse the freed slot", c.post("/api/sales/space-holds", headers=h,
                                            json={**create, "workstation_ids": [ws[2]], "hold_days": 1}),
             "id", "status")
    return 0


if __name__ == "__main__":
    sys.exit(main())
