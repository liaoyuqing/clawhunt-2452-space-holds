import uuid
from dataclasses import dataclass
from typing import Annotated, Iterator

from fastapi import Depends, Header
from sqlalchemy.orm import Session

from .db import get_db
from .errors import AppError

# Fixed fictional org for the single-tenant private deployment of this work order.
DEFAULT_ORG = uuid.UUID("3f0c1a52-0000-4000-8000-000000002452")
DEFAULT_SITE = uuid.UUID("3f0c1a52-0000-4000-8000-00000000a001")


@dataclass(frozen=True)
class CurrentUser:
    user_id: uuid.UUID
    role: str
    org_id: uuid.UUID
    site_id: uuid.UUID

    @property
    def is_supervisor(self) -> bool:
        return self.role in ("supervisor", "admin")


def current_user(
    x_user_id: Annotated[str | None, Header(alias="X-User-Id")] = None,
    x_user_role: Annotated[str | None, Header(alias="X-User-Role")] = None,
) -> CurrentUser:
    if not x_user_id:
        raise AppError(401, "UNAUTHENTICATED", "X-User-Id header is required")
    try:
        user_id = uuid.UUID(x_user_id)
    except ValueError as exc:
        raise AppError(401, "UNAUTHENTICATED", "X-User-Id must be a UUID") from exc
    role = (x_user_role or "advisor").lower()
    if role not in ("advisor", "supervisor", "admin"):
        raise AppError(403, "FORBIDDEN", "unknown role")
    return CurrentUser(user_id=user_id, role=role, org_id=DEFAULT_ORG, site_id=DEFAULT_SITE)


DbSession = Annotated[Session, Depends(get_db)]
User = Annotated[CurrentUser, Depends(current_user)]


def db_session() -> Iterator[Session]:
    yield from get_db()
