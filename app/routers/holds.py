"""HTTP surface for space holds, the quote.approved subscriber and the expiry job."""
from __future__ import annotations

import json
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..config import settings_provider
from ..db import DbSession
from ..deps import CurrentUser, User
from ..errors import AppError
from ..schemas import (ConvertOut, ErrorEnvelope, EventIn, EventOut, ExpireRunOut, ExpireRunRequest,
                       HoldActions, HoldCreate, HoldExtend, HoldList, HoldOut, HoldRelease, SignContract)
from ..services import events, holds

router = APIRouter(prefix="/api/sales/space-holds", tags=["space-holds"])
events_router = APIRouter(prefix="/api/sales/space-holds", tags=["space-holds"])
jobs_router = APIRouter(prefix="/api/sales/jobs", tags=["jobs"])

ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope, "description": "missing or malformed caller identity"},
    403: {"model": ErrorEnvelope, "description": "role or ownership check failed"},
    404: {"model": ErrorEnvelope, "description": "space hold not found"},
    409: {"model": ErrorEnvelope, "description": "slot conflict or the hold is no longer active"},
    422: {"model": ErrorEnvelope, "description": "schema validation, quota or business rule violation"},
}


def _json(model: BaseModel | dict, status_code: int = 200) -> JSONResponse:
    """Serialise through the declared model so the status code and the body agree."""
    payload = model.model_dump(mode="json") if isinstance(model, BaseModel) else model
    return JSONResponse(status_code=status_code, content=json.loads(json.dumps(payload, default=str)))


@router.post("", response_model=HoldOut, status_code=201, responses=ERRORS,
             summary="Create a hold for one of the caller's leads")
def create_hold(
    body: HoldCreate,
    db: DbSession,
    user: User,
    idempotency_key: Annotated[str | None, Query(max_length=128,
                                                 description="replaying the same key returns the same hold")] = None,
) -> JSONResponse:
    payload, status = holds.create_hold(
        db, settings_provider(), advisor_id=user.user_id, org_id=user.org_id, site_id=user.site_id,
        lead_id=body.lead_id, unit_id=body.unit_id, workstation_ids=body.workstation_ids,
        hold_days=body.hold_days, idempotency_key=idempotency_key)
    return _json(HoldOut.model_validate(payload), status)


@router.get("", response_model=HoldList, responses=ERRORS, summary="List the caller's own holds")
def list_holds(
    db: DbSession,
    user: User,
    mine: Annotated[bool, Query(description="only the caller's holds are supported")] = True,
    status: Annotated[str | None, Query(pattern="^(active|released|expired|converted)$")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JSONResponse:
    if not mine:
        raise AppError(422, "VALIDATION_ERROR", "only mine=true is supported by this endpoint",
                       {"field": "mine"})
    result = holds.list_mine(db, user.user_id, status=status, limit=limit, offset=offset)
    return _json(HoldList.model_validate(result))


@router.post("/{hold_id}/release", response_model=HoldActions, responses=ERRORS,
             summary="Release a hold (holder or supervisor, reason mandatory)")
def release(hold_id: uuid.UUID, body: HoldRelease, db: DbSession, user: User) -> JSONResponse:
    hold = holds.release_hold(db, hold_id, actor_id=user.user_id, is_supervisor=user.is_supervisor,
                              reason=body.reason)
    return _json(HoldActions.model_validate({"hold": hold}))


@router.post("/{hold_id}/extend", response_model=HoldActions, responses=ERRORS,
             summary="Extend a hold once, supervisor only, at most 7 days")
def extend(hold_id: uuid.UUID, body: HoldExtend, db: DbSession, user: User) -> JSONResponse:
    cfg = settings_provider()
    hold = holds.extend_hold(db, cfg, hold_id, actor_id=user.user_id, is_supervisor=user.is_supervisor,
                             extend_days=body.extend_days)
    return _json(HoldActions.model_validate({"hold": hold}))


@router.post("/{hold_id}/convert", response_model=ConvertOut, responses=ERRORS,
             summary="Contract signed: mark the hold converted")
def convert(hold_id: uuid.UUID, body: SignContract, db: DbSession, user: User) -> JSONResponse:
    hold, already = holds.convert_hold(db, hold_id)
    return _json(ConvertOut.model_validate({"hold": hold, "already_converted": already}))


@events_router.post("/events/quote-approved", response_model=EventOut, responses=ERRORS,
                    summary="quote.approved subscriber: hold the quoted space until the quote expires")
def quote_approved(body: EventIn, db: DbSession) -> JSONResponse:
    from ..deps import DEFAULT_ORG, DEFAULT_SITE

    result = events.handle_quote_approved(
        db, settings_provider(), org_id=DEFAULT_ORG, site_id=DEFAULT_SITE,
        event_id=body.event_id, event_type=body.event_type, data=body.data.model_dump())
    return _json(EventOut.model_validate(result))


@jobs_router.post("/space-hold-expiry", response_model=ExpireRunOut, responses=ERRORS,
                  summary="Expire overdue holds and notify their holders (runs every 10 minutes)")
def run_expiry(body: ExpireRunRequest, db: DbSession, user: User) -> JSONResponse:
    if not user.is_supervisor:
        raise AppError(403, "FORBIDDEN", "only a supervisor or the scheduler may trigger the expiry task", {})
    result = holds.expire_due(db, settings_provider(), limit=body.limit)
    return _json(ExpireRunOut.model_validate(result))
