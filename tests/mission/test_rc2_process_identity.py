"""RC2-IA01: Controlled Owner Resolution - keamanan identitas proses.

Semua kasus memakai mission store nyata. Identitas proses diuji lewat
hor.mission.recovery.pid_identity dengan process_identity dimock pada lapisan
PEMBACAAN (bukan verdict), sehingga jalur yang menghasilkan verdict ikut diuji.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.adapters.base import AdapterError, ProcessGone  # noqa: E402
from hor.mission.recovery import IdentityState, pid_identity  # noqa: E402
from hor.mission.states import MissionState, TaskState  # noqa: E402
from hor.mission.store import MissionStore, StoreError  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rc2ia01_")
        self.store = MissionStore(os.path.join(self.tmp, "m.db"))
        self.mid = self.store.create_mission("ia01", self.tmp)
        self.store.add_task(self.mid, "A", "Task A", "kerjakan A", manifest_pos=0)
        self.store.mission_to(self.mid, MissionState.RUNNING, "test", "mulai")

    def tearDown(self):
        self.store.close()

    def _run_exited(self, task_id="A", pid=999999, created=1):
        from hor.mission.store import utcnow
        con = self.store._con
        con.execute("INSERT INTO runs (run_id,task_id,mission_id,attempt,adapter,status,"
                    "fencing_token,worker_pid,worker_created_epoch_ms,started_at) "
                    "VALUES (?,?,?,1,'omp','EXITED',1,?,?,?)",
                    ("run-" + task_id, task_id, self.mid, pid, created, utcnow()))
        con.execute("INSERT INTO fencing_counters (task_id,last_token,updated_at) VALUES (?,1,?) "
                    "ON CONFLICT(task_id) DO UPDATE SET last_token=1", (task_id, utcnow()))
        con.execute("UPDATE tasks SET status=? WHERE task_id=?", ("VERIFYING", task_id))
        con.commit()
        return "run-" + task_id


class IdentityClassification(unittest.TestCase):
    """Empat keadaan harus dibedakan; kegagalan baca BUKAN bukti mati."""

    def test_dead_confirmed(self):
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            self.assertIs(pid_identity(1, 100), IdentityState.DEAD_CONFIRMED)

    def test_access_denied_is_unknown_not_dead(self):
        with mock.patch("hor.adapters.base.process_identity",
                        side_effect=AdapterError("access denied")):
            self.assertIs(pid_identity(1, 100), IdentityState.IDENTITY_UNKNOWN)

    def test_identity_unavailable_is_unknown(self):
        with mock.patch("hor.adapters.base.process_identity", side_effect=OSError("gagal")):
            self.assertIs(pid_identity(1, 100), IdentityState.IDENTITY_UNKNOWN)

    def test_no_recorded_pid_is_unknown(self):
        self.assertIs(pid_identity(None, None), IdentityState.IDENTITY_UNKNOWN)

    def test_missing_creation_time_is_unknown(self):
        with mock.patch("hor.adapters.base.process_identity", return_value=1234):
            self.assertIs(pid_identity(1, None), IdentityState.IDENTITY_UNKNOWN)

    def test_alive(self):
        with mock.patch("hor.adapters.base.process_identity", return_value=1000):
            self.assertIs(pid_identity(1, 1000), IdentityState.ALIVE)

    def test_pid_reused(self):
        with mock.patch("hor.adapters.base.process_identity", return_value=5000):
            self.assertIs(pid_identity(1, 1000), IdentityState.PID_REUSED)


class ResolutionSafety(Base):
    def test_rejects_when_identity_unknown(self):
        rid = self._run_exited()
        with mock.patch("hor.adapters.base.process_identity",
                        side_effect=AdapterError("access denied")):
            with self.assertRaises(StoreError) as cm:
                self.store.resolve_task(self.mid, "A", rid, "rearm", "uji")
        self.assertIn("tidak dapat dipastikan", str(cm.exception))
        self.assertEqual(self.store.get_task("A")["status"], "VERIFYING")

    def test_rejects_when_worker_alive(self):
        # PID nyata milik proses ini + creation time yang COCOK -> ALIVE
        from hor.adapters.base import process_identity
        pid = os.getpid()
        rid = self._run_exited(pid=pid, created=process_identity(pid))
        with self.assertRaises(StoreError) as cm:
            self.store.resolve_task(self.mid, "A", rid, "rearm", "uji")
        self.assertIn("masih hidup", str(cm.exception))

    def test_rejects_when_pid_reused(self):
        rid = self._run_exited(pid=1, created=1)
        with mock.patch("hor.adapters.base.process_identity", return_value=999999999):
            with self.assertRaises(StoreError) as cm:
                self.store.resolve_task(self.mid, "A", rid, "cancel", "uji")
        self.assertIn("PID reuse", str(cm.exception))

    def test_rejects_verified_task(self):
        rid = self._run_exited()
        # Trigger SQLite mewajikan tugas VERIFIED punya verification_id yang sah.
        self.store._con.execute("INSERT INTO verifications (verification_id,task_id,run_id,"
                                "machine_ok,semantic_ok,verifier,artifact_sha256,created_at) "
                                "VALUES (1,'A',?,1,1,'deterministic',?,?)",
                                (rid, "0" * 64, "2026-12-22T00:00:00Z"))
        vid = self.store._con.execute(
            "SELECT verification_id FROM verifications WHERE task_id='A'").fetchone()[0]
        self.store._con.commit()
        self.store._set_task("A", TaskState.VERIFIED, "test", "terverifikasi",
                             verification_id=vid)
        self.assertEqual(self.store.get_task("A")["status"], "VERIFIED")
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            with self.assertRaises(StoreError) as cm:
                self.store.resolve_task(self.mid, "A", rid, "rearm", "uji")
        self.assertIn("VERIFIED", str(cm.exception))

    def test_rejects_unauthorised_actor(self):
        rid = self._run_exited()
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            with self.assertRaises(StoreError) as cm:
                self.store.resolve_task(self.mid, "A", rid, "rearm", "uji", actor="penyerang")
        self.assertIn("tidak diizinkan", str(cm.exception))

    def test_rejects_stale_fencing(self):
        rid = self._run_exited()
        self.store._con.execute("UPDATE fencing_counters SET last_token=5 WHERE task_id='A'")
        self.store._con.commit()
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            with self.assertRaises(StoreError):
                self.store.resolve_task(self.mid, "A", rid, "rearm", "uji")

    def test_preserves_raw_facts_and_evidence(self):
        rid = self._run_exited()
        before = dict(self.store.get_run(rid))
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            self.store.resolve_task(self.mid, "A", rid, "accept-partial", "uji")
        after = dict(self.store.get_run(rid))
        for k in ("exit_code", "outcome", "final_stop_reason", "fencing_token", "worker_pid"):
            self.assertEqual(before[k], after[k], k)
        ev = [dict(r) for r in self.store._con.execute(
            "SELECT kind, detail FROM events WHERE task_id='A' AND kind='resolution'")]
        self.assertEqual(len(ev), 1)          # resolusi dicatat sebagai event TERPISAH

    def test_lease_cleared_atomically(self):
        rid = self._run_exited()
        self.store._con.execute(
            "INSERT INTO leases (task_id,run_id,owner_pid,owner_created_epoch_ms,fencing_token,"
            "acquired_at,heartbeat_at,expires_at) VALUES ('A',?,1,1,1,'x','x','x')", (rid,))
        self.store._con.commit()
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            self.store.resolve_task(self.mid, "A", rid, "cancel", "uji")
        sisa = self.store._con.execute("SELECT COUNT(*) FROM leases WHERE task_id='A'").fetchone()[0]
        self.assertEqual(sisa, 0)


class OrphanRunAfterDispatch(Base):
    """Kasus HOR-F04: run yatim, outcome UNKNOWN, worker mati, lease masih ada.

    Sesuai keputusan RC2: rearm DITOLAK untuk outcome UNKNOWN (keamanan efek
    samping tidak terbukti). Jalur aman adalah cancel, dan mission dapat
    dilanjutkan lewat successor.
    """

    def test_orphan_unknown_is_refused_for_rearm_but_cancellable(self):
        rid = self._run_exited(pid=999999, created=1)
        con = self.store._con
        con.execute("UPDATE runs SET outcome='UNKNOWN', worker_created_epoch_ms=1 WHERE run_id=?", (rid,))
        con.execute("INSERT INTO leases (task_id,run_id,owner_pid,owner_created_epoch_ms,fencing_token,"
                    "acquired_at,heartbeat_at,expires_at) VALUES ('A',?,?,1,1,'x','x','x')",
                    (rid, 999998))
        con.commit()
        with mock.patch("hor.adapters.base.process_identity", side_effect=ProcessGone(1)):
            with self.assertRaises(StoreError):
                self.store.resolve_task(self.mid, "A", rid, "rearm", "worker yatim terbukti mati")
            status = self.store.resolve_task(self.mid, "A", rid, "cancel", "worker yatim terbukti mati")
        self.assertEqual(status, TaskState.CANCELLED.value)


class CliResolve(unittest.TestCase):
    def test_cli_resolve_refuses_missing_mission(self):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"))
        r = subprocess.run([sys.executable, "-m", "hor.cli", "mission", "resolve",
                            "--mission-id", "tidak-ada",
                            "--database", os.path.join(tempfile.mkdtemp(), "m.db"),
                            "--task-id", "A", "--run-id", "x", "--decision", "rearm",
                            "--reason", "uji"], capture_output=True, text=True, timeout=120, env=env)
        # jalur resolve menolak dengan EXIT_REFUSED (2) - berbeda dari status/report (1)
        self.assertEqual(r.returncode, 2)
        self.assertIn("tidak ada", r.stderr)


if __name__ == "__main__":
    unittest.main()
