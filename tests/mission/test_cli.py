"""CLI tests (WP-08).

The CLI is exercised against a REAL SQLite database, and the mission engine is
driven by a controlled adapter. The real-OMP end-to-end run is reported
separately and is never inferred from these tests.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from hor.cli import main  # noqa: E402
from hor.mission.store import MissionStore, RunFacts
from hor.mission.states import MissionState, TaskState  # noqa: E402


class CliBase(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="cli_"))
        self.db = self.ws / "mission.db"
        self.env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}

    def cli(self, *args, expect=0):
        code = main(list(args))
        self.assertEqual(code, expect, f"exit {code} != {expect} untuk {args}")
        return code

    def create(self):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.cli("mission", "create", "--name", "m", "--workspace", str(self.ws),
                     "--database", str(self.db), "--json")
        return json.loads(buf.getvalue())["mission_id"]

    def seed(self, mid, tasks=(("A", "A:alpha"),)):
        st = MissionStore(self.db)
        for i, (t, exp) in enumerate(tasks):
            st.add_task(mid, t, t, f"kerjakan {t}", deps=[x for x, _ in tasks[:i]],
                        manifest_pos=i, expected_content=exp)
        st.close()

    def run_cli(self, *args, timeout=120):
        return subprocess.run([sys.executable, "-m", "hor.cli", *args], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=timeout, env=self.env)


class CreateAndStatus(CliBase):
    def test_create_then_status_same_database(self):
        mid = self.create()
        self.seed(mid, (("A", "A:alpha"), ("B", "B:beta")))
        r = self.run_cli("mission", "status", "--mission-id", mid, "--database", str(self.db))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(mid, r.stdout)
        self.assertIn("B", r.stdout)
        self.assertIn("deps: A", r.stdout)

    def test_status_json_is_valid(self):
        mid = self.create()
        self.seed(mid)
        r = self.run_cli("mission", "status", "--mission-id", mid, "--database", str(self.db), "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data["mission"]["mission_id"], mid)
        self.assertEqual(data["counts"]["PENDING"], 1)

    def test_unknown_mission_exits_usage(self):
        r = self.run_cli("mission", "status", "--mission-id", "tidak-ada", "--database", str(self.db))
        self.assertEqual(r.returncode, 1)
        self.assertIn("tidak ditemukan", r.stderr)

    def test_relative_database_is_rejected(self):
        r = self.run_cli("mission", "status", "--mission-id", "x", "--database", "relatif.db")
        self.assertEqual(r.returncode, 1)
        self.assertIn("absolut", r.stderr)


class Lifecycle(CliBase):
    def test_pause_resume_stop(self):
        """pause/resume/stop on a RUNNING mission, without needing a real worker.

        Unit test: the task is already BLOCKED, so resume never launches a
        worker. The real OMP execution is covered by the integration pilot.
        """
        mid = self.create()
        self.seed(mid, (("A", "A:alpha"), ("B", "B:beta")))
        st = MissionStore(self.db)
        # A legal route to BLOCKED for A; B stays PENDING so the mission is
        # still RUNNING and can really be paused.
        st.mission_to(mid, MissionState.RUNNING, "tes", "fixture")
        claim = st.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        st.mark_dispatch_attempted(claim.run_id, claim.fencing_token)
        st.record_identity(claim.run_id, claim.fencing_token, 1, 1)
        st.mark_run_facts(claim.run_id, claim.fencing_token,
                          RunFacts(exit_code=None, agent_end=False, final_stop_reason=None,
                                   error="fixture: outcome tidak diketahui"))
        st.close()
        r = self.run_cli("mission", "resume", "--mission-id", mid, "--database", str(self.db),
                         "--max-tasks", "1", "--deadline", "60", "--task-timeout", "5")
        self.assertIn(r.returncode, (0, 2), r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        st = MissionStore(self.db)
        if st.get_mission(mid)["status"] != "RUNNING":
            st.mission_to(mid, MissionState.RUNNING, "tes", "fixture: mission berjalan")
        st.close()
        r = self.run_cli("mission", "pause", "--mission-id", mid, "--database", str(self.db))
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_cli("mission", "stop", "--mission-id", mid, "--database", str(self.db))
        self.assertEqual(r.returncode, 0, r.stderr)
        st = MissionStore(self.db)
        self.assertEqual(st.get_mission(mid)["status"], "STOPPED")
        st.close()

    def test_resume_terminal_mission_is_refused(self):
        mid = self.create()
        self.seed(mid)
        self.run_cli("mission", "stop", "--mission-id", mid, "--database", str(self.db))
        r = self.run_cli("mission", "resume", "--mission-id", mid, "--database", str(self.db))
        self.assertEqual(r.returncode, 2)

    def test_stop_on_terminal_mission_is_a_noop(self):
        mid = self.create()
        self.seed(mid)
        self.run_cli("mission", "stop", "--mission-id", mid, "--database", str(self.db))
        r = self.run_cli("mission", "stop", "--mission-id", mid, "--database", str(self.db))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("STOPPED", r.stdout)


class ReportAndInspect(CliBase):
    def test_report_without_report_is_refused_and_runs_nothing(self):
        mid = self.create()
        self.seed(mid)
        r = self.run_cli("mission", "report", "--mission-id", mid, "--database", str(self.db))
        self.assertEqual(r.returncode, 2)
        self.assertIn("belum ada", r.stderr)
        st = MissionStore(self.db)
        self.assertEqual(st._con.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0,
                         "report menjalankan worker")
        st.close()

    def test_inspect_shows_recovery_and_runs(self):
        mid = self.create()
        self.seed(mid)
        r = self.run_cli("mission", "inspect", "--mission-id", mid, "--database", str(self.db))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("recovery berikutnya", r.stdout)
        self.assertIn("lease aktif", r.stdout)


class Doctor(CliBase):
    def test_doctor_reports_checks(self):
        self.create()
        r = self.run_cli("doctor", "--database", str(self.db), "--workspace", str(self.ws))
        self.assertIn(r.returncode, (0, 2), r.stderr)
        self.assertIn("database dapat dibuka", r.stdout)

    def test_doctor_json(self):
        self.create()
        r = self.run_cli("doctor", "--database", str(self.db), "--workspace", str(self.ws), "--json")
        data = json.loads(r.stdout)
        self.assertIsInstance(data["ok"], bool)
        self.assertTrue(any(c["name"] == "database dapat dibuka" for c in data["checks"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
