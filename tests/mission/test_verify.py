"""Evidence verification tests (WP-06).

Machine checks are deterministic and are tested directly. The semantic layer is
an interface: these tests prove it is separate from the worker and that a
worker can never adjudicate its own output. They do not claim a general
semantic engine exists.
"""
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.verify import (  # noqa: E402
    WORKER_IDENTITIES, MachineVerdict, VerificationRequest, machine_verify, sha256_file,
)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="verify_"))
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.art = self.ws / "A.txt"
        self.art.write_text("A:alpha\n", encoding="utf-8")
        self.sha = hashlib.sha256(self.art.read_bytes()).hexdigest()

    def req(self, **kw):
        base: dict = dict(mission_id="M1", task_id="A", run_id="R1", workspace=str(self.ws),
                    run_task_id="A", run_mission_id="M1", run_status="EXITED",
                    worker_identity="omp", artifact_path=str(self.art),
                    expected_content="A:alpha")
        base.update(kw)
        return VerificationRequest(**base)

    def failed(self, **kw):
        return machine_verify(self.req(**kw)).failed()


class MachineIdentityTests(Base):
    def test_correct_identity_passes(self):
        v = machine_verify(self.req(expected_sha256=self.sha))
        self.assertTrue(v.ok)
        self.assertEqual(v.failed(), [])

    def test_wrong_task_identity(self):
        self.assertIn("task_id_matches", self.failed(run_task_id="B"))

    def test_wrong_mission_identity(self):
        self.assertIn("mission_id_matches", self.failed(run_mission_id="M2"))

    def test_run_not_exited(self):
        self.assertIn("run_exited", self.failed(run_status="RUNNING"))

    def test_missing_worker_identity(self):
        self.assertIn("worker_identity_known", self.failed(worker_identity=None))


class MachineArtifactTests(Base):
    def test_workspace_containment(self):
        outside = self.tmp / "luar.txt"
        outside.write_text("A:alpha\n", encoding="utf-8")
        self.assertIn("workspace_containment", self.failed(artifact_path=str(outside)))

    def test_missing_artifact(self):
        v = machine_verify(self.req(artifact_path=str(self.ws / "tidak_ada.txt")))
        self.assertFalse(v.ok)
        self.assertIn("artifact_exists", v.failed())

    def test_sha_mismatch(self):
        self.assertIn("sha256_matches", self.failed(expected_sha256="0" * 64))

    def test_wrong_content_is_rejected(self):
        """The counterexample: A:totally-wrong must not pass A:alpha."""
        self.art.write_text("A:totally-wrong\n", encoding="utf-8")
        v = machine_verify(self.req(expected_content="A:alpha"))
        self.assertFalse(v.ok)
        self.assertIn("exact_content", v.failed())

    def test_prefix_only_would_have_passed(self):
        """Documents why the exact check matters: the prefix still matches."""
        self.art.write_text("A:totally-wrong\n", encoding="utf-8")
        self.assertTrue(self.art.read_text().startswith("A:"))

    def test_stale_artifact_vs_baseline(self):
        self.assertIn("freshness_vs_baseline", self.failed(baseline_sha256=self.sha))

    def test_reused_evidence(self):
        self.assertIn("evidence_not_reused", self.failed(already_accepted=(self.sha,)))

    def test_path_must_be_absolute(self):
        rel = os.path.relpath(self.art, self.ws)
        self.assertIn("artifact_path_absolute", self.failed(artifact_path=rel))


class SemanticBoundaryTests(Base):
    def test_workers_may_not_verify_their_own_output(self):
        """The set of worker identities is explicit and excludes reviewers."""
        self.assertIn("omp", WORKER_IDENTITIES)
        self.assertIn("rea", WORKER_IDENTITIES)
        self.assertIn("hermes", WORKER_IDENTITIES)
        self.assertNotIn("planner-reviewer", WORKER_IDENTITIES)

    def test_semantic_layer_is_separate_from_machine_layer(self):
        """Machine verdict is complete without any reviewer being consulted."""
        v = machine_verify(self.req(expected_sha256=self.sha))
        self.assertIsInstance(v, MachineVerdict)
        self.assertFalse(hasattr(v, "semantic_ok"))

    def test_sha256_file_matches_hashlib(self):
        self.assertEqual(sha256_file(self.art), self.sha)


if __name__ == "__main__":
    unittest.main(verbosity=2)
