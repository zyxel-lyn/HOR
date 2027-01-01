"""Persistent mission store on SQLite (Herompea v0.2, WP-03).

Every state change runs inside a single transaction. Where the database can
enforce an invariant (fencing, identity, verification, adjudication, foreign
keys, idempotent receipts) it does, and Python guards stay as a second layer.

Concurrency model: WAL + ``BEGIN IMMEDIATE`` for writers, a bounded busy
timeout, and short transactions. Claims are serialised by the database lock,
so two connections or two processes cannot claim the same task.
"""
from __future__ import annotations

import os

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

try:                                    # paket: hor.mission.store
    from .failure_cause import FailureCause, classify_cause
except ImportError:                     # dijalankan sebagai skrip lepas
    from failure_cause import FailureCause, classify_cause  # type: ignore
from .states import (
    OWNER_ACTORS, GuardError, MissionState, TaskState, WorkerIdentity, guard_not_applicable,
    guard_task_running, guard_verified, guard_worker_mutation, mission,
    mission_may_complete,
)
from .worker import Outcome, RetryPolicy, classify, may_retry

SCHEMA_VERSION = 3
DEFAULT_LEASE_SECONDS = 30 * 60
DEFAULT_BUSY_TIMEOUT_MS = 5000

# Worker identities: a worker cannot verify its own output (HOR-022).
WORKER_IDENTITIES = {"omp", "rea", "hermes"}
EXITED = "EXITED"
# Task states from which no further automatic work can happen.
TERMINAL_TASK_STATES = {TaskState.VERIFIED, TaskState.PARTIAL, TaskState.BLOCKED,
                        TaskState.NOT_APPLICABLE, TaskState.CANCELLED}

# Run lifecycle statuses in which a run still owns its lease.
ACTIVE_RUN_STATUSES = ("DISPATCHED", "RUNNING")

# Delivery receipt lifecycle: pending -> delivered | failed | unknown.
# delivered is terminal; failed/unknown may be retried back to pending.
RECEIPT_STATUSES = ("pending", "delivered", "failed", "unknown")
RECEIPT_ALLOWED = {
    "pending": {"delivered", "failed", "unknown"},
    "delivered": set(),
    "failed": {"pending", "delivered"},
    "unknown": {"pending", "delivered"},
}

_RECONCILABLE = {MissionState.RECONCILING, MissionState.COMPLETED,
                 MissionState.COMPLETED_WITH_LIMITATIONS, MissionState.FAILED}
_MISSION_TERMINAL = {MissionState.COMPLETED, MissionState.COMPLETED_WITH_LIMITATIONS,
                     MissionState.FAILED, MissionState.STOPPED}

# task_to() may only use these transitions; the rest need a guarded method
# (claim, record_identity, finish_run, verify_and_attach).
_GUARDED_TASK_TARGETS = {TaskState.CLAIMED, TaskState.DISPATCHED, TaskState.RUNNING,
                         TaskState.VERIFYING, TaskState.VERIFIED}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _plus(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def _parse_ts(value: str) -> datetime:
    """Parse a stored ISO timestamp; naive values are taken as UTC."""
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def format_inspection_gaps(gaps: list[tuple[str, str]]) -> str:
    """``A (reason), B (reason)`` — task ids kept first, fail-closed reasons visible."""
    return ", ".join(f"{tid} ({reason})" for tid, reason in gaps)


class StoreError(RuntimeError):
    """Raised for store-level contract violations."""


class BudgetExhausted(StoreError):
    """A bounded stop, not a failure: invocation budget or mission deadline.

    The runner treats this as the legitimate end of a bounded invocation
    (BOUNDED, exit 0), unlike every other claim refusal which is material.
    """


class ClaimContention(StoreError):
    """R5-01: a transient refusal, not a defect and not a failure.

    Another actor holds the task (lease, resource lock) or has moved it on
    concurrently (status changed, dependency not yet verified). The mission
    stays RUNNING and the work is retried on the next bounded invocation; the
    task is never marked failed and the mission is never parked in BLOCKED.
    """


_SQLITE_INT_MAX = 9223372036854775807


def _check_max_attempts(task_id: str, value) -> int:
    """R5-01: positive integer is the contract. Booleans, decimals, null,
    objects, arrays, numeric strings and values beyond SQLite capacity are
    rejected with StoreError so no caller path can persist them."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise StoreError(
            f"max_attempts {task_id} harus integer positif, bukan "
            f"{type(value).__name__}")
    if value <= 0:
        raise StoreError(f"max_attempts {task_id} harus positif (diberi {value})")
    if value > _SQLITE_INT_MAX:
        raise StoreError(
            f"max_attempts {task_id} melebihi kapasitas penyimpanan SQLite")
    return value


@dataclass(frozen=True)
class Claim:
    task_id: str
    run_id: str
    fencing_token: int
    attempt: int
    mission_id: str


@dataclass(frozen=True)
class RunFacts:
    """What a worker attempt actually produced (from the adapter)."""

    exit_code: int | None
    agent_end: bool
    final_stop_reason: str | None
    answer: str = ""
    outcome: Outcome = Outcome.OUTCOME_UNKNOWN
    timed_out: bool = False
    cancelled: bool = False
    worker_pid: int | None = None
    worker_created_epoch_ms: int | None = None
    error: str | None = None
    # Capture facts (HOR-035): an incomplete capture can never be SUCCESS.
    capture_complete: bool = True
    capture_truncated: bool = False
    capture_bytes: int = 0
    capture_errors: tuple[str, ...] = ()
    # Bukti EKSPLISIT dari adapter/runtime bahwa provider yang gagal (tersanitasi).
    # None = tidak ada bukti; stop reason 'error' saja bukan bukti provider.
    provider_evidence: str | None = None


class MissionStore:
    """SQLite-backed persistent store. One instance per connection."""

    def __init__(self, path: str | Path, busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS):
        self.path = str(path)
        self._con = sqlite3.connect(self.path, timeout=busy_timeout_ms / 1000,
                                   isolation_level=None)  # explicit transactions
        self._con.row_factory = sqlite3.Row
        self._savepoint_n = 0
        c = self._con
        c.execute("PRAGMA foreign_keys = ON")
        c.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
        c.execute("PRAGMA journal_mode = WAL")
        c.execute("PRAGMA synchronous = NORMAL")
        self._migrate()

    # ------------------------------------------------------------- plumbing
    def _migrate(self) -> None:
        from .schema import apply_schema, installed_version
        # executescript commits implicitly, so schema creation stays outside
        # an explicit transaction; data migrations run inside one.
        apply_schema(self._con)
        got = installed_version(self._con)
        if got != SCHEMA_VERSION:
            raise StoreError(f"schema version tidak sesuai: {got} != {SCHEMA_VERSION}")

    @contextmanager
    def immediate(self) -> Iterator[sqlite3.Connection]:
        """BEGIN IMMEDIATE ... COMMIT, rollback on any error.

        R5-01: nesting-safe. A call made while a transaction is already open
        uses a SAVEPOINT instead of issuing a second BEGIN, so a method that
        owns a transaction can be composed into a larger atomic unit without
        ``cannot start a transaction within a transaction`` and without the
        inner scope committing or rolling back the outer one.
        """
        if self._con.in_transaction:
            self._savepoint_n += 1
            name = f"sp_{self._savepoint_n}"
            self._con.execute(f"SAVEPOINT {name}")
            try:
                yield self._con
            except BaseException:
                self._con.execute(f"ROLLBACK TO {name}")
                self._con.execute(f"RELEASE {name}")
                raise
            else:
                self._con.execute(f"RELEASE {name}")
            return
        self._con.execute("BEGIN IMMEDIATE")
        try:
            yield self._con
        except BaseException:
            self._con.execute("ROLLBACK")
            raise
        else:
            self._con.execute("COMMIT")

    def close(self) -> None:
        self._con.close()

    def __enter__(self) -> "MissionStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # --------------------------------------------------------------- event
    def _event(self, kind: str, actor: str, *, mission_id=None, task_id=None,
               run_id=None, frm=None, to=None, detail=None) -> None:
        self._con.execute(
            "INSERT INTO events (at,mission_id,task_id,run_id,kind,from_state,to_state,actor,detail) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (utcnow(), mission_id, task_id, run_id, kind,
             getattr(frm, "value", frm), getattr(to, "value", to), actor, detail))

    # ------------------------------------------------------------- mission
    def _insert_mission(self, mid: str, name: str, workspace: str,
                        deadline_at: str | None, max_tasks: int | None) -> None:
        self._con.execute(
            "INSERT INTO missions (mission_id,name,workspace,status,created_at,updated_at,"
            "deadline_at,max_tasks) VALUES (?,?,?,?,?,?,?,?)",
            (mid, name, workspace, MissionState.PENDING.value, utcnow(), utcnow(),
             deadline_at, max_tasks))
        self._event("mission_created", "runner", mission_id=mid,
                    to=MissionState.PENDING, detail=name)

    def create_mission(self, name: str, workspace: str,
                       deadline_at: str | None = None, max_tasks: int | None = None) -> str:
        """Create a mission (HOR-013).

        ``max_tasks`` is an INVOCATION-SCOPED budget: the maximum number of
        tasks one bounded runner invocation may process. ``None`` means
        unlimited; ``0`` means no work may be claimed at all. Negative values
        are rejected.
        """
        if max_tasks is not None and max_tasks < 0:
            raise ValueError(f"max_tasks tidak boleh negatif: {max_tasks}")
        mid = str(uuid.uuid4())
        with self.immediate():
            self._insert_mission(mid, name, workspace, deadline_at, max_tasks)
        return mid

    def create_mission_with_tasks(self, name: str, workspace: str, tasks: list[dict],
                                  deadline_at: str | None = None,
                                  max_tasks: int | None = None) -> str:
        """R5-01: create a mission and all of its tasks atomically.

        One outer transaction (``immediate()``) owns the whole batch; each
        ``add_task`` runs as a nested scope (SAVEPOINT). A task that fails
        validation therefore rolls back the whole unit: no mission and no
        earlier task is persisted.
        """
        if max_tasks is not None and max_tasks < 0:
            raise ValueError(f"max_tasks tidak boleh negatif: {max_tasks}")
        mid = str(uuid.uuid4())
        with self.immediate():
            self._insert_mission(mid, name, workspace, deadline_at, max_tasks)
            for i, task in enumerate(tasks):
                self.add_task(
                    mid, task["task_id"], task.get("title") or task["task_id"],
                    task["instruction"], deps=task.get("deps") or [],
                    manifest_pos=task.get("manifest_pos", i),
                    max_attempts=task.get("max_attempts", 2),
                    expected_content=task.get("expected_content"),
                    inspection_required=task.get("inspection_required", False))
        return mid

    def get_mission(self, mission_id: str) -> sqlite3.Row:
        row = self._con.execute("SELECT * FROM missions WHERE mission_id=?", (mission_id,)).fetchone()
        if row is None:
            raise StoreError(f"mission tidak ada: {mission_id}")
        return row

    def mission_to(self, mission_id: str, new: MissionState, actor: str, reason: str = "",
                   *, evidence_dir: str | Path | None = None) -> None:
        """Guarded mission transition.

        A terminal mission never changes again. COMPLETED /
        COMPLETED_WITH_LIMITATIONS / FAILED require RECONCILING and satisfied
        requirements, so a bounded run cannot fail a resumable mission.

        R5-V1: the required-inspection evidence gate is enforced HERE, inside
        the same transaction as the transition, so no caller can bypass the
        runner/reconcile gate by writing COMPLETED directly. FAILED stays
        allowed: a failed mission is not a false success.
        """
        with self.immediate():
            row = self.get_mission(mission_id)
            cur = MissionState(row["status"])
            if cur in _MISSION_TERMINAL:
                raise StoreError(f"mission sudah terminal: {cur.value}")
            mission(cur, new)  # legal table
            if new in (MissionState.COMPLETED, MissionState.COMPLETED_WITH_LIMITATIONS,
                       MissionState.FAILED):
                if cur is not MissionState.RECONCILING:
                    raise StoreError(
                        f"mission {new.value} hanya dari RECONCILING, bukan {cur.value}")
                required = {r["task_id"]: TaskState(r["status"])
                            for r in self.tasks(mission_id)}
                ok, pending = mission_may_complete(required)
                if new is MissionState.FAILED:
                    if ok:
                        raise StoreError("mission tidak boleh FAILED: semua requirement terpenuhi")
                elif not ok:
                    raise StoreError(f"mission tidak boleh {new.value}: requirement terbuka {pending}")
                if new in (MissionState.COMPLETED, MissionState.COMPLETED_WITH_LIMITATIONS):
                    gaps = self.required_inspection_gaps(mission_id, evidence_dir)
                    if gaps:
                        raise StoreError(
                            "required inspection belum lengkap: " + format_inspection_gaps(gaps))
            self._con.execute("UPDATE missions SET status=?, updated_at=? WHERE mission_id=?",
                              (new.value, utcnow(), mission_id))
            self._event("transition", actor, mission_id=mission_id, frm=cur, to=new, detail=reason)

    # ---------------------------------------------------------------- tasks
    def set_execution_plan(self, mission_id: str, *, directive_path: str | None,
                           directive_sha256: str, plan: dict, plan_path: str | None,
                           compiled_by: str) -> None:
        """Persist the ONE execution plan of a mission (HOR-041).

        Starting or resuming a mission must never recompile the directive: this
        stored plan is the single source of truth.
        """
        with self.immediate():
            self._con.execute(
                "UPDATE missions SET directive_path=?, directive_sha256=?, plan_json=?, "
                "plan_path=?, compiled_at=?, compiled_by=? WHERE mission_id=?",
                (directive_path, directive_sha256, json.dumps(plan, sort_keys=True),
                 plan_path, utcnow(), compiled_by, mission_id))

    def get_execution_plan(self, mission_id: str) -> dict | None:
        row = self._con.execute("SELECT plan_json, directive_sha256, compiled_by, compiled_at "
                                "FROM missions WHERE mission_id=?", (mission_id,)).fetchone()
        if row is None or not row["plan_json"]:
            return None
        return {"plan": json.loads(row["plan_json"]), "directive_sha256": row["directive_sha256"],
                "compiled_by": row["compiled_by"], "compiled_at": row["compiled_at"]}

    def add_task(self, mission_id: str, task_id: str, title: str, instruction: str,
                 deps: list[str] | None = None, priority: int = 0,
                 manifest_pos: int = 0, assigned_agent: str | None = None,
                 resource_key: str | None = None, max_attempts: int = 2,
                 retry_policy: RetryPolicy = RetryPolicy.NEVER,
                 expected_content: str | None = None, inspection_required: bool = False,
                 artifact_dir: str | None = None) -> None:
        with self.immediate():
            known = {r[0] for r in self._con.execute(
                "SELECT task_id FROM tasks WHERE mission_id=?", (mission_id,))}
            missing = [d for d in (deps or []) if d not in known]
            if missing:
                raise StoreError(f"dependency tidak ada dalam mission: {missing}")
            # R5-01: the store is the last line of defence, not only the CLI.
            _check_max_attempts(task_id, max_attempts)
            if not isinstance(inspection_required, bool):
                raise StoreError(
                    f"inspection_required {task_id} harus boolean, bukan "
                    f"{type(inspection_required).__name__}")
            self._con.execute(
                "INSERT INTO tasks (task_id,mission_id,title,instruction,deps,status,"
                "priority,manifest_pos,assigned_agent,resource_key,max_attempts,retry_policy,"
                "expected_content,inspection_required,artifact_dir,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, mission_id, title, instruction, json.dumps(deps or []),
                 TaskState.PENDING.value, priority, manifest_pos, assigned_agent,
                 resource_key, max_attempts, retry_policy.value, expected_content,
                 int(bool(inspection_required)), artifact_dir, utcnow(), utcnow()))

    def get_task(self, task_id: str) -> sqlite3.Row:
        row = self._con.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise StoreError(f"task tidak ada: {task_id}")
        return row

    def get_run(self, run_id: str) -> sqlite3.Row:
        r = self._con.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if r is None:
            raise StoreError(f"run tidak ada: {run_id}")
        return r

    def accepted_hashes(self, task_id: str) -> list[str]:
        """Artifact hashes already accepted for this task (reuse detection).

        R5-V1 (WP-F follow-up): only artifact rows count. A rea_inspection row
        stores the DIRECTORY snapshot digest in sha256, so including it made the
        gate treat a valid inspection subject as a reused artifact hash.
        """
        return [row[0] for row in self._con.execute(
            "SELECT sha256 FROM evidence WHERE task_id=? AND sha256 IS NOT NULL "
            "AND kind != 'rea_inspection'", (task_id,))]

    def tasks(self, mission_id: str) -> list[sqlite3.Row]:
        return self._con.execute(
            "SELECT * FROM tasks WHERE mission_id=? ORDER BY manifest_pos, task_id",
            (mission_id,)).fetchall()

    def _set_task(self, task_id: str, new: TaskState, actor: str, reason: str,
                  **extra) -> None:
        row = self.get_task(task_id)
        cur = TaskState(row["status"])
        from .states import task as task_transition
        task_transition(cur, new)  # legal table
        sets = ["status=?", "updated_at=?"]
        vals: list = [new.value, utcnow()]
        for k, v in extra.items():
            sets.append(f"{k}=?")
            vals.append(v)
        vals.append(task_id)
        self._con.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE task_id=?", vals)
        self._event("transition", actor, mission_id=row["mission_id"], task_id=task_id,
                    frm=cur, to=new, detail=reason)

    def task_to(self, task_id: str, new: TaskState, actor: str, reason: str = "") -> None:
        """Guarded generic transition for non-dispatch states.

        A task can never enter RUNNING (or any dispatch/verification state)
        here: that needs a real active run with recorded worker identity, so it
        goes through claim/record_identity/finish_run/verify_and_attach.

        BLOCKED -> PENDING/READY re-arms a task only with an explicit owner
        resolution: ``actor`` must be an owner and ``reason`` must say why.
        """
        with self.immediate():
            row = self.get_task(task_id)
            cur = TaskState(row["status"])
            if new in _GUARDED_TASK_TARGETS:
                raise StoreError(
                    f"transisi {cur.value} -> {new.value} hanya lewat API terjaga "
                    "(claim/record_identity/finish_run/verify_and_attach)")
            if cur is TaskState.BLOCKED and new in (TaskState.PENDING, TaskState.READY):
                if actor not in OWNER_ACTORS:
                    raise StoreError(f"resolusi BLOCKED butuh owner, bukan {actor!r}")
                if not reason or not reason.strip():
                    raise StoreError("resolusi BLOCKED butuh alasan eksplisit")
            if new is TaskState.READY:
                self._assert_dependencies_verified(task_id)
            self._set_task(task_id, new, actor, reason)

    def _assert_dependencies_verified(self, task_id: str) -> None:
        deps = json.loads(self.get_task(task_id)["deps"] or "[]")
        for d in deps:
            row = self._con.execute("SELECT status FROM tasks WHERE task_id=?", (d,)).fetchone()
            if row is None or TaskState(row["status"]) is not TaskState.VERIFIED:
                raise StoreError(
                    f"dependency {d} belum VERIFIED ({row['status'] if row else 'hilang'})")

    # --------------------------------------------------------------- claims
    def _next_fencing_token(self, task_id: str) -> int:
        """Monotonic token from the counter (never a free number).

        Private on purpose: only claim() may advance the counter, so callers
        cannot fence arbitrary runs.
        """
        row = self._con.execute("SELECT last_token FROM fencing_counters WHERE task_id=?",
                                (task_id,)).fetchone()
        if row is None:
            self._con.execute("INSERT INTO fencing_counters VALUES (?,?,?)", (task_id, 0, utcnow()))
            last = 0
        else:
            last = row["last_token"]
        token = last + 1
        self._con.execute("UPDATE fencing_counters SET last_token=?, updated_at=? WHERE task_id=?",
                          (token, utcnow(), task_id))
        return token

    def claim(self, task_id: str, adapter: str = "omp", provider_model: str | None = None,
              owner_pid: int | None = None, owner_created_epoch_ms: int | None = None,
              lease_seconds: int = DEFAULT_LEASE_SECONDS) -> Claim:
        """Atomically claim a task. Raises StoreError if not claimable."""
        with self.immediate():
            t = self.get_task(task_id)
            if TaskState(t["status"]) not in (TaskState.PENDING, TaskState.READY):
                raise ClaimContention(f"task tidak dapat diklaim: status {t['status']}")
            m = self.get_mission(t["mission_id"])
            if MissionState(m["status"]) is not MissionState.RUNNING:
                raise StoreError(f"mission tidak RUNNING: {m['status']}")
            if m["deadline_at"] and _parse_ts(m["deadline_at"]) <= datetime.now(timezone.utc):
                raise BudgetExhausted(
                    f"deadline mission {m['deadline_at']} sudah lewat: claim ditolak")
            # HOR-013: max_tasks is an invocation-scoped budget. NULL = unlimited,
            # 0 = no work at all; every attempt (retries included) counts.
            if m["max_tasks"] is not None and (
                    m["max_tasks"] == 0 or m["tasks_done"] >= m["max_tasks"]):
                raise BudgetExhausted(
                    f"anggaran mission habis: {m['tasks_done']}/{m['max_tasks']} task diproses")
            # R5-01: a legacy database may still hold a non-integer budget. Refuse
            # the claim in a controlled way instead of raising TypeError later.
            _check_max_attempts(task_id, t["max_attempts"])
            if t["attempts"] >= t["max_attempts"]:
                raise StoreError(
                    f"task {task_id}: percobaan habis ({t['attempts']}/{t['max_attempts']})")
            live = self._con.execute(
                "SELECT task_id, expires_at FROM leases WHERE task_id=?", (task_id,)).fetchone()
            if live:
                raise ClaimContention(f"task masih di-lease sampai {live['expires_at']}")
            # Dependencies must be VERIFIED.
            deps = json.loads(t["deps"] or "[]")
            for d in deps:
                dr = self._con.execute("SELECT status FROM tasks WHERE task_id=?", (d,)).fetchone()
                if dr is None or TaskState(dr["status"]) is not TaskState.VERIFIED:
                    raise ClaimContention(f"dependency {d} belum VERIFIED ({dr['status'] if dr else 'hilang'})")
            if t["resource_key"]:
                held = self._con.execute("SELECT task_id FROM resource_locks WHERE resource_key=?",
                                        (t["resource_key"],)).fetchone()
                if held:
                    raise ClaimContention(f"resource {t['resource_key']} dikunci oleh {held['task_id']}")

            attempt = t["attempts"] + 1
            token = self._next_fencing_token(task_id)
            run_id = str(uuid.uuid4())
            self._con.execute(
                "INSERT INTO runs (run_id,task_id,mission_id,attempt,adapter,provider_model,"
                "fencing_token,status,started_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (run_id, task_id, t["mission_id"], attempt, adapter, provider_model,
                 token, "DISPATCHED", utcnow()))
            self._con.execute(
                "INSERT INTO leases (task_id,run_id,owner_pid,owner_created_epoch_ms,"
                "fencing_token,acquired_at,heartbeat_at,expires_at) VALUES (?,?,?,?,?,?,?,?)",
                (task_id, run_id, owner_pid or 0, owner_created_epoch_ms or 0,
                 token, utcnow(), utcnow(), _plus(lease_seconds)))
            if t["resource_key"]:
                self._con.execute(
                    "INSERT INTO resource_locks VALUES (?,?,?,?,?,?)",
                    (t["resource_key"], task_id, run_id, token, utcnow(), _plus(lease_seconds)))
            if TaskState(t["status"]) is TaskState.PENDING:
                self._set_task(task_id, TaskState.READY, "runner", "deps terpenuhi")
            self._set_task(task_id, TaskState.CLAIMED, "runner",
                           f"claim attempt {attempt} runner={os.getpid()} "
                           f"created={owner_created_epoch_ms or 0}")
            self._con.execute("UPDATE tasks SET attempts=? WHERE task_id=?", (attempt, task_id))
            self._con.execute(
                "UPDATE missions SET tasks_done=tasks_done+1, updated_at=? WHERE mission_id=?",
                (utcnow(), t["mission_id"]))
            return Claim(task_id=task_id, run_id=run_id, fencing_token=token,
                         attempt=attempt, mission_id=t["mission_id"])

    # ------------------------------------------------------------ identity
    def _assert_active_token(self, task_id: str, run_id: str, token: int) -> sqlite3.Row:
        """Fencing + ownership check for every mutation of an in-flight run.

        Requires, in one transaction: an active lease for this task, the lease
        bound to THIS run, the run bound to this task and to the lease's
        mission, the run still active, and the presented token equal to both
        the run's and the counter's CURRENT value.
        """
        lease = self._con.execute("SELECT * FROM leases WHERE task_id=?", (task_id,)).fetchone()
        if lease is None:
            raise StoreError(f"tidak ada lease aktif untuk task {task_id}")
        if lease["run_id"] != run_id:
            raise StoreError(f"lease task {task_id} milik run {lease['run_id']}, bukan {run_id}")
        r = self._con.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if r is None:
            raise StoreError(f"run tidak ada: {run_id}")
        if r["task_id"] != task_id:
            raise StoreError(f"run {run_id} milik task {r['task_id']}, bukan {task_id}")
        t = self.get_task(task_id)
        if r["mission_id"] != t["mission_id"] or lease["fencing_token"] != r["fencing_token"]:
            raise StoreError(f"lease/run/task tidak konsisten untuk run {run_id}")
        counter = self._con.execute("SELECT last_token FROM fencing_counters WHERE task_id=?",
                                    (task_id,)).fetchone()
        current = counter["last_token"] if counter else None
        if r["fencing_token"] != current:
            raise StoreError(f"run {run_id} bukan run aktif (token {r['fencing_token']} != {current})")
        try:
            guard_worker_mutation(lease["fencing_token"], token)
            guard_worker_mutation(current, token)
        except GuardError as e:
            raise StoreError(str(e)) from e
        if r["status"] not in ACTIVE_RUN_STATUSES:
            raise StoreError(f"run {run_id} tidak aktif: status {r['status']}")
        return r

    def record_identity(self, run_id: str, token: int, pid: int,
                        created_epoch_ms: int) -> None:
        """Persist the REAL worker identity. Fencing must be current (HOR-004).

        This is the only path that may move a task to RUNNING.
        """
        with self.immediate():
            r = self._con.execute("SELECT task_id FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if r is None:
                raise StoreError(f"run tidak ada: {run_id}")
            task_id = r["task_id"]
            run = self._assert_active_token(task_id, run_id, token)
            if run["worker_pid"] is not None:
                raise StoreError(f"identitas run {run_id} sudah tercatat")
            if run["dispatch_attempted_at"] is None:
                # HOR-018: identity only after a durable dispatch marker.
                raise StoreError(
                    f"run {run_id}: dispatch marker belum tercatat; identitas tidak boleh disimpan")
            identity = WorkerIdentity(pid, created_epoch_ms, run_id, token)
            guard_task_running(identity)
            self._con.execute(
                "UPDATE runs SET worker_pid=?, worker_created_epoch_ms=?, worker_started_at=?, "
                "status='RUNNING' WHERE run_id=?",
                (pid, created_epoch_ms, utcnow(), run_id))
            self._set_task(task_id, TaskState.DISPATCHED, "runner", "proses dibuat")
            self._set_task(task_id, TaskState.RUNNING, "runner",
                           f"identitas worker pid={pid}")

    def mark_dispatch_attempted(self, run_id: str, token: int) -> None:
        """Durable marker written BEFORE spawning a worker (HOR-008).

        Fenced like every worker mutation. Once set, a missing PID means the
        outcome is UNKNOWN, never "the worker never launched".
        """
        with self.immediate():
            r = self._con.execute("SELECT task_id, dispatch_attempted_at FROM runs WHERE run_id=?",
                                  (run_id,)).fetchone()
            if r is None:
                raise StoreError(f"run tidak ada: {run_id}")
            self._assert_active_token(r["task_id"], run_id, token)
            if r["dispatch_attempted_at"] is None:
                self._con.execute("UPDATE runs SET dispatch_attempted_at=? WHERE run_id=?",
                                  (utcnow(), run_id))
            else:
                # Never re-issue: a committed marker means a worker may already
                # exist for this run. Launching again would duplicate execution.
                raise StoreError(f"run {run_id}: dispatch marker sudah tercatat")

    def rearm_undispatched(self, run_id: str, actor: str = "recovery") -> str:
        """Return a claim that was never dispatched to the queue (HOR-027).

        This refuses to act unless the run really was never dispatched: no
        dispatch marker, no worker identity. It does not consume the retry
        budget, does not create a phantom execution attempt, and does not go
        through :meth:`finish_run` (which would record an execution that never
        happened).

        The run is closed as ABORTED with an explicit reason, the task returns
        to the queue, and the whole check-and-mutate happens in ONE transaction
        so a live owner cannot be robbed in between (HOR-030).
        """
        with self.immediate():
            r = self._con.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if r is None:
                raise StoreError(f"run tidak ada: {run_id}")
            task_id = r["task_id"]
            if r["status"] not in ("ACTIVE", "DISPATCHED", "WAITING"):
                raise StoreError(f"run {run_id} tidak aktif: {r['status']}")
            if r["dispatch_attempted_at"] is not None:
                raise StoreError(f"run {run_id} sudah dispatch: tidak boleh di-rearm")
            if r["worker_pid"] is not None:
                raise StoreError(f"run {run_id} punya identitas worker: tidak boleh di-rearm")
            lease = self._con.execute("SELECT * FROM leases WHERE task_id=?", (task_id,)).fetchone()
            if lease is None or lease["run_id"] != run_id:
                raise StoreError(f"lease bukan milik run {run_id}: tidak boleh di-rearm")
            # A live owner keeps its claim: recovery must not take it over.
            from hor.adapters.base import AdapterError, process_identity
            try:
                actual = process_identity(lease["owner_pid"])
                alive = abs(actual - lease["owner_created_epoch_ms"]) <= 2000
            except AdapterError:
                alive = False
            except Exception:  # noqa: BLE001
                alive = True                      # unknown identity: never take over
            if alive:
                raise StoreError(
                    f"owner runner pid {lease['owner_pid']} masih hidup: claim tidak boleh direbut")
            t = self.get_task(task_id)
            # The attempt number is reused by the next claim, so the aborted run
            # keeps its row but releases the UNIQUE(task_id, attempt) slot by
            # recording it under a negative attempt. Evidence is not deleted.
            # The aborted run keeps its row (evidence) and its real attempt number
            # in attempt_original; a negative attempt releases the partial UNIQUE
            # index slot so the same attempt can be claimed again, repeatedly,
            # without a phantom attempt being counted (HOR-034).
            self._con.execute(
                "UPDATE runs SET status='ABORTED', outcome='ABORTED', attempt_original=attempt, "
                "attempt=-(attempt * 1000 + (SELECT COUNT(*) FROM runs WHERE task_id=? AND status='ABORTED')), "
                "error=?, finished_at=? WHERE run_id=?",
                (task_id, "recovery: claim tanpa dispatch, tidak pernah ada worker", utcnow(), run_id))
            self._con.execute("DELETE FROM leases WHERE task_id=?", (task_id,))
            self._con.execute("DELETE FROM resource_locks WHERE task_id=?", (task_id,))
            # attempts was incremented by claim(); undo it: nothing executed.
            self._con.execute("UPDATE tasks SET attempts=MAX(attempts-1,0) WHERE task_id=?",
                              (task_id,))
            self._con.execute(
                "UPDATE missions SET tasks_done=MAX(tasks_done-1,0), updated_at=? WHERE mission_id=?",
                (utcnow(), t["mission_id"]))
            target = TaskState.READY if t["status"] in ("PENDING", "READY", "CLAIMED") else TaskState.BLOCKED
            self._set_task(task_id, target, actor,
                           f"rearm: run {run_id[:8]} belum pernah dispatch; attempt tidak dihitung")
            return target.value

    def heartbeat(self, run_id: str, token: int, lease_seconds: int = DEFAULT_LEASE_SECONDS) -> None:
        with self.immediate():
            r = self._con.execute("SELECT task_id FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if r is None:
                raise StoreError(f"run tidak ada: {run_id}")
            self._assert_active_token(r["task_id"], run_id, token)
            self._con.execute("UPDATE leases SET heartbeat_at=?, expires_at=? WHERE task_id=?",
                              (utcnow(), _plus(lease_seconds), r["task_id"]))

    # ---------------------------------------------------------- completion
    def finish_run(self, run_id: str, token: int, facts: RunFacts,
                   artifact_path: str | None = None,
                   artifact_sha256: str | None = None) -> str:
        """Record the worker result. Returns the task status.

        The outcome is RECOMPUTED from raw facts (HOR-002/HOR-003); a
        caller-supplied ``facts.outcome`` that contradicts them is ignored.
        This method never sets VERIFIED: on success the task stops at
        VERIFYING and only :meth:`verify_and_attach` may verify it.
        """
        with self.immediate():
            r = self._con.execute("SELECT task_id FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if r is None:
                raise StoreError(f"run tidak ada: {run_id}")
            task_id = r["task_id"]
            run = self._assert_active_token(task_id, run_id, token)
            t = self.get_task(task_id)
            outcome = classify(facts.exit_code, facts.agent_end, facts.final_stop_reason,
                               answer=facts.answer, timed_out=facts.timed_out,
                               cancelled=facts.cancelled,
                               retry_policy=RetryPolicy(t["retry_policy"]))
            self._con.execute(
                "UPDATE runs SET status='EXITED', exit_code=?, agent_end=?, final_stop_reason=?, "
                "result_ok=?, outcome=?, error=?, finished_at=? WHERE run_id=?",
                (facts.exit_code, int(bool(facts.agent_end)), facts.final_stop_reason,
                 int(outcome is Outcome.SUCCESS), outcome.value,
                 facts.error, utcnow(), run_id))
            self._con.execute("DELETE FROM leases WHERE task_id=?", (task_id,))
            self._con.execute("DELETE FROM resource_locks WHERE task_id=?", (task_id,))

            cur = TaskState(t["status"])
            if cur is TaskState.CLAIMED:
                # The worker may have run without recorded identity: unknown.
                self._set_task(task_id, TaskState.BLOCKED, "runner",
                               "identitas worker tidak tercatat: hasil tidak dapat diverifikasi",
                               finished_at=utcnow())
                return TaskState.BLOCKED.value
            if cur is TaskState.DISPATCHED:
                self._set_task(task_id, TaskState.BLOCKED, "runner",
                               "worker selesai tanpa identitas tercatat: outcome tidak diketahui",
                               finished_at=utcnow())
                return TaskState.BLOCKED.value
            if cur is not TaskState.RUNNING:
                raise StoreError(f"task {task_id} tidak sedang berjalan: status {cur.value}")

            if outcome is Outcome.SUCCESS:
                self._set_task(task_id, TaskState.VERIFYING, "runner",
                               "worker sukses: menunggu verifikasi")
                return TaskState.VERIFYING.value
            # Not a success: enter VERIFYING first (the only legal step from
            # RUNNING), then decide. No intermediate state is invented.
            self._set_task(task_id, TaskState.VERIFYING, "runner",
                           f"worker selesai: outcome={outcome.value}")
            if may_retry(outcome, RetryPolicy(t["retry_policy"])) and \
                    t["attempts"] < t["max_attempts"]:
                self._set_task(task_id, TaskState.FAILED, "runner",
                               f"gagal (retry diizinkan): outcome={outcome.value}")
                self._set_task(task_id, TaskState.READY, "runner", "retry berikutnya")
                return TaskState.READY.value
            self._set_task(task_id, TaskState.BLOCKED, "runner",
                           f"outcome {outcome.value}: tidak diulang otomatis",
                           finished_at=utcnow())
            return TaskState.BLOCKED.value

    def mark_run_facts(self, run_id: str, token: int, facts: RunFacts) -> str:
        """Persist raw execution facts; then decide the next task state.

        Same fencing and lifecycle rules as :meth:`finish_run`, but the outcome
        is recomputed from the facts (never trusted from the caller).
        """
        with self.immediate():
            r = self._con.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if r is None:
                raise StoreError(f"run tidak ada: {run_id}")
            task_id = r["task_id"]
            self._assert_active_token(task_id, run_id, token)
            t = self.get_task(task_id)
            outcome = classify(facts.exit_code, facts.agent_end, facts.final_stop_reason,
                               answer=facts.answer, timed_out=facts.timed_out,
                               cancelled=facts.cancelled,
                               retry_policy=RetryPolicy(t["retry_policy"]))
            # HOR-035: the store decides, using the persisted capture facts. An
            # incomplete capture downgrades a SUCCESS to UNKNOWN; it never turns
            # an UNKNOWN into SUCCESS.
            if outcome is Outcome.SUCCESS and not facts.capture_complete:
                outcome = Outcome.OUTCOME_UNKNOWN
            error = facts.error
            if not facts.capture_complete and not error:
                error = (f"capture tidak lengkap: truncated={facts.capture_truncated} "
                         f"errors={list(facts.capture_errors)}")
            # Diagnostik PENYEBAB - terpisah dari outcome dan TIDAK mengubah retry.
            # verification_failed TIDAK pernah disimpulkan di sini: verifikasi aktual
            # belum dijalankan pada tahap ini (dibuktikan verify_and_attach, bukan mark_run_facts).
            # provider_evidence hanya diisi bila runtime MEMBERI bukti eksplisit:
            # stop reason 'error' saja tidak cukup.
            cause = classify_cause(facts.exit_code, facts.agent_end, facts.final_stop_reason,
                                   timed_out=facts.timed_out, cancelled=facts.cancelled,
                                   provider_evidence=getattr(facts, "provider_evidence", None))
            if cause is not FailureCause.UNKNOWN_CAUSE:
                catatan = f"failure_cause={cause.value}"
                error = f"{error} | {catatan}" if error else catatan
            self._con.execute(
                "UPDATE runs SET status='EXITED', exit_code=?, agent_end=?, final_stop_reason=?, "
                "result_ok=?, outcome=?, error=?, capture_complete=?, capture_truncated=?, "
                "capture_bytes=?, capture_errors=?, finished_at=? WHERE run_id=?",
                (facts.exit_code, int(bool(facts.agent_end)), facts.final_stop_reason,
                 int(outcome is Outcome.SUCCESS), outcome.value, error,
                 int(bool(facts.capture_complete)), int(bool(facts.capture_truncated)),
                 int(facts.capture_bytes), json.dumps(list(facts.capture_errors)),
                 utcnow(), run_id))
            self._con.execute("DELETE FROM leases WHERE task_id=?", (task_id,))
            self._con.execute("DELETE FROM resource_locks WHERE task_id=?", (task_id,))
            cur = TaskState(t["status"])
            if cur is not TaskState.RUNNING:
                self._set_task(task_id, TaskState.BLOCKED, "runner",
                               f"fakta run dicatat, task berstatus {cur.value}",
                               finished_at=utcnow())
                return TaskState.BLOCKED.value
            if outcome is Outcome.SUCCESS:
                self._set_task(task_id, TaskState.VERIFYING, "runner", "worker sukses: menunggu verifikasi")
                return TaskState.VERIFYING.value
            self._set_task(task_id, TaskState.VERIFYING, "runner", f"outcome={outcome.value}")
            if may_retry(outcome, RetryPolicy(t["retry_policy"])) and t["attempts"] < t["max_attempts"]:
                self._set_task(task_id, TaskState.FAILED, "runner", "gagal (retry diizinkan)")
                self._set_task(task_id, TaskState.READY, "runner", "retry berikutnya")
                return TaskState.READY.value
            self._set_task(task_id, TaskState.BLOCKED, "runner",
                           f"outcome {outcome.value}: tidak diulang otomatis", finished_at=utcnow())
            return TaskState.BLOCKED.value

    def verify_and_attach(self, task_id: str, run_id: str, token: int,
                          verification: dict) -> str:
        """Guarded verification: the ONLY method that may set VERIFIED.

        ``verification`` must carry ``machine_ok``, ``semantic_ok``,
        ``artifact_path``, ``artifact_sha256`` and ``verifier``. The artifact
        must exist on disk and its actual sha256 must equal the recorded value;
        nothing is assumed from non-empty strings.
        """
        machine_ok = verification.get("machine_ok")
        semantic_ok = verification.get("semantic_ok")
        artifact_path = verification.get("artifact_path")
        artifact_sha256 = verification.get("artifact_sha256")
        verifier = verification.get("verifier")
        # HOR-022: typed flags only. "false" is a truthy non-empty string.
        for label, value in (("machine_ok", machine_ok), ("semantic_ok", semantic_ok)):
            if not isinstance(value, bool):
                raise StoreError(f"{label} harus boolean, bukan {type(value).__name__}: {value!r}")
        if not verifier or not isinstance(verifier, str):
            raise StoreError("verifikasi butuh nama verifier independen")
        if verifier.lower() in WORKER_IDENTITIES:
            # A worker cannot attest its own output (HOR-022).
            raise StoreError(f"verifier '{verifier}' adalah identitas worker: self-attestation ditolak")
        with self.immediate():
            r = self._con.execute("SELECT task_id FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if r is None:
                raise StoreError(f"run tidak ada: {run_id}")
            if r["task_id"] != task_id:
                raise StoreError(f"run {run_id} bukan milik task {task_id}")
            # The lease is already released by finish_run, so verify against the
            # run identity itself (token must be the run's and the counter's).
            run = self._con.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            counter = self._con.execute(
                "SELECT last_token FROM fencing_counters WHERE task_id=?", (task_id,)).fetchone()
            current = counter["last_token"] if counter else None
            try:
                guard_worker_mutation(run["fencing_token"], token)
                guard_worker_mutation(current, token)
            except GuardError as e:
                raise StoreError(str(e)) from e
            if run["fencing_token"] != current:
                raise StoreError(f"run {run_id} bukan run aktif")
            if run["status"] != EXITED:
                # HOR-022: verification is about a finished attempt.
                raise StoreError(f"run {run_id} belum EXITED: status {run['status']}")
            t = self.get_task(task_id)
            if TaskState(t["status"]) is not TaskState.VERIFYING:
                raise StoreError(f"task {task_id} bukan VERIFYING: {t['status']}")
            if not artifact_path or not artifact_sha256:
                raise StoreError("verifikasi butuh artefak dengan hash")
            p = Path(artifact_path)
            if not p.is_file():
                raise StoreError(f"artefak tidak ada di disk: {artifact_path}")
            actual = hashlib.sha256(p.read_bytes()).hexdigest()
            if actual != artifact_sha256:
                raise StoreError(f"sha256 artefak tidak cocok: {actual} != {artifact_sha256}")
            if not (machine_ok and semantic_ok):
                # A failed independent check is recorded, but never VERIFIED.
                vid = str(uuid.uuid4())
                self._con.execute(
                    "INSERT INTO verifications VALUES (?,?,?,?,?,?,?,?)",
                    (vid, task_id, run_id, artifact_sha256, 0 if machine_ok is False else 1,
                     0 if semantic_ok is False else 1, verifier, utcnow()))
                self._set_task(task_id, TaskState.FAILED, "verifier",
                               "verifikasi mesin/semantik gagal", finished_at=utcnow())
                return TaskState.FAILED.value
            vid = str(uuid.uuid4())
            self._con.execute(
                "INSERT INTO verifications VALUES (?,?,?,?,?,?,?,?)",
                (vid, task_id, run_id, artifact_sha256, 1, 1, verifier, utcnow()))
            guard_verified(vid, artifact_sha256)
            self._con.execute(
                "INSERT INTO evidence (evidence_id,task_id,run_id,mission_id,kind,path,"
                "sha256,source,fencing_token,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), task_id, run_id, t["mission_id"], "artifact",
                 artifact_path, artifact_sha256, verifier, run["fencing_token"], utcnow()))
            self._set_task(task_id, TaskState.VERIFIED, "verifier", "artefak terverifikasi",
                           verification_id=vid, artifact_path=artifact_path,
                           artifact_sha256=artifact_sha256, finished_at=utcnow())
            return TaskState.VERIFIED.value

    # -------------------------------------------------- owner resolution
    def resolve_task(self, mission_id: str, task_id: str, run_id: str,
                     decision: str, reason: str, actor: str = "owner") -> str:
        """Owner adjudication of one EXITED run: rearm, cancel or accept-partial.

        Only the task's CURRENT run may be resolved: an older, fenced-out run
        is refused. ``rearm`` keeps attempts and evidence (the attempt really
        happened), clears the task's ``finished_at`` and closes the run as
        CANCELLED with the owner's reason. The owner targets are not in the
        automatic transition table (VERIFYING -> CANCELLED, for instance, is
        not legal there), so the task row is written directly with the same
        fields :meth:`_set_task` writes, and one resolution event records why.
        """
        if not reason or not reason.strip():
            raise StoreError("resolusi owner butuh alasan eksplisit")
        with self.immediate():
            m = self.get_mission(mission_id)
            cur_mission = MissionState(m["status"])
            if cur_mission in _MISSION_TERMINAL:
                raise StoreError(f"mission sudah terminal: {cur_mission.value}")
            t = self.get_task(task_id)
            if t["mission_id"] != mission_id:
                raise StoreError(f"task {task_id} bukan milik mission {mission_id}")
            r = self.get_run(run_id)
            if r["task_id"] != task_id:
                raise StoreError(f"run {run_id} milik task {r['task_id']}, bukan {task_id}")
            # Run boleh RUNNING bila worker terbukti mati (HOR-F04): status EXITED
            # bukan syarat mutlak, tetapi fakta eksekusinya tidak boleh dipalsukan.
            if r["status"] not in (EXITED, "RUNNING"):
                raise StoreError(f"run {run_id} berstatus {r['status']}: resolusi tidak diizinkan")
            counter = self._con.execute(
                "SELECT last_token FROM fencing_counters WHERE task_id=?",
                (task_id,)).fetchone()
            current = counter["last_token"] if counter else None
            if current is None or int(r["fencing_token"]) != int(current):
                raise StoreError(
                    f"run {run_id} bukan run aktif (token {r['fencing_token']} != {current})")
            lease = self._con.execute(
                "SELECT * FROM leases WHERE task_id=?", (task_id,)).fetchone()
            if lease is not None and (lease["run_id"] != run_id
                                     or int(lease["fencing_token"]) != int(r["fencing_token"])):
                raise StoreError(
                    f"lease task {task_id} milik run {lease['run_id']}, bukan {run_id}")
            # Identitas proses diperiksa LANGSUNG sebelum mutasi apa pun.
            # Empat keadaan dibedakan: hanya DEAD_CONFIRMED yang boleh dilanjutkan.
            # IDENTITY_UNKNOWN (akses ditolak, gagal baca) TIDAK dianggap mati.
            from .recovery import IdentityState, pid_identity
            worker = pid_identity(r["worker_pid"], r["worker_created_epoch_ms"])
            if worker is IdentityState.ALIVE:
                raise StoreError(
                    f"worker run {run_id} (pid {r['worker_pid']}) masih hidup: resolusi ditolak")
            if worker is IdentityState.PID_REUSED:
                raise StoreError(
                    f"pid {r['worker_pid']} sudah dipakai proses lain (PID reuse): identitas tidak pasti")
            if worker is IdentityState.IDENTITY_UNKNOWN:
                raise StoreError(
                    f"identitas worker run {run_id} (pid {r['worker_pid']}) tidak dapat dipastikan: "
                    f"resolusi ditolak (tidak ada bukti proses mati)")
            if lease is not None:
                owner = pid_identity(lease["owner_pid"], lease["owner_created_epoch_ms"])
                if owner is not IdentityState.DEAD_CONFIRMED:
                    raise StoreError(
                        f"runner/owner pid {lease['owner_pid']} berstatus {owner.value}: "
                        f"resolusi ditolak (harus terbukti mati)")
            # Dependency: task yang bergantung pada task ini tidak boleh sudah berjalan
            # dari hasil yang belum sah.
            dependents = self._con.execute(
                "SELECT task_id, status FROM tasks WHERE mission_id=? AND deps LIKE ?",
                (mission_id, f'%"{task_id}"%')).fetchall()
            berjalan = [x["task_id"] for x in dependents
                        if x["status"] not in ("PENDING", "READY", "BLOCKED")]
            if berjalan:
                raise StoreError(
                    f"task turunan {berjalan} sudah berjalan dari hasil {task_id}: resolusi ditolak")
            # Retry budget: rearm hanya bila masih ada sisa percobaan.
            if decision not in ("rearm", "cancel", "accept-partial"):
                raise StoreError(
                    f"keputusan tidak sah: {decision!r} (rearm|cancel|accept-partial)")
            # Aktor: hanya peran owner yang dikenal boleh melakukan adjudikasi ini.
            if actor not in OWNER_ACTORS:
                raise StoreError(f"aktor {actor!r} tidak diizinkan (owner: {sorted(OWNER_ACTORS)})")
            # Task state yang sah: VERIFIED tidak pernah dibuka kembali.
            if TaskState(t["status"]) in (TaskState.VERIFIED, TaskState.CANCELLED):
                raise StoreError(
                    f"task {task_id} berstatus {t['status']}: resolusi tidak diizinkan")
            if decision == "rearm" and int(t["attempts"]) >= int(t["max_attempts"]):
                raise StoreError(
                    f"budget retry habis ({t['attempts']}/{t['max_attempts']}): rearm ditolak, "
                    f"gunakan cancel atau accept-partial")
            frm = TaskState(t["status"])
            now = utcnow()
            # Lease dan resource lock dibersihkan ATOMIK bersama mutasi task.
            # Raw run facts dan evidence TIDAK disentuh: resolusi dicatat terpisah.
            self._con.execute("DELETE FROM leases WHERE task_id=?", (task_id,))
            self._con.execute("DELETE FROM resource_locks WHERE task_id=?", (task_id,))
            if decision == "rearm":
                # Keamanan efek samping harus TERBUKTI sebelum rearm. Satu-satunya
                # sumber kebenaran adalah kebijakan retry yang sudah ada:
                # may_retry(outcome, retry_policy). Outcome yang diketahui
                # (SUCCESS/EMPTY/FAILED) TIDAK otomatis aman diulang.
                from .worker import Outcome, RetryPolicy, may_retry
                run_outcome = (r["outcome"] or Outcome.OUTCOME_UNKNOWN.value).upper()
                policy = RetryPolicy(t["retry_policy"])
                try:
                    outcome_enum = Outcome(run_outcome)
                except ValueError:
                    outcome_enum = Outcome.OUTCOME_UNKNOWN
                if not may_retry(outcome_enum, policy):
                    raise StoreError(
                        f"rearm ditolak: outcome {run_outcome} dengan retry_policy "
                        f"{policy.value} tidak mengizinkan percobaan ulang "
                        f"(keamanan efek samping tidak terbukti). Gunakan cancel atau accept-partial.")
                # Run TIDAK diubah (raw execution facts dipertahankan).
                # Keputusan owner dicatat sebagai event terpisah, bukan menimpa kolom run.
                self._con.execute(
                    "UPDATE tasks SET status=?, finished_at=NULL, updated_at=? WHERE task_id=?",
                    (TaskState.READY.value, now, task_id))
                to = TaskState.READY
            elif decision == "cancel":
                self._con.execute(
                    "UPDATE tasks SET status=?, finished_at=?, updated_at=? WHERE task_id=?",
                    (TaskState.CANCELLED.value, now, now, task_id))
                to = TaskState.CANCELLED
            else:
                self._con.execute(
                    "UPDATE tasks SET status=?, finished_at=?, updated_at=? WHERE task_id=?",
                    (TaskState.PARTIAL.value, now, now, task_id))
                to = TaskState.PARTIAL
            self._event("resolution", actor, mission_id=mission_id, task_id=task_id,
                        run_id=run_id, frm=frm, to=to,
                        detail=f"decision={decision} run_id={run_id} reason={reason}")
            # Status adjudikasi dipersistensikan pada run itu sendiri. Raw facts
            # (status, exit_code, outcome, error) TIDAK diubah: yang ditulis hanya
            # kolom adjudikasi, agar recovery tahu run ini sudah diselesaikan owner.
            self._con.execute(
                "UPDATE runs SET owner_decision=?, owner_resolved_at=? WHERE run_id=?",
                (decision, now, run_id))
            return to.value

    # ------------------------------------------------------------ evidence
    def add_evidence(self, run_id: str, token: int, kind: str, path: str,
                     sha256: str, source: str, note: str | None = None) -> str:
        """Attach evidence to a run.

        This is not a worker mutation: an independent inspector (REA) attaches
        evidence after the worker has finished, so the lease is already gone.
        The run identity, task and mission binding and the fencing token are
        still verified exactly.
        """
        with self.immediate():
            run = self._con.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if run is None:
                raise StoreError(f"run tidak ada: {run_id}")
            if int(run["fencing_token"]) != int(token):
                raise StoreError(f"fencing token tidak cocok untuk run {run_id}")
            if run["status"] not in ("EXITED", "RUNNING", "DISPATCHED", "WAITING", "ACTIVE"):
                raise StoreError(f"run {run_id} tidak dapat diberi evidence: status {run['status']}")
            eid = str(uuid.uuid4())
            self._con.execute(
                "INSERT INTO evidence (evidence_id,task_id,run_id,mission_id,kind,path,sha256,"
                "source,fencing_token,created_at,note) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (eid, run["task_id"], run_id, run["mission_id"], kind, path, sha256, source,
                 token, utcnow(), note))
            return eid

    # ------------------------------------------------------------ delivery
    def open_receipt(self, mission_id: str, kind: str, key: str,
                     transport_idempotent: bool = False) -> tuple[str, bool]:
        """Create or fetch a receipt. Returns (status, newly_created)."""
        with self.immediate():
            row = self._con.execute(
                "SELECT status FROM delivery_receipts WHERE mission_id=? AND kind=? AND idempotency_key=?",
                (mission_id, kind, key)).fetchone()
            if row:
                return row["status"], False
            self._con.execute(
                "INSERT INTO delivery_receipts (receipt_id,mission_id,kind,idempotency_key,status,"
                "attempts,transport_idempotent,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), mission_id, kind, key, "pending", 0,
                 int(transport_idempotent), utcnow(), utcnow()))
            return "pending", True

    def mark_receipt(self, mission_id: str, kind: str, key: str, status: str,
                     error: str | None = None) -> None:
        """Advance one receipt's lifecycle.

        pending -> delivered/failed/unknown; delivered is terminal;
        failed/unknown -> pending (retry) or delivered is allowed.
        """
        if status not in RECEIPT_STATUSES:
            raise StoreError(f"status receipt tidak sah: {status}")
        with self.immediate():
            row = self._con.execute(
                "SELECT status FROM delivery_receipts WHERE mission_id=? AND kind=? "
                "AND idempotency_key=?", (mission_id, kind, key)).fetchone()
            if row is None:
                raise StoreError(f"receipt tidak ada: {mission_id}/{kind}/{key}")
            cur = row["status"]
            if status != cur and status not in RECEIPT_ALLOWED.get(cur, set()):
                raise StoreError(f"transisi receipt tidak sah: {cur} -> {status}")
            self._con.execute(
                "UPDATE delivery_receipts SET status=?, attempts=attempts+1, error=?, "
                "updated_at=?, delivered_at=CASE WHEN ?='delivered' THEN ? ELSE delivered_at END "
                "WHERE mission_id=? AND kind=? AND idempotency_key=?",
                (status, error, utcnow(), status, utcnow(), mission_id, kind, key))

    # --------------------------------------------------------------- final
    def missing_required_inspections(self, mission_id: str,
                                     evidence_dir: str | Path | None = None) -> list[str]:
        """Tasks that REQUIRE an inspection but have no valid persisted REA evidence.

        R5-V1 (F-02/F-03/VI-03/VI-04): the ONE shared gate used by every
        finalization path (runner normal path, runner fast path, reconcile).
        The persistent policy (``tasks.inspection_required``) is the base; a
        persisted run manifest can only ADD a requirement, never remove one.
        Evidence counts only when it is bound to this mission, this task and the
        run that ACTUALLY underlies the task's VERIFIED status (WP-D:
        ``tasks.verification_id`` -> ``verifications.run_id`` ->
        ``runs.run_id``, and the evidence row's own ``e.run_id = v.run_id``).
        A missing verification row or a NULL ``v.run_id`` yields no joinable
        row, which is a GAP (fail-closed); "latest run" or "largest token" is
        never used as a substitute for the authoritative link. The evidence
        must be on an EXITED run of that task/mission, carry a 64-hex sha256,
        a ``rea:`` source and a fencing token equal to the token of that run
        itself
        (B-05: any non-null integer used to satisfy the gate). The run's own
        token is the binding, never ``fencing_counters.last_token`` (a later
        attempt raises the counter) and never a live lease (the lease is gone
        before REA attaches evidence). Unreadable or foreign manifests are
        skipped and never lower the gate.

        WP-E: the evidence is also verified against disk (``note`` JSON,
        subject snapshot, MANIFEST.json, members, artifact hash and optional
        membership_digest); a missing, unreadable or inconsistent snapshot is
        a gap with a reportable reason (see ``required_inspection_gaps``).
        """
        return [tid for tid, _reason in self.required_inspection_gaps(mission_id, evidence_dir)]

    def required_inspection_gaps(self, mission_id: str,
                                 evidence_dir: str | Path | None = None) -> list[tuple[str, str]]:
        """``missing_required_inspections`` with the fail-closed reason per task."""
        import re as _re

        if evidence_dir is None:
            evidence_dir = Path(self.get_mission(mission_id)["workspace"]) / "evidence"
        manifest_path = Path(evidence_dir) / "manifests"
        sha_ok = _re.compile(r"^[0-9a-fA-F]{64}$")
        missing: list[tuple[str, str]] = []
        for row in self.tasks(mission_id):
            if row["status"] != TaskState.VERIFIED.value:
                continue
            required = bool(row["inspection_required"])
            if not required and manifest_path.is_dir():
                for f in manifest_path.glob("*.json"):
                    try:
                        data = json.loads(f.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if not isinstance(data, dict):
                        continue
                    if data.get("mission_id") not in (None, mission_id):
                        continue
                    if data.get("task_id") == row["task_id"] and data.get("inspection_required"):
                        required = True
                        break
            if not required:
                continue
            # WP-D attempt binding: the evidence must belong to the run the
            # task's verification record points at. Inner joins make a missing
            # verification row or a NULL verifications.run_id a GAP.
            rows = self._con.execute(
                "SELECT e.sha256, e.source, e.fencing_token, e.note, e.path AS ev_path, "
                "e.run_id AS ev_run_id, v.artifact_sha256 AS verified_sha256, "
                "t.artifact_path, t.artifact_sha256 AS task_artifact_sha256, "
                "r.run_id AS run_run_id, r.fencing_token AS run_token "
                "FROM evidence e "
                "JOIN tasks t ON t.task_id = e.task_id "
                "JOIN verifications v ON v.verification_id = t.verification_id "
                "JOIN runs r ON r.run_id = v.run_id "
                "WHERE e.task_id=? AND e.kind='rea_inspection' AND e.mission_id=? "
                "AND e.run_id IS NOT NULL AND v.run_id IS NOT NULL "
                "AND e.run_id = v.run_id AND v.task_id = t.task_id "
                "AND r.mission_id=? AND r.task_id=e.task_id "
                "AND r.status='EXITED' AND e.fencing_token = r.fencing_token",
                (row["task_id"], mission_id, mission_id)).fetchall()
            valid = False
            reason = "tidak ada evidence rea_inspection yang terikat ke run VERIFIED"
            workspace = str(self.get_mission(mission_id)["workspace"])
            for ev in rows:
                sha = ev["sha256"]
                source = ev["source"]
                if ev["fencing_token"] is None:
                    reason = "evidence rea_inspection tanpa fencing token"
                    continue
                if not isinstance(sha, str) or not sha_ok.match(sha):
                    reason = "sha256 evidence bukan 64-hex"
                    continue
                if not isinstance(source, str) or not source.startswith("rea:"):
                    reason = "source evidence bukan rea:*"
                    continue
                problem = self._inspection_evidence_problem(
                    ev, row["task_id"], workspace, evidence_dir)
                if problem is not None:
                    reason = problem
                    continue
                valid = True
                break
            if not valid:
                missing.append((row["task_id"], reason))
        return missing

    def _inspection_evidence_problem(self, ev, task_id: str, workspace: str,
                                     evidence_dir) -> str | None:
        """WP-E: verify one persisted rea_inspection row against disk.

        ``note`` is the inspection JSON; the subject snapshot it names must be
        present, intact and match the artifact NOW (fail-closed with a reason).
        """
        from .inspection_evidence import inspection_problem
        note = ev["note"]
        if not isinstance(note, str) or not note.strip():
            return "note evidence kosong"
        try:
            inspection = json.loads(note)
        except ValueError:
            return "note bukan JSON yang valid"
        artifact = ev["artifact_path"]
        if not artifact:
            return "artefak task tidak tercatat"
        # WP-E: evidence.path is the artifact path recorded by the runner.
        # It must name the task artifact NOW: a missing or foreign path is
        # a gap, never a row that is accepted because the sha looks right.
        ev_path = ev["ev_path"]
        if not isinstance(ev_path, str) or not ev_path:
            return "evidence tanpa path artefak"
        try:
            same = Path(ev_path).resolve() == Path(artifact).resolve()
            readable = Path(ev_path).is_file() and Path(ev_path).stat().st_size >= 0
            Path(ev_path).read_bytes()
        except OSError:
            return "evidence path tidak dapat dibaca di disk"
        if not readable:
            return "evidence path tidak ada di disk atau bukan file"
        if not same:
            return "evidence path bukan artefak task yang diinspeksi"
        return inspection_problem(
            inspection, task_id=task_id, artifact=artifact,
            mission_id=self.get_task(task_id)["mission_id"],
            run_id=ev["run_run_id"], fencing_token=ev["run_token"],
            artifact_sha256=ev["task_artifact_sha256"] or ev["verified_sha256"],
            known_hashes=self.accepted_hashes(task_id),
            workspace=workspace, evidence_dir=str(evidence_dir))

    def reconcile(self, mission_id: str, actor: str = "runner",
                  evidence_dir: str | Path | None = None) -> tuple[str, list[str]]:
        """Final reconciliation against the requirement manifest.

        R5-V1 (WP-F): a terminal mission is never rewritten (no UPDATE, no
        event), but its persisted status is not a verdict on the evidence
        NOW. COMPLETED / COMPLETED_WITH_LIMITATIONS are re-checked read-only
        against the same gate; a gap or open requirement returns
        ``STALE_COMPLETED`` with the gap ids. FAILED / STOPPED stay as they are.
        """
        with self.immediate():
            m = self.get_mission(mission_id)
            cur = MissionState(m["status"])
            if cur in _MISSION_TERMINAL:
                # Never overwrite a terminal state (STOPPED/FAILED/COMPLETED...).
                if cur in (MissionState.COMPLETED, MissionState.COMPLETED_WITH_LIMITATIONS):
                    required = {row["task_id"]: TaskState(row["status"])
                                for row in self.tasks(mission_id)}
                    ok, pending = mission_may_complete(required)
                    gaps = list(pending)
                    if ok:
                        gaps = [tid for tid, _reason in
                                self.required_inspection_gaps(mission_id, evidence_dir)]
                    if gaps:
                        return "STALE_COMPLETED", gaps
                return cur.value, []
            if cur not in _RECONCILABLE:
                mission(cur, MissionState.RECONCILING)  # legal table
                self._con.execute("UPDATE missions SET status=?, updated_at=? WHERE mission_id=?",
                                  (MissionState.RECONCILING.value, utcnow(), mission_id))
                self._event("transition", actor, mission_id=mission_id, frm=cur,
                            to=MissionState.RECONCILING, detail="reconciliation diminta")
            required = {row["task_id"]: TaskState(row["status"]) for row in self.tasks(mission_id)}
            # HOR-023: a mission with tasks still able to progress is resumable,
            # not failed. Only terminal-but-unsuccessful tasks justify FAILED.
            resumable = [tid for tid, st in required.items() if st not in TERMINAL_TASK_STATES]
            if resumable:
                self._con.execute("UPDATE missions SET status=?, updated_at=? WHERE mission_id=?",
                                  (MissionState.RUNNING.value, utcnow(), mission_id))
                self._event("reconciliation", actor, mission_id=mission_id,
                            to=MissionState.RUNNING,
                            detail="belum final: " + ",".join(resumable))
                return "INCOMPLETE", resumable
            ok, pending = mission_may_complete(required)
            if ok:
                # R5-V1 (F-03): a mission that requires an inspection never
                # becomes COMPLETED without valid persisted inspection evidence.
                # Stay in RECONCILING and name the gap; a later reconcile after
                # the evidence exists completes normally.
                gap_pairs = self.required_inspection_gaps(mission_id, evidence_dir)
                gaps = [tid for tid, _reason in gap_pairs]
                if gaps:
                    self._event("reconciliation", actor, mission_id=mission_id,
                                to=MissionState.RECONCILING,
                                detail="required inspection belum lengkap: "
                                       + format_inspection_gaps(gap_pairs))
                    return "BLOCKED", gaps
            final = MissionState.COMPLETED if ok else MissionState.FAILED
            self._con.execute("UPDATE missions SET status=?, updated_at=?, reconciled_at=?, "
                              "completed_at=? WHERE mission_id=?",
                              (final.value, utcnow(), utcnow(),
                               utcnow() if ok else None, mission_id))
            self._event("reconciliation", actor, mission_id=mission_id, to=final,
                        detail="pending: " + ",".join(pending) if pending else "semua requirement VERIFIED")
            return final.value, pending
