"""Shared OpenAPI error responses."""
from __future__ import annotations

from typing import Any

from ..schemas import ErrorEnvelope

ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope, "description": "missing or malformed caller identity"},
    403: {"model": ErrorEnvelope, "description": "role or ownership check failed"},
    404: {"model": ErrorEnvelope, "description": "space hold not found"},
    409: {"model": ErrorEnvelope, "description": "slot conflict or the hold is no longer active"},
    422: {"model": ErrorEnvelope, "description": "schema validation, quota or business rule violation"},
}
