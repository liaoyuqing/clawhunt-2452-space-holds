# space-hold-service (ClawHunt order 2452)

Space holds for the sales workbench of a membership space platform: reserve one
workstation set (or a whole office) for one of your leads, release it, extend it once,
pre-hold the space of an approved quotation, and let a 10 minute job expire what was
never converted.

Stack: Python 3.11, FastAPI, SQLAlchemy 2 (Core, plain SQL in the service layer),
Alembic, PostgreSQL 16, APScheduler. Money is never stored here; if a field ever
carries an amount it is an integer number of cents.

## What it does

| Endpoint | Rule |
| --- | --- |
| `POST /api/sales/space-holds` | the lead must be the caller's; `hold_days` 1..7; a workstation area needs `workstation_ids`, a whole office must not carry any; 409 `SPACE_HOLD_CONFLICT` lists the workstations already covered by a live lease or another live hold; a 6th live hold of one advisor is 422 `SPACE_HOLD_LIMIT`; `?idempotency_key=` replays the same hold |
| `POST /api/sales/space-holds/{id}/release` | holder or supervisor, reason mandatory, 409 when the hold is not active |
| `POST /api/sales/space-holds/{id}/extend` | supervisor only, 1..7 days, exactly one extension per hold (422 `SPACE_HOLD_EXTEND_ONCE`) |
| `GET /api/sales/space-holds?mine=true` | the caller's own holds, optional `status` filter, `limit`/`offset` |
| `POST /api/sales/space-holds/{id}/convert` | contract signed: active -> converted (idempotent) |
| `POST /api/sales/space-holds/events/quote-approved` | quote.approved subscriber: hold the quoted space until the quotation `valid_until`; if it is taken, no hold and the advisor gets "所选空间已被预留"; replays are no-ops |
| `POST /api/sales/jobs/space-hold-expiry` | supervisor or scheduler; overdue active holds -> expired plus a notification |
| `GET /healthz` | liveness plus a database round trip |

Caller identity arrives from the gateway as `X-User-Id` / `X-User-Role`
(`advisor`, `supervisor`, `admin`). The notification service is a stub: payloads
are written to the `notifications` table with stable template ids
(`space_hold.created`, `space_hold.released`, `space_hold.converted`,
`space_hold.expired`, `space_hold.selected_space_taken`); that table is the only
outbound side effect, so every notice is assertable and the real messaging client can be
swapped in behind `app/services/notify.py`.

## Install

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venvScriptsactivate
pip install -r requirements.txt
cp .env.example .env                              # then edit DATABASE_URL (PowerShell: Copy-Item .env.example .env)
```

Every setting is read from the environment (or `.env`): `DATABASE_URL` looks like
`postgresql+psycopg://USER:PASSWORD@HOST:PORT/DBNAME` (tested on PostgreSQL 16); a
password containing `#` must be percent-encoded as `%23`; the password is
never committed. `DB_SCHEMA` (default `public`) is the schema the service and the
migration work in, so several orders can share one database.

## Migrate

```bash
alembic upgrade head      # creates the schema if missing and applies 0001_space_holds
alembic downgrade base
```

## Run

```bash
uvicorn app.main:app_factory --factory --host 0.0.0.0 --port 8000
# optional: the expiry job inside the API process
python -m app.scheduler                       # every 10 minutes
SPACE_HOLD_RUN_ONCE=1 python -m app.scheduler # single tick, for cron
```

OpenAPI is served at `/openapi.json` and `/docs`; a generated copy lives in
`openapi/openapi.json` (regenerate with `python scripts/dump_openapi.py`).

## Test

```bash
export DATABASE_URL='postgresql+psycopg://user:pass@host:5432/db'
export DB_SCHEMA=spacehold_2452      # any name: migrate + test follow it
pytest -q            # 48 cases, real PostgreSQL 16
```

The suite runs `alembic upgrade head` once, then truncates between cases. Cases that
matter for the acceptance criteria live in `tests/test_acceptance.py`:

* AC1 - two threads race for the same workstation: exactly one 201 and one 409, and a
  raw SQL insert proves the partial unique index is the last line of defence;
* AC2 - five holds are accepted, the sixth is 422 `SPACE_HOLD_LIMIT`, a release frees a quota slot;
* AC3 - the first extension is 200, the second is 422 `SPACE_HOLD_EXTEND_ONCE`;
* AC4 - the clock is frozen through `SPACE_HOLD_FROZEN_NOW`: one second before
  `expires_at` nothing expires, one second after the hold is expired and the holder
  has a `space_hold.expired` notification.

## Layout

```
app/
  main.py        FastAPI factory, /healthz
  db.py          engine, request-scoped session, DbSession dependency
  deps.py        caller identity from the gateway headers
  clock.py       utcnow() with the SPACE_HOLD_FROZEN_NOW test hook
  schemas.py     request/response models (also the OpenAPI source)
  services/      holds.py (domain SQL), events.py (quote.approved), notify.py (stub), idem.py
  routers/       holds.py (HTTP), demo.py (off by default)
  scheduler.py   APScheduler entry point, every 10 minutes
migrations/      Alembic 0001: tables, checks, partial unique index, triggers
tests/           pytest suites (create, actions, quote event, contract, acceptance AC1..AC4)
scripts/         dump_openapi.py, demo_flow.py
docs/checks/    acceptance.md - criterion, command, expected result, edge values
evidence/        real command output (pytest log, demo transcript)
openapi/         generated OpenAPI 3.1 document
```

## Delivered in this order

| Item | Where |
| --- | --- |
| the four hold endpoints | `app/routers/holds.py` |
| quote.approved subscriber | `app/services/events.py` (`POST /api/sales/space-holds/events/quote-approved`) |
| expiry task, every 10 minutes | `app/services/holds.py:expire_due`, `app/scheduler.py`, `POST /api/sales/jobs/space-hold-expiry` |
| contract and concurrency tests | `tests/` (48 cases) |
| OpenAPI description | `openapi/openapi.json`, served at `/openapi.json` |
| acceptance checklist | `docs/checks/acceptance.md` |

## Notes and limits

* the CRM lead, the space catalogue and the quotation start date come from stub tables
  (`lead_stub`, `space_unit_stub`, `workstation_stub`, `quote_stub`) that mirror the
  production contracts; replacing them with the real services only touches those reads;
* a slot is `(unit_id, unit_part_id)` where `unit_part_id` is the workstation, or the
  office unit id plus one row per workstation for a whole office;
* concurrency is handled in two independent layers: a transaction-scoped advisory lock
  per slot (ordered by key, so two requests cannot deadlock) and the partial unique index
  `uq_space_holds_active_slot` on `(unit_id, unit_part_id) where status = 'active'`.