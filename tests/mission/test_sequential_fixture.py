"""Fixture-based acceptance test: real dependency chain A -> B -> C -> report.

WP-02R (HOR-005, HOR-006): A has no dependency, B depends on A, C on B.
Proves that a task cannot be claimed before its dependency is VERIFIED, and
that bounded execution does not by itself fail a mission.

The fake worker keeps this hermetic: no OMP/REA runtime is involved, so this
is fixture-level proof, never runtime proof.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.selection import TaskView, detect_cycle, select_next  # noqa: E402
from hor.mission.states import (  # noqa: E402
    GuardError, MissionState, TaskState, WorkerIdentity, guard_not_applicable,
    guard_task_running, guard_verified, mission, mission_may_complete, task,
)
from hor.mission.worker import (  # noqa: E402
    Outcome, RetryPolicy, WorkerResult, classify, may_retry,
)


class FakeStore:
    def __init__(self, deps):
        self.mission = MissionState.RUNNING
        self.deps = deps
        self.tasks = {tid: TaskState.PENDING for tid in deps}
        self.attempts = {tid: 0 for tid in deps}
        self.events = []
        self.receipts = {}
        self.reports = []

    def views(self, leased=()):
        return [TaskView(task_id=tid, status=st, deps=self.deps[tid], position=i,
                         leased=tid in leased)
                for i, (tid, st) in enumerate(sorted(self.tasks.items()))]

    def to(self, tid, new, reason):
        self.tasks[tid] = task(self.tasks[tid], new)
        self.events.append((tid, new.value, reason))

    def mission_to(self, new, reason):
        self.mission = mission(self.mission, new)
        self.events.append(("MISSION", new.value, reason))

    def deliver(self, key, payload):
        """Idempotent delivery with explicit lifecycle (HOR-007)."""
        rec = self.receipts.get(key)
        if rec and rec["status"] == "delivered":
            return "already delivered"
        self.receipts[key] = {"status": "pending", "payload": payload}
        try:
            send = lambda p: self.reports.append(p)  # noqa: E731 transport
            send(payload)
            self.receipts[key]["status"] = "delivered"
        except Exception:
            self.receipts[key]["status"] = "failed"
        return self.receipts[key]["status"]


def fake_worker(tid, mode="success"):
    if mode == "unknown":
        return WorkerResult(run_id=f"r-{tid}", ok=False,
                            outcome=classify(1, False, None), exit_code=1,
                            worker_pid=100, worker_created_epoch_ms=1000)
    if mode == "silent":
        return WorkerResult(run_id=f"r-{tid}", ok=False,
                            outcome=classify(0, True, "stop", answer="[SILENT]"),
                            exit_code=0, agent_end=True, final_stop_reason="stop",
                            answer="[SILENT]", worker_pid=100, worker_created_epoch_ms=1000)
    return WorkerResult(run_id=f"r-{tid}", ok=True,
                        outcome=classify(0, True, "stop", answer=f"hasil {tid}"),
                        exit_code=0, agent_end=True, final_stop_reason="stop",
                        answer=f"hasil {tid}", artifacts=(f"{tid}.out",),
                        worker_pid=100, worker_created_epoch_ms=1000)


def run_mission(store, modes=None, max_tasks=5):
    """Bounded sequential continuation, resumable from persisted state."""
    modes = modes or {}
    processed = 0
    while processed < max_tasks:
        sel = select_next(store.views())
        if sel.chosen is None:
            break
        tid = sel.chosen.task_id
        store.to(tid, TaskState.READY, "deps VERIFIED")
        store.to(tid, TaskState.CLAIMED, "claim")
        result = fake_worker(tid, modes.get(tid, "success"))
        try:
            guard_task_running(WorkerIdentity(pid=result.worker_pid,
                                              created_epoch_ms=result.worker_created_epoch_ms,
                                              run_id=result.run_id))
            store.to(tid, TaskState.DISPATCHED, "proses dibuat")
        except GuardError as e:
            store.to(tid, TaskState.BLOCKED, str(e))
            processed += 1
            continue
        store.to(tid, TaskState.RUNNING, "identitas worker tercatat")
        store.to(tid, TaskState.VERIFYING, f"exit={result.exit_code}")
        if result.outcome is Outcome.SUCCESS:
            try:
                guard_verified("vr-1", "sha-art")
                store.to(tid, TaskState.VERIFIED, "artefak terverifikasi")
            except GuardError as e:
                store.to(tid, TaskState.FAILED, str(e))
        elif may_retry(result.outcome, RetryPolicy.IDEMPOTENT_TASK) and store.attempts[tid] < 2:
            store.attempts[tid] += 1
            store.to(tid, TaskState.READY, "retry diizinkan kontrak idempoten")
        else:
            store.to(tid, TaskState.BLOCKED, "outcome tidak diketahui: tidak diulang")
        processed += 1
    return processed


class DependencyChainTests(unittest.TestCase):
    DEPS = {"A": (), "B": ("A",), "C": ("B",)}

    def test_b_not_claimable_before_a_verified(self):
        s = FakeStore(self.DEPS)
        first = select_next(s.views()).chosen
        self.assertIsNotNone(first)
        assert first is not None
        self.assertEqual(first.task_id, "A")
        s.to("A", TaskState.READY, "")
        s.to("A", TaskState.CLAIMED, "")
        s.to("A", TaskState.DISPATCHED, "")
        s.to("A", TaskState.RUNNING, "")
        # A still running -> B must not be selectable
        self.assertIsNone(select_next(s.views()).chosen)

    def test_c_not_claimable_before_b_verified(self):
        s = FakeStore(self.DEPS)
        s.tasks["A"] = TaskState.VERIFIED
        s.tasks["B"] = TaskState.RUNNING
        self.assertIsNone(select_next(s.views()).chosen)

    def test_full_chain_runs_in_order(self):
        s = FakeStore(self.DEPS)
        run_mission(s, max_tasks=10)
        order = [e[0] for e in s.events if e[1] == "VERIFIED"]
        self.assertEqual(order, ["A", "B", "C"])

    def test_bounded_run_is_resumable_not_failed(self):
        """HOR-006: hitting max_tasks is not a mission failure."""
        s = FakeStore(self.DEPS)
        n = run_mission(s, max_tasks=1)
        self.assertEqual(n, 1)
        self.assertEqual(s.tasks["A"], TaskState.VERIFIED)
        self.assertEqual(s.tasks["B"], TaskState.PENDING)
        self.assertIs(s.mission, MissionState.RUNNING)   # still resumable
        run_mission(s, max_tasks=10)                      # resume from persisted state
        self.assertEqual([e[0] for e in s.events if e[1] == "VERIFIED"], ["A", "B", "C"])

    def test_blocked_dependency_stalls_mission(self):
        s = FakeStore(self.DEPS)
        run_mission(s, modes={"A": "unknown"}, max_tasks=1)
        self.assertEqual(s.tasks["A"], TaskState.BLOCKED)
        self.assertIsNone(select_next(s.views()).chosen)
        ok, pending = mission_may_complete(s.tasks)
        self.assertFalse(ok)
        self.assertIn("A", pending)

    def test_missing_dependency_blocks(self):
        s = FakeStore({"B": ("GHOST",)})
        self.assertIsNone(select_next(s.views()).chosen)
        self.assertEqual(select_next(s.views()).waiting, ["GHOST"])

    def test_cycle_detected(self):
        s = FakeStore({"A": ("B",), "B": ("A",)})
        self.assertEqual(sorted(set(detect_cycle(s.views()))), ["A", "B"])

    def test_not_applicable_does_not_satisfy_dependency(self):
        """HOR-005: NOT_APPLICABLE needs adjudication; it is not a silent default."""
        s = FakeStore({"A": (), "B": ("A",)})
        s.tasks["A"] = TaskState.NOT_APPLICABLE
        self.assertIsNone(select_next(s.views()).chosen)

    def test_not_applicable_requires_adjudication_guard(self):
        with self.assertRaises(GuardError):
            guard_not_applicable(None, None)
        with self.assertRaises(GuardError):
            guard_not_applicable("tidak relevan", "omp")   # not an adjudicator
        self.assertIsNone(guard_not_applicable("tidak relevan untuk v0.2", "planner"))


class DeliveryLifecycleTests(unittest.TestCase):
    def test_delivered_once(self):
        s = FakeStore({})
        self.assertEqual(s.deliver("m:final", "REPORT 1"), "delivered")
        self.assertEqual(s.deliver("m:final", "REPORT 1"), "already delivered")
        self.assertEqual(s.reports, ["REPORT 1"])   # not sent twice


if __name__ == "__main__":
    unittest.main(verbosity=2)
