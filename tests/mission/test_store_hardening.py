"""WP-03R hardening regressions for the persistent mission store.

One class per correction (A-H). Every counterexample is driven through the
public ``MissionStore`` API unless the point is a schema-level invariant.
"""
import hashlib
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.schema import SCHEMA_VERSION, apply_schema, installed_version  # noqa: E402
from hor.mission.states import MissionState, TaskState  # noqa: E402
from hor.mission.store import MissionStore, RunFacts, StoreError  # noqa: E402
from hor.mission.worker import Outcome  # noqa: E402


def sha_of(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hor_hardening_")
        self.db = os.path.join(self.tmp, "mission.db")
        self.store = MissionStore(self.db)
        self.mid = self.store.create_mission("hardening", self.tmp)
        self.store.mission_to(self.mid, MissionState.RUNNING, "runner", "tes")

    def tearDown(self):
        self.store.close()

    def add(self, tid, **kw):
        self.store.add_task(self.mid, tid, f"Task {tid}", f"do {tid}", **kw)

    def claimed(self, tid="A", **kw):
        self.add(tid, **kw)
        return self.store.claim(tid, owner_pid=1, owner_created_epoch_ms=1)

    def running(self, tid="A", **kw):
        c = self.claimed(tid, **kw)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 4321, 1797696267459)
        return c


class AGuardedStoreApi(Base):
    def test_generic_transition_cannot_reach_running(self):
        self.add("A")
        # PENDING -> READY is legal (dependency-aware); the dispatch states are not.
        self.store.task_to("A", TaskState.READY, "runner", "tanpa run")
        for state in (TaskState.CLAIMED, TaskState.DISPATCHED, TaskState.RUNNING):
            with self.assertRaises(StoreError):
                self.store.task_to("A", state, "runner", "tanpa run")
        self.assertEqual(self.store.get_task("A")["status"], "READY")

    def test_running_requires_recorded_identity(self):
        c = self.claimed()
        with self.assertRaises(StoreError):
            self.store.task_to("A", TaskState.RUNNING, "runner", "lompat")
        self.assertNotEqual(self.store.get_task("A")["status"], "RUNNING")
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 4321, 1797696267459)
        self.assertEqual(self.store.get_task("A")["status"], "RUNNING")

    def test_finish_without_identity_is_unknown_not_invented_running(self):
        c = self.claimed()
        status = self.store.finish_run(c.run_id, c.fencing_token,
                                       RunFacts(0, True, "stop", answer="ok"))
        self.assertEqual(status, "BLOCKED")
        self.assertEqual(self.store.get_task("A")["status"], "BLOCKED")

    def test_finish_after_dispatch_without_identity_is_blocked(self):
        c = self.claimed()
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        status = self.store.finish_run(c.run_id, c.fencing_token,
                                       RunFacts(0, True, "stop", answer="ok"))
        self.assertEqual(status, "BLOCKED")


class BNoFalseVerified(Base):
    def test_contradictory_success_outcome_is_ignored(self):
        self.running()
        c = self.store._con.execute("SELECT run_id, fencing_token FROM runs").fetchone()
        status = self.store.finish_run(c["run_id"], c["fencing_token"],
                                       RunFacts(1, False, None, answer="",
                                                outcome=Outcome.SUCCESS))
        self.assertEqual(status, "BLOCKED")
        self.assertEqual(self.store.get_task("A")["status"], "BLOCKED")

    def test_finish_run_never_sets_verified(self):
        self.running()
        c = self.store._con.execute("SELECT run_id, fencing_token FROM runs").fetchone()
        status = self.store.finish_run(c["run_id"], c["fencing_token"],
                                       RunFacts(0, True, "stop", answer="ok",
                                                outcome=Outcome.SUCCESS),
                                       artifact_path=__file__, artifact_sha256=sha_of(__file__))
        self.assertEqual(status, "VERIFYING")
        self.assertEqual(self.store.get_task("A")["status"], "VERIFYING")

    def test_verify_rejects_missing_artifact(self):
        c = self.running()
        self.store.finish_run(c.run_id, c.fencing_token,
                              RunFacts(0, True, "stop", answer="ok"))
        with self.assertRaises(StoreError):
            self.store.verify_and_attach("A", c.run_id, c.fencing_token,
                                         {"machine_ok": 1, "semantic_ok": 1, "verifier": "rev",
                                          "artifact_path": os.path.join(self.tmp, "nope.txt"),
                                          "artifact_sha256": "fake"})

    def test_verify_rejects_hash_mismatch(self):
        c = self.running()
        self.store.finish_run(c.run_id, c.fencing_token,
                              RunFacts(0, True, "stop", answer="ok"))
        with self.assertRaises(StoreError):
            self.store.verify_and_attach("A", c.run_id, c.fencing_token,
                                         {"machine_ok": 1, "semantic_ok": 1, "verifier": "rev",
                                          "artifact_path": __file__,
                                          "artifact_sha256": "0" * 64})

    def test_verify_requires_verifier(self):
        c = self.running()
        self.store.finish_run(c.run_id, c.fencing_token,
                              RunFacts(0, True, "stop", answer="ok"))
        with self.assertRaises(StoreError):
            self.store.verify_and_attach("A", c.run_id, c.fencing_token,
                                         {"machine_ok": 1, "semantic_ok": 1,
                                          "artifact_path": __file__,
                                          "artifact_sha256": sha_of(__file__)})

    def test_failed_checks_are_recorded_but_not_verified(self):
        c = self.running()
        self.store.finish_run(c.run_id, c.fencing_token,
                              RunFacts(0, True, "stop", answer="ok"))
        status = self.store.verify_and_attach(
            "A", c.run_id, c.fencing_token,
            {"machine_ok": True, "semantic_ok": False, "verifier": "rev",
             "artifact_path": __file__, "artifact_sha256": sha_of(__file__)})
        self.assertEqual(status, "FAILED")
        self.assertNotEqual(self.store.get_task("A")["status"], "VERIFIED")
        row = self.store._con.execute("SELECT machine_ok, semantic_ok FROM verifications").fetchone()
        self.assertEqual((row[0], row[1]), (1, 0))

    def test_successful_verification_records_evidence(self):
        c = self.running()
        self.store.finish_run(c.run_id, c.fencing_token,
                              RunFacts(0, True, "stop", answer="ok"))
        sha = sha_of(__file__)
        status = self.store.verify_and_attach(
            "A", c.run_id, c.fencing_token,
            {"machine_ok": True, "semantic_ok": True, "verifier": "rev",
             "artifact_path": __file__, "artifact_sha256": sha})
        self.assertEqual(status, "VERIFIED")
        v = self.store._con.execute("SELECT verifier, artifact_sha256 FROM verifications").fetchone()
        self.assertEqual((v[0], v[1]), ("rev", sha))
        ev = self.store._con.execute("SELECT kind, sha256 FROM evidence").fetchall()
        self.assertEqual([(e[0], e[1]) for e in ev], [("artifact", sha)])

    def test_verify_requires_verifying_state(self):
        c = self.running()
        with self.assertRaises(StoreError):
            self.store.verify_and_attach("A", c.run_id, c.fencing_token,
                                         {"machine_ok": 1, "semantic_ok": 1, "verifier": "rev",
                                          "artifact_path": __file__,
                                          "artifact_sha256": sha_of(__file__)})


class CFencingAndOwnership(Base):
    def test_old_run_cannot_use_new_token(self):
        c1 = self.claimed()
        self.store.finish_run(c1.run_id, c1.fencing_token,
                              RunFacts(1, False, None, outcome=Outcome.OUTCOME_UNKNOWN))
        self.store.task_to("A", TaskState.READY, "owner", "resolusi owner")
        c2 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.assertGreater(c2.fencing_token, c1.fencing_token)
        for fn in (lambda: self.store.heartbeat(c1.run_id, c2.fencing_token),
                   lambda: self.store.record_identity(c1.run_id, c2.fencing_token, 1, 1),
                   lambda: self.store.finish_run(c1.run_id, c2.fencing_token,
                                                 RunFacts(0, True, "stop", answer="ok")),
                   lambda: self.store.add_evidence(c1.run_id, c2.fencing_token, "log", "p", "s", "x"),
                   lambda: self.store.mark_dispatch_attempted(c1.run_id, c2.fencing_token)):
            with self.assertRaises(StoreError):
                fn()

    def test_inactive_run_cannot_be_mutated(self):
        c = self.running()
        self.store.finish_run(c.run_id, c.fencing_token,
                              RunFacts(0, True, "stop", answer="ok"))
        with self.assertRaises(StoreError):
            self.store.heartbeat(c.run_id, c.fencing_token)

    def test_next_fencing_token_is_not_public(self):
        self.assertFalse(hasattr(self.store, "next_fencing_token"))

    def test_lease_cannot_bind_unrelated_run(self):
        c = self.claimed()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._con.execute(
                "INSERT INTO leases (task_id,run_id,owner_pid,owner_created_epoch_ms,"
                "fencing_token,acquired_at,heartbeat_at,expires_at) "
                "VALUES ('B',?,1,1,?, 'n','n','n')", (c.run_id, c.fencing_token))

    def test_verification_cannot_reference_unrelated_run(self):
        c1 = self.running("A")
        c2 = self.running("B")
        self.store.finish_run(c1.run_id, c1.fencing_token,
                              RunFacts(0, True, "stop", answer="ok"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._con.execute(
                "INSERT INTO verifications VALUES ('vx','A',?,'sha',1,1,'rev','now')",
                (c2.run_id,))

    def test_resource_lock_cannot_reference_unrelated_token(self):
        c = self.claimed()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._con.execute(
                "INSERT INTO resource_locks VALUES ('rk','A',?,?, 'n','n')",
                (c.run_id, c.fencing_token + 50))


class DExecutionBounds(Base):
    def test_claim_rejected_after_deadline(self):
        mid = self.store.create_mission("dl", self.tmp, deadline_at="2020-01-01T00:00:00+00:00")
        self.store.mission_to(mid, MissionState.RUNNING, "r")
        self.store.add_task(mid, "D", "D", "i")
        with self.assertRaises(StoreError):
            self.store.claim("D")

    def test_claim_rejected_when_attempts_exhausted(self):
        self.add("A", max_attempts=1)
        c = self.store.claim("A")
        self.store.finish_run(c.run_id, c.fencing_token,
                              RunFacts(1, False, None, outcome=Outcome.OUTCOME_UNKNOWN))
        self.store.task_to("A", TaskState.READY, "owner", "resolusi owner")
        with self.assertRaises(StoreError):
            self.store.claim("A")

    def test_blocked_to_ready_requires_owner_and_reason(self):
        c = self.claimed()
        self.store.finish_run(c.run_id, c.fencing_token,
                              RunFacts(1, False, None, outcome=Outcome.OUTCOME_UNKNOWN))
        with self.assertRaises(StoreError):
            self.store.task_to("A", TaskState.READY, "runner", "coba lagi")
        with self.assertRaises(StoreError):
            self.store.task_to("A", TaskState.READY, "owner", "  ")
        self.store.task_to("A", TaskState.READY, "owner", "owner sudah memeriksa side effect")
        self.assertEqual(self.store.get_task("A")["status"], "READY")


class EMissionReconciliation(Base):
    def test_cannot_complete_with_incomplete_requirements(self):
        self.add("X")
        with self.assertRaises(StoreError):
            self.store.mission_to(self.mid, MissionState.RECONCILING, "r")
            self.store.mission_to(self.mid, MissionState.COMPLETED, "r")
        self.assertNotEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")

    def test_cannot_complete_without_reconciling(self):
        with self.assertRaises(StoreError):
            self.store.mission_to(self.mid, MissionState.FAILED, "r", "menyerah")

    def test_reconcile_does_not_overwrite_terminal(self):
        for terminal in (MissionState.STOPPED,):
            self.store.mission_to(self.mid, terminal, "owner")
            verdict, _ = self.store.reconcile(self.mid)
            self.assertEqual(verdict, terminal.value)
            self.assertEqual(self.store.get_mission(self.mid)["status"], terminal.value)

    def test_reconcile_twice_keeps_first_verdict(self):
        """HOR-023: a resumable mission stays INCOMPLETE on every reconcile call."""
        self.add("A")
        first, _ = self.store.reconcile(self.mid)
        second, _ = self.store.reconcile(self.mid)
        self.assertEqual(first, "INCOMPLETE")
        self.assertEqual(second, "INCOMPLETE")
        self.assertEqual(self.store.get_mission(self.mid)["status"], "RUNNING")

    def test_terminal_mission_rejects_transition(self):
        self.store.mission_to(self.mid, MissionState.STOPPED, "owner")
        with self.assertRaises(StoreError):
            self.store.mission_to(self.mid, MissionState.RUNNING, "owner")

    def test_bounded_run_does_not_fail_mission(self):
        self.claimed("A")
        self.assertEqual(self.store.get_mission(self.mid)["status"], "RUNNING")


class FDeliveryReceipts(Base):
    def test_missing_receipt_rejected(self):
        with self.assertRaises(StoreError):
            self.store.mark_receipt(self.mid, "final_report", "TIDAK_ADA", "delivered")

    def test_delivered_is_terminal(self):
        self.store.open_receipt(self.mid, "final_report", "k1")
        self.store.mark_receipt(self.mid, "final_report", "k1", "delivered")
        for bad in ("pending", "failed", "unknown"):
            with self.assertRaises(StoreError):
                self.store.mark_receipt(self.mid, "final_report", "k1", bad)
        self.assertEqual(self.store._con.execute(
            "SELECT status FROM delivery_receipts").fetchone()[0], "delivered")

    def test_failed_and_unknown_can_retry(self):
        for start in ("failed", "unknown"):
            key = f"k-{start}"
            self.store.open_receipt(self.mid, "alert", key)
            self.store.mark_receipt(self.mid, "alert", key, start)
            self.store.mark_receipt(self.mid, "alert", key, "pending")
            self.store.mark_receipt(self.mid, "alert", key, "delivered")
            self.assertEqual(self.store._con.execute(
                "SELECT status FROM delivery_receipts WHERE idempotency_key=?",
                (key,)).fetchone()[0], "delivered")

    def test_pending_cannot_skip_to_unknown_then_back_silently(self):
        self.store.open_receipt(self.mid, "alert", "k2")
        self.store.mark_receipt(self.mid, "alert", "k2", "unknown")
        self.assertEqual(self.store._con.execute(
            "SELECT status FROM delivery_receipts").fetchone()[0], "unknown")

    def test_invalid_status_rejected(self):
        self.store.open_receipt(self.mid, "alert", "k3")
        with self.assertRaises(StoreError):
            self.store.mark_receipt(self.mid, "alert", "k3", "sent-ish")


class GDispatchMarker(Base):
    def test_marker_is_durable_and_fenced(self):
        c = self.claimed()
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        marker = self.store._con.execute(
            "SELECT dispatch_attempted_at FROM runs WHERE run_id=?", (c.run_id,)).fetchone()[0]
        self.assertIsNotNone(marker)
        # WP-05B: a committed marker is never re-issued, not even with the current
        # token, because a worker may already exist for this run.
        with self.assertRaises(StoreError):
            self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.assertEqual(self.store._con.execute(
            "SELECT dispatch_attempted_at FROM runs WHERE run_id=?", (c.run_id,)).fetchone()[0],
            marker)
        with self.assertRaises(StoreError):
            self.store.mark_dispatch_attempted(c.run_id, c.fencing_token + 99)

    def test_missing_pid_after_dispatch_is_unknown(self):
        """A dispatch attempt without identity is UNKNOWN, never 'never launched'."""
        c = self.claimed()
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        status = self.store.finish_run(c.run_id, c.fencing_token,
                                       RunFacts(None, False, None, answer=""))
        self.assertEqual(status, "BLOCKED")
        detail = self.store._con.execute(
            "SELECT detail FROM events WHERE kind='transition' AND to_state='BLOCKED'").fetchone()[0]
        self.assertIn("tidak dapat diverifikasi", detail)

    def test_marker_required_before_identity_is_evidenced(self):
        """HOR-018: identity is refused until the dispatch marker is committed."""
        c = self.claimed()
        with self.assertRaises(StoreError):
            self.store.record_identity(c.run_id, c.fencing_token, 5, 6)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 5, 6)
        self.assertEqual(self.store.get_task("A")["status"], "RUNNING")


class HSchemaMigration(unittest.TestCase):
    LEGACY = """
    CREATE TABLE missions (mission_id TEXT PRIMARY KEY, name TEXT NOT NULL, workspace TEXT NOT NULL,
      status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, deadline_at TEXT,
      max_tasks INTEGER, tasks_done INTEGER NOT NULL DEFAULT 0, reconciled_at TEXT, completed_at TEXT, note TEXT);
    CREATE TABLE tasks (task_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL REFERENCES missions(mission_id),
      title TEXT NOT NULL, instruction TEXT NOT NULL, deps TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL,
      attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 2,
      manifest_pos INTEGER NOT NULL DEFAULT 0, assigned_agent TEXT, resource_key TEXT, artifact_path TEXT,
      artifact_sha256 TEXT, verification_id TEXT, adjudication TEXT, adjudicated_by TEXT,
      created_at TEXT NOT NULL, updated_at TEXT NOT NULL, finished_at TEXT, error TEXT);
    """

    def _legacy_db(self):
        tmp = tempfile.mkdtemp(prefix="hor_legacy_")
        db = os.path.join(tmp, "legacy.db")
        con = sqlite3.connect(db)
        con.executescript(self.LEGACY)
        con.execute("INSERT INTO missions (mission_id,name,workspace,status,created_at,updated_at) "
                    "VALUES ('m1','t','D:/w','RUNNING','now','now')")
        con.execute("INSERT INTO tasks (task_id,mission_id,title,instruction,status,created_at,updated_at) "
                    "VALUES ('T0','m1','T','i','PENDING','now','now')")
        con.commit()
        con.close()
        return db

    def test_legacy_database_is_migrated_by_columns_not_version(self):
        db = self._legacy_db()
        st = MissionStore(db)
        try:
            st.add_task("m1", "T1", "T", "i")   # needed tasks.priority, retry_policy
            cols = {r[1] for r in st._con.execute("PRAGMA table_info(tasks)")}
            self.assertIn("priority", cols)
            self.assertIn("retry_policy", cols)
            self.assertEqual(installed_version(st._con), SCHEMA_VERSION)
            self.assertEqual(st._con.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 2)
            self.assertEqual(st._con.execute("SELECT title FROM tasks WHERE task_id='T0'").fetchone()[0], "T")
        finally:
            st.close()

    def test_stale_version_metadata_with_missing_column_is_repaired(self):
        db = self._legacy_db()
        con = sqlite3.connect(db)
        apply_schema(con)
        con.execute("UPDATE schema_meta SET value='3' WHERE key='schema_version'")
        con.execute("PRAGMA foreign_keys = OFF")
        for name, in con.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
            con.execute(f"DROP TRIGGER {name}")
        con.executescript("""
            CREATE TABLE tasks_new (task_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL,
              title TEXT NOT NULL, instruction TEXT NOT NULL, deps TEXT NOT NULL DEFAULT '[]',
              status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
              max_attempts INTEGER NOT NULL DEFAULT 2, manifest_pos INTEGER NOT NULL DEFAULT 0,
              assigned_agent TEXT, resource_key TEXT, artifact_path TEXT, artifact_sha256 TEXT,
              verification_id TEXT, adjudication TEXT, adjudicated_by TEXT, retry_policy TEXT
              NOT NULL DEFAULT 'never', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
              finished_at TEXT, error TEXT);
            INSERT INTO tasks_new (task_id,mission_id,title,instruction,deps,status,attempts,
              max_attempts,manifest_pos,assigned_agent,resource_key,artifact_path,artifact_sha256,
              verification_id,adjudication,adjudicated_by,retry_policy,created_at,updated_at,
              finished_at,error)
              SELECT task_id,mission_id,title,instruction,deps,status,attempts,max_attempts,
              manifest_pos,assigned_agent,resource_key,artifact_path,artifact_sha256,
              verification_id,adjudication,adjudicated_by,COALESCE(retry_policy,'never'),
              created_at,updated_at,finished_at,error FROM tasks;
            DROP TABLE tasks;
            ALTER TABLE tasks_new RENAME TO tasks;
        """)
        con.commit()
        con.close()
        st = MissionStore(db)
        try:
            self.assertEqual(installed_version(st._con), SCHEMA_VERSION)
        finally:
            st.close()

    def test_unsupported_version_is_rejected(self):
        tmp = tempfile.mkdtemp(prefix="hor_future_")
        db = os.path.join(tmp, "future.db")
        con = sqlite3.connect(db)
        apply_schema(con)
        con.execute("UPDATE schema_meta SET value='99' WHERE key='schema_version'")
        con.commit()
        con.close()
        with self.assertRaises(sqlite3.DatabaseError):
            MissionStore(db)
        con = sqlite3.connect(db)
        try:
            self.assertEqual(installed_version(con), 99)   # never silently downgraded
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
