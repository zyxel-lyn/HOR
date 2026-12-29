"""Schema definition and versioned migrations for the mission store.

The schema lives in code (single source of truth) and is exported to
``docs/architecture/schema-v0.2.sql`` for review. Versioning is explicit so a
fixture database from an older version can be migrated, never silently
overwritten.
"""
from __future__ import annotations

import sqlite3

SCHEMA_VERSION = 3

_BASE = """
CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS missions (
    mission_id TEXT PRIMARY KEY, name TEXT NOT NULL, workspace TEXT NOT NULL,
    status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    deadline_at TEXT, max_tasks INTEGER, tasks_done INTEGER NOT NULL DEFAULT 0,
    reconciled_at TEXT, completed_at TEXT, note TEXT,
    runner_pid INTEGER, runner_created_ms INTEGER, report_path TEXT, report_sha256 TEXT,
    directive_path TEXT, directive_sha256 TEXT, plan_json TEXT, plan_path TEXT,
    compiled_at TEXT, compiled_by TEXT);

CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    title TEXT NOT NULL, instruction TEXT NOT NULL, deps TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 2, priority INTEGER NOT NULL DEFAULT 0,
    manifest_pos INTEGER NOT NULL DEFAULT 0, assigned_agent TEXT, resource_key TEXT,
    artifact_path TEXT, artifact_sha256 TEXT, verification_id TEXT, expected_content TEXT,
    inspection_required INTEGER NOT NULL DEFAULT 0, artifact_dir TEXT,
    adjudication TEXT, adjudicated_by TEXT, retry_policy TEXT NOT NULL DEFAULT 'never',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, finished_at TEXT, error TEXT,
    UNIQUE (mission_id, task_id));
CREATE INDEX IF NOT EXISTS idx_tasks_mission_status ON tasks(mission_id, status);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    attempt INTEGER NOT NULL, adapter TEXT NOT NULL, provider_model TEXT,
    worker_pid INTEGER, worker_started_at TEXT, worker_created_epoch_ms INTEGER,
    fencing_token INTEGER NOT NULL, status TEXT NOT NULL, exit_code INTEGER,
    agent_end INTEGER, final_stop_reason TEXT, result_ok INTEGER, outcome TEXT,
    answer_path TEXT, dispatch_attempted_at TEXT, error TEXT, attempt_original INTEGER,
    capture_complete INTEGER, capture_truncated INTEGER, capture_bytes INTEGER,
    capture_errors TEXT,
    owner_decision TEXT, owner_resolved_at TEXT,
    started_at TEXT NOT NULL, finished_at TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS uq_runs_active_attempt ON runs(task_id, attempt)
    WHERE status IN ('ACTIVE','DISPATCHED','WAITING','RUNNING');
CREATE INDEX IF NOT EXISTS idx_runs_task ON runs(task_id, attempt);
CREATE INDEX IF NOT EXISTS idx_runs_mission ON runs(mission_id);

CREATE TABLE IF NOT EXISTS leases (
    task_id TEXT PRIMARY KEY REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    owner_pid INTEGER NOT NULL, owner_created_epoch_ms INTEGER NOT NULL,
    fencing_token INTEGER NOT NULL, acquired_at TEXT NOT NULL,
    heartbeat_at TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS idx_leases_token ON leases(task_id, fencing_token);

CREATE TABLE IF NOT EXISTS fencing_counters (
    task_id TEXT PRIMARY KEY REFERENCES tasks(task_id) ON DELETE CASCADE,
    last_token INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS evidence (
    evidence_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    kind TEXT NOT NULL, path TEXT, sha256 TEXT, bytes INTEGER, source TEXT NOT NULL,
    fencing_token INTEGER, created_at TEXT NOT NULL, note TEXT);
CREATE INDEX IF NOT EXISTS idx_evidence_task ON evidence(task_id);

CREATE TABLE IF NOT EXISTS verifications (
    verification_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
    artifact_sha256 TEXT NOT NULL, machine_ok INTEGER NOT NULL,
    semantic_ok INTEGER NOT NULL, verifier TEXT NOT NULL, created_at TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS delivery_receipts (
    receipt_id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    kind TEXT NOT NULL, idempotency_key TEXT NOT NULL, payload_path TEXT,
    status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    transport_idempotent INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, updated_at TEXT, delivered_at TEXT, error TEXT,
    UNIQUE (mission_id, kind, idempotency_key));

CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
    mission_id TEXT, task_id TEXT, run_id TEXT, kind TEXT NOT NULL,
    from_state TEXT, to_state TEXT, actor TEXT NOT NULL, detail TEXT);
CREATE INDEX IF NOT EXISTS idx_events_mission ON events(mission_id, event_id);

CREATE TABLE IF NOT EXISTS resource_locks (
    resource_key TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    fencing_token INTEGER NOT NULL, acquired_at TEXT NOT NULL, expires_at TEXT NOT NULL);
"""

_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS trg_lease_task_must_match_run_ins
BEFORE INSERT ON leases FOR EACH ROW
WHEN (SELECT task_id FROM runs WHERE run_id = NEW.run_id) <> NEW.task_id
BEGIN SELECT RAISE(ABORT, 'lease run_id belongs to another task'); END;

CREATE TRIGGER IF NOT EXISTS trg_lease_task_must_match_run_upd
BEFORE UPDATE ON leases FOR EACH ROW
WHEN (SELECT task_id FROM runs WHERE run_id = NEW.run_id) <> NEW.task_id
BEGIN SELECT RAISE(ABORT, 'lease run_id belongs to another task'); END;

CREATE TRIGGER IF NOT EXISTS trg_lease_token_must_match_run
BEFORE INSERT ON leases FOR EACH ROW
WHEN (SELECT fencing_token FROM runs WHERE run_id = NEW.run_id) <> NEW.fencing_token
BEGIN SELECT RAISE(ABORT, 'lease fencing token does not match run'); END;

CREATE TRIGGER IF NOT EXISTS trg_lease_token_must_be_current
BEFORE INSERT ON leases FOR EACH ROW
WHEN NEW.fencing_token <> (SELECT COALESCE(MAX(last_token), -1) FROM fencing_counters
                           WHERE task_id = NEW.task_id)
BEGIN SELECT RAISE(ABORT, 'lease fencing token is not the current token: claim must take it from fencing_counters'); END;

CREATE TRIGGER IF NOT EXISTS trg_fencing_monotonic
BEFORE UPDATE ON fencing_counters FOR EACH ROW
WHEN NEW.last_token <= OLD.last_token
BEGIN SELECT RAISE(ABORT, 'fencing token must increase monotonically'); END;

CREATE TRIGGER IF NOT EXISTS trg_running_requires_identity
BEFORE UPDATE OF status ON runs FOR EACH ROW
WHEN NEW.status = 'RUNNING' AND (NEW.worker_pid IS NULL OR NEW.worker_created_epoch_ms IS NULL)
BEGIN SELECT RAISE(ABORT, 'RUNNING rejected: worker identity (pid, creation time) missing'); END;

CREATE TRIGGER IF NOT EXISTS trg_verified_requires_verification
BEFORE UPDATE OF status ON tasks FOR EACH ROW
WHEN NEW.status = 'VERIFIED' AND (NEW.verification_id IS NULL
     OR NOT EXISTS (SELECT 1 FROM verifications v WHERE v.verification_id = NEW.verification_id
                    AND v.task_id = NEW.task_id AND v.machine_ok = 1 AND v.semantic_ok = 1))
BEGIN SELECT RAISE(ABORT, 'VERIFIED rejected: no valid verification record'); END;

CREATE TRIGGER IF NOT EXISTS trg_na_requires_adjudication
BEFORE UPDATE OF status ON tasks FOR EACH ROW
WHEN NEW.status = 'NOT_APPLICABLE' AND (NEW.adjudication IS NULL OR NEW.adjudicated_by IS NULL)
BEGIN SELECT RAISE(ABORT, 'NOT_APPLICABLE rejected: adjudication required'); END;

CREATE TRIGGER IF NOT EXISTS trg_run_mission_consistency
BEFORE INSERT ON runs FOR EACH ROW
WHEN (SELECT mission_id FROM tasks WHERE task_id = NEW.task_id) <> NEW.mission_id
BEGIN SELECT RAISE(ABORT, 'run mission_id does not match task mission_id'); END;

CREATE TRIGGER IF NOT EXISTS trg_evidence_run_identity_ins
BEFORE INSERT ON evidence FOR EACH ROW
WHEN NEW.run_id IS NOT NULL AND (SELECT task_id FROM runs WHERE run_id = NEW.run_id) <> NEW.task_id
BEGIN SELECT RAISE(ABORT, 'evidence run_id belongs to another task'); END;

CREATE TRIGGER IF NOT EXISTS trg_evidence_run_identity_upd
BEFORE UPDATE ON evidence FOR EACH ROW
WHEN NEW.run_id IS NOT NULL AND (SELECT task_id FROM runs WHERE run_id = NEW.run_id) <> NEW.task_id
BEGIN SELECT RAISE(ABORT, 'evidence run_id belongs to another task'); END;

CREATE TRIGGER IF NOT EXISTS trg_verification_run_identity_ins
BEFORE INSERT ON verifications FOR EACH ROW
WHEN NEW.run_id IS NOT NULL AND (SELECT task_id FROM runs WHERE run_id = NEW.run_id) <> NEW.task_id
BEGIN SELECT RAISE(ABORT, 'verification run_id belongs to another task'); END;

CREATE TRIGGER IF NOT EXISTS trg_resource_lock_run_identity
BEFORE INSERT ON resource_locks FOR EACH ROW
WHEN (SELECT task_id FROM runs WHERE run_id = NEW.run_id) <> NEW.task_id
BEGIN SELECT RAISE(ABORT, 'resource lock run_id belongs to another task'); END;

CREATE TRIGGER IF NOT EXISTS trg_evidence_mission_consistency
BEFORE INSERT ON evidence FOR EACH ROW
WHEN (SELECT mission_id FROM tasks WHERE task_id = NEW.task_id) <> NEW.mission_id
BEGIN SELECT RAISE(ABORT, 'evidence mission_id does not match task mission_id'); END;

CREATE TRIGGER IF NOT EXISTS trg_verification_identity_consistency
BEFORE INSERT ON verifications FOR EACH ROW
WHEN NEW.run_id IS NOT NULL AND NOT EXISTS (
     SELECT 1 FROM runs r WHERE r.run_id = NEW.run_id AND r.task_id = NEW.task_id)
BEGIN SELECT RAISE(ABORT, 'verification run_id does not belong to task_id'); END;

CREATE TRIGGER IF NOT EXISTS trg_resource_lock_run_consistency
BEFORE INSERT ON resource_locks FOR EACH ROW
WHEN NOT EXISTS (SELECT 1 FROM runs r WHERE r.run_id = NEW.run_id
                 AND r.task_id = NEW.task_id AND r.fencing_token = NEW.fencing_token)
BEGIN SELECT RAISE(ABORT, 'resource lock run/task/token do not match'); END;

CREATE TRIGGER IF NOT EXISTS trg_tasks_touch
AFTER UPDATE ON tasks FOR EACH ROW
BEGIN UPDATE tasks SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE task_id = NEW.task_id; END;
"""


_DOC_HEADER = (
    "-- HOR v0.2 persistent mission store (SQLite)\n"
    "-- GENERATED from src/hor/mission/schema.py (schema_version {version}). Do not edit by hand.\n"
    "-- Review artifact for docs; the code is the single source of truth.\n"
    "PRAGMA foreign_keys = ON;\n"
)


def _split_statements(script: str) -> list[str]:
    """Split a DDL script into complete statements, SQLite-aware (no regex)."""
    out: list[str] = []
    buf: list[str] = []
    for line in script.splitlines():
        if not buf and (not line.strip() or line.lstrip().startswith("--")):
            continue
        buf.append(line)
        candidate = "\n".join(buf)
        if candidate.rstrip().endswith(";") and sqlite3.complete_statement(candidate):
            out.append(candidate.strip())
            buf = []
    if buf:
        raise sqlite3.OperationalError(f"incomplete DDL statement: {buf[0]!r}")
    return out


def _statement_kind(statement: str) -> str:
    words = statement.split()[:3]
    if words and words[0].upper() == "PRAGMA":
        return "pragma"
    keyword = words[1].upper() if len(words) > 1 else ""
    if keyword == "TABLE":
        return "table"
    if keyword == "INDEX" or (keyword == "UNIQUE" and words[2].upper() == "INDEX"):
        return "index"
    if keyword == "TRIGGER":
        return "trigger"
    raise ValueError(f"unknown DDL statement: {statement.splitlines()[0]!r}")


def render_ddl() -> str:
    """The full schema as executable SQL: tables, then indexes, then triggers.

    Built from the same _BASE/_TRIGGERS strings the runtime applies, so the
    review document ``docs/architecture/schema-v0.2.sql`` cannot drift from
    the code and the SQL literals are not duplicated anywhere.
    """
    statements = _split_statements(_BASE) + _split_statements(_TRIGGERS)
    order = ("table", "index", "trigger")
    kinds = [_statement_kind(s) for s in statements]
    unknown = sorted({k for k in kinds} - set(order))
    if unknown:
        raise ValueError(f"DDL statements of unrenderable kind: {unknown}")
    body = "\n\n".join(
        statement
        for kind in order
        for statement in statements
        if _statement_kind(statement) == kind)
    return _DOC_HEADER.format(version=SCHEMA_VERSION) + "\n" + body + "\n"


_TABLE_ORDER = ("missions", "tasks", "runs", "leases", "fencing_counters", "evidence",
                "verifications", "delivery_receipts", "events", "resource_locks")


def _expected_columns() -> dict[str, list[tuple[str, str]]]:
    """(column, declared type) per table, read from the canonical _BASE DDL."""
    con = sqlite3.connect(":memory:")
    try:
        con.executescript(_BASE)
        out = {}
        for table in _TABLE_ORDER:
            out[table] = [(r[1], r[2].upper()) for r in con.execute(f"PRAGMA table_info({table})")]
        return out
    finally:
        con.close()


def missing_columns(con: sqlite3.Connection) -> dict[str, list[str]]:
    """Columns the canonical schema declares but this database lacks."""
    out: dict[str, list[str]] = {}
    for table, expected in _expected_columns().items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if not have:
            continue  # table absent: _BASE creates it (CREATE TABLE IF NOT EXISTS)
        missing = [name for name, _ in expected if name not in have]
        if missing:
            out[table] = missing
    return out


def apply_schema(con: sqlite3.Connection) -> None:
    """Bring the database to the latest schema (idempotent).

    A database that predates ``schema_meta`` (or carries an older version) is
    migrated by column completeness, not by trusting the version number alone.
    An unsupported/newer version is rejected instead of silently upgraded.
    """
    exists = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'").fetchone()
    current = 0
    if exists is not None:
        current = installed_version(con)
        if current > SCHEMA_VERSION:
            raise sqlite3.DatabaseError(
                f"schema versi {current} tidak didukung (maksimum {SCHEMA_VERSION}): "
                "database dibuat oleh versi yang lebih baru")
    con.executescript(_BASE)          # missing tables only
    # Completeness, not the version number, decides whether to migrate:
    # a database can claim the latest version while a column is missing (HOR-019).
    if current < SCHEMA_VERSION or missing_columns(con):
        migrate(con, current)        # adds missing columns, then bumps the version
    con.executescript(_TRIGGERS)      # after migration: triggers reference new columns
    remaining = missing_columns(con)
    if remaining:
        raise sqlite3.DatabaseError(f"skema tidak lengkap setelah migrasi: {remaining}")
    if installed_version(con) != SCHEMA_VERSION:
        raise sqlite3.DatabaseError(
            f"versi skema {installed_version(con)} != {SCHEMA_VERSION}")


def installed_version(con: sqlite3.Connection) -> int:
    row = con.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    return int(row[0]) if row else 0


# Defaults that existing rows must actually have after a migration. A column
# that exists but is NULL for legacy rows is not a migrated database (HOR-025).
_REQUIRED_DEFAULTS = {
    "tasks": {"priority": "0", "manifest_pos": "0", "retry_policy": "'NEVER'"},
    "missions": {"tasks_done": "0"},
}


def _backfill_and_validate(con: sqlite3.Connection) -> None:
    """Fill defaults in legacy rows, then prove the result is usable.

    Raises sqlite3.DatabaseError when a required value still cannot be
    established: an explicitly refused migration is better than a database that
    reports a version it cannot honour.
    """
    for table, cols in _REQUIRED_DEFAULTS.items():
        present = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col, default in cols.items():
            if col not in present:
                continue
            con.execute(f"UPDATE {table} SET {col} = {default} WHERE {col} IS NULL")
            left = con.execute(f"SELECT COUNT(*) FROM {table} WHERE {col} IS NULL").fetchone()[0]
            if left:
                raise sqlite3.DatabaseError(
                    f"migrasi tidak aman: {table}.{col} masih NULL pada {left} baris")
    # The schema must also be able to hold the canonical constraints.
    bad = con.execute("SELECT COUNT(*) FROM tasks WHERE status IS NULL OR mission_id IS NULL").fetchone()[0]
    if bad:
        raise sqlite3.DatabaseError(f"migrasi tidak aman: {bad} task tanpa identitas/status")


def migrate(con: sqlite3.Connection, from_version: int) -> int:
    """Apply migrations in order. Returns the resulting version.

    Runs in one transaction when the caller is not already in one: either the
    whole migration is applied or none of it is.

    v2 -> v3: add dispatch marker, retry policy, fencing counters, resource locks.
    Unknown/older versions are handled by column completeness, so a database
    without ``schema_meta`` is upgraded for real instead of being trusted.
    """
    if from_version > SCHEMA_VERSION:
        raise sqlite3.DatabaseError(f"schema versi {from_version} tidak didukung")
    own_txn = not con.in_transaction
    if own_txn:
        con.execute("BEGIN IMMEDIATE")
    try:
        expected = _expected_columns()
        for table, columns in missing_columns(con).items():
            declarations = dict(expected[table])
            for col in columns:
                decl = declarations[col]
                if "NOT NULL" in decl and "DEFAULT" not in decl:
                    raise sqlite3.DatabaseError(
                        f"kolom wajib {table}.{col} tidak dapat ditambahkan secara aman")
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        # HOR-025: SQLite's ADD COLUMN keeps NOT NULL/DEFAULT only for columns that
        # declare them, and existing rows silently get NULL. Backfill and validate
        # the ACTUAL schema instead of trusting that the column name now exists.
        _backfill_and_validate(con)
        con.execute("INSERT OR IGNORE INTO schema_meta VALUES ('schema_version', '0')")
        con.execute("UPDATE schema_meta SET value=? WHERE key='schema_version'",
                    (str(SCHEMA_VERSION),))
        if own_txn:
            con.execute("COMMIT")
    except BaseException:
        if own_txn:
            con.execute("ROLLBACK")
        raise
    return SCHEMA_VERSION
