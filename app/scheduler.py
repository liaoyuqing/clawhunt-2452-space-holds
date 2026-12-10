"""Expiry job: every 10 minutes, inside the API process or as a one-shot cron call."""
from __future__ import annotations

import os

from apscheduler.schedulers.background import BackgroundScheduler

from .config import settings_provider
from .db import configure, engine
from .services.holds import expire_due

INTERVAL_MINUTES = 10


def run_once() -> dict:
    from sqlalchemy.orm import Session

    with Session(engine()) as db:
        result = expire_due(db, settings_provider())
    print(f"expiry run at {result['ran_at']}: scanned {result['scanned']}, expired {result['expired']}")
    return result


def build_scheduler() -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(run_once, "interval", minutes=INTERVAL_MINUTES, id="space-hold-expiry",
                      coalesce=True, max_instances=1, replace_existing=True)
    return scheduler


def main() -> None:
    configure(settings_provider())
    if os.environ.get("SPACE_HOLD_RUN_ONCE") == "1":
        run_once()
        return
    scheduler = build_scheduler()
    scheduler.start()
    print(f"space-hold expiry job armed, every {INTERVAL_MINUTES} minutes")
    try:
        import time

        while True:
            time.sleep(3600)
    except KeyboardInterrupt:  # pragma: no cover
        scheduler.shutdown()


if __name__ == "__main__":  # pragma: no cover
    main()
