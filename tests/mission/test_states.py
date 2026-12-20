"""Exhaustive tests for the HOR v0.2 state machines (WP-02 design proof)."""
import itertools
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.states import (  # noqa: E402
    MISSION_ALLOWED, RUN_ALLOWED, TASK_ALLOWED, MissionState, RunState,
    TaskState, TransitionError, mission, mission_may_complete, run, task,
)


class MissionStateTests(unittest.TestCase):
    def test_every_pair_is_classified(self):
        """For every from/to pair, either it raises or it returns the target."""
        states = list(MissionState)
        for a, b in itertools.product(states, states):
            allowed = b in MISSION_ALLOWED[a]
            if allowed:
                self.assertIs(mission(a, b), b)
            else:
                with self.assertRaises(TransitionError):
                    mission(a, b)

    def test_cannot_jump_running_to_completed(self):
        with self.assertRaises(TransitionError):
            mission(MissionState.RUNNING, MissionState.COMPLETED)

    def test_terminal_states_have_no_exit(self):
        for s in (MissionState.COMPLETED, MissionState.FAILED, MissionState.STOPPED):
            self.assertEqual(MISSION_ALLOWED[s], set())


class TaskStateTests(unittest.TestCase):
    def test_every_pair_is_classified(self):
        for a, b in itertools.product(list(TaskState), list(TaskState)):
            if b in TASK_ALLOWED[a]:
                self.assertIs(task(a, b), b)
            else:
                with self.assertRaises(TransitionError):
                    task(a, b)

    def test_claimed_cannot_skip_to_verified(self):
        with self.assertRaises(TransitionError):
            task(TaskState.CLAIMED, TaskState.VERIFIED)

    def test_unknown_outcome_goes_blocked_not_ready(self):
        # Runner crash: RUNNING -> BLOCKED is legal, RUNNING -> READY is not.
        self.assertIs(task(TaskState.RUNNING, TaskState.BLOCKED), TaskState.BLOCKED)
        with self.assertRaises(TransitionError):
            task(TaskState.RUNNING, TaskState.READY)

    def test_verified_is_terminal(self):
        self.assertEqual(TASK_ALLOWED[TaskState.VERIFIED], set())


class RunStateTests(unittest.TestCase):
    def test_every_pair_is_classified(self):
        for a, b in itertools.product(list(RunState), list(RunState)):
            if b in RUN_ALLOWED[a]:
                self.assertIs(run(a, b), b)
            else:
                with self.assertRaises(TransitionError):
                    run(a, b)

    def test_lost_is_terminal(self):
        self.assertEqual(RUN_ALLOWED[RunState.LOST], set())


class CompletionTests(unittest.TestCase):
    def test_mission_cannot_complete_with_pending_task(self):
        ok, pending = mission_may_complete({"T1": TaskState.VERIFIED, "T2": TaskState.PENDING})
        self.assertFalse(ok)
        self.assertEqual(pending, ["T2"])

    def test_mission_completes_when_all_success(self):
        ok, pending = mission_may_complete({"T1": TaskState.VERIFIED, "T2": TaskState.NOT_APPLICABLE})
        self.assertTrue(ok)
        self.assertEqual(pending, [])

    def test_partial_and_blocked_block_completion(self):
        for st in (TaskState.PARTIAL, TaskState.BLOCKED, TaskState.FAILED):
            ok, _ = mission_may_complete({"T1": st})
            self.assertFalse(ok, st)


if __name__ == "__main__":
    unittest.main(verbosity=2)
