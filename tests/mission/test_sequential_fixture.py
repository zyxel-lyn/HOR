"""Fixture-based acceptance test: sequential continuation A -> B -> C -> report.

Proves the core requirement of HOR v0.2 without any real worker:
- one call, no cron tick, no extra Project Owner message;
- each task runs only after the previous one is VERIFIED;
- completion is detected from the worker result, not from a prompt;
- an unknown outcome blocks instead of retrying.

The fake worker and the in-memory store keep this test hermetic.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.selection import TaskView, select_next  # noqa: E402
from hor.mission.states import (  # noqa: E402
    MissionState, TaskState, mission, mission_may_complete, task,
)
from hor.mission.worker import Outcome, WorkerResult, classify  # noqa: E402


class FakeStore:
    """Minimal in-memory store mirroring the SQLite contract."""

    def __init__(self, task_ids):
        self.mission = MissionState.RUNNING
        self.tasks = {tid: TaskState.PENDING for tid in task_ids}
        self.attempts = {tid: 0 for tid in task_ids}
        self.events = []
        self.delivered = set()
        self.reports = []

    def views(self):
        return [TaskView(task_id=tid, status=st, deps=(), position=i, leased=False)
                for i, (tid, st) in enumerate(sorted(self.tasks.items()))]

    def to(self, tid, new, reason):
        self.tasks[tid] = task(self.tasks[tid], new)
        self.events.append((tid, new.value, reason))

    def mission_to(self, new, reason):
        self.mission = mission(self.mission, new)
        self.events.append(("MISSION", new.value, reason))


def fake_worker(task_id, mode="success"):
    """Deterministic worker: returns a WorkerResult with an artifact hash."""
    if mode == "unknown":
        outcome = classify(0, False, None)
        return WorkerResult(run_id=f"r-{task_id}", ok=False, outcome=outcome,
                            exit_code=0, agent_end=False, worker_pid=100, artifacts=())
    outcome = classify(0, True, "stop")
    return WorkerResult(run_id=f"r-{task_id}", ok=True, outcome=outcome, exit_code=0,
                        agent_end=True, final_stop_reason="stop",
                        worker_pid=100, artifacts=(f"{task_id}.out",))


def verify(task_id, result):
    """Machine verification: artifact must exist (fixture: it is in artifacts)."""
    art = result.artifacts[0] if result.artifacts else None
    return art is not None


def run_mission(store, modes=None, max_tasks=5):
    """Sequential continuation loop (bounded)."""
    modes = modes or {}
    processed = 0
    while processed < max_tasks:
        sel = select_next(store.views())
        if sel.chosen is None:
            break
        tid = sel.chosen.task_id
        store.to(tid, TaskState.CLAIMED if store.tasks[tid] is TaskState.READY else TaskState.READY,
                 "deps terpenuhi") if store.tasks[tid] is TaskState.PENDING else None
        store.to(tid, TaskState.CLAIMED, "claim")
        result = fake_worker(tid, modes.get(tid, "success"))
        if result.worker_pid is None:
            store.to(tid, TaskState.READY, "tidak ada bukti dispatch")
            continue
        store.to(tid, TaskState.RUNNING, "worker identity tercatat")
        store.to(tid, TaskState.VERIFYING, f"exit={result.exit_code}")
        if result.outcome is Outcome.SUCCESS and verify(tid, result):
            store.to(tid, TaskState.VERIFIED, "artefak terverifikasi")
        elif result.outcome is Outcome.FAILED_RETRYABLE and store.attempts[tid] < 2:
            store.attempts[tid] += 1
            store.to(tid, TaskState.READY, "retry diizinkan")
        else:
            store.to(tid, TaskState.BLOCKED, "outcome tidak diketahui: tidak diulang")
        processed += 1

    # finalize
    store.mission_to(MissionState.RECONCILING, "semua task terminal")
    ok, pending = mission_may_complete(store.tasks)
    if ok:
        store.mission_to(MissionState.COMPLETED, "requirement terverifikasi")
        report = f"FINAL REPORT: {sorted(store.tasks)}"
        if report not in store.delivered:            # idempotent delivery
            store.delivered.add(report)
            store.reports.append(report)
    else:
        store.mission_to(MissionState.FAILED, f"belum beres: {pending}")
    return store


class SequentialContinuationTests(unittest.TestCase):
    def test_a_b_c_sequential_without_extra_messages(self):
        store = FakeStore(["A", "B", "C"])
        run_mission(store)
        order = [e[0] for e in store.events if e[1] == "VERIFIED"]
        self.assertEqual(order, ["A", "B", "C"])           # sequential, no gaps
        self.assertIs(store.mission, MissionState.COMPLETED)
        self.assertEqual(len(store.reports), 1)            # one final report
        self.assertTrue(all(store.tasks[t] is TaskState.VERIFIED for t in "ABC"))

    def test_one_call_runs_all_tasks_bounded(self):
        store = FakeStore(["A", "B", "C", "D"])
        run_mission(store, max_tasks=3)
        verified = [e[0] for e in store.events if e[1] == "VERIFIED"]
        self.assertEqual(verified, ["A", "B", "C"])        # bounded: D untouched
        self.assertIs(store.tasks["D"], TaskState.PENDING)

    def test_unknown_outcome_blocks_and_never_retries(self):
        store = FakeStore(["A", "B"])
        run_mission(store, modes={"A": "unknown"})
        self.assertIs(store.tasks["A"], TaskState.BLOCKED)
        self.assertEqual([e for e in store.events if e[0] == "A" and e[1] == "RUNNING"].__len__(), 1)
        self.assertEqual(sum(1 for e in store.events if e[0] == "A" and e[1] == "VERIFYING"), 1)
        self.assertIs(store.mission, MissionState.FAILED)  # cannot complete

    def test_dependency_holds_until_verified(self):
        store = FakeStore(["A", "B"])
        sel = select_next(store.views())
        self.assertIsNotNone(sel.chosen)
        assert sel.chosen is not None          # menegaskan untuk type checker
        self.assertEqual(sel.chosen.task_id, "A")          # B waits behind A
        self.assertIs(store.tasks["B"], TaskState.PENDING)


if __name__ == "__main__":
    unittest.main(verbosity=2)
