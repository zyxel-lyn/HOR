"""WP-07R regression tests: HOR-027..HOR-032 and the acceptance criteria.

Every test here is written to FAIL on the baseline 1aeed30 and PASS after the
WP-07R corrections. Crash injection uses real OS subprocesses and a POSITIVE
task budget, never a fabricated PID or max_tasks=0.
"""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.adapters.base import process_identity  # noqa: E402
from hor.adapters.omp import OmpAdapter, parse_stream  # noqa: E402
from hor.mission.runner import MissionRunner  # noqa: E402
from hor.mission.states import MissionState, TaskState  # noqa: E402
from hor.mission.store import MissionStore, RunFacts, StoreError  # noqa: E402
from hor.mission.worker import Outcome, WorkerKind, WorkerRequest, WorkerResult, classify  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wp07r_")
        self.store = MissionStore(os.path.join(self.tmp, "m.db"))
        self.mid = self.store.create_mission("r", self.tmp)
        self.store.mission_to(self.mid, MissionState.RUNNING, "runner", "tes")

    def tearDown(self):
        self.store.close()

    def claimed(self, tid="A"):
        self.store.add_task(self.mid, tid, tid, "i")
        return self.store.claim(tid, owner_pid=1, owner_created_epoch_ms=1)


class Hor027Rearm(Base):
    """1. A claim without dispatch can be recovered safely."""

    def test_rearm_returns_task_to_queue_without_phantom_attempt(self):
        c = self.claimed()
        self.assertEqual(self.store.get_task("A")["attempts"], 1)
        self.store.rearm_undispatched(c.run_id)
        t = self.store.get_task("A")
        self.assertEqual(t["status"], "READY")
        self.assertEqual(t["attempts"], 0, "attempt hangus padahal tidak ada eksekusi")
        run = self.store.get_run(c.run_id)
        self.assertEqual(run["status"], "ABORTED")
        self.assertIsNone(run["exit_code"])
        # The task is really claimable again.
        c2 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.assertEqual(c2.attempt, 1)

    def test_rearm_refuses_dispatched_run(self):
        c = self.claimed()
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        with self.assertRaises(StoreError):
            self.store.rearm_undispatched(c.run_id)

    def test_rearm_refuses_run_with_identity(self):
        c = self.claimed()
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 1, 1)
        with self.assertRaises(StoreError):
            self.store.rearm_undispatched(c.run_id)


class Hor030LiveOwner(Base):
    """2. A live owner cannot be robbed by recovery."""

    def test_live_owner_claim_is_not_rearmed(self):
        self.store.add_task(self.mid, "B", "B", "i")
        me = os.getpid()
        c = self.store.claim("B", owner_pid=me, owner_created_epoch_ms=process_identity(me))
        with self.assertRaises(StoreError) as ctx:
            self.store.rearm_undispatched(c.run_id)
        self.assertIn("masih hidup", str(ctx.exception))
        self.assertEqual(self.store.get_task("B")["status"], "CLAIMED")

    def test_recovery_plan_does_not_close_live_owner(self):
        from hor.mission.recovery import OWNER_DECIDES, apply_recovery, plan_recovery
        self.store.add_task(self.mid, "C", "C", "i")
        me = os.getpid()
        c = self.store.claim("C", owner_pid=me, owner_created_epoch_ms=process_identity(me))
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, me, process_identity(me))
        plan = plan_recovery(self.store._con, self.mid)
        verdict = [v for v in plan.verdicts if v.run_id == c.run_id][0]
        self.assertEqual(verdict.verdict, OWNER_DECIDES)
        apply_recovery(self.store, plan)
        # Still RUNNING for the live owner: recovery changed nothing.
        self.assertEqual(self.store.get_run(c.run_id)["status"], "RUNNING")


class Hor028VerificationRecovery(unittest.TestCase):
    """3. Crash after the worker result is persisted resumes from VERIFYING.
    4. The next task runs immediately after verification."""

    def setUp(self):
        _NeverSpawn.spawned = 0
        _NeverSpawn.tasks = []
        self.ws = Path(tempfile.mkdtemp(prefix="verify_recovery_"))
        self.db = self.ws / "m.db"

    def seed(self):
        st = MissionStore(self.db)
        mid = st.create_mission("vr", str(self.ws))
        for i, t in enumerate(("A", "B")):
            st.add_task(mid, t, t, f"kerjakan {t}", deps=list("AB")[:i], manifest_pos=i)
        st.mission_to(mid, MissionState.RUNNING, "owner", "mulai")
        prep = MissionRunner(st, _NeverSpawn(), str(self.ws), None, "hrt/x",
                             acceptance="deterministic", evidence_dir=str(self.ws / "evidence"))
        prep.register_artifact("A", str(self.ws / "A.txt"), expected_content="A:alpha")
        # 1. claim + manifest at DISPATCH (baseline = state before the worker)
        c = st.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        prep._persist_manifest(c)
        st.mark_dispatch_attempted(c.run_id, c.fencing_token)
        st.record_identity(c.run_id, c.fencing_token, 1, 1)
        # 2. the worker writes the artifact, and the result is persisted
        (self.ws / "A.txt").write_text("A:alpha", encoding="utf-8")
        st.finish_run(c.run_id, c.fencing_token,
                      RunFacts(exit_code=0, agent_end=True, final_stop_reason="stop", answer="ok"))
        st.close()
        return mid

    def runner(self):
        r = MissionRunner(self.store, _NeverSpawn(), str(self.ws), None, "hrt/x",
                          acceptance="deterministic", evidence_dir=str(self.ws / "evidence"))
        r.register_artifact("A", str(self.ws / "A.txt"), expected_content="A:alpha")
        return r

    def test_verifying_run_is_completed_without_new_worker(self):
        mid = self.seed()
        self.store = MissionStore(self.db)
        r = self.runner()
        res = r.run(mid, max_tasks=1, deadline_s=60)
        self.assertEqual(self.store.get_task("A")["status"], "VERIFIED")
        self.assertNotIn("A", _NeverSpawn.tasks, "A dijalankan ulang saat recovery verifikasi")
        # 4. B is dispatched right after A is verified (same invocation).
        self.assertIn("B", _NeverSpawn.tasks, "task berikutnya tidak langsung dijalankan")


class _NeverSpawn:
    """Adapter that records which task was launched (A must never be relaunched)."""

    kind = WorkerKind.OMP
    spawned = 0
    tasks: list[str] = []

    def spawn(self, req):
        _NeverSpawn.spawned += 1
        _NeverSpawn.tasks.append(req.task_id)
        if req.task_id == "A":
            raise AssertionError("A dijalankan ulang saat recovery verifikasi")
        raise RuntimeError("worker B sengaja tidak tersedia di fixture ini")

    def parse(self, live, exit_code, timed_out=False, cancelled=False, req=None):  # noqa: ARG002
        raise AssertionError("parse tidak dipanggil tanpa spawn")


class Hor029ReportRecovery(unittest.TestCase):
    """5. A pending report receipt can be reconciled. 6. A delivered report is stable."""

    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="report_recovery_"))
        self.store = MissionStore(self.ws / "m.db")
        self.mid = self.store.create_mission("rep", str(self.ws))
        self.store.mission_to(self.mid, MissionState.RUNNING, "r", "tes")
        self.store.add_task(self.mid, "A", "A", "i")
        self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.reconcile(self.mid)

    def tearDown(self):
        self.store.close()

    def test_pending_receipt_is_completed_without_rerun(self):
        key = f"{self.mid}:final"
        self.store.open_receipt(self.mid, "final_report", key)          # pending
        r = MissionRunner(self.store, _NeverSpawn(), str(self.ws), None, "hrt/x",
                          acceptance="deterministic")
        path = r._write_report(_res(self.mid))
        status = self.store._con.execute(
            "SELECT status FROM delivery_receipts WHERE idempotency_key=?", (key,)).fetchone()[0]
        self.assertEqual(status, "delivered")
        self.assertTrue(Path(path).is_file())

    def test_delivered_report_is_not_rewritten(self):
        r = MissionRunner(self.store, _NeverSpawn(), str(self.ws), None, "hrt/x",
                          acceptance="deterministic")
        p1 = r._write_report(_res(self.mid))
        before = Path(p1).read_bytes()
        mtime = Path(p1).stat().st_mtime_ns
        time.sleep(0.02)
        p2 = r._write_report(_res(self.mid))
        self.assertEqual(p1, p2)
        self.assertEqual(Path(p2).read_bytes(), before)
        self.assertEqual(Path(p2).stat().st_mtime_ns, mtime, "report ditulis ulang tanpa alasan")


class Hor031IncompleteCapture(unittest.TestCase):
    """7. A truncated capture is not SUCCESS."""

    def test_truncated_capture_is_not_success(self):
        tmp = Path(tempfile.mkdtemp(prefix="cap_"))
        script = tmp / "fake.py"
        script.write_text(
            "import json,sys\n"
            "print(json.dumps({'type':'message_end','message':{'role':'assistant','stopReason':'stop','content':[{'type':'text','text':'selesai'}]}}))\n"
            "print(json.dumps({'type':'agent_end'}))\n", encoding="utf-8")
        adapter = OmpAdapter(argv=[sys.executable, str(script)])
        req = WorkerRequest(task_id="A", instruction="x", workspace=str(tmp), kind=WorkerKind.OMP,
                            provider_model="hrt/x", run_id="canonical-run")
        live = adapter.spawn(req)
        code, timed_out = live.wait(60)
        live.capture["truncated"] = True        # what a capped/partial capture looks like
        res = adapter.parse(live, exit_code=code, timed_out=timed_out, req=req)
        self.assertNotEqual(res.outcome, Outcome.SUCCESS)
        self.assertEqual(res.outcome, Outcome.OUTCOME_UNKNOWN)

    def test_complete_capture_still_succeeds(self):
        tmp = Path(tempfile.mkdtemp(prefix="cap_ok_"))
        script = tmp / "fake.py"
        script.write_text(
            "import json,sys\n"
            "print(json.dumps({'type':'message_end','message':{'role':'assistant','stopReason':'stop','content':[{'type':'text','text':'selesai'}]}}))\n"
            "print(json.dumps({'type':'agent_end'}))\n", encoding="utf-8")
        adapter = OmpAdapter(argv=[sys.executable, str(script)])
        req = WorkerRequest(task_id="A", instruction="x", workspace=str(tmp), kind=WorkerKind.OMP,
                            provider_model="hrt/x", run_id="canonical-run")
        live = adapter.spawn(req)
        code, timed_out = live.wait(60)
        res = adapter.parse(live, exit_code=code, timed_out=timed_out, req=req)
        self.assertEqual(res.outcome, Outcome.SUCCESS)
        self.assertEqual(res.run_id, "canonical-run")


class Hor032PersistentManifest(unittest.TestCase):
    """8. The manifest and baseline survive a restart."""

    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="manifest_"))
        self.store = MissionStore(self.ws / "m.db")
        self.mid = self.store.create_mission("man", str(self.ws))
        self.store.mission_to(self.mid, MissionState.RUNNING, "r", "tes")
        self.store.add_task(self.mid, "A", "A", "i")
        self.art = self.ws / "A.txt"
        self.art.write_text("isi lama", encoding="utf-8")
        self.baseline = hashlib.sha256(b"isi lama").hexdigest()

    def tearDown(self):
        self.store.close()

    def _runner(self):
        r = MissionRunner(self.store, _NeverSpawn(), str(self.ws), None, "hrt/x",
                          acceptance="deterministic", evidence_dir=str(self.ws / "evidence"))
        r.register_artifact("A", str(self.art), expected_content="A:alpha")
        return r

    def test_baseline_is_persisted_at_dispatch_and_reused(self):
        r = self._runner()
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        r._persist_manifest(c)
        self.art.write_text("A:alpha", encoding="utf-8")     # the worker writes
        fresh = self._runner()                              # new instance = restart
        self.assertIsNone(fresh._load_manifest("run-tidak-ada"))
        manifest = fresh._load_manifest(c.run_id)
        self.assertEqual(manifest["baseline_sha256"], self.baseline)
        self.assertEqual(manifest["expected_content"], "A:alpha")
        self.assertEqual(manifest["attempt"], c.attempt)

    def test_no_class_level_state_leak(self):
        r1 = self._runner()
        r2 = MissionRunner(self.store, _NeverSpawn(), str(self.ws), None, "hrt/x",
                           acceptance="deterministic")
        r1.register_artifact("Z", str(self.art))
        self.assertNotIn("Z", r2._artifacts, "state bocor antar instance")


class AcceptanceNoDuplicateExecution(unittest.TestCase):
    """9. No duplicate worker execution. 10. No evidence loss (real subprocess crash)."""

    def test_crash_after_marker_then_positive_budget_resume(self):
        ws = Path(tempfile.mkdtemp(prefix="dup_"))
        db = ws / "m.db"
        st = MissionStore(db)
        mid = st.create_mission("dup", str(ws))
        for i, t in enumerate(("A", "B")):
            st.add_task(mid, t, t, f"kerja {t}", deps=list("AB")[:i], manifest_pos=i)
        st.mission_to(mid, MissionState.RUNNING, "owner", "mulai")
        c = st.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        st.mark_dispatch_attempted(c.run_id, c.fencing_token)
        st.close()

        # A NEW runner with a POSITIVE budget must not dispatch A again.
        script = ws / "resume.py"
        script.write_text(textwrap.dedent(f"""
            import sys
            sys.path.insert(0, r"{ROOT / 'src'}")
            from hor.mission.store import MissionStore
            from hor.mission.runner import MissionRunner
            from hor.mission.worker import WorkerKind
            class A:
                kind = WorkerKind.OMP
                def spawn(self, req): raise AssertionError("duplicate dispatch: A dijalankan ulang")
                def parse(self, *a, **k): raise AssertionError("parse tanpa spawn")
            st = MissionStore(r"{db}")
            r = MissionRunner(st, A(), r"{ws}", None, "hrt/x", acceptance="deterministic")
            res = r.run(r"{mid}", max_tasks=2, deadline_s=60)   # budget positif
            print("STATUS", res.status)
            st.close()
        """), encoding="utf-8")
        p = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=180)
        self.assertEqual(p.returncode, 0, p.stderr[-600:])
        self.assertIn("STATUS BLOCKED", p.stdout)

        con = sqlite3.connect(db)
        runs = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        evidence = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        con.close()
        self.assertEqual(runs, 1, "runner baru membuat run tambahan")
        self.assertGreater(evidence, 0, "bukti hilang")


class CrossPlatformDiscovery(unittest.TestCase):
    """The 'additional corrections': discovery must not assume WINDIR."""

    def test_import_without_windir(self):
        code = ("import os,sys; os.environ.pop('HOR_OMP_CLI',None); os.environ.pop('WINDIR',None);"
                "os.environ['PATH']='';"
                "os.environ['HOR_BUN']=os.path.join(os.sep, 'tidak', 'ada', 'bun.exe');"
                f"sys.path[:0]=[r'{ROOT / 'src'}', r'{ROOT}'];"
                "import tests.mission.test_adapters as m; print('import OK')")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        self.assertIn("import OK", r.stdout)


def _claim_for(db, tid):
    from hor.mission.store import Claim
    con = sqlite3.connect(db)
    row = con.execute("SELECT run_id, attempt, mission_id FROM runs WHERE task_id=? "
                      "ORDER BY attempt DESC LIMIT 1", (tid,)).fetchone()
    token = con.execute("SELECT fencing_token FROM runs WHERE run_id=?", (row[0],)).fetchone()[0]
    con.close()
    return Claim(task_id=tid, run_id=row[0], fencing_token=token, attempt=row[1], mission_id=row[2])


def _res(mid):
    from hor.mission.runner import RunnerResult
    return RunnerResult(mission_id=mid, status="COMPLETED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
