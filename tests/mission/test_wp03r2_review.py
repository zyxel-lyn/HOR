"""Independent review tests for WP-03R2 (written by Hermes, not by OMP).

Each test encodes a Planner counterexample reproduced on commit 6b36663.
They must FAIL on 6b36663 and PASS after the WP-03R2 corrections.
"""
import hashlib
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.states import MissionState, TaskState  # noqa: E402
from hor.mission.store import MissionStore, RunFacts, StoreError  # noqa: E402
from hor.mission.worker import Outcome, RetryPolicy  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wp03r2_")
        self.db = os.path.join(self.tmp, "m.db")
        self.store = MissionStore(self.db)
        self.mid = self.store.create_mission("rev", self.tmp)
        self.store.mission_to(self.mid, MissionState.RUNNING, "runner", "tes")

    def tearDown(self):
        self.store.close()

    def artifact(self, name="a.txt", data=b"data"):
        p = os.path.join(self.tmp, name)
        with open(p, "wb") as f:
            f.write(data)
        return p, hashlib.sha256(data).hexdigest()


class Hor012DatabaseIdentity(Base):
    def test_evidence_cannot_reference_another_tasks_run(self):
        """HOR-012: evidence(task B) with a run belonging to task A is rejected."""
        self.store.add_task(self.mid, "A", "A", "i")
        self.store.add_task(self.mid, "B", "B", "i")
        cA = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._con.execute(
                "INSERT INTO evidence (evidence_id,task_id,run_id,mission_id,kind,source,created_at) "
                "VALUES ('e1','B',?,?,'artifact','omp','now')", (cA.run_id, self.mid))

    def test_lease_cannot_reference_another_tasks_run(self):
        self.store.add_task(self.mid, "A", "A", "i")
        self.store.add_task(self.mid, "B", "B", "i")
        cA = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        tok = cA.fencing_token
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._con.execute(
                "INSERT INTO leases (task_id,run_id,owner_pid,owner_created_epoch_ms,fencing_token,"
                "acquired_at,heartbeat_at,expires_at) VALUES ('B',?,1,1,?,'now','now','now')",
                (cA.run_id, tok))

    def test_update_is_also_guarded(self):
        """Enforce on UPDATE, not only INSERT."""
        self.store.add_task(self.mid, "A", "A", "i")
        self.store.add_task(self.mid, "B", "B", "i")
        cA = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        cB = self.store.claim("B", owner_pid=1, owner_created_epoch_ms=1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._con.execute("UPDATE evidence SET task_id='B' WHERE evidence_id='x'") if False else \
                self.store._con.execute(
                    "UPDATE runs SET task_id='B' WHERE run_id=?", (cA.run_id,))


class Hor013Budget(Base):
    def test_zero_max_tasks_rejects_claim(self):
        """HOR-013: max_tasks=0 is a real budget, not ignored."""
        mid = self.store.create_mission("zero", self.tmp, max_tasks=0)
        self.store.mission_to(mid, MissionState.RUNNING, "r")
        self.store.add_task(mid, "Z", "Z", "i")
        with self.assertRaises(StoreError):
            self.store.claim("Z")

    def test_negative_max_tasks_rejected(self):
        with self.assertRaises(ValueError):
            self.store.create_mission("neg", self.tmp, max_tasks=-1)

    def test_exhausted_budget_rejects_claim(self):
        mid = self.store.create_mission("one", self.tmp, max_tasks=1)
        self.store.mission_to(mid, MissionState.RUNNING, "r")
        self.store.add_task(mid, "P", "P", "i")
        self.store.add_task(mid, "Q", "Q", "i")
        c = self.store.claim("P", owner_pid=1, owner_created_epoch_ms=1)
        self.store.finish_run(c.run_id, c.fencing_token,
                              RunFacts(1, False, None, outcome=Outcome.OUTCOME_UNKNOWN))
        with self.assertRaises(StoreError):
            self.store.claim("Q")


class Hor018DispatchMarker(Base):
    def test_identity_requires_marker(self):
        """HOR-018: RUNNING cannot be recorded before the dispatch marker."""
        self.store.add_task(self.mid, "C", "C", "i")
        c = self.store.claim("C", owner_pid=1, owner_created_epoch_ms=1)
        with self.assertRaises(StoreError):
            self.store.record_identity(c.run_id, c.fencing_token, 4321, 123)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 4321, 123)
        self.assertEqual(self.store.get_task("C")["status"], "RUNNING")


class Hor020RetryLifecycle(Base):
    def test_idempotent_retry_returns_to_ready(self):
        """HOR-020: a repeat-safe retry must not leave task/run RUNNING."""
        self.store.add_task(self.mid, "R", "R", "i", retry_policy=RetryPolicy.IDEMPOTENT_TASK)
        c = self.store.claim("R", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 1, 1)
        status = self.store.finish_run(c.run_id, c.fencing_token,
                                       RunFacts(1, False, None, outcome=Outcome.FAILED_RETRYABLE))
        self.assertEqual(status, "READY")
        self.assertEqual(self.store.get_task("R")["status"], "READY")
        self.assertEqual(self.store._con.execute(
            "SELECT status FROM runs WHERE run_id=?", (c.run_id,)).fetchone()[0], "EXITED")
        self.assertEqual(self.store.claim("R", owner_pid=1, owner_created_epoch_ms=1).attempt, 2)

    def test_retry_exhaustion_blocks(self):
        self.store.add_task(self.mid, "E", "E", "i", retry_policy=RetryPolicy.IDEMPOTENT_TASK,
                            max_attempts=1)
        c = self.store.claim("E", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 1, 1)
        status = self.store.finish_run(c.run_id, c.fencing_token,
                                       RunFacts(1, False, None, outcome=Outcome.FAILED_RETRYABLE))
        self.assertEqual(status, "BLOCKED")


class Hor021Rearm(Base):
    def test_runner_cannot_rearm_blocked_task(self):
        """HOR-021: BLOCKED -> PENDING is owner-only, like BLOCKED -> READY."""
        self.store.add_task(self.mid, "X", "X", "i")
        self.store.task_to("X", TaskState.READY, "runner", "a")
        self.store.task_to("X", TaskState.BLOCKED, "runner", "b")
        for target in (TaskState.PENDING, TaskState.READY):
            with self.assertRaises(Exception):
                self.store.task_to("X", target, "runner", "re-arm oleh runner")
        self.assertEqual(self.store.get_task("X")["status"], "BLOCKED")

    def test_owner_can_resolve(self):
        self.store.add_task(self.mid, "Y", "Y", "i")
        self.store.task_to("Y", TaskState.READY, "runner", "a")
        self.store.task_to("Y", TaskState.BLOCKED, "runner", "b")
        self.store.task_to("Y", TaskState.READY, "owner", "sudah diperiksa manual")
        self.assertEqual(self.store.get_task("Y")["status"], "READY")


class Hor022VerificationProvenance(Base):
    def _run_exited(self):
        self.store.add_task(self.mid, "V", "V", "i")
        c = self.store.claim("V", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 1, 1)
        self.store.finish_run(c.run_id, c.fencing_token,
                              RunFacts(0, True, "stop", answer="ok", outcome=Outcome.SUCCESS))
        return c

    def test_string_false_flags_rejected(self):
        c = self._run_exited()
        art, sha = self.artifact()
        with self.assertRaises(Exception):
            self.store.verify_and_attach("V", c.run_id, c.fencing_token,
                                         {"machine_ok": "false", "semantic_ok": "false",
                                          "artifact_sha256": sha, "artifact_path": art,
                                          "verifier": "reviewer"})

    def test_worker_self_attestation_rejected(self):
        c = self._run_exited()
        art, sha = self.artifact()
        for verifier in ("omp", "rea", "hermes"):
            with self.assertRaises(Exception):
                self.store.verify_and_attach("V", c.run_id, c.fencing_token,
                                             {"machine_ok": True, "semantic_ok": True,
                                              "artifact_sha256": sha, "artifact_path": art,
                                              "verifier": verifier})

    def test_mismatched_run_rejected(self):
        c = self._run_exited()
        art, sha = self.artifact()
        with self.assertRaises(Exception):
            self.store.verify_and_attach("V", "run-tidak-ada", c.fencing_token,
                                         {"machine_ok": True, "semantic_ok": True,
                                          "artifact_sha256": sha, "artifact_path": art,
                                          "verifier": "reviewer"})

    def test_contradictory_false_flags_rejected(self):
        """A failed check is recorded, but the task is never VERIFIED."""
        c = self._run_exited()
        art, sha = self.artifact()
        status = self.store.verify_and_attach("V", c.run_id, c.fencing_token,
                                              {"machine_ok": False, "semantic_ok": True,
                                               "artifact_sha256": sha, "artifact_path": art,
                                               "verifier": "reviewer"})
        self.assertNotEqual(status, "VERIFIED")
        self.assertNotEqual(self.store.get_task("V")["status"], "VERIFIED")

    def test_valid_independent_record_verifies(self):
        c = self._run_exited()
        art, sha = self.artifact()
        self.store.verify_and_attach("V", c.run_id, c.fencing_token,
                                     {"machine_ok": True, "semantic_ok": True,
                                      "artifact_sha256": sha, "artifact_path": art,
                                      "verifier": "reviewer"})
        self.assertEqual(self.store.get_task("V")["status"], "VERIFIED")


class Hor023PrematureFinalisation(Base):
    def test_reconcile_with_pending_is_incomplete_not_failed(self):
        """HOR-023: an open task makes the mission resumable, not FAILED."""
        self.store.add_task(self.mid, "P1", "P1", "i")
        verdict, _ = self.store.reconcile(self.mid)
        self.assertNotEqual(verdict, "FAILED")
        self.assertNotEqual(self.store.get_mission(self.mid)["status"], "FAILED")

    def test_reconcile_fails_when_tasks_are_terminal_but_unsuccessful(self):
        self.store.add_task(self.mid, "P2", "P2", "i")
        self.store.task_to("P2", TaskState.READY, "runner", "a")
        self.store.task_to("P2", TaskState.BLOCKED, "runner", "b")
        verdict, _ = self.store.reconcile(self.mid)
        self.assertEqual(verdict, "FAILED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
