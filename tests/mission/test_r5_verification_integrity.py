"""R5-V1 verification integrity: F-02, F-03 and the FAILED claim C3.

One shared gate (MissionStore.missing_required_inspections) decides every
finalization path: a mission that REQUIRES an inspection is never reported
COMPLETED, and never gets a mission report, without valid persisted evidence.
"""
import contextlib
import hashlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.cli import main  # noqa: E402
from hor.mission.runner import MissionRunner, RunnerResult  # noqa: E402
from hor.mission.states import MissionState  # noqa: E402
from hor.mission.store import MissionStore, RunFacts, StoreError  # noqa: E402
from hor.mission.worker import WorkerKind  # noqa: E402
from tests.mission.rea_fixture import add_valid_evidence, make_subject  # noqa: E402

VALID_SHA = "a" * 64


class _NullAdapter:
    """No worker is spawned: these tests never dispatch through the adapter."""
    kind = WorkerKind.OMP


class Base(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="r5v1_"))
        self.db = self.ws / "m.db"
        self.store = MissionStore(self.db)
        self.mid = self.store.create_mission("m", str(self.ws))

    def tearDown(self):
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass

    def runner(self):
        return MissionRunner(self.store, _NullAdapter(), str(self.ws), None, "hrt/x",
                             acceptance="deterministic",
                             evidence_dir=str(self.ws / "evidence"))

    def running_mission(self, *tasks):
        """Create tasks (dicts accepted by add_task) and move the mission RUNNING."""
        self.store.mission_to(self.mid, MissionState.RUNNING, "owner", "tes")
        for i, t in enumerate(tasks):
            self.store.add_task(self.mid, t["task_id"], t["task_id"],
                                t.get("instruction", f"kerjakan {t['task_id']}"),
                                manifest_pos=i,
                                expected_content=t.get("expected_content"),
                                inspection_required=t.get("inspection_required", False))

    def verified_task(self, tid, inspection_required=False):
        """Drive one task to VERIFIED through the real store lifecycle."""
        if self.store.get_mission(self.mid)["status"] != "RUNNING":
            self.store.mission_to(self.mid, MissionState.RUNNING, "owner", "tes")
        exists = self.store._con.execute(
            "SELECT 1 FROM tasks WHERE task_id=?", (tid,)).fetchone()
        if not exists:
            self.store.add_task(self.mid, tid, tid, f"tulis {tid}.txt",
                                inspection_required=inspection_required,
                                expected_content=f"{tid}:isi")
        c = self.store.claim(tid, owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 100, 1000)
        art = self.ws / f"{tid}.txt"
        art.write_text(f"{tid}:isi", encoding="utf-8")
        self.store.finish_run(c.run_id, c.fencing_token, RunFacts(0, True, "stop", answer="ok"))
        self.store.verify_and_attach(tid, c.run_id, c.fencing_token, {
            "machine_ok": True, "semantic_ok": True, "verifier": "rev",
            "artifact_path": str(art),
            "artifact_sha256": hashlib.sha256(art.read_bytes()).hexdigest()})
        return c

    def report_path(self):
        return self.ws / "evidence" / f"mission-report-{self.mid[:8]}.json"


class FinalizationGateTests(Base):
    def test_mission_without_inspection_required_completes_with_report(self):
        self.running_mission({"task_id": "A"})
        self.verified_task("A")
        res = self.runner().run(self.mid, max_tasks=5, deadline_s=60)
        self.assertEqual(res.status, "COMPLETED")
        self.assertTrue(self.report_path().is_file())
        self.assertEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")

    def test_required_inspection_with_valid_evidence_completes(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        c = self.verified_task("A", inspection_required=True)
        add_valid_evidence(self.store, self.ws, c)
        res = self.runner().run(self.mid, max_tasks=5, deadline_s=60)
        self.assertEqual(res.status, "COMPLETED")
        self.assertTrue(self.report_path().is_file())
        self.assertEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")

    def test_missing_evidence_blocks_normal_path_without_report(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        self.verified_task("A", inspection_required=True)
        res = self.runner().run(self.mid, max_tasks=5, deadline_s=60)
        self.assertEqual(res.status, "BLOCKED")
        self.assertIn("A", res.reason)
        self.assertFalse(self.report_path().exists())
        self.assertNotEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")
        self.assertEqual(self.store.get_mission(self.mid)["status"], "RECONCILING")

    def test_missing_evidence_blocks_fast_path_without_report(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        self.verified_task("A", inspection_required=True)
        # Simulate a legacy DB where the mission was already persisted COMPLETED.
        self.store._con.execute("UPDATE missions SET status='COMPLETED' WHERE mission_id=?",
                                (self.mid,))
        res = self.runner().run(self.mid, max_tasks=5, deadline_s=60)
        self.assertEqual(res.status, "BLOCKED")
        self.assertFalse(self.report_path().exists())


class EvidenceValidityTests(Base):
    """VI-03/VI-04: evidence must be bound, finished, hashed, rea:-sourced, fenced."""

    def _gate_with_row(self, sha, source, fencing_token):
        self.running_mission({"task_id": "A", "inspection_required": True})
        c = self.verified_task("A", inspection_required=True)
        # WP-E fixture: a REAL subject snapshot; VALID_SHA is the "valid" sentinel
        # replaced by the snapshot's own membership digest.
        note = make_subject(self.ws, c.run_id, str(self.ws / "A.txt"), task_id="A",
                            fencing_token=c.fencing_token)
        note["mission_id"] = self.mid
        row_sha = note["subject_sha256"] if sha == VALID_SHA else sha
        self.store._con.execute(
            "INSERT INTO evidence (evidence_id,task_id,run_id,mission_id,kind,path,sha256,"
            "source,fencing_token,created_at,note) VALUES ('e1','A',?,?,'rea_inspection',?,"
            "?,?,?,'2026-01-01T00:00:00Z',?)",
            (c.run_id, self.mid, note["artifact_path"], row_sha, source, fencing_token,
             json.dumps(note)))
        self.store._con.commit()
        return self.runner()._missing_required_inspections(self.mid)

    def test_bad_sha256_fails_closed(self):
        self.assertEqual(self._gate_with_row("s", "rea:inspect_artifact", 1), ["A"])

    def test_short_sha256_fails_closed(self):
        self.assertEqual(self._gate_with_row("a" * 63, "rea:inspect_artifact", 1), ["A"])

    def test_source_not_rea_prefix_fails_closed(self):
        self.assertEqual(self._gate_with_row(VALID_SHA, "rea", 1), ["A"])

    def test_missing_fencing_token_fails_closed(self):
        self.assertEqual(self._gate_with_row(VALID_SHA, "rea:inspect_artifact", None), ["A"])

    def test_valid_row_passes_the_gate(self):
        self.assertEqual(self._gate_with_row(VALID_SHA, "rea:inspect_artifact", 1), [])

    def _verified_other_task(self, tid):
        """Drive another task of the same mission to VERIFIED (with its run EXITED)."""
        self.store.add_task(self.mid, tid, tid, f"tulis {tid}.txt",
                            expected_content=f"{tid}:isi")
        cb = self.store.claim(tid, owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(cb.run_id, cb.fencing_token)
        self.store.record_identity(cb.run_id, cb.fencing_token, 101, 1001)
        art = self.ws / f"{tid}.txt"
        art.write_text(f"{tid}:isi", encoding="utf-8")
        self.store.finish_run(cb.run_id, cb.fencing_token, RunFacts(0, True, "stop", answer="ok"))
        self.store.verify_and_attach(tid, cb.run_id, cb.fencing_token, {
            "machine_ok": True, "semantic_ok": True, "verifier": "rev",
            "artifact_path": str(art),
            "artifact_sha256": hashlib.sha256(art.read_bytes()).hexdigest()})
        return cb

    def test_evidence_of_another_task_does_not_satisfy(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        self.verified_task("A", inspection_required=True)
        cb = self._verified_other_task("B")
        add_valid_evidence(self.store, self.ws, cb)
        self.assertEqual(self.runner()._missing_required_inspections(self.mid), ["A"])

    def test_evidence_on_another_run_of_same_task_not_exited_fails_closed(self):
        """Evidence attached to an earlier, non-EXITED run of the same task."""
        self.running_mission({"task_id": "A", "inspection_required": True})
        # run 1: claimed, never finished (not EXITED); valid-looking evidence on it.
        c1 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c1.run_id, c1.fencing_token)
        self.store.record_identity(c1.run_id, c1.fencing_token, 100, 1000)
        (self.ws / "A.txt").write_text("A:isi", encoding="utf-8")
        add_valid_evidence(self.store, self.ws, c1)
        # Close run 1 as ABORTED and put the task back to PENDING so run 2 can verify it.
        self.store._con.execute("UPDATE runs SET status='ABORTED' WHERE run_id=?",
                                (c1.run_id,))
        self.store._con.execute("DELETE FROM leases WHERE task_id='A'")
        self.store._con.execute(
            "UPDATE tasks SET status='PENDING', attempts=0 WHERE task_id='A'")
        self.store._con.commit()
        # run 2: the real lifecycle that reaches VERIFIED.
        c2 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c2.run_id, c2.fencing_token)
        self.store.record_identity(c2.run_id, c2.fencing_token, 101, 1001)
        art = self.ws / "A.txt"
        art.write_text("A:isi", encoding="utf-8")
        self.store.finish_run(c2.run_id, c2.fencing_token, RunFacts(0, True, "stop", answer="ok"))
        self.store.verify_and_attach("A", c2.run_id, c2.fencing_token, {
            "machine_ok": True, "semantic_ok": True, "verifier": "rev",
            "artifact_path": str(art),
            "artifact_sha256": hashlib.sha256(art.read_bytes()).hexdigest()})
        self.assertEqual(self.store.get_task("A")["status"], "VERIFIED")
        self.assertEqual(self.runner()._missing_required_inspections(self.mid), ["A"])

    def test_foreign_mission_evidence_does_not_satisfy(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        self.verified_task("A", inspection_required=True)
        other = self.store.create_mission("other", str(self.ws))
        self.store.add_task(other, "Z", "Z", "x")
        self.store.mission_to(other, MissionState.RUNNING, "owner", "tes")
        cz = self.store.claim("Z", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(cz.run_id, cz.fencing_token)
        self.store.record_identity(cz.run_id, cz.fencing_token, 103, 1003)
        self.store.finish_run(cz.run_id, cz.fencing_token,
                              RunFacts(0, True, "stop", answer="ok"))
        (self.ws / "Z.txt").write_text("Z:isi", encoding="utf-8")
        add_valid_evidence(self.store, self.ws, cz)
        self.assertEqual(self.runner()._missing_required_inspections(self.mid), ["A"])


class FastPathTests(Base):
    def test_already_completed_mission_without_evidence_blocks_and_no_report(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        self.verified_task("A", inspection_required=True)
        self.store._con.execute("UPDATE missions SET status='COMPLETED' WHERE mission_id=?",
                                (self.mid,))
        res = self.runner().run(self.mid, max_tasks=5, deadline_s=60)
        self.assertEqual(res.status, "BLOCKED")
        self.assertIn("A", res.reason)
        self.assertFalse(self.report_path().exists())


class ReconcileGateTests(Base):
    def test_reconcile_blocks_then_completes_after_evidence(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        c = self.verified_task("A", inspection_required=True)
        verdict, gaps = self.store.reconcile(self.mid)
        self.assertEqual((verdict, gaps), ("BLOCKED", ["A"]))
        self.assertNotEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")
        self.assertEqual(self.store.get_mission(self.mid)["status"], "RECONCILING")
        detail = self.store._con.execute(
            "SELECT detail FROM events WHERE kind='reconciliation' ORDER BY event_id DESC"
        ).fetchone()[0]
        self.assertIn("A", detail)
        add_valid_evidence(self.store, self.ws, c)
        verdict, pending = self.store.reconcile(self.mid)
        self.assertEqual(verdict, "COMPLETED")
        self.assertEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")


class RestartTests(Base):
    def test_gate_result_unchanged_after_restart(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        c = self.verified_task("A", inspection_required=True)
        self.assertEqual(self.runner()._missing_required_inspections(self.mid), ["A"])
        self.store.close()
        self.store = MissionStore(self.db)
        self.assertEqual(self.runner()._missing_required_inspections(self.mid), ["A"])
        add_valid_evidence(self.store, self.ws, c)
        self.store.close()
        self.store = MissionStore(self.db)
        self.assertEqual(self.runner()._missing_required_inspections(self.mid), [])


class InspectorFailureTests(Base):
    def test_inspector_failure_still_refuses_task(self):
        self.running_mission({"task_id": "A", "inspection_required": True,
                              "expected_content": "A:alpha"})
        r = self.runner()
        r.register_artifact("A", str(self.ws / "A.txt"), expected_content="A:alpha")
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        r._persist_manifest(c)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 1, 1)
        self.store.mark_run_facts(c.run_id, c.fencing_token,
                                  RunFacts(exit_code=0, agent_end=True,
                                           final_stop_reason="stop", answer="ok"))
        (self.ws / "A.txt").write_text("A:alpha", encoding="utf-8")
        r.inspection_required = {"A"}

        def failing_inspector(tid, art, ctx):
            raise RuntimeError("REA tidak tersedia")

        r.inspector = failing_inspector
        rr = RunnerResult(mission_id=self.mid, status="x")
        r._verify(rr, "A", c)
        self.assertNotEqual(self.store.get_task("A")["status"], "VERIFIED")
        self.assertEqual(self.store.get_task("A")["status"], "PARTIAL")


class CliGateTests(unittest.TestCase):
    def _mission(self):
        ws = Path(tempfile.mkdtemp(prefix="r5v1cli_"))
        db = ws / "m.db"
        st = MissionStore(db)
        mid = st.create_mission("m", str(ws))
        st.mission_to(mid, MissionState.RUNNING, "owner", "tes")
        st.add_task(mid, "A", "A", "tulis A.txt", inspection_required=True,
                    expected_content="A:isi")
        c = st.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        st.mark_dispatch_attempted(c.run_id, c.fencing_token)
        st.record_identity(c.run_id, c.fencing_token, 100, 1000)
        art = ws / "A.txt"
        art.write_text("A:isi", encoding="utf-8")
        st.finish_run(c.run_id, c.fencing_token, RunFacts(0, True, "stop", answer="ok"))
        st.verify_and_attach("A", c.run_id, c.fencing_token, {
            "machine_ok": True, "semantic_ok": True, "verifier": "rev",
            "artifact_path": str(art),
            "artifact_sha256": hashlib.sha256(art.read_bytes()).hexdigest()})
        st.close()
        return mid, ws, db

    def _cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_blocked_mission_exits_refused_and_status_shows_reconciling(self):
        mid, ws, db = self._mission()
        code, _out, _err = self._cli(["mission", "start", "--mission-id", mid,
                                      "--database", str(db), "--max-tasks", "5",
                                      "--deadline", "60"])
        self.assertEqual(code, 2)
        self.assertFalse((ws / "evidence" / f"mission-report-{mid[:8]}.json").exists())
        code, out, _err = self._cli(["mission", "status", "--mission-id", mid,
                                     "--database", str(db)])
        self.assertEqual(code, 0)
        self.assertIn("RECONCILING", out)
        self.assertNotIn("COMPLETED", out)
        # A later resume is also refused (still RECONCILING, gate unsatisfied).
        code, _out, _err = self._cli(["mission", "resume", "--mission-id", mid,
                                      "--database", str(db), "--max-tasks", "5",
                                      "--deadline", "60"])
        self.assertEqual(code, 2)


class StoreBoundaryGateTests(Base):
    """R5-V1 round 2: the evidence gate lives in MissionStore.mission_to itself."""

    def _reconciling_mission(self, inspection_required=True):
        self.running_mission({"task_id": "A", "inspection_required": inspection_required})
        c = self.verified_task("A", inspection_required=inspection_required)
        self.store.mission_to(self.mid, MissionState.RECONCILING, "owner", "tes")
        return c

    def test_t1_store_mission_to_completed_blocks_without_evidence(self):
        self._reconciling_mission()
        with self.assertRaises(StoreError) as ctx:
            self.store.mission_to(self.mid, MissionState.COMPLETED, "owner", "paksa")
        self.assertIn("required inspection belum lengkap: A", str(ctx.exception))
        self.assertEqual(self.store.get_mission(self.mid)["status"], "RECONCILING")

    def test_t2_store_mission_to_completed_succeeds_with_valid_evidence(self):
        c = self._reconciling_mission()
        add_valid_evidence(self.store, self.ws, c)
        self.store.mission_to(self.mid, MissionState.COMPLETED, "owner", "selesai",
                              evidence_dir=self.ws / "evidence")
        self.assertEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")

    def test_t3_store_mission_to_completed_without_inspection_requirement(self):
        self._reconciling_mission(inspection_required=False)
        self.store.mission_to(self.mid, MissionState.COMPLETED, "owner", "selesai",
                              evidence_dir=self.ws / "evidence")
        self.assertEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")

    def test_t4_store_mission_to_failed_stays_allowed_with_missing_inspection(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        self.verified_task("A", inspection_required=True)
        self.store.add_task(self.mid, "B", "B", "tulis B.txt")
        self.store.mission_to(self.mid, MissionState.RECONCILING, "owner", "tes")
        self.assertEqual(self.store.missing_required_inspections(self.mid), ["A"])
        self.store.mission_to(self.mid, MissionState.FAILED, "owner", "gagal",
                              evidence_dir=self.ws / "evidence")
        self.assertEqual(self.store.get_mission(self.mid)["status"], "FAILED")

    def test_t5_rejection_leaves_no_partial_state_or_transition_event(self):
        self._reconciling_mission()
        sql = ("SELECT COUNT(*) FROM events WHERE mission_id=? AND kind='transition' "
               "AND to_state='COMPLETED'")
        before = self.store._con.execute(sql, (self.mid,)).fetchone()[0]
        for _ in range(2):
            with self.assertRaises(StoreError) as ctx:
                self.store.mission_to(self.mid, MissionState.COMPLETED, "owner", "paksa")
            self.assertIn("required inspection belum lengkap: A", str(ctx.exception))
        self.assertEqual(self.store.get_mission(self.mid)["status"], "RECONCILING")
        after = self.store._con.execute(sql, (self.mid,)).fetchone()[0]
        self.assertEqual(after, before)


class EvidenceFencingBindingTests(Base):
    """R5-V1 round 2 (B-05): evidence must be bound to its own run's fencing token.

    The authoritative binding is ``e.fencing_token == r.fencing_token`` where
    ``r`` is the EXITED run the evidence joins on: never
    ``fencing_counters.last_token`` (a later attempt raises the counter) and
    never a live lease (REA attaches evidence after the lease is released).
    """

    def _required_task(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        return self.verified_task("A", inspection_required=True)

    def _insert_raw(self, eid, tid, run_id, token):
        # add_evidence verifies the token against the run and rejects any
        # mismatch, so a forged row is inserted with a direct SQL INSERT here.
        self.store._con.execute(
            "INSERT INTO evidence (evidence_id,task_id,run_id,mission_id,kind,path,sha256,"
            "source,fencing_token,created_at,note) VALUES (?,?,?,?,'rea_inspection','p',?,"
            "'rea:inspect_artifact',?,'2026-01-01T00:00:00Z',NULL)",
            (eid, tid, run_id, self.mid, VALID_SHA, token))
        self.store._con.commit()

    def test_e1_wrong_token_does_not_satisfy_gate(self):
        c = self._required_task()
        # add_evidence would reject this token; direct INSERT simulates a
        # persisted row whose token is not its run's.
        self._insert_raw("e1", "A", c.run_id, c.fencing_token + 1)
        self.assertEqual(self.store.missing_required_inspections(self.mid), ["A"])

    def test_e2_zero_token_does_not_satisfy_gate(self):
        c = self._required_task()
        self._insert_raw("e2", "A", c.run_id, 0)
        self.assertEqual(self.store.missing_required_inspections(self.mid), ["A"])

    def test_e2b_negative_token_does_not_satisfy_gate(self):
        c = self._required_task()
        self._insert_raw("e2b", "A", c.run_id, -1)
        self.assertEqual(self.store.missing_required_inspections(self.mid), ["A"])

    def test_e3_null_token_does_not_satisfy_gate(self):
        c = self._required_task()
        self._insert_raw("e3", "A", c.run_id, None)
        self.assertEqual(self.store.missing_required_inspections(self.mid), ["A"])

    def test_e4_stale_token_from_earlier_attempt_does_not_satisfy_gate(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        # Attempt 1: claimed (token 1), then aborted and its lease released.
        c1 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c1.run_id, c1.fencing_token)
        self.store.record_identity(c1.run_id, c1.fencing_token, 100, 1000)
        self.store._con.execute("UPDATE runs SET status='ABORTED' WHERE run_id=?", (c1.run_id,))
        self.store._con.execute("DELETE FROM leases WHERE task_id='A'")
        self.store._con.execute("UPDATE tasks SET status='PENDING', attempts=0 WHERE task_id='A'")
        self.store._con.commit()
        # Attempt 2: claimed (token 2) and driven to VERIFIED.
        c2 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c2.run_id, c2.fencing_token)
        self.store.record_identity(c2.run_id, c2.fencing_token, 101, 1001)
        art = self.ws / "A.txt"
        art.write_text("A:isi", encoding="utf-8")
        self.store.finish_run(c2.run_id, c2.fencing_token, RunFacts(0, True, "stop", answer="ok"))
        self.store.verify_and_attach("A", c2.run_id, c2.fencing_token, {
            "machine_ok": True, "semantic_ok": True, "verifier": "rev",
            "artifact_path": str(art),
            "artifact_sha256": hashlib.sha256(art.read_bytes()).hexdigest()})
        self.assertNotEqual(c1.fencing_token, c2.fencing_token)
        # Evidence on the second run carries the FIRST run's (stale) token.
        self._insert_raw("e4", "A", c2.run_id, c1.fencing_token)
        self.assertEqual(self.store.missing_required_inspections(self.mid), ["A"])

    def test_e5_evidence_of_another_task_run_does_not_satisfy_gate(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        self.verified_task("A", inspection_required=True)
        # Task B has its own verified run and valid REA evidence on that run.
        cb = self.verified_task("B", inspection_required=True)
        add_valid_evidence(self.store, self.ws, cb)
        self.assertEqual(self.store.missing_required_inspections(self.mid), ["A"])

    def test_e6_matching_token_satisfies_gate_and_completes_mission(self):
        c = self._required_task()
        add_valid_evidence(self.store, self.ws, c)
        self.assertEqual(self.store.missing_required_inspections(self.mid), [])
        self.store.mission_to(self.mid, MissionState.RECONCILING, "owner", "tes")
        self.store.mission_to(self.mid, MissionState.COMPLETED, "owner", "selesai",
                              evidence_dir=self.ws / "evidence")
        self.assertEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")

    def test_e6b_two_claim_run_with_its_own_token_still_satisfies_gate(self):
        """VI-06: a task claimed more than once keeps working with its own token."""
        self.running_mission({"task_id": "A", "inspection_required": True})
        c1 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c1.run_id, c1.fencing_token)
        self.store.record_identity(c1.run_id, c1.fencing_token, 100, 1000)
        self.store._con.execute("UPDATE runs SET status='ABORTED' WHERE run_id=?", (c1.run_id,))
        self.store._con.execute("DELETE FROM leases WHERE task_id='A'")
        self.store._con.execute("UPDATE tasks SET status='PENDING', attempts=0 WHERE task_id='A'")
        self.store._con.commit()
        c2 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c2.run_id, c2.fencing_token)
        self.store.record_identity(c2.run_id, c2.fencing_token, 101, 1001)
        art = self.ws / "A.txt"
        art.write_text("A:isi", encoding="utf-8")
        self.store.finish_run(c2.run_id, c2.fencing_token, RunFacts(0, True, "stop", answer="ok"))
        self.store.verify_and_attach("A", c2.run_id, c2.fencing_token, {
            "machine_ok": True, "semantic_ok": True, "verifier": "rev",
            "artifact_path": str(art),
            "artifact_sha256": hashlib.sha256(art.read_bytes()).hexdigest()})
        add_valid_evidence(self.store, self.ws, c2)
        self.assertEqual(self.store.missing_required_inspections(self.mid), [])


class AttemptBindingTests(Base):
    """WP-D: evidence must be bound to the run that underlies VERIFIED.

    The authoritative link is tasks.verification_id -> verifications.run_id ->
    runs.run_id, and the evidence row must carry e.run_id = v.run_id. Evidence
    attached to a superseded (earlier EXITED) attempt of the same task, even
    with its own valid token, must not satisfy the gate.
    """

    def _superseded_then_verified(self):
        """Attempt 1 EXITED with its own valid evidence; attempt 2 VERIFIED."""
        self.running_mission({"task_id": "A", "inspection_required": True})
        c1 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c1.run_id, c1.fencing_token)
        self.store.record_identity(c1.run_id, c1.fencing_token, 100, 1000)
        self.store.finish_run(c1.run_id, c1.fencing_token,
                              RunFacts(0, True, "stop", answer="ok"))
        # Evidence on attempt 1: its own EXITED run, its own token.
        (self.ws / "A.txt").write_text("A:isi", encoding="utf-8")
        add_valid_evidence(self.store, self.ws, c1)
        # Attempt 1 is superseded: the task is claimed again and VERIFIED there.
        self.store._con.execute("UPDATE tasks SET status='READY' WHERE task_id='A'")
        self.store._con.commit()
        c2 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c2.run_id, c2.fencing_token)
        self.store.record_identity(c2.run_id, c2.fencing_token, 101, 1001)
        art = self.ws / "A.txt"
        art.write_text("A:isi", encoding="utf-8")
        self.store.finish_run(c2.run_id, c2.fencing_token, RunFacts(0, True, "stop", answer="ok"))
        self.store.verify_and_attach("A", c2.run_id, c2.fencing_token, {
            "machine_ok": True, "semantic_ok": True, "verifier": "rev",
            "artifact_path": str(art),
            "artifact_sha256": hashlib.sha256(art.read_bytes()).hexdigest()})
        self.assertEqual(self.store.get_task("A")["status"], "VERIFIED")
        return c1, c2

    def test_e7_evidence_on_superseded_exited_run_does_not_satisfy_gate(self):
        _c1, c2 = self._superseded_then_verified()
        self.assertEqual(self.store.missing_required_inspections(self.mid), ["A"])
        # Evidence on the run that actually underlies VERIFIED satisfies it.
        add_valid_evidence(self.store, self.ws, c2)
        self.assertEqual(self.store.missing_required_inspections(self.mid), [])

    def test_e8_missing_verification_row_is_a_gap(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        c = self.verified_task("A", inspection_required=True)
        add_valid_evidence(self.store, self.ws, c)
        self.assertEqual(self.store.missing_required_inspections(self.mid), [])
        self.store._con.execute(
            "DELETE FROM verifications WHERE verification_id="
            "(SELECT verification_id FROM tasks WHERE task_id='A')")
        self.store._con.commit()
        self.assertEqual(self.store.missing_required_inspections(self.mid), ["A"])

    def test_e9_null_verification_run_id_is_a_gap(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        c = self.verified_task("A", inspection_required=True)
        add_valid_evidence(self.store, self.ws, c)
        self.store._con.execute("UPDATE verifications SET run_id=NULL WHERE task_id='A'")
        self.store._con.commit()
        self.assertEqual(self.store.missing_required_inspections(self.mid), ["A"])

    def test_e10_null_task_verification_id_is_a_gap(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        c = self.verified_task("A", inspection_required=True)
        add_valid_evidence(self.store, self.ws, c)
        self.store._con.execute(
            "UPDATE tasks SET verification_id=NULL WHERE task_id='A'")
        self.store._con.commit()
        self.assertEqual(self.store.missing_required_inspections(self.mid), ["A"])


class CliReconcileVerbTests(Base):
    """WP-C: `mission reconcile` memakai store.reconcile, gerbang yang sama."""

    def _cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def _reconciling(self, inspection_required=True):
        self.running_mission({"task_id": "A", "inspection_required": inspection_required})
        c = self.verified_task("A", inspection_required=inspection_required)
        self.store.mission_to(self.mid, MissionState.RECONCILING, "owner", "tes")
        return c

    def _reconcile(self):
        return self._cli(["mission", "reconcile", "--mission-id", self.mid,
                          "--database", str(self.db)])

    def test_reconcile_cli_reports_gap_and_refuses(self):
        self._reconciling()
        code, out, _err = self._reconcile()
        self.assertEqual(code, 2)
        self.assertEqual(self.store.get_mission(self.mid)["status"], "RECONCILING")
        self.assertIn("gap: A", out)

    def test_reconcile_cli_completes_with_valid_evidence(self):
        c = self._reconciling()
        add_valid_evidence(self.store, self.ws, c)
        code, out, _err = self._reconcile()
        self.assertEqual(code, 0)
        self.assertEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")
        self.assertIn("COMPLETED", out)

    def test_reconcile_cli_is_idempotent_on_terminal_mission(self):
        c = self._reconciling()
        add_valid_evidence(self.store, self.ws, c)
        code, _out, _err = self._reconcile()
        self.assertEqual(code, 0)
        sql = "SELECT COUNT(*) FROM events WHERE mission_id=? AND kind='transition'"
        before = self.store._con.execute(sql, (self.mid,)).fetchone()[0]
        code, _out, _err = self._reconcile()
        self.assertEqual(code, 0)
        self.assertEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")
        after = self.store._con.execute(sql, (self.mid,)).fetchone()[0]
        self.assertEqual(after, before)

    def test_reconcile_cli_completes_mission_without_inspection_requirement(self):
        self.running_mission({"task_id": "A"})
        self.verified_task("A")
        code, out, _err = self._reconcile()
        self.assertEqual(code, 0)
        self.assertEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")
        self.assertIn("COMPLETED", out)

class TerminalReconcileConsistencyTests(Base):
    """WP-F: a persisted COMPLETED with a verification gap is not a success.

    The stored history is never rewritten (no UPDATE, no event), but the
    reconcile verdict, the CLI exit code and both outputs must name the gap.
    """

    def _cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def _reconcile(self):
        return self._cli(["mission", "reconcile", "--mission-id", self.mid,
                          "--database", str(self.db)])

    def _legacy_completed(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        c = self.verified_task("A", inspection_required=True)
        self.store._con.execute("UPDATE missions SET status='COMPLETED' WHERE mission_id=?",
                                (self.mid,))
        self.store._con.commit()
        return c

    def _counts(self):
        sql_e = "SELECT COUNT(*) FROM events WHERE mission_id=?"
        sql_m = "SELECT status, updated_at, reconciled_at, completed_at FROM missions WHERE mission_id=?"
        return (self.store._con.execute(sql_e, (self.mid,)).fetchone()[0],
                tuple(self.store._con.execute(sql_m, (self.mid,)).fetchone()))

    def test_store_terminal_completed_with_gap_is_stale_and_not_rewritten(self):
        self._legacy_completed()
        before = self._counts()
        verdict, gaps = self.store.reconcile(self.mid)
        self.assertEqual((verdict, gaps), ("STALE_COMPLETED", ["A"]))
        self.assertEqual(self._counts(), before)
        self.assertEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")

    def test_cli_terminal_completed_with_gap_refuses_and_separates_status(self):
        self._legacy_completed()
        before = self._counts()
        code, out, _err = self._reconcile()
        self.assertEqual(code, 2)
        self.assertIn("status (persisted): COMPLETED", out)
        self.assertIn("verdict (validasi kini): STALE_COMPLETED", out)
        self.assertIn("gap: A", out)
        self.assertEqual(self._counts(), before)
        code, out, _err = self._cli(["mission", "reconcile", "--mission-id", self.mid,
                                     "--database", str(self.db), "--json"])
        self.assertEqual(code, 2)
        data = json.loads(out)
        self.assertEqual(data["status"], "COMPLETED")
        self.assertEqual(data["persisted_status"], "COMPLETED")
        self.assertEqual(data["verdict"], "STALE_COMPLETED")
        self.assertIs(data["persisted"], False)
        self.assertEqual(data["gaps"], ["A"])

    def test_terminal_completed_that_meets_gate_is_idempotent_exit_0(self):
        c = self._legacy_completed()
        add_valid_evidence(self.store, self.ws, c)
        before = self._counts()
        for _ in range(2):
            verdict, gaps = self.store.reconcile(self.mid)
            self.assertEqual((verdict, gaps), ("COMPLETED", []))
            code, out, _err = self._cli(["mission", "reconcile", "--mission-id", self.mid,
                                         "--database", str(self.db), "--json"])
            self.assertEqual(code, 0)
            data = json.loads(out)
            self.assertEqual(data["verdict"], "COMPLETED")
            self.assertIs(data["persisted"], True)
            self.assertEqual(data["gaps"], [])
        self.assertEqual(self._counts(), before)
        self.assertEqual(self.store.get_mission(self.mid)["status"], "COMPLETED")

    def test_terminal_stopped_stays_unsuccessful(self):
        self.running_mission({"task_id": "A"})
        self.store.mission_to(self.mid, MissionState.STOPPED, "owner")
        verdict, gaps = self.store.reconcile(self.mid)
        self.assertEqual((verdict, gaps), ("STOPPED", []))
        self.assertEqual(self.store.get_mission(self.mid)["status"], "STOPPED")
        code, out, _err = self._reconcile()
        self.assertEqual(code, 2)
        self.assertIn("status (persisted): STOPPED", out)

    def test_terminal_failed_stays_unsuccessful(self):
        self.running_mission({"task_id": "A"})
        self.store._con.execute("UPDATE missions SET status='FAILED' WHERE mission_id=?",
                                (self.mid,))
        self.store._con.commit()
        verdict, gaps = self.store.reconcile(self.mid)
        self.assertEqual((verdict, gaps), ("FAILED", []))
        code, out, _err = self._reconcile()
        self.assertEqual(code, 2)
        self.assertIn("status (persisted): FAILED", out)
        self.assertIn("verdict (validasi kini): FAILED", out)


class AuditRound3FollowUpTests(Base):
    """Temuan audit independen round 3 (R3F): MAJOR manifest bytes + MINOR 2/4/5."""

    def _cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def _reconciling(self):
        self.running_mission({"task_id": "A", "inspection_required": True})
        c = self.verified_task("A", inspection_required=True)
        self.store.mission_to(self.mid, MissionState.RECONCILING, "owner", "tes")
        return c

    def _reconcile(self):
        return self._cli(["mission", "reconcile", "--mission-id", self.mid,
                          "--database", str(self.db)])

    def test_f01_malformed_manifest_bytes_is_a_gap_not_a_crash(self):
        for bad in ("abc", None, "-", "1.5"):
            with self.subTest(bytes=bad):
                self.setUp()
                c = self._reconciling()
                add_valid_evidence(self.store, self.ws, c)
                row = self.store._con.execute(
                    "SELECT note FROM evidence WHERE task_id='A' "
                    "AND kind='rea_inspection'").fetchone()
                note = json.loads(row[0])
                mf = Path(note["subject_path"]) / "MANIFEST.json"
                man = json.loads(mf.read_text(encoding="utf-8"))
                for m in man["members"]:
                    m["bytes"] = bad
                mf.write_text(json.dumps(man), encoding="utf-8")
                gaps = [tid for tid, _r in self.store.required_inspection_gaps(self.mid)]
                self.assertEqual(gaps, ["A"], f"bytes={bad!r} harus jadi gap, bukan exception")

    def test_f02_accepted_hashes_ignores_inspection_snapshot_digest(self):
        c = self._reconciling()
        add_valid_evidence(self.store, self.ws, c)
        row = self.store._con.execute(
            "SELECT sha256 FROM evidence WHERE task_id='A' AND kind='rea_inspection'").fetchone()
        self.assertNotIn(row[0], self.store.accepted_hashes("A"))

    def test_f03_status_verb_reports_stale_completed(self):
        c = self._reconciling()
        add_valid_evidence(self.store, self.ws, c)
        self.assertEqual(self._reconcile()[0], 0)
        note = json.loads(self.store._con.execute(
            "SELECT note FROM evidence WHERE task_id='A' AND kind='rea_inspection'").fetchone()[0])
        (Path(note["subject_path"]) / "A.txt").write_text("DIUBAH", encoding="utf-8")
        code, out, _err = self._cli(["mission", "status", "--mission-id", self.mid,
                                     "--database", str(self.db)])
        self.assertEqual(code, 2)
        self.assertIn("STALE_COMPLETED", out)

    def test_f04_report_verb_refuses_stale_completed(self):
        c = self._reconciling()
        add_valid_evidence(self.store, self.ws, c)
        self.assertEqual(self._reconcile()[0], 0)
        note = json.loads(self.store._con.execute(
            "SELECT note FROM evidence WHERE task_id='A' AND kind='rea_inspection'").fetchone()[0])
        (Path(note["subject_path"]) / "A.txt").write_text("DIUBAH", encoding="utf-8")
        # laporan final harus ADA supaya gerbang integritas yang diuji, bukan cek file
        rp = self.ws / "evidence" / f"mission-report-{self.mid[:8]}.json"
        rp.parent.mkdir(parents=True, exist_ok=True)
        payload = {"mission": {"mission_id": self.mid, "status": "COMPLETED"}}
        payload["report_sha256"] = hashlib.sha256(
            json.dumps(payload, indent=2, default=str).encode("utf-8")).hexdigest()
        rp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        code, out, err = self._cli(["mission", "report", "--mission-id", self.mid,
                                    "--database", str(self.db)])
        self.assertEqual(code, 2)
        self.assertIn("STALE_COMPLETED", out + err)

    def test_f05_valid_evidence_still_accepted_and_status_exit_0(self):
        c = self._reconciling()
        add_valid_evidence(self.store, self.ws, c)
        self.assertEqual(self._reconcile()[0], 0)
        code, out, _err = self._cli(["mission", "status", "--mission-id", self.mid,
                                     "--database", str(self.db)])
        self.assertEqual(code, 0)
        self.assertNotIn("STALE_COMPLETED", out)


if __name__ == "__main__":
    unittest.main()
