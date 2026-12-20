"""Persistent mission store on SQLite (HOR v0.2, WP-03).

Every state change runs inside a single transaction. Where the database can
enforce an invariant (fencing, identity, verification, adjudication, foreign
keys, idempotent receipts) it does, and Python guards stay as a second layer.

Concurrency model: WAL + ``BEGIN IMMEDIATE`` for writers, a bounded busy
timeout, and short transactions. Claims are serialised by the database lock,
so two connections or two processes cannot claim the same task.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from .states import (
    GuardError, MissionState, TaskState, WorkerIdentity, guard_not_applicable,
    guard_task_running, guard_verified, guard_worker_mutation, mission,
    mission_may_complete,
)
from .worker import Outcome, RetryPolicy, may_retry

SCHEMA_VERSION = 3
DEFAULT_LEASE_SECONDS = 30 * 60
DEFAULT_BUSY_TIMEOUT_MS = 5000


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _plus(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


class StoreError(RuntimeError):
    """Raised for store-level contract violations."""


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


class MissionStore:
    """SQLite-backed persistent store. One instance per connection."""

    def __init__(self, path: str | Path, busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS):
        self.path = str(path)
        self._con = sqlite3.connect(self.path, timeout=busy_timeout_ms / 1000,
                                   isolation_level=None)  # explicit transactions
        self._con.row_factory = sqlite3.Row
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
        """BEGIN IMMEDIATE ... COMMIT, rollback on any error."""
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
    def create_mission(self, name: str, workspace: str,
                       deadline_at: str | None = None, max_tasks: int | None = None) -> str:
        mid = str(uuid.uuid4())
        with self.immediate():
            self._con.execute(
                "INSERT INTO missions (mission_id,name,workspace,status,created_at,updated_at,"
                "deadline_at,max_tasks) VALUES (?,?,?,?,?,?,?,?)",
                (mid, name, workspace, MissionState.PENDING.value, utcnow(), utcnow(),
                 deadline_at, max_tasks))
            self._event("mission_created", "runner", mission_id=mid,
                        to=MissionState.PENDING, detail=name)
        return mid

    def get_mission(self, mission_id: str) -> sqlite3.Row:
        row = self._con.execute("SELECT * FROM missions WHERE mission_id=?", (mission_id,)).fetchone()
        if row is None:
            raise StoreError(f"mission tidak ada: {mission_id}")
        return row

    def mission_to(self, mission_id: str, new: MissionState, actor: str, reason: str = "") -> None:
        with self.immediate():
            row = self.get_mission(mission_id)
            cur = MissionState(row["status"])
            mission(cur, new)  # legal table
            self._con.execute("UPDATE missions SET status=?, updated_at=? WHERE mission_id=?",
                              (new.value, utcnow(), mission_id))
            self._event("transition", actor, mission_id=mission_id, frm=cur, to=new, detail=reason)

    # ---------------------------------------------------------------- tasks
    def add_task(self, mission_id: str, task_id: str, title: str, instruction: str,
                 deps: list[str] | None = None, priority: int = 0,
                 manifest_pos: int = 0, assigned_agent: str | None = None,
                 resource_key: str | None = None, max_attempts: int = 2,
                 retry_policy: RetryPolicy = RetryPolicy.NEVER) -> None:
        with self.immediate():
            known = {r[0] for r in self._con.execute(
                "SELECT task_id FROM tasks WHERE mission_id=?", (mission_id,))}
            missing = [d for d in (deps or []) if d not in known]
            if missing:
                raise StoreError(f"dependency tidak ada dalam mission: {missing}")
            self._con.execute(
                "INSERT INTO tasks (task_id,mission_id,title,instruction,deps,status,"
                "priority,manifest_pos,assigned_agent,resource_key,max_attempts,retry_policy,"
                "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, mission_id, title, instruction, json.dumps(deps or []),
                 TaskState.PENDING.value, priority, manifest_pos, assigned_agent,
                 resource_key, max_attempts, retry_policy.value, utcnow(), utcnow()))

    def get_task(self, task_id: str) -> sqlite3.Row:
        row = self._con.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise StoreError(f"task tidak ada: {task_id}")
        return row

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
        with self.immediate():
            self._set_task(task_id, new, actor, reason)

    # --------------------------------------------------------------- claims
    def next_fencing_token(self, task_id: str) -> int:
        """Monotonic token from the counter (never a free number)."""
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
                raise StoreError(f"task tidak dapat diklaim: status {t['status']}")
            m = self.get_mission(t["mission_id"])
            if MissionState(m["status"]) is not MissionState.RUNNING:
                raise StoreError(f"mission tidak RUNNING: {m['status']}")
            live = self._con.execute(
                "SELECT task_id, expires_at FROM leases WHERE task_id=?", (task_id,)).fetchone()
            if live:
                raise StoreError(f"task masih di-lease sampai {live['expires_at']}")
            # Dependencies must be VERIFIED.
            deps = json.loads(t["deps"] or "[]")
            for d in deps:
                dr = self._con.execute("SELECT status FROM tasks WHERE task_id=?", (d,)).fetchone()
                if dr is None or TaskState(dr["status"]) is not TaskState.VERIFIED:
                    raise StoreError(f"dependency {d} belum VERIFIED ({dr['status'] if dr else 'hilang'})")
            if t["resource_key"]:
                held = self._con.execute("SELECT task_id FROM resource_locks WHERE resource_key=?",
                                        (t["resource_key"],)).fetchone()
                if held:
                    raise StoreError(f"resource {t['resource_key']} dikunci oleh {held['task_id']}")

            attempt = t["attempts"] + 1
            token = self.next_fencing_token(task_id)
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
            self._set_task(task_id, TaskState.CLAIMED, "runner", f"claim attempt {attempt}")
            self._con.execute("UPDATE tasks SET attempts=? WHERE task_id=?", (attempt, task_id))
            return Claim(task_id=task_id, run_id=run_id, fencing_token=token,
                         attempt=attempt, mission_id=t["mission_id"])

    # ------------------------------------------------------------ identity
    def record_identity(self, run_id: str, token: int, pid: int,
                        created_epoch_ms: int) -> None:
        """Persist the REAL worker identity. Fencing must be current (HOR-004)."""
        with self.immediate():
            r = self._con.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if r is None:
                raise StoreError(f"run tidak ada: {run_id}")
            self._assert_active_token(r["task_id"], token)
            self._con.execute(
                "UPDATE runs SET worker_pid=?, worker_created_epoch_ms=?, worker_started_at=?, "
                "status='RUNNING' WHERE run_id=?",
                (pid, created_epoch_ms, utcnow(), run_id))
            guard_task_running(WorkerIdentity(pid, created_epoch_ms, run_id))
            self._set_task(r["task_id"], TaskState.DISPATCHED, "runner", "proses dibuat")
            self._set_task(r["task_id"], TaskState.RUNNING, "runner",
                           f"identitas worker pid={pid}")

    def _assert_active_token(self, task_id: str, token: int) -> None:
        row = self._con.execute("SELECT fencing_token FROM leases WHERE task_id=?",
                                (task_id,)).fetchone()
        active = row["fencing_token"] if row else None
        guard_worker_mutation(active, token)

    def heartbeat(self, run_id: str, token: int, lease_seconds: int = DEFAULT_LEASE_SECONDS) -> None:
        with self.immediate():
            r = self._con.execute("SELECT task_id FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if r is None:
                raise StoreError(f"run tidak ada: {run_id}")
            self._assert_active_token(r["task_id"], token)
            self._con.execute("UPDATE leases SET heartbeat_at=?, expires_at=? WHERE task_id=?",
                              (utcnow(), _plus(lease_seconds), r["task_id"]))

    # ---------------------------------------------------------- completion
    def finish_run(self, run_id: str, token: int, facts: RunFacts,
                   artifact_path: str | None = None,
                   artifact_sha256: str | None = None,
                   verifier: str = "runner") -> str:
        """Record the worker result and move the task. Returns the task status."""
        with self.immediate():
            r = self._con.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if r is None:
                raise StoreError(f"run tidak ada: {run_id}")
            task_id = r["task_id"]
            self._assert_active_token(task_id, token)
            self._con.execute(
                "UPDATE runs SET status='EXITED', exit_code=?, agent_end=?, final_stop_reason=?, "
                "result_ok=?, outcome=?, error=?, finished_at=? WHERE run_id=?",
                (facts.exit_code, int(bool(facts.agent_end)), facts.final_stop_reason,
                 int(facts.outcome is Outcome.SUCCESS), facts.outcome.value,
                 facts.error, utcnow(), run_id))
            t = self.get_task(task_id)
            cur = TaskState(t["status"])
            # Reach VERIFYING through the legal path only.
            if cur is TaskState.CLAIMED:
                self._set_task(task_id, TaskState.DISPATCHED, "runner",
                               "dispatch diakui tanpa identitas (hasil tidak dapat diverifikasi)")
                cur = TaskState.DISPATCHED
            if cur is TaskState.DISPATCHED:
                self._set_task(task_id, TaskState.RUNNING, "runner", "worker selesai, identitas tidak tercatat")
                cur = TaskState.RUNNING
            self._set_task(task_id, TaskState.VERIFYING, "runner", f"outcome={facts.outcome.value}")

            status: str
            if facts.outcome is Outcome.SUCCESS:
                if artifact_path and artifact_sha256:
                    vid = str(uuid.uuid4())
                    self._con.execute(
                        "INSERT INTO verifications VALUES (?,?,?,?,?,?,?,?)",
                        (vid, task_id, run_id, artifact_sha256, 1, 1, verifier, utcnow()))
                    guard_verified(vid, artifact_sha256)
                    self._con.execute(
                        "INSERT INTO evidence (evidence_id,task_id,run_id,mission_id,kind,path,"
                        "sha256,source,fencing_token,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (str(uuid.uuid4()), task_id, run_id, t["mission_id"], "artifact",
                         artifact_path, artifact_sha256, r["adapter"], token, utcnow()))
                    self._set_task(task_id, TaskState.VERIFIED, "verifier",
                                   "artefak terverifikasi", verification_id=vid,
                                   artifact_path=artifact_path, artifact_sha256=artifact_sha256,
                                   finished_at=utcnow())
                    status = TaskState.VERIFIED.value
                else:
                    self._set_task(task_id, TaskState.PARTIAL, "verifier",
                                   "tidak ada artefak terverifikasi", finished_at=utcnow())
                    status = TaskState.PARTIAL.value
            elif may_retry(facts.outcome, RetryPolicy(t["retry_policy"])) and \
                    t["attempts"] < t["max_attempts"]:
                self._set_task(task_id, TaskState.FAILED, "runner", "gagal (retry diizinkan)")
                self._set_task(task_id, TaskState.READY, "runner", "retry berikutnya")
                status = TaskState.READY.value
            else:
                self._set_task(task_id, TaskState.BLOCKED, "runner",
                               "outcome tidak diketahui atau retry habis: tidak diulang",
                               finished_at=utcnow())
                status = TaskState.BLOCKED.value

            self._con.execute("DELETE FROM leases WHERE task_id=?", (task_id,))
            self._con.execute("DELETE FROM resource_locks WHERE task_id=?", (task_id,))
            return status

    # ------------------------------------------------------------ evidence
    def add_evidence(self, run_id: str, token: int, kind: str, path: str,
                     sha256: str, source: str) -> str:
        with self.immediate():
            r = self._con.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if r is None:
                raise StoreError(f"run tidak ada: {run_id}")
            self._assert_active_token(r["task_id"], token)
            eid = str(uuid.uuid4())
            self._con.execute(
                "INSERT INTO evidence (evidence_id,task_id,run_id,mission_id,kind,path,sha256,"
                "source,fencing_token,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (eid, r["task_id"], run_id, r["mission_id"], kind, path, sha256, source,
                 token, utcnow()))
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
        if status not in ("pending", "delivered", "failed", "unknown"):
            raise StoreError(f"status receipt tidak sah: {status}")
        with self.immediate():
            self._con.execute(
                "UPDATE delivery_receipts SET status=?, attempts=attempts+1, error=?, "
                "updated_at=?, delivered_at=CASE WHEN ?='delivered' THEN ? ELSE delivered_at END "
                "WHERE mission_id=? AND kind=? AND idempotency_key=?",
                (status, error, utcnow(), status, utcnow(), mission_id, kind, key))

    # --------------------------------------------------------------- final
    def reconcile(self, mission_id: str, actor: str = "runner") -> tuple[str, list[str]]:
        """Final reconciliation against the requirement manifest."""
        with self.immediate():
            m = self.get_mission(mission_id)
            if MissionState(m["status"]) is not MissionState.RECONCILING:
                self._con.execute("UPDATE missions SET status=?, updated_at=? WHERE mission_id=?",
                                  (MissionState.RECONCILING.value, utcnow(), mission_id))
                self._event("transition", actor, mission_id=mission_id, frm=m["status"],
                            to=MissionState.RECONCILING, detail="semua task terminal")
            required = {row["task_id"]: TaskState(row["status"]) for row in self.tasks(mission_id)}
            ok, pending = mission_may_complete(required)
            final = MissionState.COMPLETED if ok else MissionState.FAILED
            self._con.execute("UPDATE missions SET status=?, updated_at=?, reconciled_at=?, "
                              "completed_at=? WHERE mission_id=?",
                              (final.value, utcnow(), utcnow(),
                               utcnow() if ok else None, mission_id))
            self._event("reconciliation", actor, mission_id=mission_id, to=final,
                        detail="pending: " + ",".join(pending) if pending else "semua requirement VERIFIED")
            return final.value, pending
