"""Dependency-aware sequential task selection (Herompea v0.2).

A task is selectable only when every dependency is VERIFIED and no live lease
holds it. NOT_APPLICABLE does NOT satisfy a dependency unless the dependent's
requirement was adjudicated (HOR-005); the default is strict.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .states import TaskState

SATISFIED_STRICT = {TaskState.VERIFIED}


@dataclass(frozen=True)
class TaskView:
    task_id: str
    status: TaskState
    deps: tuple[str, ...] = ()
    position: int = 0
    leased: bool = False
    priority: int = 0
    assigned_agent: str | None = None


@dataclass
class Selection:
    chosen: TaskView | None = None
    reason: str = ""
    waiting: list[str] = field(default_factory=list)
    all_terminal: bool = False


def select_next(tasks: list[TaskView]) -> Selection:
    """Pick the next runnable task: manifest order, then priority."""
    by_id = {t.task_id: t for t in tasks}
    candidates = [t for t in tasks
                  if t.status in (TaskState.PENDING, TaskState.READY) and not t.leased]
    candidates.sort(key=lambda t: (t.position, -t.priority))

    for t in candidates:
        missing = [d for d in t.deps
                   if by_id.get(d) is None or by_id[d].status not in SATISFIED_STRICT]
        if not missing:
            return Selection(chosen=t, reason=f"task {t.task_id} siap: semua dependency VERIFIED")

    active = [t for t in tasks if t.status not in
              (TaskState.VERIFIED, TaskState.NOT_APPLICABLE, TaskState.BLOCKED,
               TaskState.PARTIAL, TaskState.CANCELLED)]
    if not active:
        return Selection(all_terminal=True, reason="semua task terminal")
    waiting = sorted({d for t in active if t.status in (TaskState.PENDING, TaskState.READY)
                      for d in t.deps
                      if by_id.get(d) is None or by_id[d].status not in SATISFIED_STRICT})
    return Selection(reason=f"tidak ada task siap: {len(active)} aktif, menunggu {waiting}",
                     waiting=waiting)


def detect_cycle(tasks: list[TaskView]) -> list[str]:
    """Return task ids in a dependency cycle (empty if none)."""
    by_id = {t.task_id: t for t in tasks}
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {tid: WHITE for tid in by_id}

    def visit(tid: str, stack: list[str]) -> list[str]:
        color[tid] = GRAY
        for dep in by_id[tid].deps:
            if dep not in by_id:
                continue
            if color[dep] == GRAY:
                return stack[stack.index(dep):] + [dep]
            if color[dep] == WHITE:
                found = visit(dep, stack + [dep])
                if found:
                    return found
        color[tid] = BLACK
        return []

    for tid in by_id:
        if color[tid] == WHITE:
            found = visit(tid, [tid])
            if found:
                return found
    return []
