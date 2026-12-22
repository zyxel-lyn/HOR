"""RC2 regression tests: Pause/Resume (WP-RC2-02).

Bukti perilaku, bukan klaim: mission store nyata di direktori sementara dan
adapter fixture terkontrol (pola sama dengan test_runner.py).
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.states import MissionState, TaskState  # noqa: E402
from hor.mission.store import MissionStore  # noqa: E402

from tests.mission.test_runner import FakeAdapter, artifact_verifier  # noqa: E402
from hor.mission.runner import MissionRunner  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rc2_")
        self.store = MissionStore(os.path.join(self.tmp, "m.db"))
        self.mid = self.store.create_mission("rc2", self.tmp)
        self.store.add_task(self.mid, "A", "Task A", "kerjakan A (tulis A.out)", manifest_pos=0)

    def tearDown(self):
        self.store.close()

    def runner(self):
        r = MissionRunner(self.store, FakeAdapter("success"), self.tmp, artifact_verifier,
                          "hrt/deepseek-v4.1-flash-1214", acceptance="deterministic")
        r.register_artifact("A", str(Path(self.tmp) / "A.out"), expected_content="isi A.out")
        return r

    def status(self):
        return MissionState(self.store.get_mission(self.mid)["status"])


class PauseResumeTests(Base):
    """WP-RC2-02: PAUSED bukan jalan buntu, dan tidak ada silent success."""

    def test_run_from_paused_transitions_to_running_and_executes(self):
        self.store.mission_to(self.mid, MissionState.RUNNING, "test", "mulai")
        self.store.mission_to(self.mid, MissionState.PAUSED, "test", "jeda")
        self.assertIs(self.status(), MissionState.PAUSED)

        res = self.runner().run(self.mid, max_tasks=1, deadline_s=60)

        self.assertIn(res.status, ("BOUNDED", "COMPLETED"))
        task = self.store.get_task("A")
        self.assertIn(task["status"], (TaskState.VERIFIED.value, TaskState.VERIFYING.value))

    def test_run_from_paused_is_recorded_in_events(self):
        self.store.mission_to(self.mid, MissionState.RUNNING, "test", "mulai")
        self.store.mission_to(self.mid, MissionState.PAUSED, "test", "jeda")
        self.runner().run(self.mid, max_tasks=1, deadline_s=60)
        ev = [dict(r) for r in self.store._con.execute(
            "SELECT from_state,to_state FROM events WHERE mission_id=? ORDER BY rowid", (self.mid,))]
        pasangan = [(e["from_state"], e["to_state"]) for e in ev]
        self.assertIn(("PAUSED", "RUNNING"), pasangan)

    def test_run_from_stopped_is_refused_not_silent_success(self):
        self.store.mission_to(self.mid, MissionState.STOPPED, "test", "berhenti")
        res = self.runner().run(self.mid, max_tasks=1, deadline_s=60)
        self.assertNotIn(res.status, ("COMPLETED", "BOUNDED"))
        self.assertIs(self.status(), MissionState.STOPPED)


if __name__ == "__main__":
    unittest.main()
