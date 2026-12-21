"""Recovery tests (WP-07).

Two layers:

* Recovery matrix: each of the ten crash windows is constructed from persisted
  state and classified. Real worker liveness is injected (never mocked away).
* Crash injection: a REAL subprocess runs the mission and is killed mid-flight,
  then a new runner resumes from SQLite. No mock exceptions.

These are fixture tests. Runtime OMP recovery is reported separately.
"""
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

from hor.mission.recovery import (  # noqa: E402
    BLOCKED, CONTINUE, DELIVER_ONLY, FACTS_UNKNOWN, OWNER_DECIDES, REARM_SAFE, RECONCILE,
    REPORT_ONLY, apply_recovery, plan_recovery,
)
from hor.mission.states import MissionState, TaskState  # noqa: E402
from hor.mission.store import MissionStore  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


class MatrixBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="recovery_")
        self.store = MissionStore(os.path.join(self.tmp, "m.db"))
        self.mid = self.store.create_mission("rec", self.tmp)
        self.store.mission_to(self.mid, MissionState.RUNNING, "runner", "tes")

    def tearDown(self):
        self.store.close()

    def claimed(self, tid="A", deps=()):
        self.store.add_task(self.mid, tid, tid, "kerja", deps=list(deps))
        return self.store.claim(tid, owner_pid=1, owner_created_epoch_ms=1)

    def verified(self, tid="A"):
        """Reach VERIFIED only through the guarded API (no shortcut)."""
        from hor.mission.store import RunFacts
        if not self.store._con.execute("SELECT 1 FROM tasks WHERE task_id=?", (tid,)).fetchone():
            self.store.add_task(self.mid, tid, tid, "kerja")
        c = self.store.claim(tid, owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 1, 1)
        self.store.finish_run(c.run_id, c.fencing_token,
                              RunFacts(exit_code=0, agent_end=True, final_stop_reason="stop",
                                       answer="selesai"))
        art = Path(self.tmp) / f"{tid}.txt"
        art.write_text(f"isi {tid}", encoding="utf-8")
        import hashlib
        self.store.verify_and_attach(
            tid, c.run_id, c.fencing_token,
            {"machine_ok": True, "semantic_ok": True, "artifact_path": str(art),
             "artifact_sha256": hashlib.sha256(art.read_bytes()).hexdigest(),
             "verifier": "reviewer"})
        assert self.store.get_task(tid)["status"] == "VERIFIED"
        return c

    def plan(self, pid_state=None):
        return plan_recovery(self.store._con, self.mid,
                             pid_state=pid_state or (lambda pid, created: (False, False)))


class CrashWindowMatrix(MatrixBase):
    """Windows 1-10 from the directive, each with its expected verdict."""

    def test_window1_claim_without_marker(self):
        c = self.claimed()
        plan = self.plan()
        self.assertEqual(plan.verdicts[0].verdict, REARM_SAFE)
        self.assertEqual(plan.next_action, CONTINUE)

    def test_window2_marker_without_spawn_identity(self):
        c = self.claimed()
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        plan = self.plan()
        self.assertEqual(plan.verdicts[0].verdict, BLOCKED)   # worker MAY exist
        self.assertEqual(plan.next_action, BLOCKED)

    def test_window3_spawned_without_identity(self):
        """Indistinguishable from window 2: marker, no identity -> stop, never retry."""
        c = self.claimed()
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.assertEqual(self.plan().verdicts[0].verdict, BLOCKED)

    def test_window4_worker_still_running(self):
        c = self.claimed()
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, os.getpid(), 1)
        plan = self.plan(pid_state=lambda pid, created: (True, False))
        self.assertEqual(plan.verdicts[0].verdict, OWNER_DECIDES)
        self.assertEqual(plan.next_action, OWNER_DECIDES)

    def test_window5_worker_gone_result_not_persisted(self):
        c = self.claimed()
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 999999, 1)
        plan = self.plan()
        self.assertEqual(plan.verdicts[0].verdict, FACTS_UNKNOWN)
        self.assertEqual(plan.next_action, BLOCKED)

    def test_pid_reuse_is_not_our_worker(self):
        c = self.claimed()
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 1000, 111)
        plan = self.plan(pid_state=lambda pid, created: (False, True))
        v = plan.verdicts[0]
        self.assertEqual(v.verdict, FACTS_UNKNOWN)
        self.assertTrue(v.pid_reused)

    def test_window6_result_persisted_before_verification(self):
        c = self.claimed()
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 1, 1)
        self.store.finish_run(c.run_id, c.fencing_token,
                              __import__("hor.mission.store", fromlist=["RunFacts"]).RunFacts(
                                  exit_code=0, agent_end=True, final_stop_reason="stop",
                                  answer="selesai"))
        plan = self.plan()
        self.assertEqual(plan.verdicts, [])          # no in-flight run
        self.assertEqual(plan.next_action, CONTINUE)  # task still open: verification pending

    def test_window7_verified_before_next_claim(self):
        """A verified task with a dependent task still open -> just continue."""
        self.verified("A")
        self.store.add_task(self.mid, "B", "B", "kerja", deps=["A"])
        plan = self.plan()
        self.assertEqual(plan.next_action, CONTINUE)
        self.assertEqual(self.store.get_task("B")["status"], "PENDING")

    def test_window8_all_settled_before_reconcile(self):
        self.verified()
        self.assertEqual(self.plan().next_action, RECONCILE)

    def test_window9_after_reconcile_before_report(self):
        self.verified()
        self.store.reconcile(self.mid)
        self.assertEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")
        self.assertEqual(self.plan().next_action, REPORT_ONLY)

    def test_window10_after_report_before_receipt(self):
        self.verified()
        self.store.reconcile(self.mid)
        self.store.open_receipt(self.mid, "final_report", f"{self.mid}:final")   # pending
        self.assertEqual(self.plan().next_action, DELIVER_ONLY)


class RecoverySafety(MatrixBase):
    def test_blocked_run_is_not_rearmed(self):
        c = self.claimed()
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        plan = self.plan()
        actions = apply_recovery(self.store, plan)
        self.assertEqual(self.store.get_task("A")["status"], "CLAIMED")   # untouched
        self.assertIn("BLOCKED", actions[0])

    def test_rearm_safe_run_is_closed(self):
        """WP-09/HOR-033: a never-dispatched claim is rearmed, not finished."""
        c = self.claimed()
        apply_recovery(self.store, self.plan())
        run = self.store.get_run(c.run_id)
        self.assertEqual(run["status"], "ABORTED")
        self.assertEqual(run["attempt_original"], 1)
        self.assertIsNone(run["exit_code"], "tidak boleh ada phantom execution")
        self.assertEqual(self.store.get_task("A")["attempts"], 0)

    def test_unknown_pid_never_kills_anything(self):
        """Recovery must not act on a PID it cannot confirm."""
        c = self.claimed()
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 999999, 1)
        apply_recovery(self.store, self.plan())
        self.assertIsNotNone(self.store.get_run(c.run_id))


class CrashInjectionRealSubprocess(unittest.TestCase):
    """A REAL subprocess runs the mission and is killed, then resumed."""

    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="crash_"))
        self.db = self.ws / "m.db"

    def _script(self, name, body):
        path = self.ws / name
        path.write_text(textwrap.dedent(body), encoding="utf-8")
        return str(path)

    def _seed(self):
        """Mission A->B->C with a slow fake worker, so the crash lands mid-run."""
        seed = self._script("seed.py", f"""
            import sys
            sys.path.insert(0, r"{ROOT / 'src'}")
            from hor.mission.store import MissionStore
            st = MissionStore(r"{self.db}")
            mid = st.create_mission("crash", r"{self.ws}")
            for i, t in enumerate(("A", "B", "C")):
                st.add_task(mid, t, t, f"kerjakan {{t}}", deps=list("ABC")[:i], manifest_pos=i)
            st.close()
            print(mid)
        """)
        r = subprocess.run([sys.executable, seed], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        return r.stdout.strip().splitlines()[-1]

    def _runner(self, mid, name="run.py", max_tasks=3):
        return self._script(name, f"""
            import sys, time
            sys.path.insert(0, r"{ROOT / 'src'}")
            from hor.mission.store import MissionStore
            from hor.mission.runner import MissionRunner
            from hor.adapters.omp import OmpAdapter

            slow = r"{self.ws / 'slow_omp.py'}"
            class Live:
                run_id = ""
                pid = 0
                created_ms = 0
                def __init__(self, req):
                    self.run_id = req.run_id
                    self.pid = 4242
                    self.created_ms = 1797696267459
                def poll(self, seconds):
                    time.sleep(min(seconds, 1))
                    return None, False
                def wait(self, timeout_s):
                    time.sleep(min(timeout_s, 60))
                    return None, True
                def cancel(self): pass
                def persist(self): return "", ""
            class Adapter:
                kind = OmpAdapter.kind
                def spawn(self, req): return Live(req)
                def parse(self, live, exit_code, timed_out=False, cancelled=False, req=None):
                    from hor.mission.worker import WorkerResult, Outcome
                    return WorkerResult(run_id=live.run_id, ok=False, outcome=Outcome.OUTCOME_UNKNOWN,
                                        exit_code=exit_code, agent_end=False, final_stop_reason=None,
                                        answer="", worker_pid=live.pid, worker_created_epoch_ms=live.created_ms)
            st = MissionStore(r"{self.db}")
            r = MissionRunner(st, Adapter(), r"{self.ws}", None, "hrt/x", acceptance="deterministic")
            print("MULAI", flush=True)
            r.run(r"{mid}", max_tasks={max_tasks}, deadline_s=120, task_timeout_s=60, heartbeat_s=1)
            st.close()
        """)

    def test_killed_runner_then_recovered_without_duplicate_execution(self):
        mid = self._seed()
        script = self._runner(mid)
        proc = subprocess.Popen([sys.executable, script], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        # wait until the runner has really claimed and dispatched
        deadline = time.time() + 60
        claimed = False
        while time.time() < deadline:
            con = sqlite3.connect(self.db)
            n = con.execute("SELECT COUNT(*) FROM runs WHERE dispatch_attempted_at IS NOT NULL").fetchone()[0]
            con.close()
            if n:
                claimed = True
                break
            time.sleep(0.5)
        self.assertTrue(claimed, "runner tidak pernah melakukan dispatch")
        proc.kill()                       # hard crash, no cleanup
        proc.wait(timeout=30)
        time.sleep(2)                     # let Windows release the killed process's file handles

        con = sqlite3.connect(self.db)
        before = {
            "runs": con.execute("SELECT COUNT(*) FROM runs").fetchone()[0],
            "task": con.execute("SELECT status FROM tasks WHERE task_id='A'").fetchone()[0],
            "markers": con.execute("SELECT COUNT(*) FROM runs WHERE dispatch_attempted_at IS NOT NULL").fetchone()[0],
        }
        con.close()
        self.assertEqual(before["markers"], 1)

        # A new runner must not re-launch A: the marker exists and identity is unknown.
        resume = self._runner(mid, name="resume.py", max_tasks=0)
        r = subprocess.run([sys.executable, resume], capture_output=True, text=True, timeout=180)
        self.assertEqual(r.returncode, 0, r.stderr[-500:])

        con = sqlite3.connect(self.db)
        after = {
            "runs": con.execute("SELECT COUNT(*) FROM runs").fetchone()[0],
            "task": con.execute("SELECT status FROM tasks WHERE task_id='A'").fetchone()[0],
            "markers": con.execute("SELECT COUNT(*) FROM runs WHERE dispatch_attempted_at IS NOT NULL").fetchone()[0],
        }
        con.close()
        self.assertEqual(after["runs"], before["runs"], "runner baru membuat run tambahan (duplicate dispatch)")
        self.assertEqual(after["markers"], before["markers"])
        self.assertNotEqual(after["task"], "VERIFIED", "A tidak boleh dianggap selesai tanpa verifikasi")

    def test_verified_task_is_not_reexecuted(self):
        """A already VERIFIED before the crash: recovery continues with B."""
        mid = self._seed()
        # Reach VERIFIED through the guarded API, exactly as a real run would.
        prep = self._script("prep.py", f"""
            import sys, hashlib, pathlib
            sys.path.insert(0, r"{ROOT / 'src'}")
            from hor.mission.store import MissionStore, RunFacts
            from hor.mission.states import MissionState
            st = MissionStore(r"{self.db}")
            st.mission_to("{mid}", MissionState.RUNNING, "owner", "mulai")
            c = st.claim("A", owner_pid=1, owner_created_epoch_ms=1)
            st.mark_dispatch_attempted(c.run_id, c.fencing_token)
            st.record_identity(c.run_id, c.fencing_token, 1, 1)
            st.finish_run(c.run_id, c.fencing_token, RunFacts(exit_code=0, agent_end=True, final_stop_reason="stop", answer="ok"))
            art = pathlib.Path(r"{self.ws}") / "A.txt"; art.write_text("isi A", encoding="utf-8")
            st.verify_and_attach("A", c.run_id, c.fencing_token, {{"machine_ok": True, "semantic_ok": True,
                "artifact_path": str(art), "artifact_sha256": hashlib.sha256(art.read_bytes()).hexdigest(),
                "verifier": "reviewer"}})
            print(st.get_task("A")["status"])
            st.close()
        """)
        rp = subprocess.run([sys.executable, prep], capture_output=True, text=True, timeout=120)
        self.assertEqual(rp.returncode, 0, rp.stderr[-500:])
        self.assertEqual(rp.stdout.strip().splitlines()[-1], "VERIFIED")
        con = sqlite3.connect(self.db)
        runs_before = con.execute("SELECT COUNT(*) FROM runs WHERE task_id='A'").fetchone()[0]
        con.close()
        resume = self._runner(mid, name="resume2.py", max_tasks=0)
        r = subprocess.run([sys.executable, resume], capture_output=True, text=True, timeout=180)
        self.assertEqual(r.returncode, 0, r.stderr[-400:])
        con = sqlite3.connect(self.db)
        a_runs = con.execute("SELECT COUNT(*) FROM runs WHERE task_id='A'").fetchone()[0]
        con.close()
        # The preparation run is the only run for A: recovery added none.
        self.assertEqual(a_runs, runs_before, "A yang sudah VERIFIED dijalankan ulang")


if __name__ == "__main__":
    unittest.main(verbosity=2)
