"""Space hold domain service.

Every statement goes through plain SQL so the module is not bound to one ORM
mapping; the transaction boundary is the request-scoped session.
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..clock import utcnow
from ..config import Settings
from ..errors import AppError
from . import idem, leads
from .notify import TPL_HOLD_EXPIRED, DbNotifier

ACTIVE = "active"
RELEASED = "released"
CONVERTED = "converted"
EXPIRED = "expired"

CONFLICT = "SPACE_HOLD_CONFLICT"
LIMIT = "SPACE_HOLD_LIMIT"
EXTEND_ONCE = "SPACE_HOLD_EXTEND_ONCE"
NOT_ACTIVE = "SPACE_HOLD_NOT_ACTIVE"
VALIDATION = "VALIDATION_ERROR"

SQL_LOCK = "select pg_advisory_xact_lock(1, :k)"
SQL_UNIT = "select id, kind, site_id from space_unit_stub where id = :u and deleted_at is null"
SQL_ROOM_PARTS = "select id from workstation_stub where unit_id = :u and deleted_at is null"
SQL_PARTS_OK = ("select id from workstation_stub where unit_id = :u and deleted_at is null"
                " and id = any(:ids)")
SQL_QUOTE_START = ("select start_date from quote_stub where lead_id = :l and unit_id = :u"
                   " and deleted_at is null order by created_at desc limit 1")
SQL_LEASE = ("select id, unit_part_id, start_date, end_date from space_leases"
             " where unit_id = :u and deleted_at is null and status = 'active'"
             " and (unit_part_id = :p or unit_part_id is null)"
             " and start_date <= :to and end_date >= :from")
# a live hold blocks a slot while it has not run out yet; :now is the instant the request looks at
SQL_HOLD_ON_PART = ("select h.id, p.unit_part_id, h.expires_at from space_hold_parts p"
                    " join space_holds h on h.id = p.hold_id"
                    " where h.unit_id = :u and p.unit_part_id = :p and h.deleted_at is null"
                    " and h.status = 'active' and h.expires_at > :now")
SQL_ANY_HOLD_ON_PART = ("select h.id, p.unit_part_id, h.expires_at from space_hold_parts p"
                        " join space_holds h on h.id = p.hold_id"
                        " where h.unit_id = :u and p.unit_part_id = :p and h.deleted_at is null"
                        " and h.status = 'active' and h.expires_at > :now")
SQL_COUNT_ACTIVE = ("select count(*) from space_holds where advisor_id = :a"
                    " and status = 'active' and deleted_at is null")
SQL_GET = "select * from space_holds where id = :h and deleted_at is null"
SQL_PARTS = "select unit_part_id from space_hold_parts where hold_id = :h"
SQL_INSERT = ("insert into space_holds(id, org_id, site_id, created_by, lead_id, advisor_id, unit_id,"
              " unit_part_id, kind, start_at, expires_at, hold_days, extension_days, status, source,"
              " source_ref) values (:id, :org, :site, :by, :lead, :adv, :unit, :part, :kind, :start,"
              " :expire, :days, 0, 'active', :source, :ref)")
SQL_INSERT_PART = ("insert into space_hold_parts(hold_id, unit_part_id, source)"
                   " values (:h, :p, :source)")
SQL_RELEASE = ("update space_holds set status = 'released', released_at = :now,"
               " release_reason = :reason, updated_at = :now,"
               " lock_version = lock_version + 1 where id = :h and status = 'active'")
SQL_EXTEND = ("update space_holds set expires_at = expires_at + make_interval(days => :d),"
              " extension_days = :d, extended_by = :by, extended_at = :now,"
              " updated_at = :now, lock_version = lock_version + 1"
              " where id = :h and status = 'active' and extension_days = 0")
SQL_CONVERT = ("update space_holds set status = 'converted', updated_at = :now,"
               " lock_version = lock_version + 1 where id = :h and status = 'active'")
SQL_MINE = ("select * from space_holds where advisor_id = :a and deleted_at is null"
            " and status in (:s_all, :s_active, :s_released, :s_expired, :s_converted)"
            " order by created_at desc, id limit :limit offset :offset")
SQL_COUNT_MINE = ("select count(*) from space_holds where advisor_id = :a and deleted_at is null")
SQL_DUE = ("select id, org_id, advisor_id, expires_at from space_holds"
           " where status = 'active' and deleted_at is null and expires_at <= :now"
           " order by expires_at limit :limit for update skip locked")
SQL_EXPIRE_ONE = ("update space_holds set status = 'expired', updated_at = :now,"
                  " lock_version = lock_version + 1 where id = :h and status = 'active'")


def _iso(value):
    if value is None:
        return None
    if isinstance(value, datetime) and value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _row_dict(row) -> dict:
    out = dict(row)
    for key in ("org_id", "site_id", "lead_id", "advisor_id", "unit_id", "unit_part_id",
                "source_ref", "extended_by", "created_by"):
        if key in out and out[key] is not None:
            out[key] = str(out[key])
    return out


def slot_lock_id(key: str) -> int:
    """Stable 31-bit advisory-lock key for one occupancy slot."""
    return int.from_bytes(hashlib.blake2b(key.encode("utf-8"), digest_size=4).digest(), "big") & 0x7FFFFFFF


def lock_slots(db: Session, keys) -> None:
    for lock_id in sorted({slot_lock_id(k) for k in keys}):
        db.execute(text(SQL_LOCK), {"k": lock_id})


def to_out(hold, parts) -> dict:
    status = hold["status"]
    ext = int(hold["extension_days"] or 0)
    return {
        "id": str(hold["id"]),
        "org_id": str(hold["org_id"]),
        "site_id": str(hold["site_id"]),
        "lead_id": str(hold["lead_id"]),
        "advisor_id": str(hold["advisor_id"]),
        "unit_id": str(hold["unit_id"]),
        "kind": hold["kind"],
        "workstation_ids": [] if hold["kind"] == "office" else sorted(str(p) for p in (parts or [])),
        "status": status,
        "hold_days": int(hold["hold_days"]),
        "extension_days": ext,
        "can_extend": bool(status == ACTIVE and ext == 0),
        "source": hold["source"],
        "source_ref": None if hold["source_ref"] is None else str(hold["source_ref"]),
        "start_at": _iso(hold["start_at"]),
        "expires_at": _iso(hold["expires_at"]),
        "released_at": _iso(hold["released_at"]),
        "release_reason": hold["release_reason"],
        "lock_version": int(hold["lock_version"] or 0),
        "created_at": _iso(hold["created_at"]),
        "updated_at": _iso(hold["updated_at"]),
    }


def get_row(db: Session, hold_id) -> dict:
    row = db.execute(text(SQL_GET), {"h": hold_id}).mappings().first()
    if row is None:
        raise AppError(404, "SPACE_HOLD_NOT_FOUND", "space hold not found", {"hold_id": str(hold_id)})
    return dict(row)


def parts_of(db: Session, hold_id) -> list:
    return list(db.execute(text(SQL_PARTS), {"h": hold_id}).scalars().all())


def get_hold(db: Session, hold_id) -> dict:
    return to_out(get_row(db, hold_id), parts_of(db, hold_id))


def quote_start_date(db: Session, lead_id, unit_id, now: datetime) -> date:
    """Start date of the quotation: the quote start_date, else today (UTC)."""
    row = db.execute(text(SQL_QUOTE_START), {"l": lead_id, "u": unit_id}).first()
    if row is None or row[0] is None:
        return now.date()
    return row[0]


def resolve_parts(db: Session, unit_row: dict, workstation_ids) -> tuple[list, bool]:
    """Which occupancy slots the request covers, and whether it is a whole office."""
    is_office = str(unit_row["kind"]) == "office"
    provided = list(workstation_ids or [])
    if is_office:
        if provided:
            raise AppError(422, VALIDATION, "a whole-office unit must not carry workstation_ids",
                           {"field": "workstation_ids"})
        rows = db.execute(text(SQL_ROOM_PARTS), {"u": unit_row["id"]}).scalars().all()
        return [unit_row["id"]] + list(rows), True
    if not provided:
        raise AppError(422, VALIDATION, "workstation_ids is required for a workstation area",
                       {"field": "workstation_ids"})
    wanted = sorted({str(w) for w in provided})
    known = {str(x) for x in db.execute(text(SQL_PARTS_OK), {"u": unit_row["id"], "ids": wanted}).scalars().all()}
    missing = [w for w in wanted if w not in known]
    if missing:
        raise AppError(422, "WORKSTATION_NOT_FOUND", "workstation is not part of this unit",
                       {"unit_id": str(unit_row["id"]), "missing": missing})
    return [uuid.UUID(w) for w in wanted], False


def find_conflicts(db: Session, unit_id, parts, start: date, end: date, now=None) -> list:
    """Live leases and other unexpired holds covering the requested window."""
    now = now or utcnow()
    conflicts = []
    for part in parts:
        for lease in db.execute(text(SQL_LEASE), {"u": unit_id, "p": part, "from": start, "to": end}).mappings():
            conflicts.append({
                "reason": "lease",
                "workstation_id": None if lease["unit_part_id"] is None else str(lease["unit_part_id"]),
                "ref_id": str(lease["id"]),
                "window": [lease["start_date"].isoformat(), lease["end_date"].isoformat()],
            })
        for other in db.execute(text(SQL_ANY_HOLD_ON_PART),
                                {"u": unit_id, "p": part, "now": now}).mappings():
            conflicts.append({
                "reason": "hold",
                "workstation_id": str(other["unit_part_id"]),
                "ref_id": str(other["id"]),
                "window": [_iso(other["expires_at"])],
            })
    return conflicts


def create_hold(db: Session, settings: Settings, *, advisor_id, org_id, site_id, lead_id, unit_id,
                workstation_ids, hold_days: int, idempotency_key=None,
                idem_scope: str = "POST /api/sales/space-holds", source: str = "manual",
                source_ref=None) -> tuple[dict, int]:
    if not 1 <= int(hold_days) <= settings.max_hold_days:
        raise AppError(422, VALIDATION, f"hold_days must be between 1 and {settings.max_hold_days}",
                       {"field": "hold_days", "max": settings.max_hold_days})
    leads.assert_lead_owned(db, advisor_id, lead_id)
    unit_row = db.execute(text(SQL_UNIT), {"u": unit_id}).mappings().first()
    if unit_row is None or str(unit_row["site_id"]) != str(site_id):
        raise AppError(422, "UNIT_NOT_FOUND", "space unit not found in this site", {"unit_id": str(unit_id)})
    unit_row = dict(unit_row)
    parts, is_office = resolve_parts(db, unit_row, workstation_ids)

    if idempotency_key:
        cached = idem.lookup(db, org_id, idempotency_key, idem_scope)
        if cached is not None:
            return cached[1], int(cached[0])

    lock_slots(db, [f"{unit_id}:{p}" for p in parts])
    lock_slots(db, [f"advisor:{advisor_id}"])
    now = utcnow()
    start = quote_start_date(db, lead_id, unit_id, now)
    cover_to = start + timedelta(days=max(0, int(hold_days) - 1))

    conflicts = find_conflicts(db, unit_id, parts, start, cover_to, now)
    if conflicts:
        raise AppError(409, CONFLICT, "the selected workstations are already covered", {
            "unit_id": str(unit_id),
            "start_date": start.isoformat(),
            "conflicting_workstations": sorted({c["workstation_id"] for c in conflicts if c["workstation_id"]}),
            "conflicts": conflicts,
        })

    active = int(db.execute(text(SQL_COUNT_ACTIVE), {"a": advisor_id}).scalar_one())
    if active >= settings.hold_limit:
        raise AppError(422, LIMIT, f"an advisor can keep at most {settings.hold_limit} active holds", {
            "limit": settings.hold_limit, "active": active,
        })

    hold_id = uuid.uuid4()
    expire = now + timedelta(days=int(hold_days))
    db.execute(text(SQL_INSERT), {
        "id": hold_id, "org": org_id, "site": site_id, "by": advisor_id, "lead": lead_id,
        "adv": advisor_id, "unit": unit_id, "part": parts[0],
        "kind": "office" if is_office else "workstation",
        "start": now, "expire": expire, "days": int(hold_days), "source": source, "ref": source_ref,
    })
    for part in parts:
        db.execute(text(SQL_INSERT_PART), {"h": hold_id, "p": part, "source": source})
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(409, CONFLICT, "another hold claimed the same workstations first",
                       {"unit_id": str(unit_id), "conflicts": []}) from exc
    out = to_out(get_row(db, hold_id), parts)
    DbNotifier(db).space_hold_created(
        org_id=org_id, user_id=advisor_id, hold_id=hold_id, expires_at=expire)
    if idempotency_key:
        idem.store(db, org_id, idempotency_key, idem_scope, 201, out)
    db.commit()
    return out, 201


def release_hold(db: Session, hold_id, *, actor_id, is_supervisor: bool, reason: str) -> dict:
    if not (reason or "").strip():
        raise AppError(422, VALIDATION, "reason is required to release a hold", {"field": "reason"})
    lock_slots(db, [f"hold:{hold_id}"])
    hold = get_row(db, hold_id)
    if hold["status"] != ACTIVE:
        raise AppError(409, NOT_ACTIVE, "only an active hold can be released", {"status": hold["status"]})
    if not is_supervisor and str(hold["advisor_id"]) != str(actor_id):
        raise AppError(403, "FORBIDDEN", "only the holder or a supervisor can release this hold", {})
    changed = db.execute(text(SQL_RELEASE), {"h": hold_id, "now": utcnow(), "reason": reason.strip()}).rowcount
    if changed != 1:
        db.rollback()
        raise AppError(409, NOT_ACTIVE, "the hold changed state meanwhile", {})
    DbNotifier(db).space_hold_released(
        org_id=hold["org_id"], user_id=hold["advisor_id"], hold_id=hold_id, reason=reason.strip())
    db.commit()
    return get_hold(db, hold_id)


def extend_hold(db: Session, settings: Settings, hold_id, *, actor_id, is_supervisor: bool,
                extend_days: int) -> dict:
    if not is_supervisor:
        raise AppError(403, "FORBIDDEN", "only a supervisor can extend a hold", {})
    if not 1 <= int(extend_days) <= settings.max_extension_days:
        raise AppError(422, VALIDATION, f"extend_days must be between 1 and {settings.max_extension_days}",
                       {"field": "extend_days", "max": settings.max_extension_days})
    lock_slots(db, [f"hold:{hold_id}"])
    hold = get_row(db, hold_id)
    if hold["status"] != ACTIVE:
        raise AppError(409, NOT_ACTIVE, "only an active hold can be extended", {"status": hold["status"]})
    if int(hold["extension_days"] or 0) > 0:
        raise AppError(422, EXTEND_ONCE, "a hold can be extended only once", {
            "extension_days": int(hold["extension_days"] or 0)})
    changed = db.execute(text(SQL_EXTEND), {
        "h": hold_id, "d": int(extend_days), "by": actor_id, "now": utcnow()}).rowcount
    if changed != 1:
        db.rollback()
        raise AppError(422, EXTEND_ONCE, "a hold can be extended only once", {})
    db.commit()
    return get_hold(db, hold_id)


def convert_hold(db: Session, hold_id) -> tuple[dict, bool]:
    hold = get_row(db, hold_id)
    if hold["status"] == ACTIVE:
        db.execute(text(SQL_CONVERT), {"h": hold_id, "now": utcnow()})
        DbNotifier(db).space_hold_converted(
            org_id=hold["org_id"], user_id=hold["advisor_id"], hold_id=hold_id)
        db.commit()
        return get_hold(db, hold_id), False
    return to_out(hold, parts_of(db, hold_id)), hold["status"] == CONVERTED


def list_mine(db: Session, advisor_id, *, status=None, limit: int = 50, offset: int = 0) -> dict:
    rows = db.execute(text(SQL_MINE), {
        "a": advisor_id,
        "s_all": status or ACTIVE, "s_active": status or ACTIVE, "s_released": status or RELEASED,
        "s_expired": status or EXPIRED, "s_converted": status or CONVERTED,
        "limit": limit, "offset": offset,
    }).mappings().all()
    total = len(rows) if status else int(db.execute(text(SQL_COUNT_MINE), {"a": advisor_id}).scalar_one())
    items = []
    for row in rows:
        hold = dict(row)
        items.append(to_out(hold, [] if hold["kind"] == "office" else parts_of(db, hold["id"])))
    return {"items": items, "total": total}


def expire_due(db: Session, settings: Settings, *, now: datetime | None = None, limit: int | None = None) -> dict:
    now = now or utcnow()
    batch = int(limit or settings.expire_batch_size)
    rows = db.execute(text(SQL_DUE), {"now": now, "limit": batch}).mappings().all()
    notifier = DbNotifier(db)
    items = []
    for row in rows:
        changed = db.execute(text(SQL_EXPIRE_ONE), {"h": row["id"], "now": now}).rowcount
        if changed != 1:
            continue
        note = notifier.space_hold_expired(
            org_id=row["org_id"], user_id=row["advisor_id"], hold_id=row["id"], expires_at=row["expires_at"])
        items.append({
            "hold_id": str(row["id"]),
            "advisor_id": str(row["advisor_id"]),
            "expires_at": _iso(row["expires_at"]),
            "notification_id": None if note is None else str(note),
        })
    db.commit()
    return {"ran_at": _iso(now), "scanned": len(rows), "expired": len(items), "items": items}
