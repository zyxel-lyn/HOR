"""Bounded sequential mission runner (Herompea v0.2, WP-05A).

Uses the real persistent store and a worker adapter. No cron: the runner loops
until the mission is finished or a bound is reached.

Invariants it enforces (not merely documents):
- a task enters RUNNING only after a committed dispatch marker and a recorded
  worker identity;
- the outcome is recomputed from raw process facts;
- only the independent verification gate may set VERIFIED;
- an unknown outcome blocks instead of retrying;
- the mission is reconciled before it can complete;
- one durable final report, delivered through an idempotent receipt.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from .selection import TaskView, select_next
from .states import MissionState, TaskState
from .store import BudgetExhausted, Claim, ClaimContention, MissionStore, RunFacts
from hor.adapters.base import process_identity
from .worker import Outcome, RetryPolicy, WorkerRequest, WorkerResult
from .verify import Reviewer, VerificationRequest, machine_verify
from .recovery import BLOCKED, OWNER_DECIDES, RecoveryPlan, apply_recovery, plan_recovery

# Acceptance policies (WP-06R/HOR-021): deterministic is only used when a
# mission explicitly declares that its requirement is fully deterministic.
ACCEPTANCE_DETERMINISTIC = "deterministic"
ACCEPTANCE_SEMANTIC = "semantic"

# R5-07B: a code-less SQLite error counts as contention only when the message
# names the DATABASE as locked or busy. A bare substring is too loose: a schema
# error such as "no such table: busy_tasks" must stay material.
_SQLITE_TRANSIENT_MSG = re.compile(r"database (table |schema )?(is )?(locked|busy)",
                                   re.IGNORECASE)


def _sqlite_transient(exc: BaseException) -> bool:
    """R5-07 (F5/F3): only SQLITE_BUSY (5) / SQLITE_LOCKED (6) are transient.

    Extended codes count by their primary code (``code & 0xFF``), e.g.
    SQLITE_BUSY_SNAPSHOT (517). Python >= 3.11 exposes ``sqlite_errorcode`` on
    errors from a real database; a manually built exception has no attribute, so
    the message must name the database as locked or busy (``database is locked``,
    ``database table is locked``, ``database is busy``) to be treated as
    contention. ``no such table: busy_tasks`` is a material error, not contention.
    """
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        return (int(code) & 0xFF) in (5, 6)
    return _SQLITE_TRANSIENT_MSG.search(str(exc)) is not None


# A verification function receives (task_id, run_id, artifact_path) and returns
# (machine_ok, semantic_ok, reason). WP-06 owns the general engine; a mission
# supplies a narrow deterministic fixture in the meantime.
Verifier = Callable[[str, str, str], tuple[bool, bool, str]]


class WorkerLike(Protocol):
    """What the runner needs from a launched worker (see adapters.omp.LiveWorker)."""

    run_id: str
    pid: int
    created_ms: int

    def wait(self, timeout_s: int) -> tuple[int | None, bool]: ...
    def cancel(self) -> None: ...


class AdapterLike(Protocol):
    kind: object

    def spawn(self, req: WorkerRequest) -> WorkerLike: ...
    def parse(self, live: WorkerLike, exit_code: int | None, timed_out: bool = False,
              cancelled: bool = False, req: WorkerRequest | None = None) -> WorkerResult: ...


@dataclass
class TaskSpec:
    """One task of a synthetic mission."""

    task_id: str
    instruction: str
    artifact: str                      # relative to workspace
    deps: tuple[str, ...] = ()
    max_attempts: int = 1
    retry_policy: RetryPolicy = RetryPolicy.NEVER


@dataclass
class RunnerResult:
    mission_id: str
    status: str
    processed: int = 0
    transitions: list[tuple[str, str, str, float]] = field(default_factory=list)
    continuation_latencies: list[float] = field(default_factory=list)
    runs: list[dict] = field(default_factory=list)
    report_path: str | None = None
    reason: str = ""
    recovery: RecoveryPlan | None = None
    recovery_actions: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    material_failure: bool = False


class MissionRunner:
    def __init__(self, store: MissionStore, adapter: AdapterLike, workspace: str,
                 verifier: Verifier | None, provider_model: str,
                 evidence_dir: str | None = None,
                 acceptance: str = ACCEPTANCE_SEMANTIC,
                 reviewer: Reviewer | None = None):
        self.store = store
        self.adapter = adapter
        self.workspace = str(Path(workspace))
        self.verifier = verifier
        self.provider_model = provider_model
        self.acceptance = acceptance
        self.reviewer = reviewer
        # Per-instance state: a class-level dict would leak between runners.
        self._artifacts: dict[str, str] = {}
        self.inspector = None          # callable(task_id, artifact_path) -> dict
        self.inspection_required: set[str] = set()
        self.expected: dict[str, str] = {}
        self.baseline: dict[str, str] = {}
        self._baseline_attempt: dict[str, int] = {}
        self._verified_at: float | None = None
        self.evidence_dir = str(Path(evidence_dir or Path(self.workspace) / "evidence"))
        self._worker: WorkerLike | None = None
        self._t0 = time.time()

    # ------------------------------------------------------------- helpers
    def _log(self, res: "RunnerResult", task_id: str, frm: str, to: str) -> None:
        res.transitions.append((task_id, frm, to, round(time.time() - self._t0, 3)))

    def cancel(self) -> None:
        """Owner stop / emergency: never leaves an owned worker running."""
        if self._worker is not None:
            self._worker.cancel()

    def _sqlite_loop_failure(self, res: "RunnerResult", tid: str, claim: "Claim",
                             phase: str, exc: sqlite3.Error) -> None:
        """R5-07B: classify a SQLite error in the dispatch -> identity writes.

        The same rule as ``claim``: a transient lock/busy leaves the mission
        RUNNING (the result ends BOUNDED), any other SQLite failure is material
        and must persist BLOCKED so the CLI exits non-zero. The worker is
        cancelled whenever one was spawned.
        """
        if self._worker is not None:
            try:
                self._worker.cancel()
            except Exception:  # noqa: BLE001
                pass
            self._worker = None
        if _sqlite_transient(exc):
            res.reason = res.reason or f"{phase} {tid} tertunda (database): {exc}"
            res.notes.append(f"sqlite transient {tid}: {exc}")
            # R5-07C: persist the raw run facts best effort and return the task
            # to the queue, so recovery no longer sees an in-flight DISPATCHED
            # run without a worker identity (a permanent dead end). Both writes
            # share one transaction: if the database refuses them (e.g.
            # readonly), the note records it and the transient outcome below is
            # unchanged (mission RUNNING, result BOUNDED, exit 0).
            try:
                with self.store.immediate():
                    self.store.mark_run_facts(
                        claim.run_id, claim.fencing_token,
                        RunFacts(exit_code=None, agent_end=False, final_stop_reason=None,
                                 error=res.reason or f"{phase} {tid} tertunda (database)"))
                    self.store.requeue_transient(claim.run_id)
            except Exception as e:  # noqa: BLE001
                res.notes.append(f"mark_run_facts {tid} gagal: {e}")
            return
        reason = f"{phase} {tid} gagal: {type(exc).__name__}: {exc}"
        res.status = "BLOCKED"
        res.reason = reason
        res.material_failure = True
        # Best effort: record the failure on the run before giving up. A broken
        # (e.g. readonly) database refuses this too; that never changes the
        # material outcome above.
        try:
            self.store.mark_run_facts(
                claim.run_id, claim.fencing_token,
                RunFacts(exit_code=None, agent_end=False, final_stop_reason=None,
                         error=reason))
        except Exception as e:  # noqa: BLE001
            res.notes.append(f"mark_run_facts {tid} gagal: {e}")

    # ---------------------------------------------------------------- run
    def run(self, mission_id: str, max_tasks: int = 5, deadline_s: int = 900,
            task_timeout_s: int = 300, heartbeat_s: int = 15, recover: bool = True) -> RunnerResult:
        res = RunnerResult(mission_id=mission_id, status="UNKNOWN")
        started = time.time()
        m = self.store.get_mission(mission_id)
        if MissionState(m["status"]) is MissionState.PENDING:
            self.store.mission_to(mission_id, MissionState.RUNNING, "runner", "mulai")
        elif MissionState(m["status"]) is MissionState.COMPLETED:
            # Nothing left to execute: only the report/receipt may be missing.
            res.status = "COMPLETED"
            res.report_path = self._write_report(res)
            return res
        elif MissionState(m["status"]) is MissionState.PAUSED:
            # Pause/resume: transisi sah PAUSED -> RUNNING (MISSION_ALLOWED).
            self.store.mission_to(mission_id, MissionState.RUNNING, "runner", "resume dari PAUSED")
            # lanjutkan eksekusi (jangan return di sini)
        elif MissionState(m["status"]) is MissionState.BLOCKED:
            # BLOCKED bukan izin untuk mencoba lagi: harus lewat owner resolution.
            res.status = "BLOCKED"
            res.reason = ("mission BLOCKED: buka kembali lewat 'mission reopen "
                          "--mission-id ... --reason ...' (keputusan owner) sebelum start/resume")
            return res
        elif MissionState(m["status"]) is not MissionState.RUNNING:
            res.status = m["status"]
            res.reason = "mission tidak RUNNING: " + m["status"]
            return res

        if recover:
            plan = plan_recovery(self.store._con, mission_id)
            res.recovery = plan
            actions = apply_recovery(self.store, plan)
            res.recovery_actions = actions
            if plan.next_action in (BLOCKED, OWNER_DECIDES):
                res.status = plan.next_action
                res.reason = "; ".join(a for a in actions) or plan.next_action
                return res

        runner_pid = os.getpid()
        # Real identity of the runner process, not a placeholder.
        runner_created = process_identity(runner_pid)

        # HOR-028: a run that already EXITED but whose task is still VERIFYING is
        # finished work, not new work. Continue verification BEFORE claiming
        # anything, and never re-run the worker.
        if recover:
            for row in self.store.tasks(mission_id):
                if row["status"] == TaskState.VERIFYING.value:
                    res.notes.append(f"melanjutkan verifikasi {row['task_id']} tanpa menjalankan ulang worker")
                    self._resume_verification(res, row["task_id"])

        try:
            # max_tasks=None means unlimited for this mission (the deadline still bounds it).
            while (max_tasks is None or res.processed < max_tasks) and time.time() - started < deadline_s:
                m = self.store.get_mission(mission_id)
                if MissionState(m["status"]) is MissionState.PAUSED:
                    res.status = "PAUSED"
                    return res
                if MissionState(m["status"]) is MissionState.STOPPED:
                    res.status = "STOPPED"
                    return res

                # Remaining mission budget, recomputed before every invocation.
                remaining = deadline_s - (time.time() - started)
                if remaining <= 0:
                    res.reason = "deadline mission tercapai"
                    break

                rows = self.store.tasks(mission_id)
                views = [TaskView(task_id=r["task_id"], status=TaskState(r["status"]),
                                  deps=tuple(json.loads(r["deps"] or "[]")),
                                  position=r["manifest_pos"]) for r in rows]
                sel = select_next(views)
                if sel.chosen is None:
                    break
                tid = sel.chosen.task_id
                if self._verified_at is not None:
                    res.continuation_latencies.append(round(time.time() - self._verified_at, 3))
                    self._verified_at = None

                # 1. atomic claim
                try:
                    claim = self.store.claim(
                        tid, adapter=str(getattr(self.adapter.kind, "value", self.adapter.kind)),
                        provider_model=self.provider_model, owner_pid=runner_pid,
                        owner_created_epoch_ms=runner_created)
                except BudgetExhausted as e:
                    # R5-01: a bounded stop is not a failure. The invocation
                    # budget or the mission deadline really did end this round.
                    res.reason = res.reason or f"claim {tid} ditolak: {e}"
                    break
                except ClaimContention as e:
                    # R5-01: transient contention (lease held, concurrent state
                    # change, dependency not yet verified, resource lock). The
                    # mission stays RUNNING so the next invocation retries; it
                    # is never parked in BLOCKED for someone else's lease.
                    res.reason = res.reason or f"claim {tid} ditunda: {e}"
                    res.notes.append(f"contention {tid}: {e}")
                    break
                except sqlite3.Error as e:
                    if _sqlite_transient(e):
                        # R5-01 (audit #1): a locked or busy database is contention
                        # from another process, not a defect of this task. The
                        # mission stays RUNNING and the next invocation retries; a
                        # transient lock never parks a mission in BLOCKED.
                        res.reason = res.reason or f"claim {tid} tertunda (database): {e}"
                        res.notes.append(f"sqlite transient {tid}: {e}")
                        break
                    # R5-07 (F5): any other SQLite failure (no such table, a
                    # readonly database, disk I/O error) is material, never BOUNDED.
                    res.status = "BLOCKED"
                    res.reason = f"claim {tid} gagal: {type(e).__name__}: {e}"
                    res.material_failure = True
                    break
                except Exception as e:  # noqa: BLE001
                    # R5-01: a material claim refusal (attempt budget exhausted,
                    # malformed legacy row, no quota left) must not be reported as
                    # a successful bounded run. Persist BLOCKED, the only resumable
                    # holding state, and return non-zero from the CLI.
                    res.status = "BLOCKED"
                    res.reason = f"claim {tid} gagal: {e}"
                    res.material_failure = True
                    break
                self._log(res, tid, "READY", "CLAIMED")

                # 2. durable dispatch marker BEFORE spawn (no duplicate dispatch)
                try:
                    self.store.mark_dispatch_attempted(claim.run_id, claim.fencing_token)
                except sqlite3.Error as e:
                    self._sqlite_loop_failure(res, tid, claim, "dispatch", e)
                    break

                # 3. launch an owned worker; a spawn failure must be reconciled
                row = self.store.get_task(tid)
                req = WorkerRequest(task_id=tid, instruction=row["instruction"],
                                    workspace=self.workspace, kind=self.adapter.kind,
                                    provider_model=self.provider_model, attempt=claim.attempt,
                                    timeout_s=int(min(task_timeout_s, remaining)),
                                    retry_policy=RetryPolicy(row["retry_policy"]),
                                    run_id=claim.run_id)
                # HOR-032: the baseline belongs to THIS attempt, taken at dispatch
                # and persisted, so recovery reuses it instead of re-snapshotting
                # the worker's own output.
                if tid not in self._artifacts:
                    # The trusted manifest also lives in the task row, so a mission
                    # created through the CLI is verifiable without extra setup.
                    default_artifact = str(Path(self.workspace) / f"{tid}.txt")
                    self.register_artifact(tid, default_artifact,
                                           expected_content=row["expected_content"] or None)
                try:
                    self._persist_manifest(claim)
                except sqlite3.Error as e:
                    self._sqlite_loop_failure(res, tid, claim, "manifest", e)
                    break
                try:
                    live = self.adapter.spawn(req)
                except Exception as e:  # noqa: BLE001
                    # Conservative: the attempt is recorded as failed with an unknown
                    # outcome, evidence is kept, and the task cannot look READY.
                    self.store.mark_run_facts(
                        claim.run_id, claim.fencing_token,
                        RunFacts(exit_code=None, agent_end=False, final_stop_reason=None,
                                 error=f"spawn gagal: {e}"))
                    res.runs.append({"task_id": tid, "run_id": claim.run_id, "worker_pid": None,
                                     "worker_created_epoch_ms": None, "exit_code": None,
                                     "outcome": "SPAWN_FAILED"})
                    self._log(res, tid, "DISPATCHED", "BLOCKED")
                    res.status = "BLOCKED"
                    res.reason = f"spawn {tid} gagal: {e}"
                    break
                self._worker = live

                # 4. identity (the only path to RUNNING)
                try:
                    self.store.record_identity(claim.run_id, claim.fencing_token,
                                               live.pid, live.created_ms)
                    self._log(res, tid, "DISPATCHED", "RUNNING")
                except sqlite3.Error as e:
                    # R5-07B: sqlite3.Error BEFORE the generic handler; a
                    # material error here used to fall through to reconcile()
                    # and end as BOUNDED with exit 0.
                    self._sqlite_loop_failure(res, tid, claim, "identity", e)
                    break
                except Exception as e:  # noqa: BLE001
                    # R5-07C: a non-SQLite store error at identity is material
                    # too (e.g. a stale fencing token): persist BLOCKED and let
                    # the CLI exit 2 instead of reconciling to BOUNDED exit 0.
                    live.cancel()
                    self._worker = None
                    res.status = "BLOCKED"
                    res.reason = f"identity {tid} gagal: {e}"
                    res.material_failure = True
                    break

                # 5. bounded wait with heartbeat, then real execution facts
                exit_code, timed_out = self._wait_with_heartbeat(
                    live, claim, timeout_s=int(min(task_timeout_s, remaining)),
                    heartbeat_s=heartbeat_s)
                self._worker = None
                result = self.adapter.parse(live, exit_code=exit_code, timed_out=timed_out, req=req)
                # HOR-022: a result from a different run is not this run's result.
                result_run_id = getattr(result, "run_id", None) or getattr(live, "run_id", None)
                if result_run_id != claim.run_id:
                    self.store.mark_run_facts(
                        claim.run_id, claim.fencing_token,
                        RunFacts(exit_code=exit_code, agent_end=False, final_stop_reason=None,
                                 error=f"run id tidak cocok: {result_run_id} != {claim.run_id}"))
                    res.runs.append({"task_id": tid, "run_id": claim.run_id,
                                     "worker_pid": live.pid, "worker_created_epoch_ms": live.created_ms,
                                     "exit_code": exit_code, "outcome": "RUN_ID_MISMATCH"})
                    self._log(res, tid, "RUNNING", "BLOCKED")
                    res.status = "BLOCKED"
                    res.reason = f"run id worker tidak cocok untuk {tid}"
                    break
                capture = getattr(live, "capture_status", lambda: {"complete": True})()
                self.store.mark_run_facts(
                    claim.run_id, claim.fencing_token,
                    RunFacts(exit_code=result.exit_code, agent_end=result.agent_end,
                             final_stop_reason=result.final_stop_reason, answer=result.answer,
                             timed_out=timed_out,
                             capture_complete=bool(capture.get("complete", True)),
                             capture_truncated=bool(capture.get("truncated", False)),
                             capture_bytes=int(capture.get("bytes", 0)),
                             capture_errors=tuple(capture.get("errors", ()))))
                res.runs.append({"task_id": tid, "run_id": claim.run_id, "worker_pid": live.pid,
                                 "worker_created_epoch_ms": live.created_ms,
                                 "exit_code": exit_code, "timed_out": timed_out,
                                 "outcome": result.outcome.value})

                # 6. verification pipeline: persisted facts -> machine checks ->
                #    independent adjudication -> atomic evidence attachment
                # The task state after persisting the facts is authoritative: an
                # incomplete capture leaves the task BLOCKED, so verification is
                # never attempted for it.
                task_state = self.store.get_task(tid)["status"]
                if task_state == TaskState.VERIFYING.value:
                    self._verify(res, tid, claim)
                elif result.outcome is Outcome.FAILED_RETRYABLE:
                    self._log(res, tid, "RUNNING", "READY")
                else:
                    self._log(res, tid, "RUNNING", "BLOCKED")
                res.processed += 1

                # A non-success outcome ends this invocation: a task that went
                # back to READY would otherwise be re-claimed forever.
                if result.outcome is not Outcome.SUCCESS:
                    res.reason = res.reason or f"worker {tid} berakhir: {result.outcome.value}"
                    break

                # 7. continuation latency: verified completion -> next dispatch
                if self.store.get_task(tid)["status"] == TaskState.VERIFIED.value:
                    self._verified_at = time.time()
        finally:
            # Exception or owner cancellation: never leave an owned process.
            try:
                self.cancel()
            except Exception:  # noqa: BLE001
                pass
            self._worker = None

        if res.material_failure:
            # R5-01: a material claim refusal is NOT a bounded stop. Reconciling
            # alone leaves the mission RUNNING and the CLI would exit 0 (false
            # success), so the failure is persisted as BLOCKED with its reason;
            # recovery stays an explicit owner decision (BLOCKED -> RUNNING).
            res.status = "BLOCKED"
            res.reason = res.reason or "penolakan material"
            try:
                self.store.mission_to(mission_id, MissionState.BLOCKED, "runner",
                                      res.reason[:500])
            except Exception as e:  # noqa: BLE001
                # R5-07 (F5): the BLOCKED status could not be persisted (e.g. a
                # readonly database). Never claim the row changed; keep the
                # material failure so the CLI still exits 2.
                res.notes.append(f"persist BLOCKED gagal: {e}")
            return res

        # reconcile + one durable report
        verdict, pending = self.store.reconcile(mission_id)

        res.status = verdict
        if pending and verdict != "INCOMPLETE":
            res.reason = "pending: " + ",".join(pending)
        if verdict in ("COMPLETED", "COMPLETED_WITH_LIMITATIONS"):
            # HOR-039: no report is marked delivered unless every required
            # inspection is persisted for every verified task.
            missing = self._missing_required_inspections(mission_id)
            if missing:
                res.status = "BLOCKED"
                res.reason = "required inspection belum lengkap: " + ",".join(missing)
                return res
            res.report_path = self._write_report(res)
        if res.status == "INCOMPLETE":
            res.status = "BOUNDED"
        return res

    def _wait_with_heartbeat(self, live: "WorkerLike", claim: "Claim", timeout_s: int,
                            heartbeat_s: int) -> tuple[int | None, bool]:
        """Wait for the worker, renewing the lease while it is genuinely alive.

        A heartbeat failure never kills a running worker; it is recorded and
        the wait continues so the real exit code is still captured.
        """
        end = time.time() + timeout_s
        beat_errors: list[str] = []
        while True:
            left = end - time.time()
            if left <= 0:
                break
            poll = getattr(live, "poll", None)
            if poll is not None:
                code, finished = poll(min(heartbeat_s, left))
                if finished:
                    return code, False
            else:
                code, finished = live.wait(heartbeat_s)   # fake adapters
                if finished:
                    return code, False
            try:
                self.store.heartbeat(claim.run_id, claim.fencing_token)
            except Exception as e:  # noqa: BLE001
                beat_errors.append(str(e)[:120])
        # Deadline for THIS worker reached: only now is the worker cancelled.
        code, timed_out = live.wait(0)
        return code, True if code is None else timed_out

    # ------------------------------------------------------------ helpers

    def _persist_manifest(self, claim: "Claim") -> None:
        """Record the trusted manifest for this attempt (HOR-032).

        Stored as JSON evidence bound to the run, so a later recovery uses the
        SAME baseline instead of snapshotting the artifact the worker produced.
        """
        tid = claim.task_id
        art = self._artifacts.get(tid)
        if art is None:
            return
        p = Path(art)
        sha = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
        self.baseline[tid] = sha if sha is not None else ""
        self._baseline_attempt[tid] = claim.attempt
        entry = {
            "mission_id": claim.mission_id,
            "task_id": tid,
            "run_id": claim.run_id,
            "attempt": claim.attempt,
            "fencing_token": claim.fencing_token,
            "artifact_path": art,
            "expected_content": self.expected.get(tid),
            "acceptance_policy": self.acceptance,
            "inspection_required": tid in self.inspection_required,
            "baseline_sha256": sha,
            "captured_at": "dispatch",
        }
        out = Path(self.evidence_dir) / "manifests"
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{claim.run_id}.json").write_text(json.dumps(entry, indent=2), encoding="utf-8")

    def _load_manifest(self, run_id: str) -> dict | None:
        p = Path(self.evidence_dir) / "manifests" / f"{run_id}.json"
        if not p.is_file():
            return None
        return json.loads(p.read_text(encoding="utf-8"))

    def _resume_verification(self, res: "RunnerResult", tid: str) -> None:
        """HOR-028: verify a finished run whose task is stuck in VERIFYING.

        Uses only persisted state (manifest, provenance, run facts). No worker
        is launched, and the fencing token comes from the run record itself.
        """
        run = self.store._con.execute(
            "SELECT * FROM runs WHERE task_id=? AND status='EXITED' "
            "ORDER BY attempt DESC LIMIT 1", (tid,)).fetchone()
        if run is None:
            self.store.task_to(tid, TaskState.PARTIAL, "recovery",
                               "VERIFYING tanpa run EXITED: butuh adjudikasi owner")
            self._log(res, tid, "VERIFYING", "PARTIAL")
            return
        claim = Claim(task_id=tid, run_id=run["run_id"], fencing_token=run["fencing_token"],
                      attempt=run["attempt"], mission_id=run["mission_id"])
        self._verify(res, tid, claim)

    def _inspection_problem(self, inspection, tid: str, artifact: str,
                            claim: "Claim", verdict) -> str | None:
        """Why this inspection cannot support VERIFIED (None when it can).

        Every required identity is REQUIRED: a missing field is a refusal, not a
        field that is skipped. Nothing is invented on REA's behalf.
        """
        import hashlib
        import re

        if not isinstance(inspection, dict):
            return "bukan object"
        required = ("evidence_id", "inspection_result", "task_id", "mission_id", "run_id",
                    "fencing_token", "inspector", "operation", "subject_path", "subject_sha256")
        missing = [f for f in required if inspection.get(f) in (None, "")]
        if missing:
            return f"field wajib hilang: {','.join(missing)}"
        result = str(inspection["inspection_result"]).lower()
        if result not in ("ok", "success", "passed", "complete", "complete-within-view"):
            return f"hasil inspeksi bukan keberhasilan ({result})"
        if inspection["inspector"] != "rea":
            return f"inspector bukan rea ({inspection['inspector']!r})"
        if str(inspection["operation"]) != "inspect_artifact":
            return f"operation bukan inspect_artifact ({inspection['operation']!r})"
        if inspection["task_id"] != tid:
            return f"task_id tidak cocok ({inspection['task_id']!r} != {tid!r})"
        for field, want in (("mission_id", claim.mission_id), ("run_id", claim.run_id),
                            ("fencing_token", claim.fencing_token)):
            if str(inspection[field]) != str(want):
                return f"{field} tidak cocok ({inspection[field]!r} != {want!r})"
        sha = inspection["subject_sha256"]
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", sha):
            return "subject_sha256 bukan SHA-256 heksadesimal 64 karakter"
        known = {verdict.artifact_sha256} | set(self.store.accepted_hashes(tid))
        if sha.lower() in known:
            return "subject hash sama dengan artefak/hash yang sudah diterima: evidence stale atau reused"
        subject = Path(str(inspection["subject_path"]))
        try:
            subject.resolve().relative_to(Path(self.workspace).resolve())
        except ValueError:
            return "subject di luar workspace"
        ev_root = Path(self.evidence_dir).resolve()
        try:
            subject.resolve().relative_to(ev_root)
            return "subject berada di folder evidence, bukan artefak target"
        except ValueError:
            pass
        if subject.resolve() == Path(artifact).resolve():
            return "subject adalah artefak task itu sendiri, bukan pemeriksaan independen"
        # Membership: the subject manifest must contain exactly this artifact.
        manifest_file = subject / "MANIFEST.json"
        if not manifest_file.is_file():
            return "subject tanpa MANIFEST.json: keanggotaan tidak dapat dibuktikan"
        try:
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return "MANIFEST.json tidak valid"
        members = manifest.get("members")
        if not isinstance(members, list) or not members:
            return "manifest subject tanpa daftar anggota"
        artifact_sha = hashlib.sha256(Path(artifact).read_bytes()).hexdigest()
        artifact_size = Path(artifact).stat().st_size
        # The manifest is a claim, not proof: every listed member must EXIST in
        # the snapshot with the recorded path, size and SHA-256.
        listed: dict[str, dict] = {}
        for m in members:
            if not isinstance(m, dict) or not m.get("path") or not m.get("sha256"):
                return "entri manifest subject malformed"
            listed[str(m["path"]).replace("\\", "/")] = m
        if not any(m.get("sha256") == artifact_sha and int(m.get("bytes", -1)) == artifact_size
                   for m in listed.values()):
            return "artefak tidak ada di dalam subject manifest (keanggotaan tidak terbukti)"
        actual: dict[str, dict] = {}
        for f in sorted(subject.rglob("*")):
            if f.is_file() and f.name != "MANIFEST.json":
                rel = f.relative_to(subject).as_posix()
                data = f.read_bytes()
                actual[rel] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        missing = sorted(set(listed) - set(actual))
        if missing:
            return f"file di manifest subject HILANG dari snapshot: {missing}"
        extra = sorted(set(actual) - set(listed))
        if extra:
            return f"file di snapshot tidak tercatat di manifest: {extra}"
        for rel, real in actual.items():
            want = listed[rel]
            if real["sha256"] != str(want["sha256"]).lower():
                return f"isi file BERUBAH: {rel} (manifest {str(want['sha256'])[:12]} != aktual {real['sha256'][:12]})"
            if int(want.get("bytes", -1)) != real["bytes"]:
                return f"ukuran file berbeda: {rel} (manifest {want.get('bytes')} != aktual {real['bytes']})"
        if manifest.get("run_id") not in (None, claim.run_id):
            return "manifest subject milik run lain"
        if manifest.get("artifact_sha256") not in (None, artifact_sha):
            return "hash artefak di manifest berbeda dengan artefak sekarang"
        return None

    def _reject(self, res: "RunnerResult", tid: str, reason: str) -> None:
        """Record a verification refusal without ever raising past the runner."""
        try:
            self.store.task_to(tid, TaskState.PARTIAL, "runner", reason)
            self._log(res, tid, "VERIFYING", "PARTIAL")
        except Exception as e:  # noqa: BLE001
            self._log(res, tid, "VERIFYING", f"PARTIAL ({reason}; transisi ditolak: {e})")

    def _verify(self, res: "RunnerResult", tid: str, claim: "Claim") -> None:
        """Run the real verification pipeline for one finished attempt.

        The expected path comes from the manifest registered by the mission,
        containment is checked before reading, identity and fencing come from
        the store, and a task is only VERIFIED when the machine checks pass and
        the acceptance policy is satisfied. A missing semantic reviewer leaves
        the task waiting for adjudication, never VERIFIED.
        """
        artifact = self._artifact_for(tid)
        expected = self.expected.get(tid)
        if artifact is None or expected is None:
            self._reject(res, tid, "manifest/artefak tidak tersedia")
            return
        # The manifest declares where the artifact belongs; a worker that wrote
        # somewhere else has not produced the expected artifact (HOR-020).
        workspace_root = Path(self.workspace).resolve()
        target = Path(artifact).resolve()
        try:
            target.relative_to(workspace_root)
        except ValueError:
            self._reject(res, tid, "artefak di luar workspace")
            return
        run = self.store.get_run(claim.run_id)
        # HOR-036: the persisted manifest is authoritative. A new runner's own
        # configuration must not silently replace what was declared at dispatch.
        manifest = self._load_manifest(claim.run_id)
        if manifest is None:
            self._reject(res, tid, "manifest persisten tidak ada: verifikasi ditolak")
            return
        if (manifest.get("mission_id") not in (None, run["mission_id"])
                or manifest.get("task_id") != tid
                or manifest.get("run_id") != claim.run_id
                or manifest.get("attempt") != claim.attempt):
            self._reject(res, tid, "manifest bertentangan dengan run: verifikasi ditolak")
            return
        if manifest.get("fencing_token") not in (None, claim.fencing_token):
            self._reject(res, tid, "fencing token manifest tidak cocok: verifikasi ditolak")
            return
        expected_content = manifest.get("expected_content")
        policy = manifest.get("acceptance_policy")
        baseline = manifest.get("baseline_sha256") or None
        manifest_artifact = manifest.get("artifact_path")
        if not manifest_artifact:
            self._reject(res, tid, "manifest tanpa artifact_path: verifikasi ditolak")
            return
        artifact = manifest_artifact
        # Containment is checked on the MANIFEST path, before any read.
        try:
            Path(artifact).resolve().relative_to(Path(self.workspace).resolve())
        except ValueError:
            self._reject(res, tid, "artefak manifest di luar workspace: verifikasi ditolak")
            return
        request = VerificationRequest(
            mission_id=run["mission_id"], task_id=tid, run_id=claim.run_id,
            workspace=self.workspace, run_task_id=run["task_id"],
            run_mission_id=run["mission_id"], run_status=run["status"],
            worker_identity=run["adapter"], artifact_path=artifact,
            expected_content=expected_content,
            baseline_sha256=baseline,
            already_accepted=tuple(self.store.accepted_hashes(tid)),
        )
        verdict = machine_verify(request)
        if not verdict.ok:
            self._reject(res, tid, "verifikasi mesin gagal: " + ",".join(verdict.failed()))
            return
        # HOR-039: a REQUIRED independent inspection happens inside the
        # lifecycle, before any adjudication. If it fails, times out or is
        # unavailable, the task is never VERIFIED.
        inspection = None
        needs_inspection = bool(manifest.get("inspection_required")) or tid in self.inspection_required
        if needs_inspection:
            if self.inspector is None:
                self._reject(res, tid, "manifest mewajibkan REA tetapi inspector tidak tersedia")
                return
            try:
                context = {"run_id": claim.run_id, "mission_id": claim.mission_id,
                           "task_id": tid, "fencing_token": claim.fencing_token,
                           "attempt": claim.attempt}
                inspection = self.inspector(tid, artifact, context)
            except Exception as e:  # noqa: BLE001
                self._reject(res, tid, f"REA gagal: {str(e)[:160]}")
                return
            # HOR-042: an evidence_id alone proves nothing. The inspection is
            # checked for identity, subject, result and freshness, and a failed,
            # malformed, stale or foreign inspection is refused.
            problem = self._inspection_problem(inspection, tid, artifact, claim, verdict)
            if problem:
                self._reject(res, tid, f"evidence REA ditolak: {problem}")
                return
            # Evidence is stored BEFORE the verification is declared passed.
            self.store.add_evidence(
                claim.run_id, claim.fencing_token, kind="rea_inspection",
                path=inspection.get("evidence_path") or artifact,
                sha256=inspection["subject_sha256"],
                source=f"rea:{inspection.get('operation', 'inspect_artifact')}",
                note=json.dumps(inspection, default=str))
        content = Path(artifact).read_text(encoding="utf-8", errors="replace")
        if policy == ACCEPTANCE_DETERMINISTIC:
            # The mission declared that deterministic acceptance is enough.
            semantic_ok, reviewer, reason = True, "deterministic-acceptance-policy", "policy deterministik"
        elif self.reviewer is not None:
            raw = self.reviewer.adjudicate(request, content)
            if not (isinstance(raw, tuple) and len(raw) == 2
                    and isinstance(raw[0], bool) and isinstance(raw[1], str)):
                self._reject(res, tid, "hasil reviewer tidak valid")
                return
            semantic_ok, reason = raw
            reviewer = self.reviewer.identity
        else:
            # Needs adjudication that does not exist yet: wait, do not verify.
            self._reject(res, tid, "menunggu adjudikasi reviewer")
            return
        self.store.verify_and_attach(
            tid, claim.run_id, claim.fencing_token,
            {"machine_ok": True, "semantic_ok": semantic_ok,
             "artifact_path": artifact, "artifact_sha256": verdict.artifact_sha256,
             "verifier": reviewer})
        self._log(res, tid, "VERIFYING", "VERIFIED" if semantic_ok else "FAILED")

    def register_artifact(self, task_id: str, path: str, expected_content: str | None = None) -> None:
        """Declare the trusted manifest entry, with a baseline taken BEFORE dispatch.

        The baseline is a hash of whatever already exists at that path, so an
        untouched pre-existing artifact cannot be mistaken for fresh work
        (HOR-020). Timestamps are never used as freshness evidence.
        """
        self._artifacts[task_id] = path
        if expected_content is not None:
            self.expected[task_id] = expected_content
        p = Path(path)
        if p.is_file():
            self.baseline[task_id] = hashlib.sha256(p.read_bytes()).hexdigest()
        else:
            self.baseline.pop(task_id, None)

    def _artifact_for(self, task_id: str) -> str | None:
        return self._artifacts.get(task_id)

    def _missing_required_inspections(self, mission_id: str) -> list[str]:
        """Tasks that require an inspection but have no persisted REA evidence.

        R5-02: the persistent policy (``tasks.inspection_required``) is the base
        gate; a persisted run manifest can only ADD a requirement, never remove
        one. A manifest that disappeared or disagrees cannot downgrade the gate.
        """
        missing: list[str] = []
        for row in self.store.tasks(mission_id):
            if row["status"] != TaskState.VERIFIED.value:
                continue
            required = bool(row["inspection_required"])
            manifest_path = Path(self.evidence_dir) / "manifests"
            if manifest_path.is_dir():
                for f in manifest_path.glob("*.json"):
                    # A corrupted or foreign manifest must never break the gate
                    # AND must never lower it: unreadable files are skipped, the
                    # DB policy above still stands.
                    try:
                        data = json.loads(f.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if not isinstance(data, dict):
                        continue
                    if data.get("task_id") == row["task_id"] and data.get("inspection_required"):
                        required = True
                        break
            if not required:
                continue
            # R5-02: evidence from a DIFFERENT mission must not satisfy the
            # gate. The row must be bound to THIS mission AND to a run that
            # belongs to this mission and this task, so a row with a NULL or
            # foreign run_id (for example inserted by hand, or orphaned after
            # its run was deleted) cannot satisfy the requirement.
            has_evidence = self.store._con.execute(
                "SELECT COUNT(*) FROM evidence e JOIN runs r ON r.run_id = e.run_id "
                "WHERE e.task_id=? AND e.kind='rea_inspection' AND e.mission_id=? "
                "AND e.run_id IS NOT NULL AND r.mission_id=? AND r.task_id=e.task_id",
                (row["task_id"], mission_id, mission_id)).fetchone()[0]
            if not has_evidence:
                missing.append(row["task_id"])
        return missing

    def _write_report(self, res: RunnerResult) -> str:
        """One durable report built from the WHOLE mission, written atomically."""
        out = Path(self.evidence_dir)
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"mission-report-{res.mission_id[:8]}.json"
        con = self.store._con
        mission = dict(con.execute("SELECT * FROM missions WHERE mission_id=?",
                                   (res.mission_id,)).fetchone())
        tasks = [dict(r) for r in con.execute(
            "SELECT task_id, title, status, attempts, max_attempts, retry_policy "
            "FROM tasks WHERE mission_id=? ORDER BY manifest_pos, task_id", (res.mission_id,))]
        runs = [dict(r) for r in con.execute(
            "SELECT run_id, task_id, attempt, adapter, provider_model, worker_pid, "
            "worker_created_epoch_ms, status, exit_code, agent_end, final_stop_reason, outcome, "
            "dispatch_attempted_at, started_at, finished_at FROM runs WHERE mission_id=? "
            "ORDER BY started_at", (res.mission_id,))]
        evidence = [dict(r) for r in con.execute(
            "SELECT task_id, run_id, kind, sha256, bytes, source FROM evidence WHERE mission_id=?",
            (res.mission_id,))]
        verifications = [dict(r) for r in con.execute(
            "SELECT task_id, run_id, artifact_sha256, machine_ok, semantic_ok, verifier "
            "FROM verifications WHERE task_id IN (SELECT task_id FROM tasks WHERE mission_id=?)",
            (res.mission_id,))]
        payload = {
            "mission_id": res.mission_id,
            "mission": mission,
            "tasks": tasks,
            "runs": runs,
            "evidence": evidence,
            "verifications": verifications,
            "recovery_actions": res.recovery_actions,
            "generated_by": "hor.mission.runner",
            "generated_at": __import__("datetime").datetime.now(
                __import__("datetime").timezone.utc).isoformat(),
        }
        # HOR-029: the report is the durable artifact; the receipt is only
        # delivery. Decide from what is already on disk, never by re-running.
        key = f"{res.mission_id}:final"
        if path.is_file():
            existing = json.loads(path.read_text(encoding="utf-8"))
            stored = existing.pop("report_sha256", None)
            actual = hashlib.sha256(
                json.dumps(existing, indent=2, default=str).encode("utf-8")).hexdigest()
            if stored and stored == actual:
                # Already delivered and intact: do not rewrite it, just finish the
                # receipt if delivery never completed.
                status, _ = self.store.open_receipt(res.mission_id, "final_report", key)
                if status != "delivered":
                    self.store.mark_receipt(res.mission_id, "final_report", key, "delivered",
                                            error="recovery: report sudah ada dan terverifikasi")
                return str(path)

        data = json.dumps(payload, indent=2, default=str).encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        payload["report_sha256"] = digest
        data = json.dumps(payload, indent=2, default=str).encode("utf-8")
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)                 # atomic: no half-written report
        status, new = self.store.open_receipt(res.mission_id, "final_report", key)
        if status != "delivered":
            self.store.mark_receipt(res.mission_id, "final_report", key, "delivered")
        return str(path)

    def pause(self, mission_id: str, reason: str = "diminta owner") -> None:
        """Prevent new dispatch. A running worker finishes under its own policy."""
        self.store.mission_to(mission_id, MissionState.PAUSED, "owner", reason)

    def resume(self, mission_id: str, reason: str = "dilanjutkan owner") -> None:
        self.store.mission_to(mission_id, MissionState.RUNNING, "owner", reason)

    def stop(self, mission_id: str, reason: str = "dihentikan owner") -> None:
        """Cancel new dispatch and clean up ONLY a worker whose identity is confirmed."""
        if self._worker is not None:
            self._worker.cancel()
            self._worker = None
        self.store.mission_to(mission_id, MissionState.STOPPED, "owner", reason)
