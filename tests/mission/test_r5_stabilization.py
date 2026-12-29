"""R5 engine stabilization regressions (R5-01, R5-02).

Deterministic only: no network, no model provider, no real REA server.
"""
import contextlib
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from hor.adapters.base import ProcessGone  # noqa: E402
from hor.cli import CliError, _validate_tasks, main  # noqa: E402
from hor.mission.runner import MissionRunner, _sqlite_transient  # noqa: E402
from hor.mission.states import GuardError, MissionState  # noqa: E402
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


class PostAudit2Tests(TxnBase):
    """R5-07: audit #2 corrections (F5 SQLite classification, F6 reopen gate,
    F7 artifact_dir on submit, F8 GuardError exit code)."""

    def _cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def _running(self, tid="A"):
        mid = self.store.create_mission("p2", self.tmp)
        self.store.add_task(mid, tid, tid, f"kerjakan {tid}", manifest_pos=0)
        self.store.mission_to(mid, MissionState.RUNNING, "owner", "tes")
        return mid

    def _run_with_claim_error(self, exc):
        mid = self._running()

        class _Failing(MissionStore):
            def claim(self, *a, **kw):
                raise exc

        failing = _Failing(self.db)
        try:
            r = MissionRunner(failing, _NullAdapter(), self.tmp, None, "hrt/x",
                              evidence_dir=os.path.join(self.tmp, "ev"))
            res = r.run(mid, max_tasks=2, deadline_s=30, task_timeout_s=5, heartbeat_s=1)
        finally:
            failing.close()
        return res, mid

    # ---------------------------------------------------------------- F5
    def test_no_such_table_is_material_blocked(self):
        res, mid = self._run_with_claim_error(sqlite3.OperationalError("no such table: tasks"))
        self.assertEqual(res.status, "BLOCKED")
        self.assertTrue(res.material_failure)
        self.assertIn("OperationalError", res.reason)
        self.assertIn("no such table: tasks", res.reason)
        self.assertEqual(self.store.get_mission(mid)["status"], "BLOCKED")
        self.assertEqual(self.store.get_task("A")["status"], "PENDING")

    def test_no_such_table_cli_exits_2(self):
        ws = Path(tempfile.mkdtemp(prefix="f5cli_"))
        db = ws / "m.db"
        code, out, _err = self._cli(["mission", "create", "--name", "m", "--workspace",
                                     str(ws), "--database", str(db), "--json"])
        self.assertEqual(code, 0)
        mid = json.loads(out)["mission_id"]
        st = MissionStore(db)
        st.add_task(mid, "A", "A", "kerjakan A", manifest_pos=0)
        st.mission_to(mid, MissionState.RUNNING, "owner", "tes")
        st.close()
        with mock.patch.object(MissionStore, "claim",
                               side_effect=sqlite3.OperationalError("no such table: tasks")):
            code, _out, err = self._cli(["mission", "start", "--mission-id", mid,
                                         "--database", str(db), "--max-tasks", "1"])
        self.assertEqual(code, 2, err)
        con = sqlite3.connect(db)
        status = con.execute("SELECT status FROM missions WHERE mission_id=?",
                             (mid,)).fetchone()[0]
        con.close()
        self.assertEqual(status, "BLOCKED")

    def test_readonly_database_is_material_blocked(self):
        res, mid = self._run_with_claim_error(
            sqlite3.OperationalError("attempt to write a readonly database"))
        self.assertEqual(res.status, "BLOCKED")
        self.assertTrue(res.material_failure)
        self.assertEqual(self.store.get_mission(mid)["status"], "BLOCKED")

    def test_disk_io_error_is_material_blocked(self):
        res, mid = self._run_with_claim_error(sqlite3.OperationalError("disk I/O error"))
        self.assertEqual(res.status, "BLOCKED")
        self.assertTrue(res.material_failure)
        self.assertEqual(self.store.get_mission(mid)["status"], "BLOCKED")

    def test_unpersisted_blocked_keeps_material_failure_and_notes(self):
        mid = self._running()
        with mock.patch.object(MissionStore, "claim",
                               side_effect=sqlite3.OperationalError("disk I/O error")), \
             mock.patch.object(MissionStore, "mission_to",
                               side_effect=sqlite3.OperationalError(
                                   "attempt to write a readonly database")):
            r = MissionRunner(self.store, _NullAdapter(), self.tmp, None, "hrt/x",
                              evidence_dir=os.path.join(self.tmp, "ev"))
            res = r.run(mid, max_tasks=2, deadline_s=30, task_timeout_s=5, heartbeat_s=1)
        self.assertEqual(res.status, "BLOCKED")
        self.assertTrue(res.material_failure)
        self.assertTrue(any("persist BLOCKED gagal" in n for n in res.notes), res.notes)
        self.assertEqual(self.store.get_mission(mid)["status"], "RUNNING")

    def test_locked_message_without_errorcode_stays_transient(self):
        res, mid = self._run_with_claim_error(sqlite3.OperationalError("database is locked"))
        self.assertEqual(res.status, "BOUNDED")
        self.assertFalse(res.material_failure)
        self.assertTrue(any("sqlite transient" in n for n in res.notes), res.notes)
        self.assertEqual(self.store.get_mission(mid)["status"], "RUNNING")
        self.assertEqual(self.store.get_task("A")["status"], "PENDING")

    def test_extended_busy_code_517_is_transient(self):
        exc = sqlite3.OperationalError("database is locked")
        exc.sqlite_errorcode = 517      # SQLITE_BUSY_SNAPSHOT (primary 5)
        res, mid = self._run_with_claim_error(exc)
        self.assertEqual(res.status, "BOUNDED")
        self.assertFalse(res.material_failure)
        self.assertEqual(self.store.get_mission(mid)["status"], "RUNNING")

    def test_errorcode_decides_over_message(self):
        exc = sqlite3.OperationalError("database is locked")
        exc.sqlite_errorcode = 1        # SQLITE_ERROR: not busy/locked
        res, mid = self._run_with_claim_error(exc)
        self.assertEqual(res.status, "BLOCKED")
        self.assertTrue(res.material_failure)

    # ---------------------------------------------------------------- F6
    def _blocked(self, mid):
        self.store.mission_to(mid, MissionState.BLOCKED, "runner", "uji reopen")

    def test_reopen_closes_dispatched_run_without_identity(self):
        """R5-07C: no identified worker -> owner reopen aborts the run and requeues."""
        mid = self._running()
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self._blocked(mid)
        status = self.store.reopen_mission(mid, "coba buka")
        self.assertEqual(status, "RUNNING")
        self.assertEqual(self.store.get_mission(mid)["status"], "RUNNING")
        run = self.store.get_run(c.run_id)
        self.assertIsNone(run["worker_pid"])
        self.assertEqual(run["status"], "ABORTED")
        self.assertEqual(self.store.get_task("A")["status"], "READY")
        self.assertEqual(self.store._con.execute(
            "SELECT COUNT(*) FROM leases WHERE task_id='A'").fetchone()[0], 0)
        c2 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.assertEqual(c2.attempt, 1)

    def test_reopen_refused_for_facts_unknown(self):
        mid = self._running()
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 424242, 1)
        self._blocked(mid)
        with mock.patch("hor.adapters.base.process_identity",
                        side_effect=ProcessGone(424242)):
            with self.assertRaises(StoreError) as cm:
                self.store.reopen_mission(mid, "coba buka")
        msg = str(cm.exception)
        self.assertIn("A", msg)
        self.assertIn(c.run_id, msg)
        self.assertIn("FACTS_UNKNOWN", msg)
        self.assertIn("424242", msg)
        self.assertEqual(self.store.get_mission(mid)["status"], "BLOCKED")

    def test_reopen_refused_for_live_owner_decides(self):
        mid = self._running()
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 12345, 1000)
        self._blocked(mid)
        with mock.patch("hor.adapters.base.process_identity", return_value=1000):
            with self.assertRaises(StoreError) as cm:
                self.store.reopen_mission(mid, "coba buka")
        msg = str(cm.exception)
        self.assertIn("OWNER_DECIDES", msg)
        self.assertIn("12345", msg)
        self.assertEqual(self.store.get_mission(mid)["status"], "BLOCKED")

    def test_reopen_allowed_for_resolved_by_owner(self):
        mid = self._running()
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 424242, 1)
        with mock.patch("hor.adapters.base.process_identity",
                        side_effect=ProcessGone(424242)):
            self.store.resolve_task(mid, "A", c.run_id, "cancel", "worker terbukti mati")
        self.assertEqual(self.store.get_run(c.run_id)["owner_decision"], "cancel")
        self._blocked(mid)
        with mock.patch("hor.adapters.base.process_identity",
                        side_effect=ProcessGone(424242)):
            status = self.store.reopen_mission(mid, "run sudah diputuskan owner")
        self.assertEqual(status, "RUNNING")
        self.assertEqual(self.store.get_mission(mid)["status"], "RUNNING")

    def test_reopen_allowed_for_rearm_safe(self):
        mid = self._running()
        self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)  # no dispatch marker
        self._blocked(mid)
        status = self.store.reopen_mission(mid, "belum pernah dispatch")
        self.assertEqual(status, "RUNNING")
        self.assertEqual(self.store.get_mission(mid)["status"], "RUNNING")

    # ---------------------------------------------------------------- F7
    def test_submit_fills_artifact_dir(self):
        ws = Path(tempfile.mkdtemp(prefix="sub_art_"))
        fake = ws / "fake_hermes.py"
        called = ws / "hermes_called.txt"
        tasks = [
            {"task_id": "A", "instruction": "Tulis A.txt berisi A:alpha", "deps": [],
             "expected_content": "A:alpha"},
            {"task_id": "B", "instruction": "Tulis B.txt dari A.txt berisi B:beta",
             "deps": ["A"], "expected_content": "B:beta"}]
        fake.write_text(
            "import json, pathlib, sys\n"
            "pathlib.Path(" + repr(str(called)) + ").write_text(' '.join(sys.argv[1:]), encoding='utf-8')\n"
            "print(json.dumps(" + repr({"tasks": tasks, "unresolved": []}) + "))\n",
            encoding="utf-8")
        if os.name == "nt":
            launcher = ws / "hermes_fake.cmd"
            launcher.write_text(f'@echo off\r\n"{sys.executable}" "{fake}" %*\r\n', encoding="utf-8")
        else:
            launcher = ws / "hermes_fake"
            launcher.write_text(f'#!{sys.executable}\nexec(open({str(fake)!r}).read())\n', encoding="utf-8")
            launcher.chmod(0o755)
        directive = ("1. Tulis A.txt berisi: A:alpha\n"
                     "2. Tulis B.txt dari A.txt berisi: B:beta\n")
        (ws / "directive.md").write_text(directive, encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONIOENCODING": "utf-8",
               "HOR_HERMES_CLI": f'"{launcher}"'}
        r = subprocess.run([sys.executable, "-m", "hor.cli", "mission", "submit",
                            "--workspace", str(ws), "--database", str(ws / "m.db"),
                            "--directive-file", str(ws / "directive.md"), "--json"],
                           cwd=str(ROOT), capture_output=True, text=True, timeout=180, env=env)
        self.assertTrue(called.is_file(), "Hermes palsu tidak terpanggil")
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        con = sqlite3.connect(ws / "m.db")
        rows = con.execute("SELECT task_id, artifact_dir FROM tasks "
                           "ORDER BY manifest_pos").fetchall()
        con.close()
        self.assertEqual([t for t, _ in rows], ["A", "B"])
        self.assertEqual([d for _, d in rows], [str(ws.resolve())] * 2)

    # ---------------------------------------------------------------- F8
    def test_guard_error_exits_2(self):
        with mock.patch.object(MissionStore, "reopen_mission",
                               side_effect=GuardError("guard uji")):
            code, _out, err = self._cli(["mission", "reopen", "--mission-id", "x",
                                         "--database", self.db, "--reason", "uji"])
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", err)
        self.assertIn("GuardError", err)


class _FakeLive:
    """Minimal in-process worker stand-in for the identity stage."""

    def __init__(self, pid=434343, created_ms=1797696267459):
        self.run_id = None
        self.pid = pid
        self.created_ms = created_ms
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class _SpawningAdapter:
    """Spawns an in-process stand-in; enough to reach record_identity."""
    kind = WorkerKind.OMP

    def __init__(self):
        self.live = None

    def spawn(self, req):
        self.live = _FakeLive()
        self.live.run_id = req.run_id
        return self.live

    def parse(self, *a, **kw):
        raise AssertionError("parse tidak boleh dipanggil")


class PostAudit3Tests(TxnBase):
    """R5-07B: audit #3 corrections (F1 SQLite classification on the
    dispatch->identity writes, F3 explicit database locked/busy fallback)."""

    def _cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def _running(self, tid="A"):
        mid = self.store.create_mission("p3", self.tmp)
        self.store.add_task(mid, tid, tid, f"kerjakan {tid}", manifest_pos=0)
        self.store.mission_to(mid, MissionState.RUNNING, "owner", "tes")
        return mid

    def _run_failing(self, method, exc):
        mid = self._running()
        adapter = _SpawningAdapter()
        with mock.patch.object(MissionStore, method, side_effect=exc):
            r = MissionRunner(self.store, adapter, self.tmp, None, "hrt/x",
                              evidence_dir=os.path.join(self.tmp, "ev"))
            res = r.run(mid, max_tasks=2, deadline_s=30, task_timeout_s=5, heartbeat_s=1)
        return res, mid, adapter

    # ---------------------------------------------------------------- F1
    def test_record_identity_readonly_is_material_blocked(self):
        res, mid, adapter = self._run_failing(
            "record_identity", sqlite3.OperationalError("attempt to write a readonly database"))
        self.assertEqual(res.status, "BLOCKED")
        self.assertTrue(res.material_failure)
        self.assertIn("OperationalError", res.reason)
        self.assertIn("attempt to write a readonly database", res.reason)
        self.assertTrue(adapter.live.cancelled, "worker harus dibatalkan")
        self.assertEqual(self.store.get_mission(mid)["status"], "BLOCKED")

    def test_record_identity_material_cli_exits_2(self):
        ws = Path(tempfile.mkdtemp(prefix="f1cli_"))
        db = ws / "m.db"
        code, out, _err = self._cli(["mission", "create", "--name", "m", "--workspace",
                                     str(ws), "--database", str(db), "--json"])
        self.assertEqual(code, 0)
        mid = json.loads(out)["mission_id"]
        st = MissionStore(db)
        st.add_task(mid, "A", "A", "kerjakan A", manifest_pos=0)
        st.mission_to(mid, MissionState.RUNNING, "owner", "tes")
        st.close()
        live = _FakeLive()
        with mock.patch("hor.adapters.omp.find_omp", return_value=["omp"]), \
             mock.patch("hor.adapters.omp.OmpAdapter.spawn", return_value=live), \
             mock.patch.object(MissionStore, "record_identity",
                               side_effect=sqlite3.OperationalError(
                                   "attempt to write a readonly database")):
            code, _out, err = self._cli(["mission", "start", "--mission-id", mid,
                                         "--database", str(db), "--max-tasks", "1"])
        self.assertEqual(code, 2, err)
        self.assertTrue(live.cancelled, "worker harus dibatalkan")
        con = sqlite3.connect(db)
        status = con.execute("SELECT status FROM missions WHERE mission_id=?",
                             (mid,)).fetchone()[0]
        con.close()
        self.assertEqual(status, "BLOCKED")

    def test_mark_dispatch_attempted_disk_io_is_material_blocked(self):
        res, mid, adapter = self._run_failing(
            "mark_dispatch_attempted", sqlite3.OperationalError("disk I/O error"))
        self.assertEqual(res.status, "BLOCKED")
        self.assertTrue(res.material_failure)
        self.assertIn("OperationalError", res.reason)
        self.assertIn("disk I/O error", res.reason)
        self.assertIsNone(adapter.live, "worker tidak boleh di-spawn sesudah marker gagal")
        self.assertEqual(self.store.get_mission(mid)["status"], "BLOCKED")

    def test_persist_manifest_sqlite_error_is_material_blocked(self):
        mid = self._running()
        adapter = _SpawningAdapter()
        with mock.patch.object(MissionRunner, "_persist_manifest",
                               side_effect=sqlite3.OperationalError("disk I/O error")):
            r = MissionRunner(self.store, adapter, self.tmp, None, "hrt/x",
                              evidence_dir=os.path.join(self.tmp, "ev"))
            res = r.run(mid, max_tasks=2, deadline_s=30, task_timeout_s=5, heartbeat_s=1)
        self.assertEqual(res.status, "BLOCKED")
        self.assertTrue(res.material_failure)
        self.assertIn("OperationalError", res.reason)
        self.assertIsNone(adapter.live)
        self.assertEqual(self.store.get_mission(mid)["status"], "BLOCKED")

    def test_record_identity_locked_stays_bounded(self):
        res, mid, adapter = self._run_failing(
            "record_identity", sqlite3.OperationalError("database is locked"))
        self.assertEqual(res.status, "BOUNDED")
        self.assertFalse(res.material_failure)
        self.assertTrue(any("sqlite transient" in n for n in res.notes), res.notes)
        self.assertTrue(adapter.live.cancelled, "worker harus dibatalkan")
        self.assertEqual(self.store.get_mission(mid)["status"], "RUNNING")

    def test_material_failure_survives_mark_run_facts_failure(self):
        mid = self._running()
        adapter = _SpawningAdapter()
        with mock.patch.object(MissionStore, "record_identity",
                               side_effect=sqlite3.OperationalError("disk I/O error")), \
             mock.patch.object(MissionStore, "mark_run_facts",
                               side_effect=sqlite3.OperationalError(
                                   "attempt to write a readonly database")):
            r = MissionRunner(self.store, adapter, self.tmp, None, "hrt/x",
                              evidence_dir=os.path.join(self.tmp, "ev"))
            res = r.run(mid, max_tasks=2, deadline_s=30, task_timeout_s=5, heartbeat_s=1)
        self.assertEqual(res.status, "BLOCKED")
        self.assertTrue(res.material_failure)
        self.assertTrue(any("mark_run_facts" in n for n in res.notes), res.notes)
        self.assertEqual(self.store.get_mission(mid)["status"], "BLOCKED")

    # ---------------------------------------------------------------- F3
    def test_fallback_requires_database_lock_or_busy(self):
        self.assertFalse(_sqlite_transient(
            sqlite3.OperationalError("no such table: busy_tasks")))
        self.assertTrue(_sqlite_transient(
            sqlite3.OperationalError("database is locked")))
        self.assertTrue(_sqlite_transient(
            sqlite3.OperationalError("database table is locked")))
        self.assertTrue(_sqlite_transient(
            sqlite3.OperationalError("database is busy")))

    def test_no_such_table_busy_tasks_is_material_through_runner(self):
        res, mid, adapter = self._run_failing(
            "claim", sqlite3.OperationalError("no such table: busy_tasks"))
        self.assertEqual(res.status, "BLOCKED")
        self.assertTrue(res.material_failure)
        self.assertEqual(self.store.get_mission(mid)["status"], "BLOCKED")


class PostAudit4Tests(TxnBase):
    """R5-07C: audit #4 corrections (F5 residual)."""

    def _cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def _running(self, tid="A"):
        mid = self.store.create_mission("p4", self.tmp)
        self.store.add_task(mid, tid, tid, f"kerjakan {tid}", manifest_pos=0)
        self.store.mission_to(mid, MissionState.RUNNING, "owner", "tes")
        return mid

    class _Busy(sqlite3.OperationalError):
        sqlite_errorcode = 5

    def _run_transient(self, tid, method, exc):
        mid = self._running(tid)
        adapter = _SpawningAdapter()
        orig = MissionStore.mark_run_facts
        calls = []

        def spy(store_self, *a, **kw):
            calls.append((a, kw))
            return orig(store_self, *a, **kw)

        target = MissionRunner if method == "_persist_manifest" else MissionStore
        with mock.patch.object(target, method, side_effect=exc), \
             mock.patch.object(MissionStore, "mark_run_facts", new=spy):
            r = MissionRunner(self.store, adapter, self.tmp, None, "hrt/x",
                              evidence_dir=os.path.join(self.tmp, "ev"))
            res = r.run(mid, max_tasks=2, deadline_s=30, task_timeout_s=5, heartbeat_s=1)
        return res, mid, calls

    # ---------------------------------------------------------------- T1
    def test_transient_post_claim_persists_run_facts(self):
        for n, method in enumerate(("mark_dispatch_attempted", "_persist_manifest",
                                    "record_identity")):
            tid = f"T{n}"
            with self.subTest(method=method):
                res, mid, calls = self._run_transient(
                    tid, method, self._Busy("database is locked"))
                self.assertEqual(res.status, "BOUNDED", res.reason)
                self.assertFalse(res.material_failure)
                self.assertEqual(self.store.get_mission(mid)["status"], "RUNNING")
                self.assertTrue(calls, f"mark_run_facts tidak dipanggil untuk {method}")
                run = self.store._con.execute(
                    "SELECT status, error FROM runs WHERE task_id=?", (tid,)).fetchone()
                self.assertNotEqual(run["status"], "DISPATCHED",
                                    "run tanpa worker tidak boleh tetap in-flight")
                self.assertIn("tertunda (database)", run["error"] or "")
                status = self.store.get_task(tid)["status"]
                self.assertIn(status, ("READY", "PENDING"), "task harus bisa diklaim ulang")

    # ---------------------------------------------------------------- T2
    def test_non_sqlite_identity_error_is_material_blocked(self):
        mid = self._running()
        adapter = _SpawningAdapter()
        with mock.patch.object(MissionStore, "record_identity",
                               side_effect=StoreError("fencing token bukan aktif")):
            r = MissionRunner(self.store, adapter, self.tmp, None, "hrt/x",
                              evidence_dir=os.path.join(self.tmp, "ev"))
            res = r.run(mid, max_tasks=2, deadline_s=30, task_timeout_s=5, heartbeat_s=1)
        self.assertEqual(res.status, "BLOCKED")
        self.assertTrue(res.material_failure)
        self.assertIn("fencing token bukan aktif", res.reason)
        self.assertTrue(adapter.live.cancelled, "worker harus dibatalkan")
        self.assertEqual(self.store.get_mission(mid)["status"], "BLOCKED")

    def test_non_sqlite_identity_error_cli_exits_2(self):
        ws = Path(tempfile.mkdtemp(prefix="t2cli_"))
        db = ws / "m.db"
        code, out, _err = self._cli(["mission", "create", "--name", "m", "--workspace",
                                     str(ws), "--database", str(db), "--json"])
        self.assertEqual(code, 0)
        mid = json.loads(out)["mission_id"]
        st = MissionStore(db)
        st.add_task(mid, "A", "A", "kerjakan A", manifest_pos=0)
        st.mission_to(mid, MissionState.RUNNING, "owner", "tes")
        st.close()
        live = _FakeLive()
        with mock.patch("hor.adapters.omp.find_omp", return_value=["omp"]), \
             mock.patch("hor.adapters.omp.OmpAdapter.spawn", return_value=live), \
             mock.patch.object(MissionStore, "record_identity",
                               side_effect=StoreError("fencing token bukan aktif")):
            code, _out, err = self._cli(["mission", "start", "--mission-id", mid,
                                         "--database", str(db), "--max-tasks", "1"])
        self.assertEqual(code, 2, err)
        con = sqlite3.connect(db)
        status = con.execute("SELECT status FROM missions WHERE mission_id=?",
                             (mid,)).fetchone()[0]
        con.close()
        self.assertEqual(status, "BLOCKED")

    # ---------------------------------------------------------------- T3
    def test_reopen_aborts_dispatched_run_without_worker(self):
        mid = self._running()
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.mission_to(mid, MissionState.BLOCKED, "runner", "material")
        with mock.patch("hor.adapters.base.process_identity") as pi:
            self.assertEqual(self.store.reopen_mission(mid, "owner lanjut", "owner"), "RUNNING")
            pi.assert_not_called()
        self.assertEqual(self.store.get_run(c.run_id)["status"], "ABORTED")
        self.assertIsNone(self.store.get_run(c.run_id)["worker_pid"])
        self.assertEqual(self.store.get_task("A")["status"], "READY")
        ev = self.store._con.execute(
            "SELECT actor, detail FROM events WHERE kind='resolution' AND mission_id=? "
            "ORDER BY event_id DESC LIMIT 1", (mid,)).fetchone()
        self.assertEqual(ev["actor"], "owner")
        self.assertIn("owner lanjut", ev["detail"])
        c2 = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.assertEqual(c2.task_id, "A")

    def test_reopen_still_refuses_run_with_recorded_worker(self):
        mid = self._running()
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 424242, 1)
        self.store.mission_to(mid, MissionState.BLOCKED, "runner", "material")
        with mock.patch("hor.adapters.base.process_identity",
                        side_effect=ProcessGone(424242)):
            with self.assertRaises(StoreError):
                self.store.reopen_mission(mid, "coba buka")
        self.assertEqual(self.store.get_mission(mid)["status"], "BLOCKED")
        self.assertEqual(self.store.get_task("A")["status"], "RUNNING")


if __name__ == "__main__":
    unittest.main()
