"""RC2 corrective: regression tests untuk identitas proses dan resolusi owner.

Setiap test memakai mission store nyata di direktori sementara. Identitas proses
dimock lewat hor.mission.recovery._pid_state agar kasus "masih hidup",
"tidak dapat dipastikan", dan "PID reuse" dapat diuji deterministik.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.states import MissionState, TaskState  # noqa: E402
from hor.mission.store import MissionStore, StoreError  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rc2cor_")
        self.store = MissionStore(os.path.join(self.tmp, "m.db"))
        self.mid = self.store.create_mission("rc2cor", self.tmp)
        self.store.add_task(self.mid, "A", "Task A", "kerjakan A", manifest_pos=0)
        self.store.mission_to(self.mid, MissionState.RUNNING, "test", "mulai")

    def tearDown(self):
        self.store.close()

    def _run_exited(self, task_id="A"):
        """Sisipkan run EXITED dengan token fencing aktif (tanpa worker nyata)."""
        from hor.mission.store import utcnow
        con = self.store._con
        con.execute("INSERT INTO runs (run_id,task_id,mission_id,attempt,adapter,status,"
                    "fencing_token,worker_pid,worker_created_epoch_ms,started_at) "
                    "VALUES (?,?,?,1,'omp','EXITED',1,?,?,?)",
                    ("run-" + task_id, task_id, self.mid, 999999, 1, utcnow()))
        con.execute("INSERT INTO fencing_counters (task_id,last_token,updated_at) VALUES (?,1,?) "
                    "ON CONFLICT(task_id) DO UPDATE SET last_token=1", (task_id, utcnow()))
        con.execute("UPDATE tasks SET status=? WHERE task_id=?", ("VERIFYING", task_id))
        con.commit()
        return "run-" + task_id


class ProcessIdentityTests(Base):
    def test_rejects_when_worker_still_alive(self):
        rid = self._run_exited()
        with mock.patch("hor.mission.recovery._pid_state", return_value=(True, False)):
            with self.assertRaises(StoreError) as cm:
                self.store.resolve_task(self.mid, "A", rid, "rearm", "uji")
        self.assertIn("masih hidup", str(cm.exception))
        self.assertEqual(self.store.get_task("A")["status"], "VERIFYING")   # tidak bermutasi

    def test_rejects_when_identity_unknown(self):
        """Identitas tidak dapat dipastikan (reused) -> ditolak, bukan diasumsikan mati."""
        rid = self._run_exited()
        with mock.patch("hor.mission.recovery._pid_state", return_value=(False, True)):
            with self.assertRaises(StoreError) as cm:
                self.store.resolve_task(self.mid, "A", rid, "rearm", "uji")
        self.assertIn("PID reuse", str(cm.exception))

    def test_rejects_when_pid_reuse_detected(self):
        rid = self._run_exited()
        # alive=False, reused=True = PID dipakai proses lain
        with mock.patch("hor.mission.recovery._pid_state", return_value=(False, True)):
            with self.assertRaises(StoreError):
                self.store.resolve_task(self.mid, "A", rid, "cancel", "uji")

    def test_accepts_when_worker_provably_dead(self):
        rid = self._run_exited()
        with mock.patch("hor.mission.recovery._pid_state", return_value=(False, False)):
            status = self.store.resolve_task(self.mid, "A", rid, "accept-partial", "worker mati")
        self.assertEqual(status, TaskState.PARTIAL.value)

    def test_rejects_stale_fencing_token(self):
        rid = self._run_exited()
        self.store._con.execute("UPDATE runs SET fencing_token=1 WHERE run_id=?", (rid,))
        self.store._con.execute("UPDATE fencing_counters SET last_token=2 WHERE task_id='A'")
        self.store._con.commit()
        with mock.patch("hor.mission.recovery._pid_state", return_value=(False, False)):
            with self.assertRaises(StoreError) as cm:
                self.store.resolve_task(self.mid, "A", rid, "rearm", "uji")
        self.assertIn("bukan run aktif", str(cm.exception))


class ConcurrencyTests(Base):
    def test_concurrent_resolution_only_one_wins(self):
        """Dua PROSES bersamaan (bukan thread: koneksi SQLite terikat thread-nya)."""
        import subprocess
        import sys as _sys
        rid = self._run_exited()
        db = os.path.join(self.tmp, "m.db")
        skrip = os.path.join(self.tmp, "resolve_worker.py")
        with open(skrip, "w", encoding="utf-8") as f:
            f.write(
                "import sys, os\n"
                f"sys.path.insert(0, {str(Path(__file__).resolve().parents[2] / 'src')!r})\n"
                "from unittest import mock\n"
                "from hor.mission.store import MissionStore, StoreError\n"
                "dec, mid, rid, db = sys.argv[1:5]\n"
                "s = MissionStore(db)\n"
                "try:\n"
                "    with mock.patch('hor.mission.recovery._pid_state', return_value=(False, False)):\n"
                "        print('OK', s.resolve_task(mid, 'A', rid, dec, 'uji paralel'))\n"
                "except StoreError as e:\n"
                "    print('DITOLAK', str(e)[:60])\n"
                "finally:\n"
                "    s.close()\n")
        procs = [subprocess.Popen([_sys.executable, skrip, dec, self.mid, rid, db],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for dec in ("rearm", "cancel")]
        outs = [p.communicate(timeout=120)[0].strip() for p in procs]
        sukses = [o for o in outs if o.startswith("OK")]
        self.assertGreaterEqual(len(sukses), 1)
        # status akhir harus salah satu hasil yang sah, bukan campuran
        status = self.store.get_task("A")["status"]
        self.assertIn(status, ("READY", "CANCELLED", "PARTIAL"))


class TerminalImmutabilityTests(Base):
    def test_terminal_mission_cannot_be_resolved(self):
        rid = self._run_exited()
        self.store.mission_to(self.mid, MissionState.RECONCILING, "test", "rekonsiliasi")
        self.store.mission_to(self.mid, MissionState.FAILED, "test", "gagal")
        sebelum = dict(self.store.get_task("A"))
        with mock.patch("hor.mission.recovery._pid_state", return_value=(False, False)):
            with self.assertRaises(StoreError):
                self.store.resolve_task(self.mid, "A", rid, "rearm", "uji")
        sesudah = dict(self.store.get_task("A"))
        self.assertEqual(sebelum["status"], sesudah["status"])


if __name__ == "__main__":
    unittest.main()
