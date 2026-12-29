"""Schema invariant tests against the REAL schema file (Herompea v0.2).

Schema-level proof only: SQLite enforces these, which is stronger than Python
validation but still not runtime proof of the runner.
"""
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "docs" / "architecture" / "schema-v0.2.sql"
sys.path.insert(0, str(ROOT / "src"))

from hor.mission.schema import (  # noqa: E402
    SCHEMA_VERSION,
    _split_statements,
    _statement_kind,
    apply_schema,
    render_ddl,
)


def _shape(con):
    """tables -> columns, indexes and triggers: what a schema object graph is."""
    tables = {}
    for (name,) in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        tables[name] = [
            (r[1], r[2].upper(), r[3], r[4], r[5])
            for r in con.execute(f"PRAGMA table_info({name})")]
    indexes = sorted(
        (name, tbl, sql) for name, tbl, sql in con.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master WHERE type='index' "
            "AND name NOT LIKE 'sqlite_%'"))
    triggers = sorted(
        (name, tbl, sql) for name, tbl, sql in con.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master WHERE type='trigger'"))
    return {"tables": tables, "indexes": indexes, "triggers": triggers}

LEASE = ("INSERT INTO leases (task_id,run_id,owner_pid,owner_created_epoch_ms,"
         "fencing_token,acquired_at,heartbeat_at,expires_at) VALUES (?,?,?,?,?,?,?,?)")
RECEIPT = ("INSERT INTO delivery_receipts (receipt_id,mission_id,kind,"
           "idempotency_key,status,attempts,created_at) VALUES (?,?,?,?,?,?,?)")


class SchemaBase(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute("PRAGMA foreign_keys = ON")
        self.con.executescript(SCHEMA.read_text(encoding="utf-8"))
        c = self.con
        c.execute("INSERT INTO missions (mission_id,name,workspace,status,created_at,updated_at) "
                  "VALUES ('m1','t','D:/w','RUNNING','now','now')")
        c.execute("INSERT INTO tasks (task_id,mission_id,title,instruction,status,created_at,updated_at) "
                  "VALUES ('t1','m1','T','go','READY','now','now')")
        c.execute("INSERT INTO fencing_counters VALUES ('t1', 7, 'now')")
        c.execute("INSERT INTO runs (run_id,task_id,mission_id,attempt,adapter,"
                  "fencing_token,status,started_at) VALUES ('r1','t1','m1',1,'omp',7,'DISPATCHED','now')")

    def tearDown(self):
        self.con.close()


class FencingTests(SchemaBase):
    def test_token_above_counter_rejected(self):
        """HOR-004: a token must come from the counter, not be a free number."""
        self.con.execute("INSERT INTO tasks (task_id,mission_id,title,instruction,status,created_at,updated_at) "
                         "VALUES ('t2','m1','T2','go','READY','now','now')")
        self.con.execute("INSERT INTO fencing_counters VALUES ('t2', 0, 'now')")
        self.con.execute("INSERT INTO runs (run_id,task_id,mission_id,attempt,adapter,"
                         "fencing_token,status,started_at) VALUES ('r2','t2','m1',1,'omp',6,'DISPATCHED','now')")
        with self.assertRaises(sqlite3.IntegrityError) as ctx:
            self.con.execute(LEASE, ("t2", "r2", 100, 1000, 6, "now", "now", "now"))
        self.assertIn("not the current token", str(ctx.exception))

    def test_token_without_counter_rejected(self):
        """No counter row at all: a lease cannot invent a token."""
        self.con.execute("INSERT INTO tasks (task_id,mission_id,title,instruction,status,created_at,updated_at) "
                         "VALUES ('t3','m1','T3','go','READY','now','now')")
        self.con.execute("INSERT INTO runs (run_id,task_id,mission_id,attempt,adapter,"
                         "fencing_token,status,started_at) VALUES ('r3','t3','m1',1,'omp',1,'DISPATCHED','now')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.con.execute(LEASE, ("t3", "r3", 100, 1000, 1, "now", "now", "now"))

    def test_run_mismatch_alone_is_rejected(self):
        """Counter matches the lease, but the run carries a different token."""
        self.con.execute("INSERT INTO tasks (task_id,mission_id,title,instruction,status,created_at,updated_at) "
                         "VALUES ('t4','m1','T4','go','READY','now','now')")
        self.con.execute("INSERT INTO fencing_counters VALUES ('t4', 9, 'now')")
        self.con.execute("INSERT INTO runs (run_id,task_id,mission_id,attempt,adapter,"
                         "fencing_token,status,started_at) VALUES ('r4','t4','m1',1,'omp',9,'DISPATCHED','now')")
        with self.assertRaises(sqlite3.IntegrityError) as ctx:
            self.con.execute(LEASE, ("t4", "r4", 100, 1000, 8, "now", "now", "now"))
        self.assertIn("not the current token", str(ctx.exception))

    def test_old_run_token_rejected_after_newer_claim(self):
        """HOR-004: after the counter advances, an old run's matching token is stale."""
        self.con.execute("INSERT INTO runs (run_id,task_id,mission_id,attempt,adapter,"
                         "fencing_token,status,started_at) VALUES ('r0','t1','m1',0,'omp',5,'EXITED','now')")
        self.con.execute("UPDATE fencing_counters SET last_token=8 WHERE task_id='t1'")
        with self.assertRaises(sqlite3.IntegrityError) as ctx:
            self.con.execute(LEASE, ("t1", "r0", 100, 1000, 5, "now", "now", "now"))
        self.assertIn("not the current token", str(ctx.exception))

    def test_current_token_accepted(self):
        self.con.execute(LEASE, ("t1", "r1", 100, 1000, 7, "now", "now", "now"))
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM leases").fetchone()[0], 1)

    def test_token_cannot_go_backwards(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.con.execute("UPDATE fencing_counters SET last_token=6 WHERE task_id='t1'")

    def test_second_lease_rejected(self):
        self.con.execute(LEASE, ("t1", "r1", 100, 1000, 7, "now", "now", "now"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.con.execute(LEASE, ("t1", "r1", 100, 1000, 7, "now", "now", "now"))


class IdentityTests(SchemaBase):
    def test_running_requires_worker_identity(self):
        """HOR-001 enforced by the database, not only by Python."""
        with self.assertRaises(sqlite3.IntegrityError) as ctx:
            self.con.execute("UPDATE runs SET status='RUNNING' WHERE run_id='r1'")
        self.assertIn("identity", str(ctx.exception))

    def test_running_allowed_with_identity(self):
        self.con.execute("UPDATE runs SET status='RUNNING', worker_pid=100, "
                         "worker_created_epoch_ms=1797696267459 WHERE run_id='r1'")
        self.assertEqual(self.con.execute("SELECT status FROM runs").fetchone()[0], "RUNNING")


class VerificationTests(SchemaBase):
    def test_verified_requires_record(self):
        with self.assertRaises(sqlite3.IntegrityError) as ctx:
            self.con.execute("UPDATE tasks SET status='VERIFIED' WHERE task_id='t1'")
        self.assertIn("verification", str(ctx.exception))

    def test_verified_requires_passing_record(self):
        self.con.execute("INSERT INTO verifications VALUES ('v-bad','t1',NULL,'sha',1,0,'x','now')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.con.execute("UPDATE tasks SET status='VERIFIED', verification_id='v-bad', "
                             "artifact_sha256='sha' WHERE task_id='t1'")

    def test_verified_with_valid_record(self):
        self.con.execute("INSERT INTO verifications VALUES ('v1','t1',NULL,'sha',1,1,'x','now')")
        self.con.execute("UPDATE tasks SET status='VERIFIED', verification_id='v1', "
                         "artifact_sha256='sha' WHERE task_id='t1'")
        self.assertEqual(self.con.execute("SELECT status FROM tasks").fetchone()[0], "VERIFIED")

    def test_not_applicable_requires_adjudication(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.con.execute("UPDATE tasks SET status='NOT_APPLICABLE' WHERE task_id='t1'")
        self.con.execute("UPDATE tasks SET status='NOT_APPLICABLE', adjudication='tidak relevan', "
                         "adjudicated_by='planner' WHERE task_id='t1'")
        self.assertEqual(self.con.execute("SELECT status FROM tasks").fetchone()[0], "NOT_APPLICABLE")


class CrossEntityTests(SchemaBase):
    def test_run_mission_must_match_task(self):
        self.con.execute("INSERT INTO missions (mission_id,name,workspace,status,created_at,updated_at) "
                         "VALUES ('m2','x','D:/x','RUNNING','now','now')")
        with self.assertRaises(sqlite3.IntegrityError) as ctx:
            self.con.execute("INSERT INTO runs (run_id,task_id,mission_id,attempt,adapter,"
                             "fencing_token,status,started_at) VALUES ('r9','t1','m2',9,'omp',1,'DISPATCHED','now')")
        self.assertIn("does not match", str(ctx.exception))

    def test_evidence_mission_must_match_task(self):
        self.con.execute("INSERT INTO missions (mission_id,name,workspace,status,created_at,updated_at) "
                         "VALUES ('m2','x','D:/x','RUNNING','now','now')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.con.execute("INSERT INTO evidence (evidence_id,task_id,mission_id,kind,source,created_at) "
                             "VALUES ('e1','t1','m2','artifact','omp','now')")

    def test_duplicate_task_id_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.con.execute("INSERT INTO tasks (task_id,mission_id,title,instruction,status,created_at,updated_at) "
                             "VALUES ('t1','m1','dup','go','READY','now','now')")


class DeliveryTests(SchemaBase):
    def test_duplicate_receipt_rejected(self):
        self.con.execute(RECEIPT, ("d1", "m1", "final_report", "m1:final", "delivered", 1, "now"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.con.execute(RECEIPT, ("d2", "m1", "final_report", "m1:final", "delivered", 1, "now"))

    def test_distinct_keys_allowed(self):
        self.con.execute(RECEIPT, ("d1", "m1", "final_report", "m1:final", "delivered", 1, "now"))
        self.con.execute(RECEIPT, ("d2", "m1", "task_result", "t1:1", "delivered", 1, "now"))
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM delivery_receipts").fetchone()[0], 2)

    def test_unknown_status_is_representable(self):
        """HOR-007: delivery outcome can be unknown, not just pending/delivered."""
        self.con.execute(RECEIPT, ("d3", "m1", "alert", "k3", "unknown", 1, "now"))
        self.assertEqual(self.con.execute("SELECT status FROM delivery_receipts").fetchone()[0], "unknown")


class DocParityTests(unittest.TestCase):
    """docs/architecture/schema-v0.2.sql must be render_ddl() byte for byte."""

    def test_doc_matches_renderer(self):
        raw = SCHEMA.read_bytes()
        rendered = render_ddl().encode("utf-8")
        # R5 fix: the generated doc must match the renderer regardless of the
        # checkout's line-ending normalization (core.autocrlf on Windows would
        # otherwise leave CRLF in the working tree while the renderer emits LF).
        self.assertEqual(raw.splitlines(), rendered.splitlines(),
                         "docs/architecture/schema-v0.2.sql drifted from "
                         "hor.mission.schema.render_ddl(); regenerate it, do not edit by hand")
        self.assertNotIn(b"\r\n", raw)
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))

    def test_doc_header_is_generated_marker(self):
        head = SCHEMA.read_text(encoding="utf-8").splitlines()[1]
        self.assertIn("GENERATED from src/hor/mission/schema.py", head)
        self.assertIn(f"schema_version {SCHEMA_VERSION}", head)
        self.assertIn("Do not edit by hand", head)

    def test_doc_is_executable_and_matches_runtime_schema(self):
        """Apply the doc alone to a fresh DB; compare with the normal bootstrap."""
        from_doc = sqlite3.connect(":memory:")
        from_runtime = sqlite3.connect(":memory:")
        try:
            from_doc.executescript(SCHEMA.read_text(encoding="utf-8"))
            apply_schema(from_runtime)
            self.assertEqual(_shape(from_doc), _shape(from_runtime))
            self.assertTrue(_shape(from_runtime)["tables"], "runtime schema has no tables")
            self.assertTrue(_shape(from_runtime)["triggers"], "runtime schema has no triggers")
        finally:
            from_doc.close()
            from_runtime.close()

    def test_doc_orders_tables_before_indexes_before_triggers(self):
        kinds = [_statement_kind(s) for s in _split_statements(SCHEMA.read_text(encoding="utf-8"))]
        rank = {"pragma": 0, "table": 1, "index": 2, "trigger": 3}
        self.assertEqual([rank[k] for k in kinds], sorted(rank[k] for k in kinds))


if __name__ == "__main__":
    unittest.main(verbosity=2)
