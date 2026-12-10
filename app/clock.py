import os
from datetime import datetime, timezone


def utcnow() -> datetime:
    override = os.environ.get("SPACE_HOLD_FROZEN_NOW")
    if override:
        return datetime.fromisoformat(override.replace("Z", "+00:00")).astimezone(timezone.utc)
    return datetime.now(timezone.utc)
