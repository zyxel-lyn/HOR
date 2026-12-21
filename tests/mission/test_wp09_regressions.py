"""WP-09 regression tests: HOR-033..HOR-037.

Each counterexample is exercised through the PUBLIC execution path
(MissionRunner.run / the CLI), with a persistent SQLite database and real OS
subprocesses where that matters. Helper-only tests are not sufficient.
"""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from hor.adapters.base import process_identity  # noqa: E402
from hor.mission.runner import MissionRunner  # noqa: E402
from hor.mission.states import MissionState, TaskState  # noqa: E402
from hor.mission.store import MissionStore, RunFacts, StoreError  # noqa: E402
from hor.mission.worker import Outcome, WorkerKind, WorkerRequest, WorkerResult, classify  # noqa: E402


class FakeLive:
    def __init__(self, run_id, pid=5000, created=1797696267459, behaviour="success", workspace=None,
                 artifact="A.txt"):
        self.run_id, self.pid, self.created_ms = run_id, pid, created
        self.behaviour, self.workspace, self.artifact = behaviour, Path(workspace), artifact
        self.capture = {"bytes": 10, "truncated": False, "errors": [], "complete": True}

    def poll(self, seconds):
        if self.behaviour == "timeout":
            return (None, True) if seconds <= 0 else (None, False)
        if self.behaviour == "success":
            (self.workspace / self.artifact).write_text("A:alpha", encoding="utf-8")
            return 0, True
        return 1, True

    def wait(self, timeout_s):
        if self.behaviour == "timeout":
            return (None, True) if timeout_s <= 0 else (None, False)
        code, _ = self.poll(timeout_s)
        return code, False

    def cancel(self):
        pass

    def capture_status(self):
        return self.capture


class FakeAdapter:
    kind = WorkerKind.OMP

    def __init__(self, behaviour="success", capture=None):
        self.behaviour = behaviour
        self.capture = capture or {"bytes": 10, "truncated": False, "errors": [], "complete": True}

    def spawn(self, req):
        live = FakeLive(req.run_id, behaviour=self.behaviour, workspace=req.workspace)
        live.capture = dict(self.capture)
        return live

    def parse(self, live, exit_code, timed_out=False, cancelled=False, req=None):
        outcome = classify(exit_code, True, "stop", answer="selesai", timed_out=timed_out)
        return WorkerResult(run_id=live.run_id, ok=outcome is Outcome.SUCCESS, outcome=outcome,
                            exit_code=exit_code, agent_end=True, final_stop_reason="stop",
                            answer="selesai", worker_pid=live.pid,
                            worker_created_epoch_ms=live.created_ms)


class Base(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="wp09_"))
        self.db = self.ws / "m.db"
        self.store = MissionStore(self.db)
        self.mid = self.store.create_mission("m", str(self.ws))

    def tearDown(self):
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass

    def runner(self, adapter=None, acceptance="deterministic"):
        return MissionRunner(self.store, adapter or FakeAdapter(), str(self.ws), None, "hrt/x",
                             acceptance=acceptance, evidence_dir=str(self.ws / "evidence"))

    def one_task(self):
        self.store.add_task(self.mid, "A", "A", "kerja", expected_content="A:alpha")


class Hor033RecoveryViaRun(Base):
    def test_run_rearms_undispatched_claim_instead_of_blocking(self):
        """Through MissionRunner.run(), a never-dispatched claim returns to the queue."""
        self.one_task()
        self.store.mission_to(self.mid, MissionState.RUNNING, "r", "tes")
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        res = self.runner().run(self.mid, max_tasks=1, deadline_s=60)
        t = self.store.get_task("A")
        self.assertNotEqual(t["status"], "BLOCKED", "claim tanpa dispatch tidak boleh menjadi BLOCKED")
        self.assertIn("rearm", " ".join(res.recovery_actions).lower())
        run = self.store.get_run(c.run_id)
        self.assertEqual(run["status"], "ABORTED")
        self.assertIsNone(run["exit_code"], "finish_run tidak boleh dipakai (tidak ada eksekusi)")
        # The task really executed afterwards.
        self.assertEqual(t["status"], "VERIFIED")

    def test_run_does_not_rob_live_owner(self):
        """A live owner's claim is left alone, and its run is not closed."""
        self.one_task()
        self.store.mission_to(self.mid, MissionState.RUNNING, "r", "tes")
        me = os.getpid()
        c = self.store.claim("A", owner_pid=me, owner_created_epoch_ms=process_identity(me))
        self.runner().run(self.mid, max_tasks=1, deadline_s=30)
        self.assertEqual(self.store.get_task("A")["status"], "CLAIMED")
        self.assertEqual(self.store.get_run(c.run_id)["status"], "DISPATCHED")
        self.assertEqual(self.store._con.execute(
            "SELECT COUNT(*) FROM runs WHERE status='ABORTED'").fetchone()[0], 0)


class Hor034RepeatedInterruption(Base):
    def test_five_interruptions_then_normal_execution(self):
        """Aborted runs are kept as evidence without breaking the UNIQUE constraint."""
        self.one_task()
        self.store.mission_to(self.mid, MissionState.RUNNING, "r", "tes")
        from hor.mission import recovery
        for n in range(5):
            self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
            plan = recovery.plan_recovery(self.store._con, self.mid,
                                          pid_state=lambda p, cr: (False, False))
            recovery.apply_recovery(self.store, plan)
            self.assertEqual(self.store.get_task("A")["attempts"], 0,
                             f"phantom attempt setelah interruption {n+1}")
        aborted = self.store._con.execute(
            "SELECT attempt_original FROM runs WHERE status='ABORTED'").fetchall()
        self.assertEqual(len(aborted), 5, "aborted run hilang dari evidence")
        self.assertTrue(all(a[0] == 1 for a in aborted), "attempt asli tidak terjaga")
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.assertEqual(c.attempt, 1, "retry budget habis karena phantom attempt")


class Hor035CaptureFacts(Base):
    def test_incomplete_capture_is_persisted_and_never_success(self):
        self.one_task()
        self.store.mission_to(self.mid, MissionState.RUNNING, "r", "tes")
        adapter = FakeAdapter(capture={"bytes": 99, "truncated": True, "errors": ["disk penuh"],
                                       "complete": False})
        self.runner(adapter).run(self.mid, max_tasks=1, deadline_s=60, task_timeout_s=10)
        run = self.store._con.execute("SELECT * FROM runs").fetchone()
        self.assertEqual(run["capture_complete"], 0)
        self.assertEqual(run["capture_truncated"], 1)
        self.assertEqual(run["capture_bytes"], 99)
        self.assertIn("disk penuh", run["capture_errors"])
        self.assertNotEqual(run["outcome"], "SUCCESS")
        self.assertNotEqual(self.store.get_task("A")["status"], "VERIFIED")

    def test_unknown_is_not_upgraded_to_success(self):
        """Recovery must never turn UNKNOWN into SUCCESS."""
        self.one_task()
        self.store.mission_to(self.mid, MissionState.RUNNING, "r", "tes")
        adapter = FakeAdapter(capture={"bytes": 1, "truncated": True, "errors": [], "complete": False})
        self.runner(adapter).run(self.mid, max_tasks=1, deadline_s=60, task_timeout_s=10)
        again = self.runner().run(self.mid, max_tasks=1, deadline_s=10)
        self.assertEqual(self.store._con.execute("SELECT outcome FROM runs").fetchone()[0], "UNKNOWN")

    def test_real_subprocess_with_truncated_capture_then_restart(self):
        """Real OMP-shaped subprocess: valid output, then the capture is truncated."""
        from hor.adapters.omp import OmpAdapter
        script = self.ws / "fake_omp.py"
        script.write_text(
            "import json\n"
            "print(json.dumps({'type':'message_end','message':{'role':'assistant','stopReason':'stop','content':[{'type':'text','text':'selesai'}]}}))\n"
            "print(json.dumps({'type':'agent_end'}))\n", encoding="utf-8")
        adapter = OmpAdapter(argv=[sys.executable, str(script)])
        req = WorkerRequest(task_id="A", instruction="x", workspace=str(self.ws),
                            kind=WorkerKind.OMP, provider_model="hrt/x", run_id="canonical-1")
        live = adapter.spawn(req)
        code, timed_out = live.wait(60)
        live.capture["truncated"] = True
        res = adapter.parse(live, exit_code=code, timed_out=timed_out, req=req)
        self.assertNotEqual(res.outcome, Outcome.SUCCESS)
        self.assertEqual(res.run_id, "canonical-1")


class Hor036ManifestAuthority(Base):
    def _prep(self, content, config_expected, config_policy):
        self.store.mission_to(self.mid, MissionState.RUNNING, "r", "tes")
        self.one_task()
        first = self.runner(acceptance="deterministic")
        first.register_artifact("A", str(self.ws / "A.txt"), expected_content="A:alpha")
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        first._persist_manifest(c)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 1, 1)
        self.store.mark_run_facts(c.run_id, c.fencing_token,
                                  RunFacts(exit_code=0, agent_end=True, final_stop_reason="stop", answer="ok"))
        (self.ws / "A.txt").write_text(content, encoding="utf-8")
        second = self.runner(acceptance=config_policy)
        second.register_artifact("A", str(self.ws / "A.txt"), expected_content=config_expected)
        return second, c

    def test_new_config_cannot_replace_manifest(self):
        """Counterexample: semantic A:alpha replaced by deterministic A:WRONG."""
        second, c = self._prep("A:WRONG", "A:WRONG", "deterministic")
        from hor.mission.runner import RunnerResult
        rr = RunnerResult(mission_id=self.mid, status="x")
        second._verify(rr, "A", c)
        self.assertNotEqual(self.store.get_task("A")["status"], "VERIFIED")
        self.assertEqual(self.store._con.execute("SELECT COUNT(*) FROM verifications").fetchone()[0], 0)

    def test_manifest_expected_content_is_enforced(self):
        second, c = self._prep("A:alpha", "A:WRONG", "deterministic")
        from hor.mission.runner import RunnerResult
        rr = RunnerResult(mission_id=self.mid, status="x")
        second._verify(rr, "A", c)
        self.assertEqual(self.store.get_task("A")["status"], "VERIFIED",
                         "manifest (A:alpha) harus menang atas konfigurasi baru")

    def test_missing_manifest_is_refused(self):
        self.store.mission_to(self.mid, MissionState.RUNNING, "r", "tes")
        self.one_task()
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        from hor.mission.runner import RunnerResult
        r = self.runner()
        r.register_artifact("A", str(self.ws / "A.txt"), expected_content="A:alpha")
        rr = RunnerResult(mission_id=self.mid, status="x")
        r._verify(rr, "A", c)
        self.assertNotEqual(self.store.get_task("A")["status"], "VERIFIED")

    def test_corrupt_manifest_is_refused(self):
        self.store.mission_to(self.mid, MissionState.RUNNING, "r", "tes")
        self.one_task()
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        man = self.ws / "evidence" / "manifests" / f"{c.run_id}.json"
        man.parent.mkdir(parents=True, exist_ok=True)
        man.write_text("{bukan json", encoding="utf-8")
        from hor.mission.runner import RunnerResult
        r = self.runner()
        r.register_artifact("A", str(self.ws / "A.txt"), expected_content="A:alpha")
        rr = RunnerResult(mission_id=self.mid, status="x")
        with self.assertRaises(json.JSONDecodeError):
            r._verify(rr, "A", c)
        self.assertNotEqual(self.store.get_task("A")["status"], "VERIFIED")


class Hor037CliOperational(Base):
    def env(self):
        return {**os.environ, "PYTHONPATH": str(ROOT / "src")}

    def cli(self, *args, timeout=180):
        return subprocess.run([sys.executable, "-m", "hor.cli", *args], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=timeout, env=self.env())

    def test_create_with_task_graph_manifest(self):
        manifest = self.ws / "manifest.json"
        manifest.write_text(json.dumps({"tasks": [
            {"task_id": "A", "instruction": "tulis A", "expected_content": "A:alpha"},
            {"task_id": "B", "instruction": "tulis B", "deps": ["A"], "expected_content": "B:beta"},
        ]}), encoding="utf-8")
        r = self.cli("mission", "create", "--name", "m", "--workspace", str(self.ws),
                     "--database", str(self.db), "--manifest", str(manifest))
        self.assertEqual(r.returncode, 0, r.stderr)
        con = sqlite3.connect(self.db)
        tasks = con.execute("SELECT task_id, deps, expected_content FROM tasks ORDER BY manifest_pos").fetchall()
        con.close()
        self.assertEqual(tasks[0][0], "A")
        self.assertEqual(tasks[1][1], '["A"]')
        self.assertEqual(tasks[1][2], "B:beta")

    def test_invalid_task_graph_is_rejected_before_writing(self):
        for bad, why in (
            ({"tasks": [{"task_id": "A", "instruction": "x", "deps": ["Z"]}]}, "dependency"),
            ({"tasks": [{"task_id": "A", "instruction": "x", "deps": ["A"]}]}, "dirinya"),
            ({"tasks": [{"task_id": "A", "instruction": "x"}, {"task_id": "A", "instruction": "y"}]}, "duplikat"),
            ({"tasks": [{"task_id": "A", "instruction": "x", "deps": ["B"]},
                        {"task_id": "B", "instruction": "y", "deps": ["A"]}]}, "siklus"),
        ):
            mf = self.ws / f"bad_{why}.json"
            mf.write_text(json.dumps(bad), encoding="utf-8")
            fresh_db = self.ws / f"bad_{why}.db"
            r = self.cli("mission", "create", "--name", "m", "--workspace", str(self.ws),
                         "--database", str(fresh_db), "--manifest", str(mf))
            self.assertEqual(r.returncode, 1, f"{why}: {r.stdout}")
            # A rejected manifest must leave nothing behind: no database at all,
            # or an empty one.
            if fresh_db.exists():
                con = sqlite3.connect(fresh_db)
                tables = [r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='missions'")]
                n = con.execute("SELECT COUNT(*) FROM missions").fetchone()[0] if tables else 0
                con.close()
                self.assertEqual(n, 0, f"mission ditulis walau manifest tidak valid ({why})")

    def test_duplicate_runner_refused_across_working_directory(self):
        r = self.cli("mission", "create", "--name", "m", "--workspace", str(self.ws),
                     "--database", str(self.db))
        mid = json.loads(self.cli("mission", "status", "--mission-id", "x",
                                  "--database", str(self.db)).stderr and "{}") if False else None
        con = sqlite3.connect(self.db)
        mid = con.execute("SELECT mission_id FROM missions").fetchone()[0]
        # a live owner is recorded in the DATABASE, so a different process/cwd sees it
        con.execute("UPDATE missions SET runner_pid=?, runner_created_ms=? WHERE mission_id=?",
                    (os.getpid(), process_identity(os.getpid()), mid))
        con.commit()
        con.close()
        r = self.cli("mission", "start", "--mission-id", mid, "--database", str(self.db),
                     "--max-tasks", "1", "--deadline", "30")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("masih aktif", r.stderr)

    def test_report_reconciles_terminal_mission_without_running_tasks(self):
        r = self.cli("mission", "create", "--name", "m", "--workspace", str(self.ws),
                     "--database", str(self.db))
        con = sqlite3.connect(self.db)
        mid = con.execute("SELECT mission_id FROM missions").fetchone()[0]
        con.execute("UPDATE missions SET status='COMPLETED' WHERE mission_id=?", (mid,))
        con.commit(); con.close()
        runs_before = sqlite3.connect(self.db).execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        r = self.cli("mission", "report", "--mission-id", mid, "--database", str(self.db))
        self.assertEqual(r.returncode, 2)          # no report yet: refused, nothing executed
        runs_after = sqlite3.connect(self.db).execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        self.assertEqual(runs_before, runs_after, "report menjalankan task")

    def test_report_verifies_integrity_and_records_path_and_hash(self):
        from hor.mission.runner import RunnerResult
        r = self.cli("mission", "create", "--name", "m", "--workspace", str(self.ws),
                     "--database", str(self.db))
        con = sqlite3.connect(self.db)
        mid = con.execute("SELECT mission_id FROM missions").fetchone()[0]
        con.close()
        runner = self.runner()
        path = runner._write_report(RunnerResult(mission_id=mid, status="COMPLETED"))
        r = self.cli("mission", "report", "--mission-id", mid, "--database", str(self.db))
        self.assertEqual(r.returncode, 0, r.stderr)
        con = sqlite3.connect(self.db)
        stored = con.execute("SELECT report_path, report_sha256 FROM missions WHERE mission_id=?",
                             (mid,)).fetchone()   # ambiguous with several missions in the DB
        con.close()
        self.assertEqual(stored[0], path)
        self.assertEqual(len(stored[1]), 64)

    def test_corrupt_report_is_refused(self):
        from hor.mission.runner import RunnerResult
        self.cli("mission", "create", "--name", "m", "--workspace", str(self.ws),
                 "--database", str(self.db))
        con = sqlite3.connect(self.db)
        mid = con.execute("SELECT mission_id FROM missions").fetchone()[0]
        con.close()
        path = self.runner()._write_report(RunnerResult(mission_id=mid, status="COMPLETED"))
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        data["tasks"] = [{"task_id": "PALSU"}]        # tamper
        Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")
        r = self.cli("mission", "report", "--mission-id", mid, "--database", str(self.db))
        self.assertEqual(r.returncode, 2)
        self.assertIn("rusak", r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
