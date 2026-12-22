"""RC2 focused gate: reproduksi kegagalan yang ditemukan Independent Auditor.

Setiap test di sini HARUS GAGAL pada implementasi 0e0c65a dan LULUS setelah
perbaikan. Fixture memakai jalur yang sebenarnya, bukan memock verdict akhir.

FIX 1  process identity fallback Windows (bukan mock AdapterError di process_identity)
FIX 2  orphan lifecycle nyata: claim -> dispatch -> identity -> worker mati -> tanpa fakta
FIX 3  rearm tidak boleh menimpa raw facts / membuka UNKNOWN tanpa bukti
FIX 4  verification_failed hanya bila verifikasi benar-benar dijalankan
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.adapters.base import AdapterError, ProcessGone, process_identity  # noqa: E402
from hor.mission.states import MissionState, TaskState  # noqa: E402
from hor.mission.store import MissionStore, RunFacts, StoreError  # noqa: E402
from hor.mission.failure_cause import FailureCause, classify_cause  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rc2fg_")
        self.store = MissionStore(os.path.join(self.tmp, "m.db"))
        self.mid = self.store.create_mission("fg", self.tmp)
        self.store.add_task(self.mid, "A", "Task A", "kerjakan A", manifest_pos=0)
        self.store.mission_to(self.mid, MissionState.RUNNING, "test", "mulai")

    def tearDown(self):
        self.store.close()


# ---------------------------------------------------------------- FIX 1
class ProcessIdentityFallback(Base):
    """Fallback Windows: exit 0 + stdout kosong + 'Access denied' di stderr.

    Itu TIDAK membuktikan proses tidak ada -> harus IDENTITY_UNKNOWN,
    bukan DEAD_CONFIRMED.
    """

    def _fake_powershell(self, returncode, stdout, stderr=""):
        class R:
            pass
        r = R()
        r.returncode, r.stdout, r.stderr = returncode, stdout, stderr
        return r

    def test_access_denied_is_unknown_not_dead(self):
        # paksa jalur fallback: psutil tidak tersedia
        with mock.patch.dict(sys.modules, {"psutil": None}):
            with mock.patch("subprocess.run",
                            return_value=self._fake_powershell(1, "", "Access is denied.")):
                with self.assertRaises(AdapterError) as cm:
                    process_identity(4242)
                self.assertNotIsInstance(cm.exception, ProcessGone)
                self.assertIn("denied", str(cm.exception).lower())

    def test_empty_stdout_exit0_is_unknown(self):
        # exit 0 dengan stdout kosong pun tidak membuktikan proses tidak ada
        with mock.patch.dict(sys.modules, {"psutil": None}):
            with mock.patch("subprocess.run",
                            return_value=self._fake_powershell(0, "", "")):
                with self.assertRaises(AdapterError) as cm:
                    process_identity(4242)
                self.assertNotIsInstance(cm.exception, ProcessGone)


# ---------------------------------------------------------------- FIX 2
class OrphanLifecycle(Base):
    """HOR-F04 nyata: worker mati setelah dispatch tanpa fakta eksekusi tersimpan."""

    @staticmethod
    def _dead_pid():
        """PID nyata dari proses yang sudah benar-benar selesai (bukan angka palsu)."""
        import subprocess
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait(timeout=60)
        return p.pid          # proses sudah mati, PID nyata

    def _orphan(self):
        runner_pid = self._dead_pid()      # runner yang sudah berhenti
        claim = self.store.claim("A", owner_pid=runner_pid,
                                 owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(claim.run_id, claim.fencing_token)
        worker_pid = self._dead_pid()      # worker yang kemudian mati
        self.store.record_identity(claim.run_id, claim.fencing_token, worker_pid, 1)
        return claim

    def test_orphan_run_is_still_running(self):
        c = self._orphan()
        run = self.store.get_run(c.run_id)
        self.assertEqual(run["status"], "RUNNING")        # belum ada fakta eksekusi
        self.assertEqual(self.store.get_task("A")["status"], "RUNNING")

    def test_controlled_resolution_handles_orphan(self):
        c = self._orphan()
        # worker mati (ProcessGone) -> resolusi owner boleh cancel (rearm ditolak
        # karena outcome RUNNING ini UNKNOWN tanpa bukti keamanan)
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(999999)):
            status = self.store.resolve_task(self.mid, "A", c.run_id, "cancel",
                                             "worker yatim terbukti mati")
        self.assertEqual(status, TaskState.CANCELLED.value)

    def test_mission_can_continue_after_resolution(self):
        # successor mission: setelah resolusi, pekerjaan dilanjutkan di mission baru
        # (mission terminal tetap immutable, HOR-F04)
        c = self._orphan()
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(999999)):
            self.store.resolve_task(self.mid, "A", c.run_id, "cancel", "orphan")
        mid2 = self.store.create_mission("successor", self.tmp)
        self.store.add_task(mid2, "A2", "Lanjutan", "kerjakan A2", manifest_pos=0)
        self.store.mission_to(mid2, MissionState.RUNNING, "test", "mulai")
        c2 = self.store.claim("A2")
        self.assertIsNotNone(c2.run_id)         # mission berikutnya dapat berjalan


# ---------------------------------------------------------------- FIX 3
class RearmSafety(Base):
    def _claim_with_dead_worker(self):
        import subprocess
        p = subprocess.Popen([sys.executable, "-c", "pass"]); p.wait(timeout=60)
        c = self.store.claim("A")
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, p.pid, 1)
        return c

    def _exited_unknown(self):
        c = self._claim_with_dead_worker()
        facts = RunFacts(exit_code=1, agent_end=False, final_stop_reason=None,
                         error="error asli dari worker")
        self.store.mark_run_facts(c.run_id, c.fencing_token, facts)
        return c

    def _exited_known(self):
        """Run EXITED dengan outcome FAILED dan policy yang MENGIZINKAN retry."""
        c = self._claim_with_dead_worker()
        self.store._con.execute(
            "UPDATE tasks SET retry_policy='idempotent' WHERE task_id='A'")
        facts = RunFacts(exit_code=1, agent_end=True, final_stop_reason="max_tokens",
                         error="berhenti normal")
        self.store.mark_run_facts(c.run_id, c.fencing_token, facts)
        self.store._con.execute("UPDATE runs SET outcome='FAILED' WHERE run_id=?", (c.run_id,))
        self.store._con.commit()
        return c

    def test_rearm_preserves_raw_facts(self):
        # Auditor menuntut ini untuk keputusan REARM, bukan hanya accept-partial.
        c = self._exited_known()
        sebelum = dict(self.store.get_run(c.run_id))
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            status = self.store.resolve_task(self.mid, "A", c.run_id, "rearm", "uji rearm")
        self.assertEqual(status, TaskState.READY.value)
        sesudah = dict(self.store.get_run(c.run_id))
        for k in ("status", "error", "outcome", "exit_code", "final_stop_reason"):
            self.assertEqual(sebelum[k], sesudah[k], f"kolom {k} berubah setelah rearm")
        # evidence lama tetap ada
        ev = self.store._con.execute(
            "SELECT COUNT(*) FROM events WHERE task_id='A' AND kind='resolution'").fetchone()[0]
        self.assertEqual(ev, 1)

    def test_rearm_refused_for_unknown_outcome(self):
        c = self._exited_unknown()
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            with self.assertRaises(StoreError):
                self.store.resolve_task(self.mid, "A", c.run_id, "rearm", "uji")

    def test_accept_partial_is_the_safe_path(self):
        c = self._exited_unknown()
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            status = self.store.resolve_task(self.mid, "A", c.run_id, "accept-partial", "uji")
        self.assertEqual(status, TaskState.PARTIAL.value)
        self.assertEqual(self.store.get_run(c.run_id)["error"], "error asli dari worker")


# ---------------------------------------------------------------- FIX 4
class VerificationFailure(unittest.TestCase):
    def test_stop_error_without_provider_evidence_is_unknown(self):
        self.assertIs(classify_cause(1, True, "error"), FailureCause.UNKNOWN_CAUSE)

    def test_no_task_failure_inferred_from_stop_error(self):
        # verifikasi belum dijalankan, jadi TIDAK boleh TASK_FAILURE
        self.assertNotEqual(classify_cause(1, True, "error"), FailureCause.TASK_FAILURE)


if __name__ == "__main__":
    unittest.main()
