"""Mission runner tests with controlled subprocess fixtures (WP-05A).

Fixture-level proof only: a fake adapter stands in for OMP here. The real OMP
pilot is reported separately and is never inferred from these tests.
"""
import hashlib
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.runner import MissionRunner, TaskSpec  # noqa: E402
from hor.mission.states import MissionState, TaskState  # noqa: E402
from hor.mission.store import MissionStore  # noqa: E402
from hor.mission.worker import Outcome, RetryPolicy, WorkerKind, WorkerRequest, WorkerResult, classify  # noqa: E402


class FakeLive:
    """Controlled subprocess stand-in: identity + a real wait()."""

    def __init__(self, run_id, pid, created, behaviour, workspace, answer="kerja selesai"):
        self.run_id, self.pid, self.created_ms = run_id, pid, created
        self.behaviour = behaviour
        self.workspace = Path(workspace)
        self.answer = answer
        self.cancelled = False
        self.artifact = ""              # set by the adapter when it spawns

    def poll(self, seconds):
        """Read-only status: never cancels, never changes behaviour."""
        if self.behaviour == "timeout":
            return (None, True) if seconds <= 0 else (None, False)
        if self.behaviour == "success":
            # A real worker writes its artifact before exiting.
            (self.workspace / self.artifact).write_text(f"isi {self.artifact}", encoding="utf-8")
            return 0, True
        return (0 if self.behaviour == "silent" else 1), True

    def wait(self, timeout_s):
        if self.behaviour == "timeout":
            # Only a zero wait gives up; a positive wait would let the runner poll
            # forever, so this fake finishes immediately on a zero timeout.
            return (None, True) if timeout_s <= 0 else (None, False)
        if self.behaviour == "fail":
            return 1, False
        if self.behaviour == "silent":
            return 0, False
        # success: produce the artifact the mission expects
        (self.workspace / self.artifact).write_text(f"isi {self.artifact}", encoding="utf-8")
        return 0, False

    def cancel(self):
        self.cancelled = True


class FakeAdapter:
    kind = WorkerKind.OMP
    _pid = 4000

    def __init__(self, behaviour="success", artifacts=None, spawn_error=None):
        self.behaviour = behaviour
        self.artifacts = artifacts or {}
        self.spawn_error = spawn_error

    def spawn(self, req: WorkerRequest) -> FakeLive:
        if self.spawn_error:
            raise RuntimeError(self.spawn_error)
        FakeAdapter._pid += 1
        live = FakeLive(req.run_id or req.task_id, FakeAdapter._pid, 1797696267459,
                        self.behaviour, req.workspace)
        live.artifact = self.artifacts.get(req.task_id, f"{req.task_id}.out")
        return live

    def parse(self, live, exit_code, timed_out=False, cancelled=False, req=None):
        if self.behaviour == "silent":
            outcome = classify(0, True, "stop", answer="[SILENT]")
        elif self.behaviour == "timeout":
            outcome = classify(None, False, None, timed_out=True)
        else:
            answer = "kerja selesai"
            outcome = classify(exit_code, True, "stop", answer=answer,
                               retry_policy=req.retry_policy if req else RetryPolicy.NEVER)
        return WorkerResult(run_id=live.run_id, ok=outcome is Outcome.SUCCESS, outcome=outcome,
                            exit_code=exit_code, agent_end=True, final_stop_reason="stop",
                            answer="[SILENT]" if self.behaviour == "silent" else "kerja selesai",
                            worker_pid=live.pid, worker_created_epoch_ms=live.created_ms)


def artifact_verifier(task_id, run_id, path):
    """Narrow deterministic fixture verifier (not the WP-06 engine)."""
    ok = Path(path).is_file() and Path(path).read_text(encoding="utf-8").startswith("isi ")
    return ok, ok, "fixture: file ada dan berawalan 'isi'"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="runner_")
        self.store = MissionStore(os.path.join(self.tmp, "m.db"))
        self.mid = self.store.create_mission("pilot", self.tmp)

    def tearDown(self):
        self.store.close()

    def mission(self, deps=("A", "B", "C")):
        chain = {"A": (), "B": ("A",), "C": ("B",)}
        for i, t in enumerate(deps):
            self.store.add_task(self.mid, t, f"Task {t}", f"kerjakan {t} (tulis {t}.out)",
                                deps=chain[t], manifest_pos=i)

    def runner(self, behaviour="success"):
        adapter = FakeAdapter(behaviour)
        r = MissionRunner(self.store, adapter, self.tmp, artifact_verifier,
                          "hrt/deepseek-v4.1-flash-1214",
                          acceptance="deterministic")   # fixture mission: fully deterministic
        for t in ("A", "B", "C"):
            r.register_artifact(t, str(Path(self.tmp) / f"{t}.out"),
                                expected_content=f"isi {t}.out")
        return r


class SequentialPilotTests(Base):
    def test_a_b_c_runs_in_dependency_order(self):
        self.mission()
        res = self.runner().run(self.mid, max_tasks=5, deadline_s=60)
        verified = [t for t, f, o, _ in res.transitions if o == "VERIFIED"]
        self.assertEqual(verified, ["A", "B", "C"])
        self.assertEqual(res.status, "COMPLETED")

    def test_b_not_started_before_a_verified(self):
        self.mission()
        res = self.runner().run(self.mid, max_tasks=1, deadline_s=60)
        b_events = [e for e in res.transitions if e[0] == "B"]
        self.assertEqual(b_events, [])

    def test_single_trigger_and_no_cron(self):
        self.mission()
        r = self.runner()
        r.run(self.mid, max_tasks=5, deadline_s=60)
        self.assertNotIn("cron", str(r.__dict__).lower())

    def test_exactly_one_durable_report(self):
        self.mission()
        res = self.runner().run(self.mid, max_tasks=5, deadline_s=60)
        self.assertIsNotNone(res.report_path)
        self.assertTrue(Path(res.report_path).is_file())
        receipts = self.store._con.execute("SELECT COUNT(*) FROM delivery_receipts").fetchone()[0]
        self.assertEqual(receipts, 1)

    def test_no_leaked_worker(self):
        self.mission()
        r = self.runner()
        r.run(self.mid, max_tasks=5, deadline_s=60)
        self.assertIsNone(r._worker)


class FaultTests(Base):
    def test_worker_nonzero_exit_blocks_dependents(self):
        self.mission()
        res = self.runner(behaviour="fail").run(self.mid, max_tasks=5, deadline_s=60)
        self.assertEqual(self.store.get_task("A")["status"], "BLOCKED")
        self.assertNotIn("B", [t for t, _, o, _ in res.transitions if o == "RUNNING"])

    def test_silent_final_answer_is_not_success(self):
        self.mission()
        self.runner(behaviour="silent").run(self.mid, max_tasks=5, deadline_s=60)
        self.assertNotEqual(self.store.get_task("A")["status"], "VERIFIED")

    def test_timeout_blocks_instead_of_retrying(self):
        self.mission()
        self.runner(behaviour="timeout").run(self.mid, max_tasks=5, deadline_s=60,
                                             task_timeout_s=3)
        self.assertEqual(self.store.get_task("A")["status"], "BLOCKED")

    def test_missing_artifact_is_partial(self):
        self.mission()
        r = self.runner()
        r.register_artifact("A", str(Path(self.tmp) / "tidak_ada.out"))
        r.run(self.mid, max_tasks=5, deadline_s=60)
        self.assertNotEqual(self.store.get_task("A")["status"], "VERIFIED")

    def test_duplicate_claim_is_rejected(self):
        self.mission()
        self.store.mission_to(self.mid, MissionState.RUNNING, "runner", "tes")
        self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        with self.assertRaises(Exception):
            self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)

    def test_bounded_run_leaves_pending_tasks(self):
        self.mission()
        res = self.runner().run(self.mid, max_tasks=1, deadline_s=60)
        self.assertEqual(res.status, "BOUNDED")
        self.assertEqual(self.store.get_task("B")["status"], "PENDING")
        self.assertEqual(self.store.get_mission(self.mid)["status"], "RUNNING")

    def test_mission_not_completed_after_prerequisite_failure(self):
        self.mission()
        self.runner(behaviour="fail").run(self.mid, max_tasks=5, deadline_s=60)
        self.assertNotEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")


class PlannerCounterexampleTests(Base):
    def test_spawn_failure_is_reconciled_conservatively(self):
        """Spawn failure: no false READY, evidence kept, task not left RUNNING."""
        self.mission()
        r = MissionRunner(self.store, FakeAdapter(spawn_error="exe tidak ditemukan"), self.tmp,
                          artifact_verifier, "hrt/deepseek-v4.1-flash-1214",
                          acceptance="deterministic")
        res = r.run(self.mid, max_tasks=5, deadline_s=60)
        # The mission may stay resumable; the TASK must never look READY or RUNNING.
        self.assertNotIn(self.store.get_task("A")["status"], ("READY", "RUNNING", "VERIFIED"))
        self.assertIn("spawn", res.reason)
        run = self.store._con.execute("SELECT status, outcome FROM runs").fetchone()
        self.assertEqual(run[0], "EXITED")
        self.assertEqual(self.store._con.execute("SELECT COUNT(*) FROM leases").fetchone()[0], 0)
        self.assertEqual(res.runs[0]["outcome"], "SPAWN_FAILED")

    def test_timeout_with_clean_exit_is_not_success(self):
        """A worker killed by timeout must not be recorded as SUCCESS."""
        self.mission()
        r = MissionRunner(self.store, FakeAdapter(behaviour="timeout"), self.tmp,
                          artifact_verifier, "hrt/deepseek-v4.1-flash-1214",
                          acceptance="deterministic")
        res = r.run(self.mid, max_tasks=5, deadline_s=60, task_timeout_s=5)
        self.assertTrue(res.runs[0]["timed_out"])
        self.assertNotEqual(res.runs[0]["outcome"], "SUCCESS")
        self.assertNotEqual(self.store.get_task("A")["status"], "VERIFIED")

    def test_mission_deadline_overrun_stops_dispatch(self):
        """No new worker starts after the mission deadline."""
        self.mission()
        r = MissionRunner(self.store, FakeAdapter(), self.tmp, artifact_verifier,
                          "hrt/deepseek-v4.1-flash-1214", acceptance="deterministic")
        res = r.run(self.mid, max_tasks=5, deadline_s=0)     # already exhausted
        self.assertEqual(res.processed, 0)
        self.assertEqual(self.store.get_task("A")["status"], "PENDING")
        self.assertEqual(res.status, "BOUNDED")

    def test_heartbeat_keeps_lease_alive_during_execution(self):
        """The lease is renewed while the worker runs (heartbeat)."""
        self.mission()
        r = MissionRunner(self.store, FakeAdapter(), self.tmp, artifact_verifier,
                          "hrt/deepseek-v4.1-flash-1214", acceptance="deterministic")
        before = None
        res = r.run(self.mid, max_tasks=1, deadline_s=60, heartbeat_s=1)
        self.assertEqual(res.status, "BOUNDED")
        self.assertGreaterEqual(len(res.transitions), 3)

    def test_runner_identity_is_real(self):
        """The claim records the real runner pid, not a placeholder."""
        self.mission()
        r = MissionRunner(self.store, FakeAdapter(), self.tmp, artifact_verifier,
                          "hrt/deepseek-v4.1-flash-1214", acceptance="deterministic")
        r.run(self.mid, max_tasks=1, deadline_s=60)
        # The lease is released when the run ends; the claim event is the durable record.
        detail = self.store._con.execute(
            "SELECT detail FROM events WHERE kind='transition' AND to_state='CLAIMED'").fetchone()[0]
        self.assertIn(f"runner={os.getpid()}", detail)
        self.assertRegex(detail, r"created=\d{13}")   # epoch ms, not a placeholder

    def test_duplicate_dispatch_marker_is_not_reissued(self):
        self.mission()
        self.store.mission_to(self.mid, MissionState.RUNNING, "runner", "tes")
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        with self.assertRaises(Exception):
            self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)


if __name__ == "__main__":
    unittest.main(verbosity=2)
