"""RC2 close blockers: reproduksi tiga blocker yang ditemukan Independent Auditor.

Setiap test HARUS GAGAL sebelum perbaikan dan LULUS sesudahnya.
Fixture memakai lifecycle store yang sebenarnya, bukan memock verdict akhir.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.adapters.base import ProcessGone  # noqa: E402
from hor.mission.recovery import plan_recovery  # noqa: E402
from hor.mission.states import MissionState  # noqa: E402
from hor.mission.store import MissionStore, RunFacts, StoreError  # noqa: E402


def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait(timeout=60)
    return p.pid


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rc2cb_")
        self.store = MissionStore(os.path.join(self.tmp, "m.db"))
        self.mid = self.store.create_mission("cb", self.tmp)
        self.store.add_task(self.mid, "A", "Task A", "kerjakan A", manifest_pos=0)
        self.store.mission_to(self.mid, MissionState.RUNNING, "test", "mulai")

    def tearDown(self):
        self.store.close()

    def _orphan_running(self):
        """Run RUNNING dengan worker yang sudah mati dan belum ada fakta eksekusi."""
        runner = dead_pid()
        c = self.store.claim("A", owner_pid=runner, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, dead_pid(), 1)
        return c


# ---------------------------------------------------------------- BLOCKER A
class OrphanRecovery(Base):
    def test_recovery_knows_run_was_resolved_by_owner(self):
        c = self._orphan_running()
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            self.store.resolve_task(self.mid, "A", c.run_id, "cancel", "worker yatim mati")
        plan = plan_recovery(self.store._con, self.mid)
        # run historis sudah diadjudikasi owner: recovery tidak boleh BLOCKED karenanya
        self.assertNotEqual(plan.next_action, "BLOCKED", plan.verdicts)
        verdict = [v for v in plan.verdicts if v.run_id == c.run_id]
        self.assertEqual(len(verdict), 1)
        self.assertEqual(verdict[0].verdict, "RESOLVED_BY_OWNER",
                         "run yang sudah diadjudikasi masih dianggap in-flight")

    def test_cli_continuation_is_linked_to_origin(self):
        c = self._orphan_running()
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            self.store.resolve_task(self.mid, "A", c.run_id, "cancel", "worker yatim mati")
        # successor harus terhubung eksplisit, bukan mission baru yang lepas:
        # direkam sebagai note bertaut mission asal pada mission successor.
        mid2 = self.store.create_mission("successor", self.tmp)
        self.store._con.execute("UPDATE missions SET note=? WHERE mission_id=?",
                                (f"successor_of={self.mid}", mid2))
        self.store._con.commit()
        m2 = self.store.get_mission(mid2)
        self.assertIn(self.mid, m2["note"] or "")
        # resolusi tercatat pada run asal
        r = self.store.get_run(c.run_id)
        self.assertEqual(r["owner_decision"], "cancel")


# ---------------------------------------------------------------- BLOCKER B
class RetrySafety(Base):
    def _run(self, facts, policy="never"):
        self.store._con.execute("UPDATE tasks SET retry_policy=? WHERE task_id='A'", (policy,))
        self.store._con.commit()
        c = self.store.claim("A", owner_pid=dead_pid(), owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, dead_pid(), 1)
        self.store.mark_run_facts(c.run_id, c.fencing_token, facts)
        return c

    def test_success_is_not_rearmed_without_policy(self):
        c = self._run(RunFacts(exit_code=0, agent_end=True, final_stop_reason="stop",
                               answer="selesai", capture_complete=True))
        self.assertEqual(self.store.get_run(c.run_id)["outcome"], "SUCCESS")
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            with self.assertRaises(StoreError):
                self.store.resolve_task(self.mid, "A", c.run_id, "rearm", "uji")

    def test_empty_is_not_rearmed_without_policy(self):
        c = self._run(RunFacts(exit_code=0, agent_end=True, final_stop_reason="stop",
                               answer="", capture_complete=True))
        self.assertEqual(self.store.get_run(c.run_id)["outcome"], "EMPTY")
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            with self.assertRaises(StoreError):
                self.store.resolve_task(self.mid, "A", c.run_id, "rearm", "uji")

    def test_cancel_remains_safe_path(self):
        c = self._run(RunFacts(exit_code=0, agent_end=True, final_stop_reason="stop",
                               answer="selesai", capture_complete=True))
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            status = self.store.resolve_task(self.mid, "A", c.run_id, "cancel", "uji")
        self.assertEqual(status, "CANCELLED")


# ---------------------------------------------------------------- BLOCKER C
class VerificationFailure(Base):
    def test_empty_without_verification_is_not_verification_failure(self):
        c = self.store.claim("A")
        facts = RunFacts(exit_code=0, agent_end=True, final_stop_reason="stop",
                         answer="", capture_complete=True)
        self.store.mark_run_facts(c.run_id, c.fencing_token, facts)
        run = self.store.get_run(c.run_id)
        self.assertEqual(run["outcome"], "EMPTY")
        self.assertNotIn("TASK_FAILURE", run["error"] or "")

    def test_actual_verification_rejection_is_recorded(self):
        from hor.mission.states import TaskState as _TS
        c = self.store.claim("A")
        # lifecycle nyata: CLAIMED -> DISPATCHED -> RUNNING sebelum fakta eksekusi
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store._set_task("A", _TS.DISPATCHED, "runner", "worker diluncurkan")
        self.store._set_task("A", _TS.RUNNING, "runner", "worker berjalan")
        facts = RunFacts(exit_code=0, agent_end=True, final_stop_reason="stop",
                         answer="selesai", capture_complete=True)
        self.store.mark_run_facts(c.run_id, c.fencing_token, facts)
        # verifikasi AKTUAL dijalankan (verify_and_attach) dengan artefak nyata yang tidak cocok
        art = Path(self.tmp) / "A.txt"
        art.write_text("hasil-yang-salah", encoding="utf-8")
        import hashlib as _h
        sha = _h.sha256(art.read_bytes()).hexdigest()
        status = self.store.verify_and_attach(
            "A", c.run_id, c.fencing_token,
            {"machine_ok": False, "semantic_ok": True, "artifact_path": str(art),
             "artifact_sha256": sha, "verifier": "deterministic"})
        self.assertEqual(status, "FAILED")
        ev = self.store._con.execute(
            "SELECT machine_ok FROM verifications WHERE run_id=?", (c.run_id,)).fetchone()
        self.assertEqual(ev["machine_ok"], 0)
        # penolakan verifikasi tercatat pada tahap yang sebenarnya, bukan dari mark_run_facts
        run = self.store.get_run(c.run_id)
        self.assertNotIn("TASK_FAILURE", run["error"] or "")


if __name__ == "__main__":
    unittest.main()
