"""Directive compiler tests (WP-10).

Compilation is deterministic and executes nothing. These tests cover the
requirement manifest, the dependency graph and the refusal of an unusable
directive. The real three-agent pilot is reported separately.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.directive import compile_directive  # noqa: E402

GOOD = """# Direktif
1. Tulis A.txt berisi: A:alpha
2. Tulis B.txt dari A.txt berisi: B:beta
3. Tulis C.txt dari B.txt berisi: C:final
"""


class CompileTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="directive_")

    def test_chain_graph(self):
        plan = compile_directive(GOOD, self.dir)
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual([t.task_id for t in plan.tasks], ["A", "B", "C"])
        self.assertEqual([t.deps for t in plan.tasks], [(), ("A",), ("B",)])
        self.assertEqual([t.expected_content for t in plan.tasks], ["A:alpha", "B:beta", "C:final"])

    def test_requirement_manifest_is_complete(self):
        plan = compile_directive(GOOD, self.dir)
        self.assertEqual([r.req_id for r in plan.requirements], ["R-01", "R-02", "R-03"])
        self.assertTrue(all(r.resolved for r in plan.requirements))

    def test_digest_is_deterministic(self):
        a = compile_directive(GOOD, self.dir)
        b = compile_directive(GOOD, self.dir)
        self.assertEqual(a.directive_sha256, b.directive_sha256)
        self.assertNotEqual(a.directive_sha256, compile_directive(GOOD + "4. Tulis D.txt berisi: D:d\n", self.dir).directive_sha256)

    def test_agents_are_assigned_from_real_capabilities(self):
        plan = compile_directive(GOOD, self.dir)
        self.assertEqual(plan.agents["omp"], ["A", "B", "C"])
        self.assertEqual(plan.agents["rea"], ["rea"])
        self.assertIn("adjudikasi evidence", plan.agents["hermes"])

    def test_missing_dependency_is_unresolved_not_dropped(self):
        plan = compile_directive("1. Tulis X.txt dari tidak_ada.txt berisi: X:x\n", self.dir)
        self.assertFalse(plan.ok)
        self.assertEqual(plan.requirements[0].req_id, "R-01")
        self.assertFalse(plan.requirements[0].resolved)
        self.assertIn("tidak_ada.txt", plan.requirements[0].reason)

    def test_item_without_artifact_is_recorded(self):
        plan = compile_directive(GOOD + "4. Diskusikan hasilnya dengan tim\n", self.dir)
        self.assertEqual(len(plan.requirements), 4)
        self.assertFalse(plan.requirements[3].resolved)
        self.assertFalse(plan.ok)

    def test_missing_expected_content_is_an_error(self):
        plan = compile_directive("1. Tulis A.txt sekarang\n", self.dir)
        self.assertFalse(plan.ok)
        self.assertTrue(any("isi yang diharapkan" in e for e in plan.errors))

    def test_empty_directive_is_refused(self):
        plan = compile_directive("tidak ada item\n", self.dir)
        self.assertFalse(plan.ok)
        self.assertTrue(plan.errors)

    def test_duplicate_artifact_is_refused(self):
        plan = compile_directive("1. Tulis A.txt berisi: satu\n2. Tulis A.txt berisi: dua\n", self.dir)
        self.assertFalse(plan.ok)

    def test_manifest_shape_is_cli_compatible(self):
        plan = compile_directive(GOOD, self.dir)
        manifest = plan.to_manifest()
        self.assertIn("tasks", manifest)
        for task in manifest["tasks"]:
            self.assertEqual(set(task), {"task_id", "instruction", "deps", "expected_content", "title"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
