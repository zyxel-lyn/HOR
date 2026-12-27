"""State machine, guard and completion tests (Herompea v0.2 WP-02R)."""
import itertools
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.states import (  # noqa: E402
    MISSION_ALLOWED, RUN_ALLOWED, TASK_ALLOWED, GuardError, MissionState,
    RunState, TaskState, TransitionError, WorkerIdentity, guard_not_applicable,
    guard_task_running, guard_verified, guard_worker_mutation, mission,
    mission_may_complete, run, task,
)


class LegalTableTests(unittest.TestCase):
    def _assert_table(self, table, fn, states):
        for a, b in itertools.product(list(states), list(states)):
            if b in table[a]:
                self.assertIs(fn(a, b), b)
            else:
                with self.assertRaises(TransitionError):
                    fn(a, b)

    def test_mission_pairs(self):
        self._assert_table(MISSION_ALLOWED, mission, MissionState)

    def test_task_pairs(self):
        self._assert_table(TASK_ALLOWED, task, TaskState)

    def test_run_pairs(self):
        self._assert_table(RUN_ALLOWED, run, RunState)


class Hor001RunningGuardTests(unittest.TestCase):
    """HOR-001: legal transition is not the same as a guarded transition."""

    def test_transition_is_legal(self):
        # The table alone still allows it: that was the counterexample.
        self.assertIs(task(TaskState.DISPATCHED, TaskState.RUNNING), TaskState.RUNNING)

    def test_guard_rejects_without_identity(self):
        self.assertIs(task(TaskState.DISPATCHED, TaskState.RUNNING), TaskState.RUNNING)
        for bad in (None, WorkerIdentity(), WorkerIdentity(pid=100),
                    WorkerIdentity(pid=100, created_epoch_ms=1000),
                    WorkerIdentity(created_epoch_ms=1000, run_id="r")):
            with self.assertRaises(GuardError):
                guard_task_running(bad)

    def test_guard_accepts_complete_identity(self):
        self.assertIsNone(guard_task_running(
            WorkerIdentity(pid=100, created_epoch_ms=1000, run_id="r1")))

    def test_claimed_cannot_reach_running_directly(self):
        with self.assertRaises(TransitionError):
            task(TaskState.CLAIMED, TaskState.RUNNING)


class Hor004FencingTests(unittest.TestCase):
    def test_stale_token_rejected_even_if_it_matches_an_old_run(self):
        guard_worker_mutation(active_token=5, presented_token=5)
        with self.assertRaises(GuardError):
            guard_worker_mutation(active_token=6, presented_token=5)

    def test_no_active_lease_rejected(self):
        with self.assertRaises(GuardError):
            guard_worker_mutation(active_token=None, presented_token=1)


class VerifiedGuardTests(unittest.TestCase):
    def test_verified_needs_record_and_hash(self):
        with self.assertRaises(GuardError):
            guard_verified(None, "sha")
        with self.assertRaises(GuardError):
            guard_verified("vr-1", None)
        self.assertIsNone(guard_verified("vr-1", "sha"))


class CompletionTests(unittest.TestCase):
    def test_empty_manifest_cannot_complete(self):
        ok, why = mission_may_complete({})
        self.assertFalse(ok)
        self.assertIn("manifest kosong", why[0])

    def test_subset_success_is_not_completion(self):
        ok, pending = mission_may_complete({"T1": TaskState.VERIFIED, "T2": TaskState.PENDING})
        self.assertFalse(ok)
        self.assertEqual(pending, ["T2"])

    def test_not_applicable_is_not_success_without_adjudication(self):
        ok, _ = mission_may_complete({"T1": TaskState.NOT_APPLICABLE})
        self.assertFalse(ok)

    def test_all_verified_completes(self):
        ok, pending = mission_may_complete({"T1": TaskState.VERIFIED})
        self.assertTrue(ok)
        self.assertEqual(pending, [])

    def test_cannot_jump_running_to_completed(self):
        with self.assertRaises(TransitionError):
            mission(MissionState.RUNNING, MissionState.COMPLETED)

    def test_completed_with_limitations_is_reachable(self):
        self.assertIs(mission(MissionState.RECONCILING, MissionState.COMPLETED_WITH_LIMITATIONS),
                      MissionState.COMPLETED_WITH_LIMITATIONS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
