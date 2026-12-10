"""FastAPI application factory."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from .config import Settings, set_settings, settings_provider
from .db import configure, ping
from .errors import AppError, app_error_handler
from .routers.demo import demo_router
from .routers.holds import events_router, jobs_router, router

DESCRIPTION = """
Space holds for the sales workbench of a membership space platform.

* POST /api/sales/space-holds reserves one workstation set (or a whole office) for a
  lead of the caller, for 1..7 days, after checking live leases and live holds on the
  quotation start date; a taken slot answers 409 with the offending workstations and a
  sixth live hold of the same advisor answers 422 SPACE_HOLD_LIMIT;
* POST /{id}/release (holder or supervisor, reason mandatory) and POST /{id}/extend
  (supervisor only, once, at most 7 days) keep it alive or free it;
* the quote.approved subscriber pre-holds the space chosen on the approved quotation
  until the quotation valid_until, and notifies the advisor when somebody else got
  there first;
* POST /api/sales/jobs/space-hold-expiry runs every 10 minutes and turns overdue holds
  into expired, notifying the holder (the notification service is a stub here).

Callers arrive through the gateway with X-User-Id / X-User-Role headers.
"""


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        cfg = settings or settings_provider()
        set_settings(cfg)
        configure(cfg)
        try:
            ping()
        except Exception:  # pragma: no cover - the platform decides how to react
            pass
        yield

    app = FastAPI(title="Space Hold Service", version="1.0.0", description=DESCRIPTION,
                  lifespan=lifespan)
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(router)
    app.include_router(events_router)
    app.include_router(jobs_router)
    app.include_router(demo_router)

    @app.get("/healthz", tags=["ops"], summary="Liveness plus a database round trip")
    def healthz() -> dict:
        try:
            ping()
            return {"status": "ok", "database": "ok"}
        except Exception:
            return {"status": "degraded", "database": "unreachable"}

    return app


def app_factory() -> FastAPI:
    """Entry point for uvicorn app.main:app_factory --factory."""
    return create_app()
