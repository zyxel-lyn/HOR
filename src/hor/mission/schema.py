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
    reconciled_at TEXT, completed_at TEXT, note TEXT);

CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    title TEXT NOT NULL, instruction TEXT NOT NULL, deps TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 2, priority INTEGER NOT NULL DEFAULT 0,
    manifest_pos INTEGER NOT NULL DEFAULT 0, assigned_agent TEXT, resource_key TEXT,
    artifact_path TEXT, artifact_sha256 TEXT, verification_id TEXT,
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
    answer_path TEXT, dispatch_attempted_at TEXT, error TEXT,
    started_at TEXT NOT NULL, finished_at TEXT, UNIQUE (task_id, attempt));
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

CREATE TRIGGER IF NOT EXISTS trg_evidence_mission_consistency
BEFORE INSERT ON evidence FOR EACH ROW
WHEN (SELECT mission_id FROM tasks WHERE task_id = NEW.task_id) <> NEW.mission_id
BEGIN SELECT RAISE(ABORT, 'evidence mission_id does not match task mission_id'); END;

CREATE TRIGGER IF NOT EXISTS trg_tasks_touch
AFTER UPDATE ON tasks FOR EACH ROW
BEGIN UPDATE tasks SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE task_id = NEW.task_id; END;
"""


def apply_schema(con: sqlite3.Connection) -> None:
    """Create the schema at the latest version (idempotent)."""
    con.executescript(_BASE)
    con.executescript(_TRIGGERS)
    row = con.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    if row is None:
        con.execute("INSERT INTO schema_meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    elif int(row[0]) < SCHEMA_VERSION:
        migrate(con, int(row[0]))


def installed_version(con: sqlite3.Connection) -> int:
    row = con.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    return int(row[0]) if row else 0


def migrate(con: sqlite3.Connection, from_version: int) -> int:
    """Apply migrations in order. Returns the resulting version.

    v2 -> v3: add dispatch marker, retry policy, fencing counters, resource locks.
    """
    v = from_version
    if v < 3:
        cols = {r[1] for r in con.execute("PRAGMA table_info(runs)")}
        if "dispatch_attempted_at" not in cols:
            con.execute("ALTER TABLE runs ADD COLUMN dispatch_attempted_at TEXT")
        tcols = {r[1] for r in con.execute("PRAGMA table_info(tasks)")}
        if "retry_policy" not in tcols:
            con.execute("ALTER TABLE tasks ADD COLUMN retry_policy TEXT NOT NULL DEFAULT 'never'")
        v = 3
    con.execute("UPDATE schema_meta SET value=? WHERE key='schema_version'", (str(v),))
    return v
