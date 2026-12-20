-- HOR v0.2 persistent mission store (SQLite)
-- Design only (WP-02). Applied by the runner at startup with PRAGMA journal_mode=WAL.
PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------- missions
CREATE TABLE IF NOT EXISTS missions (
    mission_id     TEXT PRIMARY KEY,          -- uuid4
    name           TEXT NOT NULL,
    workspace      TEXT NOT NULL,             -- absolute path
    status         TEXT NOT NULL,             -- MISSION_STATES
    created_at     TEXT NOT NULL,             -- ISO-8601 UTC
    updated_at     TEXT NOT NULL,
    deadline_at    TEXT,                     -- bounded execution
    max_tasks      INTEGER,                  -- bounded execution
    tasks_done     INTEGER NOT NULL DEFAULT 0,
    reconciled_at  TEXT,                     -- final reconciliation stamp
    completed_at   TEXT,
    note           TEXT
);

-- ------------------------------------------------------------------- tasks
CREATE TABLE IF NOT EXISTS tasks (
    task_id        TEXT PRIMARY KEY,          -- stable id, e.g. REQ-012 or uuid
    mission_id     TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    title          TEXT NOT NULL,
    instruction    TEXT NOT NULL,
    deps           TEXT NOT NULL DEFAULT '[]',-- JSON array of task_id
    status         TEXT NOT NULL,             -- TASK_STATES
    attempts       INTEGER NOT NULL DEFAULT 0,
    max_attempts   INTEGER NOT NULL DEFAULT 2,
    artifact_path  TEXT,                      -- required for VERIFIED
    artifact_sha256 TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    finished_at    TEXT,
    error          TEXT,
    UNIQUE (mission_id, task_id)
);
CREATE INDEX IF NOT EXISTS idx_tasks_mission_status ON tasks(mission_id, status);

-- -------------------------------------------------------------------- runs
-- One row per worker dispatch attempt. Identity is the WORKER, never the caller.
CREATE TABLE IF NOT EXISTS runs (
    run_id           TEXT PRIMARY KEY,        -- uuid4, run identity
    task_id          TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    mission_id       TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    attempt          INTEGER NOT NULL,
    adapter          TEXT NOT NULL,          -- omp | rea | hermes
    provider_model   TEXT,                   -- e.g. hrt/deepseek-v4.1-flash-1214
    worker_pid       INTEGER,                -- REAL worker pid (not the gateway)
    worker_started_at TEXT,                  -- process creation time, ISO UTC
    worker_created_epoch_ms INTEGER,          -- raw creation time used to detect PID reuse
    fencing_token    INTEGER NOT NULL,        -- monotonic, see leases
    status           TEXT NOT NULL,          -- RUN_STATES
    exit_code        INTEGER,
    agent_end        INTEGER,                -- 0/1/null
    final_stop_reason TEXT,
    result_ok        INTEGER,                -- RunResult.ok (execution success only)
    answer_path      TEXT,                   -- large output kept on disk
    error            TEXT,
    started_at       TEXT NOT NULL,
    finished_at      TEXT,
    UNIQUE (task_id, attempt)
);
CREATE INDEX IF NOT EXISTS idx_runs_task ON runs(task_id, attempt);

-- ------------------------------------------------------------------ leases
-- Exactly one live lease per task. Fencing token invalidates stale holders.
CREATE TABLE IF NOT EXISTS leases (
    task_id        TEXT PRIMARY KEY REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id         TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    owner_pid      INTEGER NOT NULL,          -- runner pid that holds it
    fencing_token  INTEGER NOT NULL,          -- must match runs.fencing_token
    acquired_at    TEXT NOT NULL,
    heartbeat_at   TEXT NOT NULL,
    expires_at     TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_leases_token ON leases(task_id, fencing_token);

-- ---------------------------------------------------------------- evidence
-- Proof attached to a task/run; content is hashed, never invented.
CREATE TABLE IF NOT EXISTS evidence (
    evidence_id    TEXT PRIMARY KEY,
    task_id        TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id         TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
    kind           TEXT NOT NULL,             -- artifact | log | mcp_response | identity
    path           TEXT,
    sha256         TEXT,
    bytes          INTEGER,
    source         TEXT NOT NULL,             -- who produced it: omp | rea | hermes | kernel
    created_at     TEXT NOT NULL,
    note           TEXT
);
CREATE INDEX IF NOT EXISTS idx_evidence_task ON evidence(task_id);

-- ------------------------------------------------------- delivery receipts
-- Idempotent delivery: the same (mission, kind, key) is delivered exactly once.
CREATE TABLE IF NOT EXISTS delivery_receipts (
    receipt_id     TEXT PRIMARY KEY,
    mission_id     TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    kind           TEXT NOT NULL,             -- task_result | final_report | alert
    idempotency_key TEXT NOT NULL,            -- e.g. task_id:attempt:VERIFIED
    payload_path   TEXT,
    status         TEXT NOT NULL,             -- pending | delivered | failed
    attempts       INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    delivered_at   TEXT,
    error          TEXT,
    UNIQUE (mission_id, kind, idempotency_key)
);

-- ---------------------------------------------------------------- events
-- Append-only audit trail: every state transition with actor and reason.
CREATE TABLE IF NOT EXISTS events (
    event_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at             TEXT NOT NULL,
    mission_id     TEXT,
    task_id        TEXT,
    run_id         TEXT,
    kind           TEXT NOT NULL,             -- transition | recovery | error | delivery
    from_state     TEXT,
    to_state       TEXT,
    actor          TEXT NOT NULL,             -- runner | watchdog | hermes | owner
    detail         TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_mission ON events(mission_id, event_id);

-- --------------------------------------------------------------- triggers
-- Reject a lease whose fencing token does not match its run (atomic claim guard).
CREATE TRIGGER IF NOT EXISTS trg_lease_token_must_match_run
BEFORE INSERT ON leases
FOR EACH ROW
WHEN (SELECT fencing_token FROM runs WHERE run_id = NEW.run_id) <> NEW.fencing_token
BEGIN
    SELECT RAISE(ABORT, 'lease fencing token does not match run');
END;

-- Keep updated_at honest on tasks.
CREATE TRIGGER IF NOT EXISTS trg_tasks_touch
AFTER UPDATE ON tasks
FOR EACH ROW
BEGIN
    UPDATE tasks SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE task_id = NEW.task_id;
END;
