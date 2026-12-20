-- HOR v0.2 persistent mission store (SQLite)
-- GENERATED from src/hor/mission/schema.py (schema_version 3). Do not edit by hand.
-- Review artifact for docs; the code is the single source of truth.
PRAGMA foreign_keys = ON;

CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE missions (
    mission_id TEXT PRIMARY KEY, name TEXT NOT NULL, workspace TEXT NOT NULL,
    status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    deadline_at TEXT, max_tasks INTEGER, tasks_done INTEGER NOT NULL DEFAULT 0,
    reconciled_at TEXT, completed_at TEXT, note TEXT);

CREATE TABLE tasks (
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

CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    attempt INTEGER NOT NULL, adapter TEXT NOT NULL, provider_model TEXT,
    worker_pid INTEGER, worker_started_at TEXT, worker_created_epoch_ms INTEGER,
    fencing_token INTEGER NOT NULL, status TEXT NOT NULL, exit_code INTEGER,
    agent_end INTEGER, final_stop_reason TEXT, result_ok INTEGER, outcome TEXT,
    answer_path TEXT, dispatch_attempted_at TEXT, error TEXT,
    started_at TEXT NOT NULL, finished_at TEXT, UNIQUE (task_id, attempt));

CREATE TABLE leases (
    task_id TEXT PRIMARY KEY REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    owner_pid INTEGER NOT NULL, owner_created_epoch_ms INTEGER NOT NULL,
    fencing_token INTEGER NOT NULL, acquired_at TEXT NOT NULL,
    heartbeat_at TEXT NOT NULL, expires_at TEXT NOT NULL);

CREATE TABLE fencing_counters (
    task_id TEXT PRIMARY KEY REFERENCES tasks(task_id) ON DELETE CASCADE,
    last_token INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);

CREATE TABLE evidence (
    evidence_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    kind TEXT NOT NULL, path TEXT, sha256 TEXT, bytes INTEGER, source TEXT NOT NULL,
    fencing_token INTEGER, created_at TEXT NOT NULL, note TEXT);

CREATE TABLE verifications (
    verification_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
    artifact_sha256 TEXT NOT NULL, machine_ok INTEGER NOT NULL,
    semantic_ok INTEGER NOT NULL, verifier TEXT NOT NULL, created_at TEXT NOT NULL);

CREATE TABLE delivery_receipts (
    receipt_id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    kind TEXT NOT NULL, idempotency_key TEXT NOT NULL, payload_path TEXT,
    status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    transport_idempotent INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, updated_at TEXT, delivered_at TEXT, error TEXT,
    UNIQUE (mission_id, kind, idempotency_key));

CREATE TABLE events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
    mission_id TEXT, task_id TEXT, run_id TEXT, kind TEXT NOT NULL,
    from_state TEXT, to_state TEXT, actor TEXT NOT NULL, detail TEXT);

CREATE TABLE resource_locks (
    resource_key TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    fencing_token INTEGER NOT NULL, acquired_at TEXT NOT NULL, expires_at TEXT NOT NULL);

CREATE INDEX idx_tasks_mission_status ON tasks(mission_id, status);

CREATE INDEX idx_runs_task ON runs(task_id, attempt);

CREATE INDEX idx_runs_mission ON runs(mission_id);

CREATE UNIQUE INDEX idx_leases_token ON leases(task_id, fencing_token);

CREATE INDEX idx_evidence_task ON evidence(task_id);

CREATE INDEX idx_events_mission ON events(mission_id, event_id);

CREATE TRIGGER trg_lease_token_must_match_run
BEFORE INSERT ON leases FOR EACH ROW
WHEN (SELECT fencing_token FROM runs WHERE run_id = NEW.run_id) <> NEW.fencing_token
BEGIN SELECT RAISE(ABORT, 'lease fencing token does not match run'); END;

CREATE TRIGGER trg_lease_token_must_be_current
BEFORE INSERT ON leases FOR EACH ROW
WHEN NEW.fencing_token <> (SELECT COALESCE(MAX(last_token), -1) FROM fencing_counters
                           WHERE task_id = NEW.task_id)
BEGIN SELECT RAISE(ABORT, 'lease fencing token is not the current token: claim must take it from fencing_counters'); END;

CREATE TRIGGER trg_fencing_monotonic
BEFORE UPDATE ON fencing_counters FOR EACH ROW
WHEN NEW.last_token <= OLD.last_token
BEGIN SELECT RAISE(ABORT, 'fencing token must increase monotonically'); END;

CREATE TRIGGER trg_running_requires_identity
BEFORE UPDATE OF status ON runs FOR EACH ROW
WHEN NEW.status = 'RUNNING' AND (NEW.worker_pid IS NULL OR NEW.worker_created_epoch_ms IS NULL)
BEGIN SELECT RAISE(ABORT, 'RUNNING rejected: worker identity (pid, creation time) missing'); END;

CREATE TRIGGER trg_verified_requires_verification
BEFORE UPDATE OF status ON tasks FOR EACH ROW
WHEN NEW.status = 'VERIFIED' AND (NEW.verification_id IS NULL
     OR NOT EXISTS (SELECT 1 FROM verifications v WHERE v.verification_id = NEW.verification_id
                    AND v.task_id = NEW.task_id AND v.machine_ok = 1 AND v.semantic_ok = 1))
BEGIN SELECT RAISE(ABORT, 'VERIFIED rejected: no valid verification record'); END;

CREATE TRIGGER trg_na_requires_adjudication
BEFORE UPDATE OF status ON tasks FOR EACH ROW
WHEN NEW.status = 'NOT_APPLICABLE' AND (NEW.adjudication IS NULL OR NEW.adjudicated_by IS NULL)
BEGIN SELECT RAISE(ABORT, 'NOT_APPLICABLE rejected: adjudication required'); END;

CREATE TRIGGER trg_run_mission_consistency
BEFORE INSERT ON runs FOR EACH ROW
WHEN (SELECT mission_id FROM tasks WHERE task_id = NEW.task_id) <> NEW.mission_id
BEGIN SELECT RAISE(ABORT, 'run mission_id does not match task mission_id'); END;

CREATE TRIGGER trg_evidence_mission_consistency
BEFORE INSERT ON evidence FOR EACH ROW
WHEN (SELECT mission_id FROM tasks WHERE task_id = NEW.task_id) <> NEW.mission_id
BEGIN SELECT RAISE(ABORT, 'evidence mission_id does not match task mission_id'); END;

CREATE TRIGGER trg_tasks_touch
AFTER UPDATE ON tasks FOR EACH ROW
BEGIN UPDATE tasks SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE task_id = NEW.task_id; END;
