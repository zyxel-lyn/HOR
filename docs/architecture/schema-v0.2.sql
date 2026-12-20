-- HOR v0.2 persistent mission store (SQLite) -- WP-02R corrected design
-- schema_version: 2
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('schema_version', '2');

-- ---------------------------------------------------------------- missions
CREATE TABLE IF NOT EXISTS missions (
    mission_id     TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    workspace      TEXT NOT NULL,
    status         TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    deadline_at    TEXT,
    max_tasks      INTEGER,
    tasks_done     INTEGER NOT NULL DEFAULT 0,
    reconciled_at  TEXT,
    completed_at   TEXT,
    note           TEXT
);

-- ------------------------------------------------------------------- tasks
CREATE TABLE IF NOT EXISTS tasks (
    task_id         TEXT PRIMARY KEY,
    mission_id      TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    title           TEXT NOT NULL,
    instruction     TEXT NOT NULL,
    deps            TEXT NOT NULL DEFAULT '[]',   -- JSON array of task_id
    status          TEXT NOT NULL,
    attempts        INTEGER NOT NULL DEFAULT 0,
    max_attempts    INTEGER NOT NULL DEFAULT 2,
    priority        INTEGER NOT NULL DEFAULT 0,
    manifest_pos    INTEGER NOT NULL DEFAULT 0,
    assigned_agent  TEXT,                         -- omp | rea | hermes
    resource_key    TEXT,                         -- resource lock identity
    artifact_path   TEXT,
    artifact_sha256 TEXT,
    verification_id TEXT,                         -- required for VERIFIED
    adjudication    TEXT,                         -- required for NOT_APPLICABLE
    adjudicated_by  TEXT,
    retry_policy    TEXT NOT NULL DEFAULT 'never',  -- HOR-003: never|idempotent|no_side_effect
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    finished_at     TEXT,
    error           TEXT,
    UNIQUE (mission_id, task_id)
);
CREATE INDEX IF NOT EXISTS idx_tasks_mission_status ON tasks(mission_id, status);

-- -------------------------------------------------------------------- runs
-- Identity is the WORKER, never the caller.
CREATE TABLE IF NOT EXISTS runs (
    run_id            TEXT PRIMARY KEY,
    task_id           TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    mission_id        TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    attempt           INTEGER NOT NULL,
    adapter           TEXT NOT NULL,
    provider_model    TEXT,
    worker_pid        INTEGER,
    worker_started_at TEXT,
    worker_created_epoch_ms INTEGER,
    fencing_token     INTEGER NOT NULL,
    status            TEXT NOT NULL,
    exit_code         INTEGER,
    agent_end         INTEGER,
    final_stop_reason TEXT,
    result_ok         INTEGER,                    -- execution success only
    outcome           TEXT,                       -- SUCCESS|EMPTY|FAILED|UNKNOWN|...
    answer_path       TEXT,
    dispatch_attempted_at TEXT,                  -- HOR-008: set BEFORE spawn
    error             TEXT,
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    UNIQUE (task_id, attempt)
);
CREATE INDEX IF NOT EXISTS idx_runs_task ON runs(task_id, attempt);
CREATE INDEX IF NOT EXISTS idx_runs_mission ON runs(mission_id);

-- ------------------------------------------------------------------ leases
CREATE TABLE IF NOT EXISTS leases (
    task_id        TEXT PRIMARY KEY REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id         TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    owner_pid      INTEGER NOT NULL,
    owner_created_epoch_ms INTEGER NOT NULL,       -- HOR-008: never trust a bare PID
    fencing_token  INTEGER NOT NULL,
    acquired_at    TEXT NOT NULL,
    heartbeat_at   TEXT NOT NULL,
    expires_at     TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_leases_token ON leases(task_id, fencing_token);

-- Fencing counter: the source of monotonically increasing tokens (HOR-004).
CREATE TABLE IF NOT EXISTS fencing_counters (
    task_id       TEXT PRIMARY KEY REFERENCES tasks(task_id) ON DELETE CASCADE,
    last_token    INTEGER NOT NULL DEFAULT 0,
    updated_at    TEXT NOT NULL
);

-- ---------------------------------------------------------------- evidence
CREATE TABLE IF NOT EXISTS evidence (
    evidence_id    TEXT PRIMARY KEY,
    task_id        TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id         TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
    mission_id     TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    kind           TEXT NOT NULL,
    path           TEXT,
    sha256         TEXT,
    bytes          INTEGER,
    source         TEXT NOT NULL,
    fencing_token  INTEGER,                       -- which run produced it
    created_at     TEXT NOT NULL,
    note           TEXT
);
CREATE INDEX IF NOT EXISTS idx_evidence_task ON evidence(task_id);

-- verification records: VERIFIED is impossible without one (guard in DB).
CREATE TABLE IF NOT EXISTS verifications (
    verification_id TEXT PRIMARY KEY,
    task_id         TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id          TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
    artifact_sha256 TEXT NOT NULL,
    machine_ok      INTEGER NOT NULL,
    semantic_ok     INTEGER NOT NULL,
    verifier        TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

-- ------------------------------------------------------- delivery receipts
-- HOR-007: a unique key is not proof of delivery. Lifecycle is explicit.
CREATE TABLE IF NOT EXISTS delivery_receipts (
    receipt_id      TEXT PRIMARY KEY,
    mission_id      TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    kind            TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    payload_path    TEXT,
    status          TEXT NOT NULL,      -- pending|delivered|failed|unknown
    attempts        INTEGER NOT NULL DEFAULT 0,
    transport_idempotent INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    updated_at      TEXT,
    delivered_at    TEXT,
    error           TEXT,
    UNIQUE (mission_id, kind, idempotency_key)
);

-- ---------------------------------------------------------------- events
CREATE TABLE IF NOT EXISTS events (
    event_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT NOT NULL,
    mission_id  TEXT,
    task_id     TEXT,
    run_id      TEXT,
    kind        TEXT NOT NULL,
    from_state  TEXT,
    to_state    TEXT,
    actor       TEXT NOT NULL,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_mission ON events(mission_id, event_id);

-- --------------------------------------------------------- resource locks
CREATE TABLE IF NOT EXISTS resource_locks (
    resource_key TEXT PRIMARY KEY,
    task_id      TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id       TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    fencing_token INTEGER NOT NULL,
    acquired_at  TEXT NOT NULL,
    expires_at   TEXT NOT NULL
);

-- --------------------------------------------------------------- triggers
-- HOR-004: a lease may only be created with the CURRENT (highest) token.
CREATE TRIGGER IF NOT EXISTS trg_lease_token_must_match_run
BEFORE INSERT ON leases
FOR EACH ROW
WHEN (SELECT fencing_token FROM runs WHERE run_id = NEW.run_id) <> NEW.fencing_token
BEGIN
    SELECT RAISE(ABORT, 'lease fencing token does not match run');
END;

CREATE TRIGGER IF NOT EXISTS trg_lease_token_must_be_current
BEFORE INSERT ON leases
FOR EACH ROW
WHEN NEW.fencing_token <> (SELECT COALESCE(MAX(last_token), -1) FROM fencing_counters
                           WHERE task_id = NEW.task_id)
BEGIN
    SELECT RAISE(ABORT, 'lease fencing token is not the current token: claim must take it from fencing_counters');
END;

-- Tokens only move forward.
CREATE TRIGGER IF NOT EXISTS trg_fencing_monotonic
BEFORE UPDATE ON fencing_counters
FOR EACH ROW
WHEN NEW.last_token <= OLD.last_token
BEGIN
    SELECT RAISE(ABORT, 'fencing token must increase monotonically');
END;

-- HOR-001: RUNNING requires a complete worker identity.
CREATE TRIGGER IF NOT EXISTS trg_running_requires_identity
BEFORE UPDATE OF status ON runs
FOR EACH ROW
WHEN NEW.status = 'RUNNING' AND (NEW.worker_pid IS NULL OR NEW.worker_created_epoch_ms IS NULL)
BEGIN
    SELECT RAISE(ABORT, 'RUNNING rejected: worker identity (pid, creation time) missing');
END;

-- VERIFIED requires a persisted verification record.
CREATE TRIGGER IF NOT EXISTS trg_verified_requires_verification
BEFORE UPDATE OF status ON tasks
FOR EACH ROW
WHEN NEW.status = 'VERIFIED' AND (NEW.verification_id IS NULL
     OR NOT EXISTS (SELECT 1 FROM verifications v WHERE v.verification_id = NEW.verification_id
                    AND v.task_id = NEW.task_id AND v.machine_ok = 1 AND v.semantic_ok = 1))
BEGIN
    SELECT RAISE(ABORT, 'VERIFIED rejected: no valid verification record');
END;

-- NOT_APPLICABLE requires adjudication.
CREATE TRIGGER IF NOT EXISTS trg_na_requires_adjudication
BEFORE UPDATE OF status ON tasks
FOR EACH ROW
WHEN NEW.status = 'NOT_APPLICABLE' AND (NEW.adjudication IS NULL OR NEW.adjudicated_by IS NULL)
BEGIN
    SELECT RAISE(ABORT, 'NOT_APPLICABLE rejected: adjudication required');
END;

-- A run's mission must match its task's mission (cross-mission mismatch).
CREATE TRIGGER IF NOT EXISTS trg_run_mission_consistency
BEFORE INSERT ON runs
FOR EACH ROW
WHEN (SELECT mission_id FROM tasks WHERE task_id = NEW.task_id) <> NEW.mission_id
BEGIN
    SELECT RAISE(ABORT, 'run mission_id does not match task mission_id');
END;

-- Evidence's mission must match its task's mission.
CREATE TRIGGER IF NOT EXISTS trg_evidence_mission_consistency
BEFORE INSERT ON evidence
FOR EACH ROW
WHEN (SELECT mission_id FROM tasks WHERE task_id = NEW.task_id) <> NEW.mission_id
BEGIN
    SELECT RAISE(ABORT, 'evidence mission_id does not match task mission_id');
END;

CREATE TRIGGER IF NOT EXISTS trg_tasks_touch
AFTER UPDATE ON tasks
FOR EACH ROW
BEGIN
    UPDATE tasks SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE task_id = NEW.task_id;
END;
