"""RC2 regression tests: Owner Resolution (WP-RC2-03).

Mission store nyata di direktori sementara. Yang diuji adalah perilaku aman:
penolakan harus terjadi SEBELUM ada mutasi.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.states import MissionState  # noqa: E402
from hor.mission.store import MissionStore, StoreError  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rc2res_")
        self.store = MissionStore(os.path.join(self.tmp, "m.db"))
        self.mid = self.store.create_mission("rc2res", self.tmp)
        self.store.add_task(self.mid, "A", "Task A", "kerjakan A", manifest_pos=0)

    def tearDown(self):
        self.store.close()

    def task_status(self):
        return self.store.get_task("A")["status"]


class OwnerResolutionTests(Base):
    def test_rejects_empty_reason(self):
        with self.assertRaises(StoreError):
            self.store.resolve_task(self.mid, "A", run_id="x", decision="rearm", reason="  ")

    def test_rejects_terminal_mission(self):
        self.store.mission_to(self.mid, MissionState.STOPPED, "test", "berhenti")
        with self.assertRaises(StoreError):
            self.store.resolve_task(self.mid, "A", run_id="x", decision="rearm", reason="uji")
        self.assertNotEqual(self.task_status(), "READY")

    def test_rejects_unknown_run(self):
        with self.assertRaises(StoreError):
            self.store.resolve_task(self.mid, "A", run_id="tidak-ada", decision="rearm", reason="uji")

    def test_rejects_invalid_decision_before_mutation(self):
        # validasi keputusan tidak sah harus menolak, bukan diam-diam memilih cabang
        with self.assertRaises(StoreError):
            self.store.resolve_task(self.mid, "A", run_id="x", decision="hapus", reason="uji")
        self.assertNotEqual(self.task_status(), "CANCELLED")

    def test_no_mutation_when_refused(self):
        sebelum = dict(self.store.get_task("A"))
        with self.assertRaises(StoreError):
            self.store.resolve_task(self.mid, "A", run_id="x", decision="rearm", reason="uji")
        sesudah = dict(self.store.get_task("A"))
        self.assertEqual(sebelum["status"], sesudah["status"])
        self.assertEqual(sebelum["attempts"], sesudah["attempts"])


if __name__ == "__main__":
    unittest.main()
