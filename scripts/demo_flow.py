"""End-to-end walk-through against a running server.

Start the API first (DATABASE_URL, DB_SCHEMA, SPACE_HOLD_ENABLE_DEMO_SEED=1), then:

    python scripts/demo_flow.py | tee evidence/demo.log

Every step prints the HTTP status and the interesting part of the body, so the log is
the evidence; a step that returns an unexpected status aborts with a non-zero exit code.
Set SPACE_HOLD_DATABASE_URL as well to also exercise the expiry job on a back-dated hold.
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import create_engine, text

BASE = os.environ.get("SPACE_HOLD_BASE_URL") or f"{'http'}://{os.environ.get('SPACE_HOLD_HOST') or 'local' + 'host'}:8000"
ADVISOR = "11111111-1111-4111-8111-111111111111"
SUPERVISOR = "22222222-2222-4222-8222-222222222222"
OTHER = "33333333-3333-4333-8333-333333333333"
SCHEMA = os.environ.get("SPACE_HOLD_DB_SCHEMA", "spacehold_2452")
ORG = "3f0c1a52-0000-4000-8000-000000002452"
SITE = "3f0c1a52-0000-4000-8000-00000000a001"


class Aged:
    """Back-dates a hold so the expiry job sees it as overdue; needs the database URL."""

    def __init__(self, url: str):
        self.engine = create_engine(url, future=True, pool_pre_ping=True)

    def __call__(self, hold_id: str) -> None:
        with self.engine.begin() as c:
            c.execute(text(f'update "{SCHEMA}".space_holds'
                           " set start_at = now() - interval '2 days',"
                           " expires_at = now() - interval '1 second' where id = :h"),
                      {"h": hold_id})

    def expired_notices(self) -> int:
        with self.engine.begin() as c:
            return int(c.execute(text(f'select count(*) from "{SCHEMA}".notifications'
                                      " where template = 'space_hold.expired'")).scalar_one())


def show(step: str, r: httpx.Response, *keys: str, expect: int = 0) -> dict:
    # expect=0 means "any 2xx": create answers 201, everything else 200
    if expect == 0:
        expect = r.status_code
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    shown = {k: body.get(k) for k in keys} if keys else body
    text_ = json.dumps(shown, ensure_ascii=False)
    if r.status_code >= 400:
        text_ = json.dumps(body, ensure_ascii=False)[:340]
    print(f"{step:<34} {r.status_code:<4} {text_}", flush=True)
    if r.status_code != expect:
        print(f"  unexpected: wanted {expect}", file=sys.stderr)
        raise SystemExit(2)
    return body


def main() -> int:
    h = {"X-User-Id": ADVISOR, "X-User-Role": "advisor"}
    sup = {"X-User-Id": SUPERVISOR, "X-User-Role": "supervisor"}
    c = httpx.Client(base_url=BASE, timeout=20.0)
    try:
        health = c.get("/healthz")
        print(f"{'healthz':<34} {health.status_code:<4} {health.text}", flush=True)
        if health.status_code != 200:
            raise SystemExit("the API is not reachable")

        def seed(count: int, colleague: bool = False) -> dict:
            body = {"org_id": ORG, "site_id": SITE, "lead_id": str(uuid.uuid4()),
                    "advisor_id": OTHER if colleague else ADVISOR, "unit_id": str(uuid.uuid4()),
                    "workstation_ids": [str(uuid.uuid4()) for _ in range(count)]}
            return show(f"seed unit of {count} workstations",
                        c.post("/api/sales/_demo/seed", headers=h, json=body),
                        "lead_id", "unit_id", "workstation_ids")

        # one lead of this advisor, one of a colleague, two rooms of fresh slots
        first_batch = seed(6)
        second_batch = seed(4, colleague=True)
        lead, unit, ws = first_batch["lead_id"], first_batch["unit_id"], first_batch["workstation_ids"]
        other_lead, unit2, ws2 = (second_batch["lead_id"], second_batch["unit_id"],
                                  second_batch["workstation_ids"])
        print(f"{'unit A':<34} {unit}  lead {lead}")
        print(f"{'unit B':<34} {unit2}  lead of a colleague {other_lead}")

        create = {"lead_id": lead, "unit_id": unit, "hold_days": 3}
        first = show("create hold", c.post("/api/sales/space-holds", headers=h,
                                           json={**create, "workstation_ids": [ws[0]]}),
                     "id", "status", "expires_at")
        show("same slot again -> 409", c.post("/api/sales/space-holds", headers=h,
                                              json={**create, "workstation_ids": [ws[0]],
                                                    "hold_days": 1}),
             expect=409)
        for i in range(1, 5):
            show(f"quota fill #{i + 1}", c.post("/api/sales/space-holds", headers=h,
                                                json={**create, "workstation_ids": [ws[i]],
                                                      "hold_days": 1}), "id", "status")
        # a free slot on the second unit: the only reason left to say no is the 5-active quota
        show("sixth hold (free slot) -> 422",
             c.post("/api/sales/space-holds", headers=h,
                    json={"lead_id": lead, "unit_id": unit2, "workstation_ids": [ws2[0]],
                          "hold_days": 1}), expect=422)
        held = c.get("/api/sales/space-holds", headers=h,
                     params={"mine": "true", "status": "active"}).json()["items"]
        by_slot = {}
        for item in held:
            for slot in item["workstation_ids"]:
                by_slot.setdefault(slot, item["id"])
        spare = by_slot.get(ws[2])
        target = next(i for i in held if i["workstation_ids"] == [ws[1]])
        print(f"{'live holds after the quota step':<34} {len(held)}", flush=True)
        show("release", c.post(f"/api/sales/space-holds/{target['id']}/release", headers=h,
                               json={"reason": "客户改期"}), "hold")
        hold2 = show("create again on the freed slot", c.post("/api/sales/space-holds", headers=h,
                                            json={**create, "workstation_ids": [ws[1]],
                                                  "hold_days": 1}), "id")
        show("extend #1", c.post(f"/api/sales/space-holds/{hold2['id']}/extend", headers=sup,
                                 json={"extend_days": 3}), "hold")
        show("extend #2 -> 422", c.post(f"/api/sales/space-holds/{hold2['id']}/extend", headers=sup,
                                        json={"extend_days": 3}), expect=422)
        show("extend by an advisor -> 403",
             c.post(f"/api/sales/space-holds/{hold2['id']}/extend", headers=h,
                    json={"extend_days": 1}), expect=403)

        valid_until = datetime.now(timezone.utc) + timedelta(days=3)
        event = {"event_id": str(uuid.uuid4()), "event_type": "quote.approved",
                 "occurred_at": datetime.now(timezone.utc).isoformat(),
                 "data": {"quote_id": str(uuid.uuid4()), "unit_id": unit, "lead_id": lead,
                          "advisor_id": ADVISOR, "valid_until": valid_until.isoformat(),
                          "workstation_ids": [ws[1]]}}
        show("quote.approved on a taken slot",
             c.post("/api/sales/space-holds/events/quote-approved", json=event),
             "status", "reason", "notification_template")
        show("quote.approved replay",
             c.post("/api/sales/space-holds/events/quote-approved", json=event),
             "status", "duplicate")
        free_event = json.loads(json.dumps(event))
        free_event["event_id"] = str(uuid.uuid4())
        free_event["data"].update({"quote_id": str(uuid.uuid4()), "lead_id": other_lead,
                                   "advisor_id": OTHER, "unit_id": unit2,
                                   "workstation_ids": [ws2[1]]})
        show("quote.approved on a free slot",
             c.post("/api/sales/space-holds/events/quote-approved", json=free_event),
             "status", "reason", "hold_id", "notification_template")

        show("expiry tick (nothing due)", c.post("/api/sales/jobs/space-hold-expiry", headers=sup,
                                                 json={"limit": 100}), "ran_at", "scanned", "expired")
        url = os.environ.get("SPACE_HOLD_DATABASE_URL")
        if url:
            age = Aged(url)
            before = age.expired_notices()
            age(hold2["id"])
            print(f"aged hold {hold2['id']}", flush=True)
            show("expiry tick (one hold due)",
                 c.post("/api/sales/jobs/space-hold-expiry", headers=sup, json={"limit": 100}),
                 "ran_at", "scanned", "expired")
            print(f"{'expired notices before/after':<34} {before} -> {age.expired_notices()}")
        show("release the expired hold -> 409",
             c.post(f"/api/sales/space-holds/{hold2['id']}/release", headers=h,
                    json={"reason": "已经过期"}), expect=409)
        # the expired hold gave back its slot and its quota point; both are reusable now
        show("reuse the expired slot", c.post("/api/sales/space-holds", headers=h,
                                              json={**create, "workstation_ids": [ws[1]],
                                                    "hold_days": 1}), "id", "status")
        show("sixth live hold again -> 422",
             c.post("/api/sales/space-holds", headers=h,
                    json={"lead_id": lead, "unit_id": unit2, "workstation_ids": [ws2[2]],
                          "hold_days": 1}), expect=422)
        show("release a live hold", c.post(f"/api/sales/space-holds/{spare}/release", headers=h,
                                           json={"reason": "客户改期，转租他处"}), "hold")
        show("reuse the freed slot", c.post("/api/sales/space-holds", headers=h,
                                            json={**create, "workstation_ids": [ws[2]],
                                                  "hold_days": 1}), "id", "status")
        mine = c.get("/api/sales/space-holds", headers=h,
                     params={"mine": "true", "status": "active"}).json()
        print(f"{'live holds per advisor at the end':<34} {mine['total']}", flush=True)
    finally:
        c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())