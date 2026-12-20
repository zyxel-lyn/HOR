"""WP-03R2 hardening regressions for HOR-013 and HOR-021.

HOR-013: ``max_tasks`` is an invocation-scoped budget. ``0`` means no claim
at all, an exhausted budget (``tasks_done >= max_tasks``) rejects a claim, and
a negative value is rejected at mission creation.

HOR-021: every transition that re-arms a BLOCKED task (BLOCKED -> PENDING and
BLOCKED -> READY) needs an explicit owner resolution: an owner actor and a
non-empty reason.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.states import MissionState, TaskState  # noqa: E402
from hor.mission.store import MissionStore, StoreError  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wp03r2_hardening_")
        self.db = os.path.join(self.tmp, "mission.db")
        self.store = MissionStore(self.db)

    def tearDown(self):
        self.store.close()

    def running_mission(self, max_tasks=None) -> str:
        mid = self.store.create_mission("hardening", self.tmp, max_tasks=max_tasks)
        self.store.mission_to(mid, MissionState.RUNNING, "runner", "tes")
        return mid

    def blocked_task(self, tid="A") -> str:
        mid = self.running_mission()
        self.store.add_task(mid, tid, f"Task {tid}", f"do {tid}")
        self.store.task_to(tid, TaskState.READY, "runner", "deps terpenuhi")
        self.store.task_to(tid, TaskState.BLOCKED, "runner", "outcome tidak diketahui")
        return mid


class Hor013Budget(Base):
    def test_zero_max_tasks_rejects_claim(self):
        mid = self.running_mission(max_tasks=0)
        self.store.add_task(mid, "A", "A", "i")
        with self.assertRaises(StoreError):
            self.store.claim("A")
        self.assertEqual(self.store.get_task("A")["status"], "PENDING")
        self.assertEqual(self.store.get_mission(mid)["tasks_done"], 0)

    def test_negative_max_tasks_rejected_at_creation(self):
        with self.assertRaises(ValueError):
            self.store.create_mission("neg", self.tmp, max_tasks=-1)
        self.assertEqual(
            self.store._con.execute("SELECT COUNT(*) FROM missions").fetchone()[0], 0)

    def test_exhausted_budget_rejects_claim(self):
        mid = self.running_mission(max_tasks=1)
        self.store.add_task(mid, "P", "P", "i")
        self.store.add_task(mid, "Q", "Q", "i")
        self.store.claim("P")
        self.assertEqual(self.store.get_mission(mid)["tasks_done"], 1)
        with self.assertRaises(StoreError):
            self.store.claim("Q")
        self.assertEqual(self.store.get_task("Q")["status"], "PENDING")

    def test_budget_boundary_is_inclusive(self):
        mid = self.running_mission(max_tasks=2)
        for tid in ("A", "B", "C"):
            self.store.add_task(mid, tid, tid, "i")
        self.store.claim("A")
        self.store.claim("B")
        with self.assertRaises(StoreError):
            self.store.claim("C")

    def test_null_max_tasks_is_unlimited(self):
        mid = self.running_mission(max_tasks=None)
        for tid in ("A", "B", "C"):
            self.store.add_task(mid, tid, tid, "i")
        for tid in ("A", "B", "C"):
            self.store.claim(tid)
        self.assertEqual(self.store.get_mission(mid)["tasks_done"], 3)


class Hor021Rearm(Base):
    def test_runner_cannot_rearm_blocked_to_pending(self):
        self.blocked_task()
        with self.assertRaises(StoreError):
            self.store.task_to("A", TaskState.PENDING, "runner", "re-arm otomatis")
        self.assertEqual(self.store.get_task("A")["status"], "BLOCKED")

    def test_runner_cannot_rearm_blocked_to_ready(self):
        self.blocked_task()
        with self.assertRaises(StoreError):
            self.store.task_to("A", TaskState.READY, "runner", "re-arm otomatis")
        self.assertEqual(self.store.get_task("A")["status"], "BLOCKED")

    def test_owner_needs_non_empty_reason(self):
        self.blocked_task()
        for target in (TaskState.PENDING, TaskState.READY):
            with self.assertRaises(StoreError):
                self.store.task_to("A", target, "owner", "")
            with self.assertRaises(StoreError):
                self.store.task_to("A", target, "owner", "   ")
        self.assertEqual(self.store.get_task("A")["status"], "BLOCKED")

    def test_owner_can_rearm_with_reason(self):
        self.blocked_task("A")
        self.store.task_to("A", TaskState.PENDING, "owner", "sudah diperiksa manual")
        self.assertEqual(self.store.get_task("A")["status"], "PENDING")

        self.store.task_to("A", TaskState.READY, "runner", "deps terpenuhi")
        self.store.task_to("A", TaskState.BLOCKED, "runner", "lagi")
        self.store.task_to("A", TaskState.READY, "owner", "resolusi manual")
        self.assertEqual(self.store.get_task("A")["status"], "READY")
        self.assertEqual(self.store.claim("A").task_id, "A")

    def test_blocked_task_is_not_claimable_automatically(self):
        self.blocked_task()
        with self.assertRaises(StoreError):
            self.store.claim("A")
        self.assertEqual(self.store.get_task("A")["status"], "BLOCKED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
