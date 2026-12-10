# Acceptance checks — order 2452 (space holds)

Every criterion below is checked by a real command. Criterion text is paraphrased on
purpose; the wording of the order is not repeated.

Environment used for the recorded run:

```bash
export DATABASE_URL='postgresql+psycopg://<user>:<password>@<host>:5433/dazi_test16'
export DB_SCHEMA=spacehold_2452      # another name reruns everything
pytest -q
```

Recorded runs: `48 passed in 266.25s` in this checkout (`evidence/pytest.log`), the same
suite in a fresh anonymous clone (`evidence/pytest-clean-clone.log`, 141.36s), and with
`DB_SCHEMA=s2452chk2` on a schema that did not exist before the run
(`evidence/pytest-nondefault-schema.log`, 138.25s). `DB_SCHEMA` reaches the migration,
the fixtures, the seed rows and the assertions alike, so nothing writes into a schema
other than the one the run created.

## AC1 — one of two concurrent requests for the same workstation succeeds

* Criterion: two advisors post a hold for the same workstation at the same time; exactly
  one gets `201`, the other gets a conflict, and the database ends with one live hold.
* Command:
  `pytest -q tests/test_acceptance.py -k ac1`
* How it is provoked: two threads wait on a `threading.Barrier(2)` and then POST to
  `/api/sales/space-holds` with different advisors, the same `unit_id` and the same
  single `workstation_ids` element.
* Expected: sorted status codes `[201, 409]`; the 409 body has
  `error.code == "SPACE_HOLD_CONFLICT"`; `select count(*)` over live holds of that
  workstation is 1 and `space_hold_parts` holds exactly one row for it.
* Second test (`-k index`) skips the service entirely and inserts two live holds with
  raw SQL: PostgreSQL raises `IntegrityError` naming `uq_space_holds_active_slot`.
* Edge values: the same advisor racing itself is also serialised (advisory lock);
  a released or expired hold frees the slot (see `test_released_hold_frees_the_workstation`).
* Failure looks like: `[201, 201]` with two live rows (lock not taken), or
  `[500, ...]` with a `UniqueViolation` escaping as an unhandled error (index not mapped
  back to 409).

## AC2 — an advisor cannot keep more than five live holds

* Criterion: the sixth live hold of the same advisor is refused with a dedicated code.
* Command: `pytest -q tests/test_acceptance.py -k ac2`
* Expected: the first five POSTs are `201`, the sixth is `422` with
  `error.code == "SPACE_HOLD_LIMIT"` and `details == {"limit": 5, "active": 5}`;
  releasing one hold lets a new one through (`201` again).
* Edge values: limit is read from `SPACE_HOLD_LIMIT_PER_ADVISOR` (default 5); holds of a
  teammate do not count; the count is per advisor, not per unit.
* Failure looks like: a sixth `201`, or the quota counted with `status = 'expired'`
  rows still included (then a released hold would never free a slot).

## AC3 — a hold can be extended only once

* Criterion: a supervisor extends a hold; a second extension attempt is refused.
* Command: `pytest -q tests/test_acceptance.py -k ac3`
* Expected: first `POST /{id}/extend {"extend_days": 7}` is `200` with
  `extension_days = 7`, the second is `422` with
  `error.code == "SPACE_HOLD_EXTEND_ONCE"`.
* Edge values: an advisor calling extend gets `403 FORBIDDEN`; `extend_days` outside
  1..7 gets `422` on the schema; extending a released/expired hold gets `409`;
  `expires_at` moves by exactly the requested days
  (`test_extend_moves_expires_at_by_exactly_the_days`).
* Failure looks like: the second call returning `200` with
  `extension_days = 14`, i.e. the `extension_days = 0` guard missing from the UPDATE.

## AC4 — the expiry task turns overdue holds into expired (frozen clock)

* Criterion: after the expiry run, an overdue hold no longer counts as active and the
  holder is notified; a hold that is not overdue stays untouched.
* Command: `pytest -q tests/test_acceptance.py -k ac4`
* How time is frozen: `app/clock.py:utcnow()` reads `SPACE_HOLD_FROZEN_NOW` when it
  is set (the test sets it through `monkeypatch.setenv`), so the run is deterministic.
* Expected: one second **before** `expires_at` the job reports `expired == 0`; one
  second **after** it reports `expired == 1`, returns the hold id and the advisor id,
  `ran_at` equals the frozen instant, the hold reads `status == "expired"` and a row
  exists in `notifications` with template `space_hold.expired` and the holder as
  recipient. A second run reports `expired == 0` (idempotent).
* Edge values: converted and released holds are never expired; the job requires a
  supervisor (`403` otherwise); `limit` caps one tick.
* Failure looks like: `expired == 1` a second before expiry (comparison is `<`
  instead of `<=`, or the clock is not injected), or `expired == 1` but no notification row.

## Contract checks that are not separate ACs

| Check | Command | Expected |
| --- | --- | --- |
| hold days outside 1..7 | `pytest -q tests/test_create_hold.py -k hold_days` | 422 on `hold_days` |
| lead of another advisor | `pytest -q tests/test_create_hold.py -k lead` | 403 `LEAD_NOT_OWNED`, unknown lead 422 `LEAD_NOT_FOUND` |
| whole office vs workstation area | `pytest -q tests/test_create_hold.py -k office` | office takes the room, office + workstation ids 422, area without ids 422 |
| live lease blocks, terminated lease does not | `pytest -q tests/test_create_hold.py -k lease` | 409 with `reason == "lease"`, resp. 201 |
| conflict body lists workstations | `pytest -q tests/test_create_hold.py -k conflict` | `conflicting_workstations` contains only the taken one |
| release rules | `pytest -q tests/test_hold_actions.py -k release` | 422 without reason, 403 for a stranger, 409 twice |
| quote.approved | `pytest -q tests/test_quote_event.py` | hold until `valid_until`, taken slot -> notification, replay -> `duplicate` |
| OpenAPI is generated, not hand-written | `python scripts/dump_openapi.py` | `openapi/openapi.json` covers 8 paths, and the committed copy matches the live app (`pytest -q tests/test_contract.py -k openapi`) |


## Container / harness checks (OpenAPI, migration, scheduler, notifications)

| Check | Command | Expected | Failure looks like |
| --- | --- | --- | --- |
| OpenAPI contract | `pytest -q tests/test_contract.py -k openapi` | spec has the 5 hold paths + the event, convert and expiry-job paths; `POST /api/sales/space-holds` documents `201`, `409`, `422`; `SpaceHoldCreate` requires `lead_id`, `unit_id`, `hold_days` with `minimum: 1`, `maximum: 7` | a path missing after a rename, or a response code dropped from the spec while the route still returns it |
| Migration is repeatable | `alembic upgrade head` twice on an empty schema, then `alembic downgrade base` | second upgrade is a no-op, downgrade drops every table of the order without error | `DuplicateTable` on the second run, or a downgrade that leaves `space_hold_parts` behind |
| Scheduler cadence | `pytest -q tests/test_contract.py -k scheduler` | the background job is registered with `IntervalTrigger(minutes=10)` and calls the same `expire_due` the HTTP entry point uses | a hard-coded `sleep` loop that re-implements the query and drifts from the tested path |
| Notification stub | `pytest -q tests/test_contract.py -k notification` | creating, releasing, converting and expiring a hold each leave one `notifications` row (`space_hold.created` / `.released` / `.converted` / `.expired`) addressed to the holder; the table is the only outbound side effect | events written to the log only, so nothing can be asserted |
| Idempotent replay | `pytest -q tests/test_quote_event.py -k replay` | the same `event_id` twice gives `status=replayed` and no second hold | two holds for one approved quote |


## Evidence

`evidence/pytest.log` and `docs/checks/pytest.log` are the untouched output of the
commands above; `evidence/demo.log` is the transcript of `scripts/demo_flow.py`
against a live server.

## Out of scope in this ordering

* the mess hall and meeting room booking of the same platform: a hold covers workstation
  areas and whole offices only;
* channel delivery: a notification is a row in the `notifications` table with a stable
  template id, so every notice is assertable; the messaging client plugs in behind
  `app/services/notify.py`;
* the reclaim of a hold when its lead is lost or its quotation is withdrawn. The order does
  not define it, so a hold only leaves `active` through release, conversion or expiry.