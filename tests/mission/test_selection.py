"""Dependency-aware selection tests (Herompea v0.2 WP-02)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.selection import TaskView, detect_cycle, select_next  # noqa: E402
from hor.mission.states import TaskState  # noqa: E402


def tv(tid, status, deps=(), pos=0, leased=False):
    return TaskView(task_id=tid, status=status, deps=tuple(deps), position=pos, leased=leased)


def chosen_id(tasks):
    """Select and assert a task was chosen, returning its id."""
    sel = select_next(tasks)
    assert sel.chosen is not None, f"tidak ada task terpilih: {sel.reason}"
    return sel.chosen.task_id


class SelectionTests(unittest.TestCase):
    def test_picks_first_ready_in_manifest_order(self):
        tasks = [tv("A", TaskState.PENDING, pos=0), tv("B", TaskState.PENDING, pos=1)]
        self.assertEqual(chosen_id(tasks), "A")

    def test_respects_dependency(self):
        tasks = [tv("B", TaskState.PENDING, deps=["A"], pos=0), tv("A", TaskState.VERIFIED, pos=1)]
        self.assertEqual(chosen_id(tasks), "B")

    def test_unverified_dependency_blocks(self):
        tasks = [tv("B", TaskState.PENDING, deps=["A"], pos=0), tv("A", TaskState.RUNNING, pos=1)]
        sel = select_next(tasks)
        self.assertIsNone(sel.chosen)
        self.assertEqual(sel.waiting, ["A"])

    def test_partial_dependency_does_not_satisfy(self):
        tasks = [tv("B", TaskState.PENDING, deps=["A"], pos=0), tv("A", TaskState.PARTIAL, pos=1)]
        self.assertIsNone(select_next(tasks).chosen)

    def test_not_applicable_does_not_satisfy_dependency(self):
        """HOR-005: NOT_APPLICABLE is not a silent substitute for VERIFIED."""
        tasks = [tv("B", TaskState.PENDING, deps=["A"], pos=0), tv("A", TaskState.NOT_APPLICABLE, pos=1)]
        self.assertIsNone(select_next(tasks).chosen)

    def test_missing_dependency_blocks(self):
        tasks = [tv("B", TaskState.PENDING, deps=["GHOST"], pos=0)]
        self.assertIsNone(select_next(tasks).chosen)

    def test_leased_task_is_skipped(self):
        tasks = [tv("A", TaskState.READY, pos=0, leased=True), tv("B", TaskState.READY, pos=1)]
        self.assertEqual(chosen_id(tasks), "B")

    def test_all_terminal(self):
        tasks = [tv("A", TaskState.VERIFIED), tv("B", TaskState.NOT_APPLICABLE)]
        self.assertTrue(select_next(tasks).all_terminal)

    def test_cycle_detected(self):
        tasks = [tv("A", TaskState.PENDING, deps=["B"]), tv("B", TaskState.PENDING, deps=["A"])]
        self.assertEqual(sorted(set(detect_cycle(tasks))), ["A", "B"])

    def test_no_cycle(self):
        tasks = [tv("A", TaskState.VERIFIED), tv("B", TaskState.PENDING, deps=["A"])]
        self.assertEqual(detect_cycle(tasks), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
