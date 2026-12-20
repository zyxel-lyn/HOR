"""Bounded sequential mission runner (HOR v0.2, WP-05A).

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
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from .selection import TaskView, select_next
from .states import MissionState, TaskState
from .store import Claim, MissionStore, RunFacts
from .worker import Outcome, RetryPolicy, WorkerRequest, WorkerResult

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


class MissionRunner:
    def __init__(self, store: MissionStore, adapter: AdapterLike, workspace: str,
                 verifier: Verifier, provider_model: str, evidence_dir: str | None = None):
        self.store = store
        self.adapter = adapter
        self.workspace = str(Path(workspace))
        self.verifier = verifier
        self.provider_model = provider_model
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

    # ---------------------------------------------------------------- run
    def run(self, mission_id: str, max_tasks: int = 5, deadline_s: int = 900,
            task_timeout_s: int = 300) -> RunnerResult:
        res = RunnerResult(mission_id=mission_id, status="UNKNOWN")
        started = time.time()
        m = self.store.get_mission(mission_id)
        if MissionState(m["status"]) is MissionState.PENDING:
            self.store.mission_to(mission_id, MissionState.RUNNING, "runner", "mulai")
        elif MissionState(m["status"]) is not MissionState.RUNNING:
            res.status = m["status"]
            res.reason = f"mission tidak RUNNING: {m['status']}"
            return res

        while res.processed < max_tasks and time.time() - started < deadline_s:
            m = self.store.get_mission(mission_id)
            if MissionState(m["status"]) is MissionState.PAUSED:
                res.status = "PAUSED"
                return res
            if MissionState(m["status"]) is MissionState.STOPPED:
                res.status = "STOPPED"
                return res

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
                claim = self.store.claim(tid, adapter=str(getattr(self.adapter.kind, "value", self.adapter.kind)),
                                         provider_model=self.provider_model,
                                         owner_pid=__import__("os").getpid(),
                                         owner_created_epoch_ms=1)
            except Exception as e:  # noqa: BLE001
                res.status = "BLOCKED"
                res.reason = f"claim {tid} gagal: {e}"
                break
            self._log(res, tid, "READY", "CLAIMED")

            # 2. durable dispatch marker BEFORE spawn
            self.store.mark_dispatch_attempted(claim.run_id, claim.fencing_token)

            # 3. launch an owned worker
            row = self.store.get_task(tid)
            req = WorkerRequest(task_id=tid, instruction=row["instruction"], workspace=self.workspace,
                                kind=self.adapter.kind, provider_model=self.provider_model,
                                attempt=claim.attempt, timeout_s=task_timeout_s,
                                retry_policy=RetryPolicy(row["retry_policy"]))
            live = self.adapter.spawn(req)
            self._worker = live

            # 4. identity (the only path to RUNNING)
            try:
                self.store.record_identity(claim.run_id, claim.fencing_token, live.pid, live.created_ms)
                self._log(res, tid, "DISPATCHED", "RUNNING")
            except Exception as e:  # noqa: BLE001
                live.cancel()
                self._worker = None
                res.status = "BLOCKED"
                res.reason = f"identity {tid} gagal: {e}"
                break

            # 5. bounded wait, then real facts
            exit_code, timed_out = live.wait(task_timeout_s)
            self._worker = None
            result = self.adapter.parse(live, exit_code=exit_code, timed_out=timed_out, req=req)
            self.store.mark_run_facts(claim.run_id, claim.fencing_token,
                                      RunFacts(exit_code=result.exit_code, agent_end=result.agent_end,
                                               final_stop_reason=result.final_stop_reason,
                                               answer=result.answer))
            res.runs.append({"task_id": tid, "run_id": claim.run_id, "worker_pid": live.pid,
                             "worker_created_epoch_ms": live.created_ms, "exit_code": exit_code,
                             "outcome": result.outcome.value})

            # 6. verification gate (independent)
            if result.outcome is Outcome.SUCCESS:
                artifact = self._artifact_for(tid)
                if artifact and Path(artifact).is_file():
                    machine_ok, semantic_ok, reason = self.verifier(tid, claim.run_id, artifact)
                    sha = hashlib.sha256(Path(artifact).read_bytes()).hexdigest()
                    self.store.verify_and_attach(tid, claim.run_id, claim.fencing_token,
                                                {"machine_ok": bool(machine_ok),
                                                 "semantic_ok": bool(semantic_ok),
                                                 "artifact_path": artifact,
                                                 "artifact_sha256": sha,
                                                 "verifier": "hor-fixture-verifier"})
                    self._log(res, tid, "VERIFYING", "VERIFIED" if (machine_ok and semantic_ok) else "FAILED")
                else:
                    self.store.task_to(tid, TaskState.PARTIAL, "runner", "tidak ada artefak")
                    self._log(res, tid, "VERIFYING", "PARTIAL")
            elif result.outcome is Outcome.FAILED_RETRYABLE:
                self._log(res, tid, "RUNNING", "READY")
            else:
                self._log(res, tid, "RUNNING", "BLOCKED")
            res.processed += 1

            # 7. continuation latency: verified completion -> next dispatch
            if self.store.get_task(tid)["status"] == TaskState.VERIFIED.value:
                self._verified_at = time.time()

        # reconcile + one durable report
        verdict, pending = self.store.reconcile(mission_id)
        res.status = verdict
        if pending and verdict != "INCOMPLETE":
            res.reason = "pending: " + ",".join(pending)
        if verdict in ("COMPLETED", "COMPLETED_WITH_LIMITATIONS"):
            res.report_path = self._write_report(res)
        if res.status == "INCOMPLETE":
            res.status = "BOUNDED"
        return res

    # ------------------------------------------------------------ helpers
    _artifacts: dict[str, str] = {}
    _verified_at: float | None = None

    def register_artifact(self, task_id: str, path: str) -> None:
        self._artifacts[task_id] = path

    def _artifact_for(self, task_id: str) -> str | None:
        return self._artifacts.get(task_id)

    def _write_report(self, res: RunnerResult) -> str:
        out = Path(self.evidence_dir)
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"mission-report-{res.mission_id[:8]}.json"
        payload = {
            "mission_id": res.mission_id,
            "status": res.status,
            "processed": res.processed,
            "runs": res.runs,
            "transitions": [{"task": t, "from": f, "to": o, "at_s": s} for t, f, o, s in res.transitions],
            "generated_by": "hor.mission.runner",
        }
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        # idempotent receipt: the same key can only be delivered once
        key = f"{res.mission_id}:final"
        status, new = self.store.open_receipt(res.mission_id, "final_report", key)
        if new:
            self.store.mark_receipt(res.mission_id, "final_report", key, "delivered")
        return str(path)
