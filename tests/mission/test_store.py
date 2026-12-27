"""Persistent mission store tests (Herompea v0.2, WP-03).

Covers the mandated cases: concurrent claims (threads and processes),
dependency/mission gates, stale fencing, stale worker mutations, cross-entity
mismatch, mid-claim rollback, RUNNING without identity, VERIFIED without a
record, restart/reopen, dependency persistence, duplicate ids, retry
exhaustion, resource locks, durable receipts, and reconciliation.
"""
import hashlib
import multiprocessing as mp
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.schema import SCHEMA_VERSION, installed_version  # noqa: E402
from hor.mission.states import MissionState, TaskState  # noqa: E402
from hor.mission.store import (  # noqa: E402
    MissionStore, RunFacts, StoreError,
)
from hor.mission.worker import Outcome  # noqa: E402


def _claim_in_process(db_path, task_id, queue):
    """Child process entry point: claim and report the result."""
    try:
        with MissionStore(db_path) as st:
            c = st.claim(task_id, owner_pid=os.getpid(), owner_created_epoch_ms=1)
            queue.put(("ok", c.run_id, c.fencing_token))
    except Exception as e:  # noqa: BLE001
        queue.put(("err", type(e).__name__, str(e)[:120]))


class StoreBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hor_store_")
        self.db = os.path.join(self.tmp, "mission.db")
        self.store = MissionStore(self.db)
        self.mid = self.store.create_mission("test", self.tmp)
        self.store.mission_to(self.mid, MissionState.RUNNING, "runner", "tes")

    def tearDown(self):
        self.store.close()

    def add(self, tid, deps=None, **kw):
        self.store.add_task(self.mid, tid, f"Task {tid}", f"do {tid}", deps=deps or [], **kw)


class CreationTests(StoreBase):
    def test_mission_and_tasks_persist(self):
        self.add("A")
        self.add("B", deps=["A"])
        self.assertEqual([r["task_id"] for r in self.store.tasks(self.mid)], ["A", "B"])
        self.assertEqual(self.store.get_mission(self.mid)["status"], "RUNNING")

    def test_dependency_graph_persists_after_reopen(self):
        self.add("A")
        self.add("B", deps=["A"])
        self.store.close()
        self.store = MissionStore(self.db)
        b = self.store.get_task("B")
        self.assertEqual(b["deps"], '["A"]')

    def test_duplicate_task_id_rejected(self):
        self.add("A")
        with self.assertRaises(sqlite3.IntegrityError):
            self.add("A")

    def test_unknown_dependency_rejected(self):
        with self.assertRaises(StoreError):
            self.add("B", deps=["GHOST"])

    def test_schema_version(self):
        self.assertEqual(installed_version(self.store._con), SCHEMA_VERSION)

    def test_restart_reopen(self):
        self.add("A")
        c = self.store.claim("A")
        self.store.close()
        self.store = MissionStore(self.db)
        self.assertEqual(self.store.get_task("A")["status"], "CLAIMED")
        self.assertEqual(self.store._con.execute(
            "SELECT fencing_token FROM leases WHERE task_id='A'").fetchone()[0], c.fencing_token)


class ClaimTests(StoreBase):
    def test_claim_requires_dependency_verified(self):
        self.add("A")
        self.add("B", deps=["A"])
        self.store.claim("A")
        with self.assertRaises(StoreError):
            self.store.claim("B")

    def test_claim_after_dependency_verified(self):
        """A dependency must really be VERIFIED (via verify_and_attach).

        finish_run alone only reaches VERIFYING; this test used to assume it
        set VERIFIED, which WP-03R (HOR-010) forbids.
        """
        self.add("A")
        self.add("B", deps=["A"])
        c = self.store.claim("A")
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 100, 1000)
        sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        self.store.finish_run(c.run_id, c.fencing_token,
                              RunFacts(0, True, "stop", answer="ok"))
        self.assertEqual(self.store.get_task("A")["status"], "VERIFYING")
        self.store.verify_and_attach("A", c.run_id, c.fencing_token,
                                     {"machine_ok": True, "semantic_ok": True, "verifier": "rev",
                                      "artifact_path": __file__, "artifact_sha256": sha})
        self.assertEqual(self.store.get_task("A")["status"], "VERIFIED")
        self.assertEqual(self.store.claim("B").task_id, "B")

    def test_claim_rejected_when_mission_paused(self):
        self.add("A")
        self.store.mission_to(self.mid, MissionState.PAUSED, "owner")
        with self.assertRaises(StoreError):
            self.store.claim("A")

    def test_claim_rejected_when_mission_stopped(self):
        self.add("A")
        self.store.mission_to(self.mid, MissionState.STOPPED, "owner")
        with self.assertRaises(StoreError):
            self.store.claim("A")

    def test_two_connections_claim_same_task(self):
        """Mandated: two connections race for one task; exactly one wins."""
        self.add("A")
        other = MissionStore(self.db)
        try:
            c1 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
            with self.assertRaises(StoreError):
                other.claim("A", owner_pid=2, owner_created_epoch_ms=2)
            self.assertEqual(c1.task_id, "A")
        finally:
            other.close()

    def test_two_threads_claim_same_task(self):
        self.add("A")
        results, lock = [], threading.Lock()

        def worker(i):
            with MissionStore(self.db) as st:
                try:
                    c = st.claim("A", owner_pid=i, owner_created_epoch_ms=i)
                    with lock:
                        results.append(("ok", c.run_id))
                except Exception as e:  # noqa: BLE001
                    with lock:
                        results.append(("err", type(e).__name__))

        ts = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        oks = [r for r in results if r[0] == "ok"]
        self.assertEqual(len(oks), 1, results)
        self.assertEqual(len(results), 4)

    def test_two_processes_claim_same_task(self):
        """Mandated: separate OS processes, not just threads."""
        self.add("A")
        ctx = mp.get_context("spawn")
        q = ctx.Queue()
        ps = [ctx.Process(target=_claim_in_process, args=(self.db, "A", q)) for _ in range(3)]
        for p in ps:
            p.start()
        for p in ps:
            p.join(60)
        out = [q.get(timeout=10) for _ in ps]
        oks = [o for o in out if o[0] == "ok"]
        self.assertEqual(len(oks), 1, out)

    def test_resource_lock_conflict(self):
        self.add("A", resource_key="db:bnb")
        self.add("B", resource_key="db:bnb")
        self.store.claim("A")
        with self.assertRaises(StoreError) as ctx:
            self.store.claim("B")
        self.assertIn("dikunci", str(ctx.exception))


class IdentityAndFencingTests(StoreBase):
    def test_running_without_identity_rejected(self):
        self.add("A")
        c = self.store.claim("A")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._con.execute(
                "UPDATE runs SET status='RUNNING' WHERE run_id=?", (c.run_id,))

    def test_record_identity_sets_running(self):
        self.add("A")
        c = self.store.claim("A")
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 4321, 1797696267459)
        self.assertEqual(self.store.get_task("A")["status"], "RUNNING")
        r = self.store._con.execute("SELECT worker_pid, worker_created_epoch_ms FROM runs WHERE run_id=?",
                                   (c.run_id,)).fetchone()
        self.assertEqual((r["worker_pid"], r["worker_created_epoch_ms"]), (4321, 1797696267459))

    def test_stale_token_rejected_after_new_claim(self):
        self.add("A")
        old = self.store.claim("A")
        # Finish A so a new claim can happen with a higher token.
        self.store.finish_run(old.run_id, old.fencing_token,
                              RunFacts(1, False, None, outcome=Outcome.OUTCOME_UNKNOWN))
        # BLOCKED -> READY needs an explicit owner resolution (WP-03R).
        self.store.task_to("A", TaskState.READY, "owner", "owner resolved")
        new = self.store.claim("A")
        self.assertGreater(new.fencing_token, old.fencing_token)
        with self.assertRaises(Exception):
            self.store.heartbeat(old.run_id, old.fencing_token)
        with self.assertRaises(Exception):
            self.store.record_identity(old.run_id, old.fencing_token, 1, 1)

    def test_fencing_monotonic(self):
        self.add("A")
        self.store.claim("A")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._con.execute("UPDATE fencing_counters SET last_token=0 WHERE task_id='A'")


class FinishTests(StoreBase):
    def _blocked(self, facts, **kw):
        """Claim, record a real worker identity, then finish the run."""
        self.add("A")
        c = self.store.claim("A")
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 100, 1000)
        return self.store.finish_run(c.run_id, c.fencing_token, facts, **kw)

    def test_unknown_outcome_blocks(self):
        status = self._blocked(RunFacts(1, False, None, outcome=Outcome.OUTCOME_UNKNOWN))
        self.assertEqual(status, "BLOCKED")
        self.assertEqual(self.store.get_task("A")["status"], "BLOCKED")

    def test_empty_output_blocks_not_verified(self):
        status = self._blocked(RunFacts(0, True, "stop", answer="", outcome=Outcome.EMPTY_OUTPUT))
        self.assertEqual(status, "BLOCKED")

    def test_success_without_artifact_stops_at_verifying(self):
        """finish_run never decides verification (WP-03R / HOR-010).

        The old expectation was PARTIAL, i.e. a completion decision made
        without any independent verification step.
        """
        status = self._blocked(RunFacts(0, True, "stop", answer="ok", outcome=Outcome.SUCCESS))
        self.assertEqual(status, "VERIFYING")

    def test_success_with_artifact_stops_at_verifying_without_evidence(self):
        """Non-empty path/hash strings are not a verification (WP-03R).

        The old test asserted VERIFIED plus an evidence row from finish_run;
        HOR-010 moves both to verify_and_attach, which checks the real file.
        """
        status = self._blocked(RunFacts(0, True, "stop", answer="ok", outcome=Outcome.SUCCESS),
                               artifact_path=__file__, artifact_sha256="abc123")
        self.assertEqual(status, "VERIFYING")
        self.assertEqual(self.store._con.execute(
            "SELECT COUNT(*) FROM evidence").fetchone()[0], 0)

    def test_retry_exhaustion_blocks(self):
        self.add("A", max_attempts=1)
        c = self.store.claim("A")
        status = self.store.finish_run(c.run_id, c.fencing_token,
                                       RunFacts(1, False, None, outcome=Outcome.FAILED_RETRYABLE))
        self.assertEqual(status, "BLOCKED")


class TransactionTests(StoreBase):
    def test_rollback_on_error(self):
        self.add("A")
        with self.assertRaises(RuntimeError):
            with self.store.immediate():
                self.store._con.execute(
                    "UPDATE tasks SET status='READY' WHERE task_id='A'")
                raise RuntimeError("gagal di tengah")
        self.assertEqual(self.store.get_task("A")["status"], "PENDING")   # not persisted

    def test_failed_claim_leaves_no_partial_lease(self):
        self.add("A")
        self.store.claim("A")
        n_leases = self.store._con.execute("SELECT COUNT(*) FROM leases").fetchone()[0]
        n_runs = self.store._con.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        with self.assertRaises(StoreError):
            self.store.claim("A")
        self.assertEqual(self.store._con.execute("SELECT COUNT(*) FROM leases").fetchone()[0], n_leases)
        self.assertEqual(self.store._con.execute("SELECT COUNT(*) FROM runs").fetchone()[0], n_runs)


class DeliveryAndReconciliationTests(StoreBase):
    def test_receipt_lifecycle(self):
        """delivered is terminal (WP-03R / HOR-017).

        The old version marked a delivered receipt "unknown"; that silently
        re-opened a terminal delivery, so the retry path is now exercised on a
        receipt that failed instead.
        """
        status, new = self.store.open_receipt(self.mid, "final_report", "m:final")
        self.assertEqual((status, new), ("pending", True))
        self.store.mark_receipt(self.mid, "final_report", "m:final", "delivered")
        status, new = self.store.open_receipt(self.mid, "final_report", "m:final")
        self.assertEqual((status, new), ("delivered", False))
        with self.assertRaises(StoreError):
            self.store.mark_receipt(self.mid, "final_report", "m:final", "unknown")
        self.store.open_receipt(self.mid, "task_result", "t1:1")
        self.store.mark_receipt(self.mid, "task_result", "t1:1", "unknown")
        self.store.mark_receipt(self.mid, "task_result", "t1:1", "pending")
        self.assertEqual(self.store._con.execute(
            "SELECT status FROM delivery_receipts WHERE kind='task_result'").fetchone()[0],
            "pending")

    def test_invalid_receipt_status_rejected(self):
        self.store.open_receipt(self.mid, "final_report", "k")
        with self.assertRaises(StoreError):
            self.store.mark_receipt(self.mid, "final_report", "k", "sent-ish")

    def test_reconciliation_fails_with_pending_tasks(self):
        """HOR-023: task yang masih PENDING membuat mission resumable, bukan FAILED."""
        self.add("A")
        self.add("B")
        verdict, pending = self.store.reconcile(self.mid)
        self.assertEqual(verdict, "INCOMPLETE")
        self.assertEqual(sorted(pending), ["A", "B"])
        self.assertEqual(self.store.get_mission(self.mid)["status"], "RUNNING")

    def test_reconciliation_completes_when_all_verified(self):
        """Reconciliation passes only on a real VERIFIED task (WP-03R).

        Previously finish_run with path/hash strings was enough; HOR-010 makes
        that a false VERIFIED, so the task is verified through the guarded API.
        """
        self.add("A")
        c = self.store.claim("A")
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 100, 1000)
        sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        self.store.finish_run(c.run_id, c.fencing_token,
                              RunFacts(0, True, "stop", answer="ok"))
        self.store.verify_and_attach("A", c.run_id, c.fencing_token,
                                     {"machine_ok": True, "semantic_ok": True, "verifier": "rev",
                                      "artifact_path": __file__, "artifact_sha256": sha})
        verdict, pending = self.store.reconcile(self.mid)
        self.assertEqual(verdict, "COMPLETED")
        self.assertEqual(pending, [])

    def test_event_log_is_durable(self):
        self.add("A")
        self.store.claim("A")
        kinds = [r[0] for r in self.store._con.execute("SELECT kind FROM events")]
        self.assertIn("mission_created", kinds)
        self.assertIn("transition", kinds)


if __name__ == "__main__":
    unittest.main(verbosity=2)
