from __future__ import annotations

import hashlib
import os
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .schema import PlanEnvelope, PlanSummary, RevisionSummary, SitePlan, validate_plan, validate_plan_id


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def db_path() -> Path:
    return Path(os.environ.get("SITEPLAN_DB", "siteplan.sqlite3"))


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        PRAGMA busy_timeout=5000;
        CREATE TABLE IF NOT EXISTS plans (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            is_default INTEGER NOT NULL DEFAULT 0,
            version INTEGER NOT NULL DEFAULT 1,
            revision INTEGER NOT NULL DEFAULT 1,
            etag TEXT NOT NULL,
            payload TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            updated_by TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS plan_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            plan_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            payload TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            updated_by TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_plan_history_plan_rev ON plan_history(plan_id, revision DESC);
        CREATE UNIQUE INDEX IF NOT EXISTS one_default ON plans(is_default) WHERE is_default=1;
        CREATE UNIQUE INDEX IF NOT EXISTS unique_revision ON plan_history(plan_id, revision);
        CREATE TABLE IF NOT EXISTS consumers (
            name TEXT PRIMARY KEY, plan_id TEXT NOT NULL, revision INTEGER NOT NULL,
            checked_at TEXT NOT NULL, confirmed INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS drafts (
            plan_id TEXT PRIMARY KEY, base_etag TEXT NOT NULL, etag TEXT NOT NULL, payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            digest TEXT PRIMARY KEY,
            expires_at TEXT NOT NULL
        );
        """
    )


@contextmanager
def connect(write: bool = False):
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] < 2:
            init_db(conn)
            conn.execute("PRAGMA user_version=2")
        if write:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        if write:
            conn.commit()
    except Exception:
        if write:
            conn.rollback()
        raise
    finally:
        conn.close()


def _summary_from_row(row: sqlite3.Row) -> PlanSummary:
    return PlanSummary(
        id=row["id"],
        name=row["name"],
        is_default=bool(row["is_default"]),
        revision=row["revision"],
        etag=row["etag"],
        updated_at=row["updated_at"],
        updated_by=row["updated_by"],
    )


def _envelope_from_row(row: sqlite3.Row) -> PlanEnvelope:
    return PlanEnvelope(
        id=row["id"],
        name=row["name"],
        is_default=bool(row["is_default"]),
        revision=row["revision"],
        etag=row["etag"],
        updated_at=row["updated_at"],
        updated_by=row["updated_by"],
        plan=SitePlan.model_validate_json(row["payload"]),
    )


def list_plans(conn: sqlite3.Connection) -> list[PlanSummary]:
    rows = conn.execute(
        "SELECT id, name, is_default, revision, etag, updated_at, updated_by "
        "FROM plans ORDER BY is_default DESC, name COLLATE NOCASE ASC, id ASC"
    ).fetchall()
    return [_summary_from_row(r) for r in rows]


def get_plan(conn: sqlite3.Connection, plan_id: str) -> PlanEnvelope | None:
    row = conn.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
    return _envelope_from_row(row) if row else None


def get_default_plan(conn: sqlite3.Connection) -> PlanEnvelope | None:
    row = conn.execute(
        "SELECT * FROM plans ORDER BY is_default DESC, updated_at DESC LIMIT 1"
    ).fetchone()
    return _envelope_from_row(row) if row else None


def save_plan(
    conn: sqlite3.Connection,
    plan_id: str,
    plan: SitePlan,
    actor: str,
    *,
    set_default: bool = False,
) -> PlanEnvelope:
    validate_plan_id(plan_id)
    validate_plan(plan)
    encoded = plan.model_dump_json()
    existing = conn.execute("SELECT revision, is_default FROM plans WHERE id=?", (plan_id,)).fetchone()
    has_any_default = conn.execute("SELECT 1 FROM plans WHERE is_default=1 LIMIT 1").fetchone() is not None
    revision = (existing["revision"] + 1) if existing else 1
    is_default = 1 if (set_default or not has_any_default or (existing and existing["is_default"])) else 0
    if set_default:
        conn.execute("UPDATE plans SET is_default=0, etag=char(34)||hex(randomblob(16))||char(34) WHERE is_default=1")
    at = now_iso()
    etag = f'"{plan_id}-r{revision}-{os.urandom(16).hex()}"'
    conn.execute(
        """INSERT INTO plans (id, name, is_default, version, revision, etag, payload, updated_at, updated_by)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            name=excluded.name,
            is_default=excluded.is_default,
            version=excluded.version,
            revision=excluded.revision,
            etag=excluded.etag,
            payload=excluded.payload,
            updated_at=excluded.updated_at,
            updated_by=excluded.updated_by""",
        (plan_id, plan.name, is_default, plan.version, revision, etag, encoded, at, actor),
    )
    conn.execute(
        "INSERT INTO plan_history (plan_id, revision, payload, updated_at, updated_by) VALUES (?, ?, ?, ?, ?)",
        (plan_id, revision, encoded, at, actor),
    )
    # Retain last 50 revisions per plan
    conn.execute(
        """DELETE FROM plan_history WHERE plan_id=? AND id NOT IN (
            SELECT id FROM plan_history WHERE plan_id=? ORDER BY revision DESC LIMIT 50
        )""",
        (plan_id, plan_id),
    )
    return PlanEnvelope(
        id=plan_id,
        name=plan.name,
        is_default=bool(is_default),
        revision=revision,
        etag=etag,
        updated_at=at,
        updated_by=actor,
        plan=plan,
    )


def set_default_plan(conn: sqlite3.Connection, plan_id: str) -> PlanEnvelope | None:
    row = conn.execute("SELECT id FROM plans WHERE id=?", (plan_id,)).fetchone()
    if not row:
        return None
    conn.execute("UPDATE plans SET is_default=0, etag=char(34)||hex(randomblob(16))||char(34) WHERE is_default=1")
    conn.execute("UPDATE plans SET is_default=1, etag=char(34)||hex(randomblob(16))||char(34) WHERE id=?", (plan_id,))
    return get_plan(conn, plan_id)


def delete_plan(conn: sqlite3.Connection, plan_id: str) -> bool:
    row = conn.execute("SELECT is_default FROM plans WHERE id=?", (plan_id,)).fetchone()
    if not row:
        return False
    was_default = bool(row["is_default"])
    conn.execute("DELETE FROM drafts WHERE plan_id=?", (plan_id,))
    conn.execute("DELETE FROM plans WHERE id=?", (plan_id,))
    conn.execute("DELETE FROM plan_history WHERE plan_id=?", (plan_id,))
    if was_default:
        nxt = conn.execute("SELECT id FROM plans ORDER BY updated_at DESC LIMIT 1").fetchone()
        if nxt:
            conn.execute("UPDATE plans SET is_default=1, etag=char(34)||hex(randomblob(16))||char(34) WHERE id=?", (nxt["id"],))
    return True


def list_history(conn: sqlite3.Connection, plan_id: str, limit: int = 50) -> list[RevisionSummary]:
    rows = conn.execute(
        "SELECT revision, updated_at, updated_by FROM plan_history WHERE plan_id=? ORDER BY revision DESC LIMIT ?",
        (plan_id, limit),
    ).fetchall()
    return [RevisionSummary(revision=r["revision"], updated_at=r["updated_at"], updated_by=r["updated_by"]) for r in rows]


def restore_revision(conn: sqlite3.Connection, plan_id: str, revision: int, actor: str) -> PlanEnvelope | None:
    row = conn.execute(
        "SELECT payload FROM plan_history WHERE plan_id=? AND revision=?",
        (plan_id, revision),
    ).fetchone()
    if not row:
        return None
    plan = SitePlan.model_validate_json(row["payload"])
    return save_plan(conn, plan_id, plan, actor)
