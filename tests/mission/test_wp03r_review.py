"""Independent review tests for WP-03R (written by Hermes, not by OMP).

Each test encodes a Planner counterexample reproduced on commit 159fcc0.
They must FAIL on 159fcc0 and PASS after the WP-03R corrections.
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.states import MissionState, TaskState  # noqa: E402
from hor.mission.store import MissionStore, RunFacts, StoreError  # noqa: E402
from hor.mission.worker import Outcome  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wp03r_")
        self.db = os.path.join(self.tmp, "m.db")
        self.store = MissionStore(self.db)
        self.mid = self.store.create_mission("rev", self.tmp)
        self.store.mission_to(self.mid, MissionState.RUNNING, "runner", "tes")

    def tearDown(self):
        self.store.close()


class Hor009GuardedApi(Base):
    def test_cannot_reach_running_without_run(self):
        """HOR-009: generic transitions must not fabricate a RUNNING task."""
        self.store.add_task(self.mid, "A", "A", "inst")
        reached = False
        try:
            for s in (TaskState.READY, TaskState.CLAIMED, TaskState.DISPATCHED, TaskState.RUNNING):
                self.store.task_to("A", s, "attacker", "tanpa run")
            reached = True
        except Exception:  # noqa: BLE001
            reached = False
        self.assertFalse(reached, "task mencapai RUNNING tanpa run record")
        self.assertNotEqual(self.store.get_task("A")["status"], "RUNNING")


class Hor010FalseVerified(Base):
    def test_contradictory_success_is_not_verified(self):
        """HOR-010: outcome SUCCESS yang bertentangan dengan fakta mentah ditolak."""
        self.store.add_task(self.mid, "A", "A", "inst")
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        facts = RunFacts(exit_code=1, agent_end=False, final_stop_reason=None,
                         answer="", outcome=Outcome.SUCCESS)
        status = self.store.finish_run(c.run_id, c.fencing_token, facts,
                                       artifact_path=os.path.join(self.tmp, "tidak_ada.txt"),
                                       artifact_sha256="fake")
        self.assertNotEqual(status, "VERIFIED")
        self.assertNotEqual(self.store.get_task("A")["status"], "VERIFIED")

    def test_nonexistent_artifact_cannot_be_verified(self):
        """A real artifact on disk is required for VERIFIED."""
        self.store.add_task(self.mid, "A", "A", "inst")
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 1, 1)
        facts = RunFacts(0, True, "stop", answer="ok", outcome=Outcome.SUCCESS)
        self.store.finish_run(c.run_id, c.fencing_token, facts)
        if hasattr(self.store, "verify_and_attach"):
            with self.assertRaises(Exception):
                self.store.verify_and_attach("A", c.run_id, c.fencing_token,
                                             {"machine_ok": 1, "semantic_ok": 1,
                                              "artifact_sha256": "fake",
                                              "artifact_path": os.path.join(self.tmp, "tidak_ada.txt"),
                                              "verifier": "rev"})
        self.assertNotEqual(self.store.get_task("A")["status"], "VERIFIED")


class Hor011Fencing(Base):
    def test_old_run_cannot_use_new_token(self):
        """HOR-011/012: run lama tidak boleh dimutasi dengan token run baru."""
        self.store.add_task(self.mid, "A", "A", "inst")
        c1 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.finish_run(c1.run_id, c1.fencing_token,
                              RunFacts(1, False, None, outcome=Outcome.OUTCOME_UNKNOWN))
        self.store.task_to("A", TaskState.READY, "owner", "resolusi")
        c2 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.assertGreater(c2.fencing_token, c1.fencing_token)
        with self.assertRaises(Exception):
            self.store.heartbeat(c1.run_id, c2.fencing_token)


class Hor013Bounds(Base):
    def test_claim_rejected_after_deadline(self):
        """HOR-013: no claim past the mission deadline."""
        mid = self.store.create_mission("dl", self.tmp, deadline_at="2020-01-01T00:00:00+00:00")
        self.store.mission_to(mid, MissionState.RUNNING, "r")
        self.store.add_task(mid, "D", "D", "i")
        with self.assertRaises(StoreError):
            self.store.claim("D")


class Hor016Reconciliation(Base):
    def test_cannot_complete_with_incomplete_tasks(self):
        """HOR-016: direct COMPLETED is refused when requirements are open."""
        self.store.add_task(self.mid, "X", "X", "i")
        with self.assertRaises(Exception):
            self.store.mission_to(self.mid, MissionState.RECONCILING, "r")
            self.store.mission_to(self.mid, MissionState.COMPLETED, "r")
        self.assertNotEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")

    def test_reconcile_does_not_overwrite_terminal(self):
        """HOR-016: terminal STOPPED stays STOPPED."""
        self.store.mission_to(self.mid, MissionState.STOPPED, "owner")
        verdict, _ = self.store.reconcile(self.mid)
        self.assertEqual(verdict, "STOPPED")
        self.assertEqual(self.store.get_mission(self.mid)["status"], "STOPPED")


class Hor017Receipts(Base):
    def test_delivered_is_terminal(self):
        """HOR-017: a delivered receipt cannot silently return to pending."""
        self.store.open_receipt(self.mid, "final_report", "k1")
        self.store.mark_receipt(self.mid, "final_report", "k1", "delivered")
        with self.assertRaises(StoreError):
            self.store.mark_receipt(self.mid, "final_report", "k1", "pending")
        self.assertEqual(self.store._con.execute(
            "SELECT status FROM delivery_receipts").fetchone()[0], "delivered")

    def test_missing_receipt_rejected(self):
        with self.assertRaises(StoreError):
            self.store.mark_receipt(self.mid, "final_report", "TIDAK_ADA", "delivered")


class Hor018DispatchMarker(Base):
    def test_marker_exists_and_is_fenced(self):
        """HOR-018: mark_dispatch_attempted is durable and fenced."""
        self.store.add_task(self.mid, "A", "A", "inst")
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.assertTrue(hasattr(self.store, "mark_dispatch_attempted"))
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        row = self.store._con.execute("SELECT dispatch_attempted_at FROM runs WHERE run_id=?",
                                      (c.run_id,)).fetchone()
        self.assertIsNotNone(row[0])
        with self.assertRaises(Exception):
            self.store.mark_dispatch_attempted(c.run_id, c.fencing_token + 99)


class Hor019Migration(unittest.TestCase):
    LEGACY = """
    CREATE TABLE missions (mission_id TEXT PRIMARY KEY, name TEXT NOT NULL, workspace TEXT NOT NULL,
      status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, deadline_at TEXT,
      max_tasks INTEGER, tasks_done INTEGER NOT NULL DEFAULT 0, reconciled_at TEXT, completed_at TEXT, note TEXT);
    CREATE TABLE tasks (task_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL REFERENCES missions(mission_id),
      title TEXT NOT NULL, instruction TEXT NOT NULL, deps TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL,
      attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 2, priority INTEGER NOT NULL DEFAULT 0,
      manifest_pos INTEGER NOT NULL DEFAULT 0, assigned_agent TEXT, resource_key TEXT, artifact_path TEXT,
      artifact_sha256 TEXT, verification_id TEXT, adjudication TEXT, adjudicated_by TEXT,
      created_at TEXT NOT NULL, updated_at TEXT NOT NULL, finished_at TEXT, error TEXT);
    """

    def test_legacy_schema_is_migrated_for_real(self):
        """HOR-019: version must not be claimed before the columns exist."""
        tmp = tempfile.mkdtemp(prefix="wp03r_legacy_")
        db = os.path.join(tmp, "legacy.db")
        con = sqlite3.connect(db)
        con.executescript(self.LEGACY)
        con.execute("INSERT INTO missions (mission_id,name,workspace,status,created_at,updated_at) "
                    "VALUES ('m1','t','D:/w','RUNNING','now','now')")
        con.commit()
        con.close()
        st = MissionStore(db)
        try:
            st.add_task("m1", "T1", "T", "i")   # fails on 159fcc0: no column 'priority'
            cols = {r[1] for r in st._con.execute("PRAGMA table_info(tasks)")}
            self.assertIn("priority", cols)
            self.assertEqual(st._con.execute("SELECT COUNT(*) FROM missions").fetchone()[0], 1)
        finally:
            st.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
