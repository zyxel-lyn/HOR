"""Dependency-aware sequential task selection (HOR v0.2).

A task is selectable only when every dependency is VERIFIED (or explicitly
NOT_APPLICABLE) and no live lease holds it. Selection is deterministic:
tasks are ordered by their position in the mission manifest.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .states import TaskState

SATISFIED = {TaskState.VERIFIED, TaskState.NOT_APPLICABLE}


@dataclass(frozen=True)
class TaskView:
    """Read-only snapshot of one task, as the selector sees it."""

    task_id: str
    status: TaskState
    deps: tuple[str, ...] = ()
    position: int = 0
    leased: bool = False


@dataclass
class Selection:
    """Result of one selection pass."""

    chosen: TaskView | None = None
    reason: str = ""
    waiting: list[str] = field(default_factory=list)   # deps not yet satisfied
    all_terminal: bool = False


def select_next(tasks: list[TaskView]) -> Selection:
    """Return the next task to run, or a reason why none can run."""
    by_id = {t.task_id: t for t in tasks}

    for t in sorted(tasks, key=lambda x: x.position):
        if t.status not in (TaskState.PENDING, TaskState.READY):
            continue
        if t.leased:
            continue
        # Dependencies must be satisfied. Missing deps count as unsatisfied.
        missing = [d for d in t.deps if by_id.get(d) is None or by_id[d].status not in SATISFIED]
        if missing:
            continue
        return Selection(chosen=t, reason=f"task {t.task_id} siap: semua dependency terpenuhi")

    # Nothing selectable: explain why.
    active = [t for t in tasks if t.status not in
              (TaskState.VERIFIED, TaskState.NOT_APPLICABLE, TaskState.BLOCKED,
               TaskState.PARTIAL)]
    if not active:
        return Selection(all_terminal=True, reason="semua task terminal")
    waiting = sorted({d for t in active if t.status in (TaskState.PENDING, TaskState.READY)
                      for d in t.deps if by_id.get(d) is None or by_id[d].status not in SATISFIED})
    return Selection(reason=f"tidak ada task siap: {len(active)} aktif, menunggu {waiting}",
                     waiting=waiting)


def detect_cycle(tasks: list[TaskView]) -> list[str]:
    """Return the task ids taking part in a dependency cycle (empty if none)."""
    by_id = {t.task_id: t for t in tasks}
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {tid: WHITE for tid in by_id}
    cycle: list[str] = []

    def visit(tid: str, stack: list[str]) -> bool:
        color[tid] = GRAY
        for dep in by_id[tid].deps:
            if dep not in by_id:
                continue
            if color[dep] == GRAY:
                cycle.extend(stack[stack.index(dep):] + [dep])
                return True
            if color[dep] == WHITE and visit(dep, stack + [dep]):
                return True
        color[tid] = BLACK
        return False

    for tid in by_id:
        if color[tid] == WHITE and visit(tid, [tid]):
            return cycle
    return []
