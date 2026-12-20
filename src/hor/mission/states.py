"""State machines for the HOR v0.2 mission engine.

Pure, side-effect free. The runner records every transition via ``check``
before writing it to the SQLite ``events`` table.

WP-02 deliverable: design only (no runtime wiring yet).
"""
from __future__ import annotations

from enum import Enum
from typing import cast


class MissionState(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    BLOCKED = "BLOCKED"
    RECONCILING = "RECONCILING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    STOPPED = "STOPPED"


class TaskState(str, Enum):
    PENDING = "PENDING"
    READY = "READY"
    CLAIMED = "CLAIMED"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    VERIFIED = "VERIFIED"
    PARTIAL = "PARTIAL"
    BLOCKED = "BLOCKED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    FAILED = "FAILED"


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
    MissionState.RECONCILING: {MissionState.COMPLETED, MissionState.FAILED},
    MissionState.COMPLETED: set(),
    MissionState.FAILED: set(),
    MissionState.STOPPED: set(),
}

TASK_ALLOWED: dict[TaskState, set[TaskState]] = {
    TaskState.PENDING: {TaskState.READY, TaskState.NOT_APPLICABLE},
    TaskState.READY: {TaskState.CLAIMED, TaskState.BLOCKED},
    TaskState.CLAIMED: {TaskState.RUNNING, TaskState.READY},
    TaskState.RUNNING: {TaskState.VERIFYING, TaskState.BLOCKED},
    TaskState.VERIFYING: {TaskState.VERIFIED, TaskState.PARTIAL,
                          TaskState.FAILED, TaskState.BLOCKED},
    TaskState.FAILED: {TaskState.READY, TaskState.BLOCKED},
    TaskState.BLOCKED: {TaskState.READY},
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

TASK_SUCCESS = {TaskState.VERIFIED, TaskState.NOT_APPLICABLE}
TASK_TERMINAL = {TaskState.VERIFIED, TaskState.PARTIAL, TaskState.BLOCKED,
                 TaskState.NOT_APPLICABLE}


class TransitionError(ValueError):
    """Raised when a transition is not allowed."""


def _check(table: dict, frm: Enum, to: Enum, entity: str) -> Enum:
    """Return ``to`` if the transition is allowed, else raise TransitionError.

    Callers narrow the Enum result back to their concrete state type with
    ``cast``; the runtime value is always the member they passed in.
    """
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


def mission_may_complete(required: dict[str, TaskState]) -> tuple[bool, list[str]]:
    """A mission completes only when every required task is a success state."""
    pending = [tid for tid, st in required.items() if st not in TASK_SUCCESS]
    return (not pending, pending)
