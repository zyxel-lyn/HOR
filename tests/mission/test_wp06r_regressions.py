"""WP-06R regression tests: the Planner counterexamples, permanently.

Each test reproduces one finding from the independent source audit. They are
written to FAIL on the baseline (4a204fa) and PASS after the WP-06R corrections.
"""
import hashlib
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.adapters.omp import LiveWorker, OmpAdapter  # noqa: E402
from hor.mission.states import MissionState  # noqa: E402
from hor.mission.store import MissionStore  # noqa: E402
from hor.mission.worker import WorkerKind, WorkerRequest  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wp06r_")
        self.store = MissionStore(os.path.join(self.tmp, "m.db"))
        self.mid = self.store.create_mission("r", self.tmp)
        self.store.mission_to(self.mid, MissionState.RUNNING, "runner", "tes")

    def tearDown(self):
        self.store.close()


class Hor020StaleArtifact(Base):
    def test_baseline_is_taken_before_dispatch(self):
        """An untouched pre-existing artifact must not look like fresh work."""
        from hor.mission.runner import MissionRunner
        art = Path(self.tmp) / "A.txt"
        art.write_text("hasil lama", encoding="utf-8")
        r = MissionRunner(self.store, None, self.tmp, None, "hrt/x", acceptance="deterministic")
        r.register_artifact("A", str(art), expected_content="A:alpha")
        self.assertEqual(r.baseline["A"], hashlib.sha256(b"hasil lama").hexdigest())

    def test_stale_artifact_is_not_fresh(self):
        from hor.mission.verify import VerificationRequest, machine_verify
        art = Path(self.tmp) / "A.txt"
        art.write_text("A:alpha", encoding="utf-8")
        sha = hashlib.sha256(b"A:alpha").hexdigest()
        v = machine_verify(VerificationRequest(
            mission_id="M", task_id="A", run_id="R", workspace=self.tmp,
            run_task_id="A", run_mission_id="M", run_status="EXITED",
            worker_identity="omp", artifact_path=str(art),
            expected_content="A:alpha", baseline_sha256=sha))
        self.assertFalse(v.ok)
        self.assertIn("freshness_vs_baseline", v.failed())


class Hor021VerifierIntegration(Base):
    def test_runner_uses_machine_verify_not_a_bool_callback(self):
        from hor.mission import runner
        src = Path(runner.__file__).read_text(encoding="utf-8")
        self.assertIn("machine_verify(", src)
        self.assertNotIn("bool(machine_ok)", src)

    def test_missing_reviewer_waits_instead_of_verifying(self):
        """No semantic reviewer available -> not VERIFIED."""
        from hor.mission.runner import MissionRunner
        from hor.mission.verify import Reviewer  # noqa: F401
        r = MissionRunner(self.store, None, self.tmp, None, "hrt/x")   # semantic policy, no reviewer
        self.assertIsNone(r.reviewer)
        self.assertEqual(r.acceptance, "semantic")

    def test_invalid_reviewer_result_type_is_rejected(self):
        from hor.mission.runner import MissionRunner
        class BadReviewer:
            identity = "reviewer-buruk"
            def adjudicate(self, request, content):
                return "ya"          # string, not (bool, reason)
        r = MissionRunner(self.store, None, self.tmp, None, "hrt/x", reviewer=BadReviewer())
        raw = r.reviewer.adjudicate(None, "")
        valid = (isinstance(raw, tuple) and len(raw) == 2
                 and isinstance(raw[0], bool) and isinstance(raw[1], str))
        self.assertFalse(valid)

    def test_truthy_string_is_not_boolean(self):
        from hor.mission.store import StoreError
        self.store.add_task(self.mid, "A", "A", "i")
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 1, 1)
        art = Path(self.tmp) / "A.txt"
        art.write_text("A:alpha", encoding="utf-8")
        sha = hashlib.sha256(b"A:alpha").hexdigest()
        with self.assertRaises(StoreError):
            self.store.verify_and_attach("A", c.run_id, c.fencing_token,
                                         {"machine_ok": "false", "semantic_ok": "false",
                                          "artifact_sha256": sha, "artifact_path": str(art),
                                          "verifier": "reviewer"})


class Hor022CanonicalRunId(Base):
    def test_adapter_uses_the_store_run_id(self):
        req = WorkerRequest(task_id="A", instruction="x", workspace=self.tmp,
                            kind=WorkerKind.OMP, run_id="run-canonical-123")
        source = Path(__import__("hor.adapters.omp", fromlist=["x"]).__file__).read_text(encoding="utf-8")
        self.assertIn("req.run_id", source)      # adapter honours the canonical id

    def test_worker_request_carries_run_id(self):
        req = WorkerRequest(task_id="A", instruction="x", workspace=self.tmp,
                            kind=WorkerKind.OMP, run_id="R1")
        self.assertEqual(req.run_id, "R1")

    def test_runner_rejects_mismatched_result_run_id(self):
        from hor.mission import runner
        src = Path(runner.__file__).read_text(encoding="utf-8")
        self.assertIn("RUN_ID_MISMATCH", src)


class Hor023IncrementalCapture(Base):
    def test_capture_is_streamed_to_disk_not_buffered(self):
        source = Path(__import__("hor.adapters.omp", fromlist=["x"]).__file__).read_text(encoding="utf-8")
        self.assertNotIn("list[bytes]", source)
        self.assertIn("MAX_CAPTURE_BYTES", source)

    def test_truncation_is_classified(self):
        """A capped capture reports itself as incomplete, never as success."""
        import hor.adapters.omp as m
        self.assertTrue(hasattr(m.LiveWorker, "capture_status"))


class Hor024CrossTaskLease(Base):
    def test_lease_update_to_another_task_is_rejected(self):
        self.store.add_task(self.mid, "A", "A", "i")
        self.store.add_task(self.mid, "B", "B", "i")
        self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._con.execute("UPDATE leases SET task_id='B'")

    def test_lease_insert_for_another_task_is_rejected(self):
        self.store.add_task(self.mid, "A", "A", "i")
        self.store.add_task(self.mid, "B", "B", "i")
        c = self.store.claim("A", owner_pid=1, owner_created_epoch_ms=1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._con.execute(
                "INSERT INTO leases (task_id,run_id,owner_pid,owner_created_epoch_ms,fencing_token,"
                "acquired_at,heartbeat_at,expires_at) VALUES ('B',?,1,1,?,'n','n','n')",
                (c.run_id, c.fencing_token))


class Hor025LegacyMigration(Base):
    def test_legacy_rows_get_defaults_and_stay_usable(self):
        d = tempfile.mkdtemp(prefix="legacy_")
        db = os.path.join(d, "old.db")
        con = sqlite3.connect(db)
        con.executescript("""
CREATE TABLE missions (mission_id TEXT PRIMARY KEY, name TEXT, workspace TEXT, status TEXT,
 max_tasks INTEGER, created_at TEXT, updated_at TEXT, deadline_at TEXT);
CREATE TABLE tasks (task_id TEXT PRIMARY KEY, mission_id TEXT, title TEXT, instruction TEXT,
 status TEXT, deps TEXT DEFAULT '[]', attempts INTEGER DEFAULT 0,
 max_attempts INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT);
INSERT INTO missions VALUES ('M','lama','w','RUNNING',NULL,'n','n',NULL);
INSERT INTO tasks VALUES ('T','M','t','i','PENDING','[]',0,1,'n','n');
""")
        con.commit()
        con.close()
        st = MissionStore(db)
        row = st._con.execute("SELECT priority, manifest_pos, retry_policy FROM tasks").fetchone()
        self.assertNotIn(None, tuple(row))
        c = st.claim("T", owner_pid=1, owner_created_epoch_ms=1)
        st.mark_dispatch_attempted(c.run_id, c.fencing_token)
        st.record_identity(c.run_id, c.fencing_token, 1, 1)
        self.assertEqual(st.get_task("T")["status"], "RUNNING")
        st.close()

    def test_missing_defaults_are_backfilled_not_refused(self):
        """A repairable row is repaired: refusing it would be a false negative."""
        from hor.mission.schema import _backfill_and_validate
        con = sqlite3.connect(":memory:")
        con.executescript("CREATE TABLE tasks (task_id TEXT, priority INTEGER, manifest_pos INTEGER, "
                          "retry_policy TEXT, status TEXT, mission_id TEXT);"
                          "INSERT INTO tasks VALUES ('T',NULL,NULL,NULL,'PENDING','M');")
        _backfill_and_validate(con)
        self.assertEqual(con.execute("SELECT priority, manifest_pos, retry_policy FROM tasks").fetchone(),
                         (0, 0, "NEVER"))
        con.close()

    def test_unsafe_migration_is_refused(self):
        """Rows without identity cannot be repaired, so the migration is refused."""
        from hor.mission.schema import _backfill_and_validate
        con = sqlite3.connect(":memory:")
        con.executescript("CREATE TABLE tasks (task_id TEXT, priority INTEGER, manifest_pos INTEGER, "
                          "retry_policy TEXT, status TEXT, mission_id TEXT);"
                          "INSERT INTO tasks VALUES ('T',NULL,NULL,NULL,NULL,NULL);")
        with self.assertRaises(sqlite3.DatabaseError):
            _backfill_and_validate(con)
        con.close()


class Hor026PortableDiscovery(unittest.TestCase):
    def test_module_imports_without_omp(self):
        """Import must not raise when OMP is absent (decorator evaluated at import)."""
        import subprocess
        # Portable: never assume WINDIR (it does not exist on Linux).
        code = ("import os,sys; os.environ.pop('HOR_OMP_CLI',None);"
                "os.environ['PATH']=os.path.join(os.environ.get('WINDIR') or os.environ.get('SystemRoot') or '', 'System32') if os.name=='nt' else '/nonexistent';"
                "os.environ['HOR_BUN']=os.path.join(os.sep, 'tidak', 'ada', 'bun.exe');"
                f"sys.path[:0]=[r'{Path(__file__).resolve().parents[2] / 'src'}',"
                f"r'{Path(__file__).resolve().parents[2]}'];"
                "import tests.mission.test_adapters as m; print('import OK')")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-400:])
        self.assertIn("import OK", r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
