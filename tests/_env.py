"""Local run helper: loads DATABASE_URL / DB_SCHEMA for pytest."""
import os


def load() -> None:
    if os.environ.get("DATABASE_URL"):
        return
    from pathlib import Path

    env = Path(__file__).resolve().parent.parent / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


load()
