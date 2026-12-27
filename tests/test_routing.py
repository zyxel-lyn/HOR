"""Tests for Herompea routing and configuration."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hor.config import ConfigError, load_config  # noqa: E402
from hor.routing import Agent, TaskKind, classify, route  # noqa: E402


class RoutingTests(unittest.TestCase):
    def test_coding_request_routes_to_omp(self):
        r = route("Build a CLI todo app with unit tests")
        self.assertIs(r.kind, TaskKind.CODING)
        self.assertIs(r.primary, Agent.OMP)
        self.assertEqual(len(r.agents), 1)

    def test_reverse_engineering_routes_to_rea(self):
        r = route("Analyze the metadata and structure of this local binary artifact")
        self.assertIs(r.kind, TaskKind.REVERSE_ENGINEERING)
        self.assertIs(r.primary, Agent.REA)

    def test_mixed_task_serialises_omp_then_rea(self):
        r = route("Build the app and then inspect the compiled binary artifact")
        self.assertIs(r.kind, TaskKind.MIXED)
        self.assertEqual(r.agents, (Agent.OMP, Agent.REA))

    def test_general_request_stays_with_hermes(self):
        r = route("Summarize this meeting note")
        self.assertIs(r.kind, TaskKind.GENERAL)
        self.assertIs(r.primary, Agent.HERMES)

    def test_empty_input_is_general(self):
        self.assertIs(classify(""), TaskKind.GENERAL)

    def test_indonesian_keywords(self):
        self.assertIs(classify("perbaiki aplikasi ini"), TaskKind.CODING)
        self.assertIs(classify("analisis struktur binary"), TaskKind.REVERSE_ENGINEERING)


class ConfigTests(unittest.TestCase):
    def test_missing_workspace_is_an_error(self):
        old = os.environ.pop("HOR_WORKSPACE", None)
        try:
            with self.assertRaises(ConfigError):
                load_config()
        finally:
            if old is not None:
                os.environ["HOR_WORKSPACE"] = old

    def test_relative_workspace_is_rejected(self):
        os.environ["HOR_WORKSPACE"] = "relative/path"
        try:
            with self.assertRaises(ConfigError):
                load_config()
        finally:
            os.environ.pop("HOR_WORKSPACE", None)

    def test_valid_workspace_loads_with_warnings(self):
        with tempfile.TemporaryDirectory() as td:
            os.environ["HOR_WORKSPACE"] = td
            for k in ("HOR_OMP_CLI", "HOR_OMP_MODELS", "HOR_REA_DIR", "HOR_REA_NODE", "HOR_REA_ENTRY"):
                os.environ.pop(k, None)
            try:
                cfg = load_config()
                self.assertEqual(cfg.workspace, td)
                self.assertEqual(cfg.evidence_dir, os.path.join(td, "evidence"))
                self.assertFalse(cfg.omp_ready)
                self.assertFalse(cfg.rea_ready)
                self.assertTrue(any("OMP not configured" in w for w in cfg.warnings))
                self.assertTrue(any("REA not configured" in w for w in cfg.warnings))
            finally:
                os.environ.pop("HOR_WORKSPACE", None)

    def test_require_agents_raises_when_unconfigured(self):
        with tempfile.TemporaryDirectory() as td:
            os.environ["HOR_WORKSPACE"] = td
            try:
                with self.assertRaises(ConfigError):
                    load_config(require_agents=True)
            finally:
                os.environ.pop("HOR_WORKSPACE", None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
