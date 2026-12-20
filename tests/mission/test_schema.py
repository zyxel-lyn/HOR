"""Schema invariant tests (HOR v0.2 WP-02).

Applies the real schema file to an in-memory SQLite database and proves the
database itself rejects the states the design forbids. This is schema-level
proof, not runtime proof.
"""
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "docs" / "architecture" / "schema-v0.2.sql"

LEASE = ("INSERT INTO leases (task_id,run_id,owner_pid,fencing_token,"
         "acquired_at,heartbeat_at,expires_at) VALUES (?,?,?,?,?,?,?)")
RECEIPT = ("INSERT INTO delivery_receipts (receipt_id,mission_id,kind,"
           "idempotency_key,status,attempts,created_at) VALUES (?,?,?,?,?,?,?)")


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute("PRAGMA foreign_keys = ON")
        self.con.executescript(SCHEMA.read_text(encoding="utf-8"))
        c = self.con
        c.execute("INSERT INTO missions (mission_id,name,workspace,status,created_at,updated_at) "
                  "VALUES ('m1','t','D:/w','RUNNING','now','now')")
        c.execute("INSERT INTO tasks (task_id,mission_id,title,instruction,status,created_at,updated_at) "
                  "VALUES ('t1','m1','T','go','READY','now','now')")
        c.execute("INSERT INTO runs (run_id,task_id,mission_id,attempt,adapter,"
                  "fencing_token,status,started_at) VALUES ('r1','t1','m1',1,'omp',7,'RUNNING','now')")

    def tearDown(self):
        self.con.close()

    def test_stale_fencing_token_is_rejected(self):
        """A lease whose token disagrees with its run cannot exist."""
        with self.assertRaises(sqlite3.IntegrityError) as ctx:
            self.con.execute(LEASE, ("t1", "r1", 100, 6, "now", "now", "now"))
        self.assertIn("fencing token", str(ctx.exception))

    def test_matching_fencing_token_is_accepted(self):
        self.con.execute(LEASE, ("t1", "r1", 100, 7, "now", "now", "now"))
        n = self.con.execute("SELECT COUNT(*) FROM leases").fetchone()[0]
        self.assertEqual(n, 1)

    def test_second_lease_on_same_task_is_rejected(self):
        self.con.execute(LEASE, ("t1", "r1", 100, 7, "now", "now", "now"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.con.execute(LEASE, ("t1", "r1", 100, 7, "now", "now", "now"))

    def test_duplicate_delivery_receipt_is_rejected(self):
        """Idempotent delivery: the same key is delivered once."""
        self.con.execute(RECEIPT, ("d1", "m1", "final_report", "m1:final", "delivered", 1, "now"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.con.execute(RECEIPT, ("d2", "m1", "final_report", "m1:final", "delivered", 1, "now"))

    def test_different_receipt_keys_are_allowed(self):
        self.con.execute(RECEIPT, ("d1", "m1", "final_report", "m1:final", "delivered", 1, "now"))
        self.con.execute(RECEIPT, ("d2", "m1", "task_result", "t1:1:VERIFIED", "delivered", 1, "now"))
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM delivery_receipts").fetchone()[0], 2)

    def test_run_requires_existing_task(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.con.execute("INSERT INTO runs (run_id,task_id,mission_id,attempt,adapter,"
                             "fencing_token,status,started_at) "
                             "VALUES ('r9','ghost','m1',1,'omp',1,'RUNNING','now')")

    def test_run_identity_columns_exist(self):
        """worker_pid and creation time are the columns that defeat PID reuse."""
        cols = {r[1] for r in self.con.execute("PRAGMA table_info(runs)")}
        self.assertIn("worker_pid", cols)
        self.assertIn("worker_created_epoch_ms", cols)


if __name__ == "__main__":
    unittest.main(verbosity=2)
