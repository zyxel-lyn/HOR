"""State machines for the Herompea v0.2 mission engine.

Pure, side-effect free. Three layers:

1. ``MISSION_ALLOWED`` / ``TASK_ALLOWED`` / ``RUN_ALLOWED``: the *legal*
   transition tables (what shape of state change is conceivable).
2. ``guard_*`` functions: the *guards* a persistent store MUST evaluate
   before it persists the new state. A transition that is legal can still be
   refused (HOR-001).

WP-02R: guards are part of the contract, not an implementation detail.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import cast


class MissionState(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    BLOCKED = "BLOCKED"
    RECONCILING = "RECONCILING"
    COMPLETED = "COMPLETED"
    COMPLETED_WITH_LIMITATIONS = "COMPLETED_WITH_LIMITATIONS"
    FAILED = "FAILED"
    STOPPED = "STOPPED"


class TaskState(str, Enum):
    PENDING = "PENDING"
    READY = "READY"
    CLAIMED = "CLAIMED"
    DISPATCHED = "DISPATCHED"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    VERIFIED = "VERIFIED"
    PARTIAL = "PARTIAL"
    BLOCKED = "BLOCKED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class RunState(str, Enum):
    DISPATCHED = "DISPATCHED"
    RUNNING = "RUNNING"
    EXITED = "EXITED"
    LOST = "LOST"
    CANCELLED = "CANCELLED"
    ORPHANED = "ORPHANED"


MISSION_ALLOWED: dict[MissionState, set[MissionState]] = {
    MissionState.PENDING: {MissionState.RUNNING, MissionState.STOPPED},
    MissionState.RUNNING: {MissionState.PAUSED, MissionState.BLOCKED,
                           MissionState.RECONCILING, MissionState.FAILED,
                           MissionState.STOPPED},
    MissionState.PAUSED: {MissionState.RUNNING, MissionState.STOPPED},
    MissionState.BLOCKED: {MissionState.RUNNING, MissionState.STOPPED},
    MissionState.RECONCILING: {MissionState.COMPLETED,
                               MissionState.COMPLETED_WITH_LIMITATIONS,
                               MissionState.FAILED},
    MissionState.COMPLETED: set(),
    MissionState.COMPLETED_WITH_LIMITATIONS: set(),
    MissionState.FAILED: set(),
    MissionState.STOPPED: set(),
}

# HOR-001 + dispatch/completion/cancellation states (WP-02R).
TASK_ALLOWED: dict[TaskState, set[TaskState]] = {
    TaskState.PENDING: {TaskState.READY, TaskState.NOT_APPLICABLE},
    TaskState.READY: {TaskState.CLAIMED, TaskState.BLOCKED},
    TaskState.CLAIMED: {TaskState.DISPATCHED, TaskState.READY, TaskState.BLOCKED},
    TaskState.DISPATCHED: {TaskState.RUNNING, TaskState.BLOCKED, TaskState.CANCELLED},
    TaskState.RUNNING: {TaskState.VERIFYING, TaskState.BLOCKED, TaskState.CANCELLED},
    TaskState.VERIFYING: {TaskState.VERIFIED, TaskState.PARTIAL,
                          TaskState.FAILED, TaskState.BLOCKED},
    TaskState.FAILED: {TaskState.READY, TaskState.BLOCKED},
    # BLOCKED -> READY needs an owner resolution (see MissionStore.task_to);
    # BLOCKED -> PENDING re-arms a never-dispatched attempt (deadline/deferred).
    TaskState.BLOCKED: {TaskState.READY, TaskState.PENDING},
    TaskState.CANCELLED: {TaskState.BLOCKED},
    TaskState.VERIFIED: set(),
    TaskState.PARTIAL: set(),
    TaskState.NOT_APPLICABLE: set(),
}

RUN_ALLOWED: dict[RunState, set[RunState]] = {
    RunState.DISPATCHED: {RunState.RUNNING, RunState.LOST, RunState.CANCELLED},
    RunState.RUNNING: {RunState.EXITED, RunState.LOST, RunState.CANCELLED,
                       RunState.ORPHANED},
    RunState.EXITED: set(),
    RunState.LOST: set(),
    RunState.CANCELLED: set(),
    RunState.ORPHANED: set(),
}

# Actors allowed to resolve a blocked task or adjudicate a task state.
OWNER_ACTORS = frozenset({"owner"})

TASK_SUCCESS = {TaskState.VERIFIED}
TASK_TERMINAL = {TaskState.VERIFIED, TaskState.PARTIAL, TaskState.BLOCKED,
                 TaskState.NOT_APPLICABLE, TaskState.CANCELLED}


class TransitionError(ValueError):
    """Raised when a transition is not allowed."""


class GuardError(ValueError):
    """Raised when a legal transition fails its guard (state not persisted)."""


def _check(table: dict, frm: Enum, to: Enum, entity: str) -> Enum:
    allowed = table.get(frm)
    if allowed is None:
        raise TransitionError(f"{entity}: state tidak dikenal: {frm}")
    if to not in allowed:
        raise TransitionError(f"{entity}: transisi {frm.value} -> {to.value} tidak sah")
    return to


def mission(frm: MissionState, to: MissionState) -> MissionState:
    return cast(MissionState, _check(MISSION_ALLOWED, frm, to, "mission"))


def task(frm: TaskState, to: TaskState) -> TaskState:
    return cast(TaskState, _check(TASK_ALLOWED, frm, to, "task"))


def run(frm: RunState, to: RunState) -> RunState:
    return cast(RunState, _check(RUN_ALLOWED, frm, to, "run"))


# ---------------------------------------------------------------- guards
@dataclass(frozen=True)
class WorkerIdentity:
    """Identity of the worker process, never the caller."""

    pid: int | None = None
    created_epoch_ms: int | None = None
    run_id: str | None = None
    fencing_token: int | None = None

    def complete(self) -> bool:
        return bool(self.pid) and bool(self.created_epoch_ms) and bool(self.run_id)


def guard_task_running(identity: WorkerIdentity | None) -> None:
    """HOR-001: a task may be stored as RUNNING only with a real worker identity."""
    if identity is None or not identity.complete():
        raise GuardError("RUNNING ditolak: identitas worker (pid, creation time, run_id) belum lengkap")


def guard_worker_mutation(active_token: int | None, presented_token: int | None) -> None:
    """HOR-004: every worker mutation must present the CURRENT token, not an old one."""
    if active_token is None:
        raise GuardError("mutasi ditolak: tidak ada lease aktif")
    if presented_token is None or presented_token != active_token:
        raise GuardError(f"mutasi ditolak: token {presented_token} bukan token aktif {active_token}")


def guard_verified(verification_record_id: str | None, artifact_sha256: str | None) -> None:
    """VERIFIED requires a persisted verification record bound to an artifact hash."""
    if not verification_record_id or not artifact_sha256:
        raise GuardError("VERIFIED ditolak: tidak ada verification record atau artefak ber-hash")


def guard_not_applicable(adjudication: str | None, adjudicated_by: str | None) -> None:
    """NOT_APPLICABLE needs a lawful adjudication, not a silent default."""
    if not adjudication or adjudicated_by not in ("owner", "planner", "reviewer"):
        raise GuardError("NOT_APPLICABLE ditolak: butuh adjudication sah (alasan + adjudikator)")


def mission_may_complete(required: dict[str, TaskState]) -> tuple[bool, list[str]]:
    """Completion needs a non-empty manifest, every required task VERIFIED."""
    if not required:
        return False, ["manifest kosong: keputusan eksplisit diperlukan"]
    pending = [tid for tid, st in required.items() if st not in TASK_SUCCESS]
    return (not pending, pending)
