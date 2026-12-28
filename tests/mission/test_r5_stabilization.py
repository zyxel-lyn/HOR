"""R5 engine stabilization regressions (R5-01, R5-02).

Deterministic only: no network, no model provider, no real REA server.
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

from hor.cli import CliError, _validate_tasks, main  # noqa: E402
from hor.mission.runner import MissionRunner  # noqa: E402
from hor.mission.states import MissionState  # noqa: E402
from hor.mission.store import (BudgetExhausted, ClaimContention, MissionStore,  # noqa: E402
                               RunFacts, StoreError)
from hor.mission.worker import WorkerKind  # noqa: E402


class _NullAdapter:
    """No worker is spawned: these tests never dispatch."""
    kind = WorkerKind.OMP


class TxnBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hor_r5_")
        self.db = os.path.join(self.tmp, "mission.db")
        self.store = MissionStore(self.db)

    def tearDown(self):
        self.store.close()


class SavepointNestingTests(TxnBase):
    """R5-01: immediate() must be nesting-safe (SAVEPOINT inside an open txn)."""

    def test_inner_failure_rolls_back_only_inner_scope(self):
        mid = self.store.create_mission("nested", self.tmp)
        with self.store.immediate():
            self.store.add_task(mid, "A", "A", "do A")
            self.store._event("outer_marker", "runner", mission_id=mid, detail="kept")
            with self.assertRaises(StoreError):
                with self.store.immediate():
                    self.store.add_task(mid, "B", "B", "do B")
                    # an unknown dependency aborts the inner scope
                    self.store.add_task(mid, "C", "C", "do C", deps=["NOPE"])
        ids = [r["task_id"] for r in self.store.tasks(mid)]
        self.assertEqual(ids, ["A"])
        self.assertFalse(self.store._con.in_transaction)
        kept = self.store._con.execute(
            "SELECT COUNT(*) FROM events WHERE kind='outer_marker'").fetchone()[0]
        self.assertEqual(kept, 1)

    def test_outer_failure_rolls_back_all_inner_work(self):
        with self.assertRaises(RuntimeError):
            with self.store.immediate():
                mid = self.store.create_mission("outer", self.tmp)
                self.store.add_task(mid, "A", "A", "do A")
                raise RuntimeError("boom")
        for table in ("missions", "tasks", "events"):
            n = self.store._con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            self.assertEqual(n, 0, table)
        self.assertFalse(self.store._con.in_transaction)

    def test_nested_scopes_commit_independently(self):
        mid = self.store.create_mission("names", self.tmp)
        before = self.store._savepoint_n
        with self.store.immediate():
            with self.store.immediate():
                self.store.add_task(mid, "A", "A", "do A")
            with self.store.immediate():
                self.store.add_task(mid, "B", "B", "do B")
        self.assertGreater(self.store._savepoint_n, before)
        self.assertEqual([r["task_id"] for r in self.store.tasks(mid)], ["A", "B"])
        self.assertFalse(self.store._con.in_transaction)


class ClaimClassificationTests(TxnBase):
    """R5-01: material failure, lease contention and budget exhaustion differ."""

    def _running_mission(self, *tids):
        mid = self.store.create_mission("c", self.tmp)
        for t in tids:
            self.store.add_task(mid, t, t, f"kerjakan {t}", manifest_pos=0)
        self.store.mission_to(mid, MissionState.RUNNING, "owner", "tes")
        return mid

    def test_deadline_and_budget_are_budget_exhausted(self):
        mid = self.store.create_mission("b", self.tmp, max_tasks=0)
        self.store.add_task(mid, "A", "A", "kerjakan A")
        self.store.mission_to(mid, MissionState.RUNNING, "owner", "tes")
        with self.assertRaises(BudgetExhausted):
            self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)

    def test_attempts_exhausted_is_material_not_budget(self):
        mid = self._running_mission("A")
        self.store._con.execute("UPDATE tasks SET attempts=max_attempts WHERE task_id='A'")
        self.store._con.commit()
        with self.assertRaises(StoreError) as cm:
            self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.assertNotIsInstance(cm.exception, BudgetExhausted)

    def test_active_lease_elsewhere_is_contention_not_material(self):
        mid = self._running_mission("A")
        self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        with self.assertRaises(ClaimContention):
            self.store.claim("A", owner_pid=2, owner_created_epoch_ms=2)

    def test_dependency_not_verified_is_contention(self):
        mid = self.store.create_mission("c", self.tmp)
        self.store.add_task(mid, "A", "A", "kerjakan A")
        self.store.add_task(mid, "B", "B", "kerjakan B", deps=["A"])
        self.store.mission_to(mid, MissionState.RUNNING, "owner", "tes")
        with self.assertRaises(ClaimContention):
            self.store.claim("B", owner_pid=1, owner_created_epoch_ms=1)

    def test_runner_contention_keeps_mission_running(self):
        """A transient refusal is not material: the mission stays RUNNING."""
        mid = self._running_mission("A")

        class _Contended(MissionStore):
            def claim(self, *a, **kw):
                raise ClaimContention("task masih di-lease sampai 2999-01-01T00:00:00Z")

        contended = _Contended(self.db)
        try:
            r = MissionRunner(contended, _NullAdapter(), self.tmp, None, "hrt/x",
                              evidence_dir=os.path.join(self.tmp, "ev"))
            res = r.run(mid, max_tasks=2, deadline_s=30, task_timeout_s=5, heartbeat_s=1)
            self.assertEqual(res.status, "BOUNDED")
            self.assertFalse(res.material_failure)
            self.assertEqual(contended.get_mission(mid)["status"], "RUNNING")
            self.assertEqual(contended.get_task("A")["status"], "PENDING")
        finally:
            contended.close()

    def test_runner_material_claim_failure_persists_blocked(self):
        mid = self._running_mission("A")
        # A legacy database may still hold a non-integer budget (pre-R5-01).
        self.store._con.execute("UPDATE tasks SET max_attempts='banana' WHERE task_id='A'")
        self.store._con.commit()
        r = MissionRunner(self.store, _NullAdapter(), self.tmp, None, "hrt/x",
                          evidence_dir=os.path.join(self.tmp, "ev"))
        res = r.run(mid, max_tasks=2, deadline_s=30, task_timeout_s=5, heartbeat_s=1)
        self.assertEqual(res.status, "BLOCKED")
        self.assertTrue(res.material_failure)
        self.assertEqual(self.store.get_mission(mid)["status"], "BLOCKED")


class B26InspectionPolicyTests(TxnBase):
    """R5-02: the persisted policy is the gate; no manifest can weaken it."""

    def test_manifest_true_is_persisted_as_integer_1(self):
        mid = self.store.create_mission_with_tasks("b26", self.tmp, [
            {"task_id": "A", "instruction": "tulis A.txt", "inspection_required": True}])
        self.assertEqual(self.store.get_task("A")["inspection_required"], 1)

    def test_manifest_missing_field_defaults_to_false(self):
        mid = self.store.create_mission_with_tasks("d", self.tmp, [
            {"task_id": "A", "instruction": "tulis A.txt"}])
        self.assertEqual(self.store.get_task("A")["inspection_required"], 0)

    def test_non_boolean_policy_is_rejected_before_anything_is_written(self):
        with self.assertRaises(CliError):
            _validate_tasks([{"task_id": "A", "instruction": "x", "inspection_required": "true"}])
        with self.assertRaises(StoreError):
            self.store.add_task("nope", "A", "A", "x", inspection_required="true")

    def test_cli_manifest_true_lands_in_the_database(self):
        import contextlib, io, json
        ws = Path(tempfile.mkdtemp(prefix="b26cli_"))
        (ws / "manifest.json").write_text(json.dumps({"tasks": [
            {"task_id": "A", "instruction": "tulis A.txt", "inspection_required": True}]}),
            encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["mission", "create", "--name", "b26", "--workspace", str(ws),
                         "--database", str(ws / "m.db"), "--manifest", str(ws / "manifest.json"),
                         "--json"])
        self.assertEqual(code, 0)
        con = sqlite3.connect(ws / "m.db")
        self.assertEqual(con.execute(
            "SELECT inspection_required FROM tasks WHERE task_id='A'").fetchone()[0], 1)

    def _verified(self, tid):
        """Drives one task to VERIFIED through the real store lifecycle."""
        self.store._con.execute("UPDATE tasks SET inspection_required=1 WHERE task_id=?", (tid,))
        self.store._con.commit()
        if self.store.get_mission(self.store.get_task(tid)["mission_id"])["status"] != "RUNNING":
            self.store.mission_to(self.store.get_task(tid)["mission_id"], MissionState.RUNNING,
                                  "owner", "tes")
        c = self.store.claim(tid, owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 100, 1000)
        art = Path(self.tmp) / f"{tid}.txt"
        art.write_text("isi artefak", encoding="utf-8")
        self.store.finish_run(c.run_id, c.fencing_token, RunFacts(0, True, "stop", answer="ok"))
        self.store.verify_and_attach(tid, c.run_id, c.fencing_token, {
            "machine_ok": True, "semantic_ok": True, "verifier": "rev",
            "artifact_path": str(art), "artifact_sha256": hashlib.sha256(art.read_bytes()).hexdigest()})
        return c

    def test_missing_manifest_cannot_drop_a_required_inspection(self):
        mid = self.store.create_mission_with_tasks("g", self.tmp, [
            {"task_id": "A", "instruction": "x", "inspection_required": True}])
        self._verified("A")
        r = MissionRunner(self.store, _NullAdapter(), self.tmp, None, "hrt/x",
                          evidence_dir=os.path.join(self.tmp, "no_manifest_here"))
        self.assertEqual(r._missing_required_inspections(mid), ["A"])

    def test_foreign_manifest_cannot_drop_a_required_inspection(self):
        mid = self.store.create_mission_with_tasks("g2", self.tmp, [
            {"task_id": "A", "instruction": "x", "inspection_required": True}])
        self._verified("A")
        ev = Path(self.tmp) / "ev_foreign"
        (ev / "manifests").mkdir(parents=True, exist_ok=True)
        (ev / "manifests" / "x.json").write_text('{"task_id":"A","inspection_required":false}',
                                                 encoding="utf-8")
        r = MissionRunner(self.store, _NullAdapter(), self.tmp, None, "hrt/x", evidence_dir=str(ev))
        self.assertEqual(r._missing_required_inspections(mid), ["A"])

    def test_corrupt_manifest_does_not_break_or_lower_the_gate(self):
        mid = self.store.create_mission_with_tasks("g3", self.tmp, [
            {"task_id": "A", "instruction": "x", "inspection_required": True}])
        self._verified("A")
        ev = Path(self.tmp) / "ev_corrupt"
        (ev / "manifests").mkdir(parents=True, exist_ok=True)
        (ev / "manifests" / "bad.json").write_text("{not json", encoding="utf-8")
        r = MissionRunner(self.store, _NullAdapter(), self.tmp, None, "hrt/x", evidence_dir=str(ev))
        self.assertEqual(r._missing_required_inspections(mid), ["A"])

    def test_evidence_from_another_mission_does_not_satisfy_the_gate(self):
        mid = self.store.create_mission_with_tasks("g4", self.tmp, [
            {"task_id": "A", "instruction": "x", "inspection_required": True}])
        self._verified("A")
        other = self.store.create_mission("other", self.tmp)
        self.store.add_task(other, "Z", "Z", "x")
        self.store._con.execute(
            "INSERT INTO evidence (evidence_id,task_id,run_id,mission_id,kind,path,sha256,source,"
            "fencing_token,created_at,note) VALUES ('e1','Z',NULL,?,'rea_inspection','p','s','rea',1,"
            "'2026-01-01T00:00:00Z',NULL)", (other,))
        self.store._con.commit()
        r = MissionRunner(self.store, _NullAdapter(), self.tmp, None, "hrt/x",
                          evidence_dir=os.path.join(self.tmp, "ev"))
        self.assertEqual(r._missing_required_inspections(mid), ["A"])

    def test_inspection_evidence_in_the_same_mission_satisfies_the_gate(self):
        mid = self.store.create_mission_with_tasks("g5", self.tmp, [
            {"task_id": "A", "instruction": "x", "inspection_required": True}])
        c = self._verified("A")
        self.store.add_evidence(c.run_id, c.fencing_token, "rea_inspection", "p", "s", "rea",
                                note="ok")
        r = MissionRunner(self.store, _NullAdapter(), self.tmp, None, "hrt/x",
                          evidence_dir=os.path.join(self.tmp, "ev"))
        self.assertEqual(r._missing_required_inspections(mid), [])

    def test_evidence_without_a_run_of_this_task_does_not_satisfy_the_gate(self):
        """Audit finding: a rea_inspection row with NULL/foreign run_id must not count."""
        mid = self.store.create_mission_with_tasks("g6", self.tmp, [
            {"task_id": "A", "instruction": "x", "inspection_required": True}])
        self._verified("A")
        self.store._con.execute(
            "INSERT INTO evidence (evidence_id,task_id,run_id,mission_id,kind,path,sha256,source,"
            "fencing_token,created_at,note) VALUES ('e2','A',NULL,?,'rea_inspection','p','s','rea',1,"
            "'2026-01-01T00:00:00Z',NULL)", (mid,))
        self.store._con.commit()
        r = MissionRunner(self.store, _NullAdapter(), self.tmp, None, "hrt/x",
                          evidence_dir=os.path.join(self.tmp, "ev"))
        self.assertEqual(r._missing_required_inspections(mid), ["A"])


class ClaimRefusalCliTests(unittest.TestCase):
    """R5-01: the CLI reports the three claim outcomes with distinct exits."""

    def _mission(self, *tids, max_tasks=None, legacy_banana=False):
        ws = Path(tempfile.mkdtemp(prefix="cli_r5_"))
        db = ws / "m.db"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["mission", "create", "--name", "m", "--workspace", str(ws),
                         "--database", str(db), "--json"])
        self.assertEqual(code, 0)
        mid = json.loads(buf.getvalue())["mission_id"]
        st = MissionStore(db)
        for i, tid in enumerate(tids):
            st.add_task(mid, tid, tid, f"kerjakan {tid}", manifest_pos=i)
        st.mission_to(mid, MissionState.RUNNING, "owner", "tes")
        st.close()
        con = sqlite3.connect(db)
        if legacy_banana:
            con.execute("UPDATE tasks SET max_attempts='banana' WHERE task_id=?", (tids[0],))
        if max_tasks is not None:
            con.execute("UPDATE missions SET max_tasks=?", (max_tasks,))
        con.commit()
        con.close()
        return mid, db

    def _start(self, mid, db):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["mission", "start", "--mission-id", mid, "--database", str(db)])
        con = sqlite3.connect(db)
        status = con.execute("SELECT status FROM missions").fetchone()[0]
        con.close()
        return code, status

    def test_material_refusal_persists_blocked_and_exits_2(self):
        mid, db = self._mission("A", legacy_banana=True)
        code, status = self._start(mid, db)
        self.assertEqual(code, 2)
        self.assertEqual(status, "BLOCKED")

    def test_exhausted_budget_is_bounded_and_exits_0(self):
        mid, db = self._mission("A", max_tasks=0)
        code, status = self._start(mid, db)
        self.assertEqual(code, 0)
        self.assertEqual(status, "RUNNING")

    def test_invalid_manifest_exits_1_without_writing(self):
        ws = Path(tempfile.mkdtemp(prefix="cli_bad_"))
        mf = ws / "manifest.json"
        mf.write_text(json.dumps({"tasks": [{"task_id": "A", "instruction": "x",
                                            "max_attempts": "banana"}]}), encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            code = main(["mission", "create", "--name", "m", "--workspace", str(ws),
                         "--database", str(ws / "m.db"), "--manifest", str(mf)])
        self.assertEqual(code, 1)
        self.assertFalse((ws / "m.db").exists())

class PostAuditFindingsTests(unittest.TestCase):
    """R5 corrections raised by the independent audit (2026-12-28)."""

    def _cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_negative_max_tasks_is_a_usage_error_not_a_traceback(self):
        ws = Path(tempfile.mkdtemp(prefix="cli_neg_"))
        code, _out, err = self._cli(["mission", "create", "--name", "neg",
                                     "--workspace", str(ws), "--database", str(ws / "m.db"),
                                     "--max-tasks", "-1"])
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)
        self.assertIn("max_tasks", err)

    def test_submit_is_atomic_when_a_late_task_is_invalid(self):
        ws = Path(tempfile.mkdtemp(prefix="sub_atomic_"))
        mf = ws / "manifest.json"
        mf.write_text(json.dumps({"tasks": [
            {"task_id": "A", "instruction": "do A", "expected_content": "x"},
            {"task_id": "B", "instruction": "do B", "deps": ["A"],
             "max_attempts": "banana"}]}), encoding="utf-8")
        db = ws / "m.db"
        code, _out, err = self._cli(["mission", "create", "--name", "m",
                                     "--workspace", str(ws), "--database", str(db),
                                     "--manifest", str(mf)])
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)
        self.assertFalse(db.exists())


class TransientContentionTests(TxnBase):
    """Audit #1: a transient refusal never parks a RUNNING mission in BLOCKED."""

    def _running(self, tid="A"):
        mid = self.store.create_mission("t", self.tmp)
        self.store.add_task(mid, tid, tid, f"kerjakan {tid}", manifest_pos=0)
        self.store.mission_to(mid, MissionState.RUNNING, "owner", "tes")
        return mid

    def test_mission_not_running_is_contention_not_material(self):
        mid = self.store.create_mission("p", self.tmp)
        self.store.add_task(mid, "A", "A", "kerjakan A", manifest_pos=0)
        self.store.mission_to(mid, MissionState.RUNNING, "owner", "mulai")
        self.store.mission_to(mid, MissionState.PAUSED, "owner", "jeda")
        with self.assertRaises(ClaimContention) as cm:
            self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.assertNotIsInstance(cm.exception, BudgetExhausted)

    def test_locked_database_keeps_mission_running(self):
        mid = self._running()

        class _Locked(MissionStore):
            def claim(self, *a, **kw):
                raise sqlite3.OperationalError("database is locked")

        locked = _Locked(self.db)
        try:
            r = MissionRunner(locked, _NullAdapter(), self.tmp, None, "hrt/x",
                              evidence_dir=os.path.join(self.tmp, "ev"))
            res = r.run(mid, max_tasks=2, deadline_s=30, task_timeout_s=5, heartbeat_s=1)
            self.assertFalse(res.material_failure)
            self.assertEqual(res.status, "BOUNDED")
            self.assertEqual(locked.get_mission(mid)["status"], "RUNNING")
            self.assertEqual(locked.get_task("A")["status"], "PENDING")
            self.assertTrue(any("sqlite" in n for n in res.notes), res.notes)
        finally:
            locked.close()


class BlockedMissionRecoveryTests(TxnBase):
    """Audit #2: BLOCKED is a holding state with a documented owner way out."""

    def _cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def _blocked(self):
        mid = self.store.create_mission("b", self.tmp)
        self.store.add_task(mid, "A", "A", "kerjakan A", manifest_pos=0)
        self.store.mission_to(mid, MissionState.RUNNING, "owner", "tes")
        self.store.mission_to(mid, MissionState.BLOCKED, "runner", "claim ditolak material")
        return mid

    def test_reopen_needs_an_explicit_reason(self):
        mid = self._blocked()
        with self.assertRaises(StoreError):
            self.store.reopen_mission(mid, "   ")
        with self.assertRaises(StoreError):
            self.store.reopen_mission(mid, "alasan", actor="runner")
        self.assertEqual(self.store.get_mission(mid)["status"], "BLOCKED")

    def test_reopen_only_applies_to_blocked(self):
        mid = self.store.create_mission("r", self.tmp)
        self.store.add_task(mid, "A", "A", "kerjakan A", manifest_pos=0)
        self.store.mission_to(mid, MissionState.RUNNING, "owner", "tes")
        with self.assertRaises(StoreError):
            self.store.reopen_mission(mid, "tidak perlu")

    def test_cli_reopen_records_an_owner_resolution_event(self):
        mid = self._blocked()
        code, out, err = self._cli(["mission", "reopen", "--mission-id", mid,
                                    "--database", self.db, "--reason", "perbaiki task"])
        self.assertEqual(code, 0, err)
        self.assertIn("BLOCKED -> RUNNING", out)
        self.assertEqual(self.store.get_mission(mid)["status"], "RUNNING")
        row = self.store._con.execute(
            "SELECT actor, detail FROM events WHERE kind='resolution' AND mission_id=?",
            (mid,)).fetchone()
        self.assertEqual(row["actor"], "owner")
        self.assertIn("perbaiki task", row["detail"])

    def test_start_refusal_names_the_real_recovery_command(self):
        mid = self._blocked()
        code, out, err = self._cli(["mission", "start", "--mission-id", mid,
                                    "--database", self.db, "--max-tasks", "1"])
        self.assertEqual(code, 2)
        self.assertIn("mission reopen", out + err)


if __name__ == "__main__":
    unittest.main()
