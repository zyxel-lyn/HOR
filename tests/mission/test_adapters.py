"""Adapter tests (WP-04A).

Fixture-based and controlled subprocesses only. These tests never connect a
worker to the mission scheduler, and a mock adapter is never presented as
runtime integration success.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.adapters.base import AdapterError, process_identity, read_text  # noqa: E402
from hor.adapters.omp import OmpAdapter, find_omp, parse_stream  # noqa: E402
from hor.adapters.rea import find_rea  # noqa: E402
from hor.mission.worker import (  # noqa: E402
    Outcome, RetryPolicy, WorkerKind, WorkerRequest, classify,
)


def req(workspace, instruction="buat hello", model="hrt/deepseek-v4.1-flash-1214", attempt=1,
        policy=RetryPolicy.NEVER):
    return WorkerRequest(task_id="T1", instruction=instruction, workspace=str(workspace),
                         kind=WorkerKind.OMP, provider_model=model, attempt=attempt,
                         retry_policy=policy)


class IdentityTests(unittest.TestCase):
    def test_process_identity_returns_creation_time(self):
        """Real creation time for a live process (defeats PID reuse)."""
        ms = process_identity(os.getpid())
        self.assertIsInstance(ms, int)
        self.assertGreater(ms, 1_500_000_000_000)   # after 2017 in epoch ms

    def test_unknown_pid_raises(self):
        with self.assertRaises(AdapterError):
            process_identity(999_999_999)


class StreamParsingTests(unittest.TestCase):
    def test_clean_stream(self):
        raw = "\n".join([
            json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": None,
                                                          "content": [{"type": "text", "text": "awal"}]}}),
            json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop",
                                                          "content": [{"type": "text", "text": "akhir"}]}}),
            json.dumps({"type": "agent_end"}),
        ])
        agent_end, stop, answer = parse_stream(raw)
        self.assertTrue(agent_end)
        self.assertEqual(stop, "stop")
        self.assertIn("akhir", answer)

    def test_empty_stream_is_not_success(self):
        agent_end, stop, answer = parse_stream("")
        self.assertFalse(agent_end)
        self.assertIsNone(stop)
        self.assertEqual(answer, "")
        self.assertNotEqual(classify(0, agent_end, stop, answer=answer), Outcome.SUCCESS)

    def test_truncated_stream(self):
        raw = json.dumps({"type": "message_end", "message": {"role": "assistant",
                                                            "stopReason": "stop",
                                                            "content": [{"type": "text", "text": "x"}]}})
        agent_end, stop, answer = parse_stream(raw)
        self.assertFalse(agent_end)              # no agent_end: unknown, not success
        self.assertEqual(classify(0, agent_end, stop, answer=answer), Outcome.OUTCOME_UNKNOWN)

    def test_invalid_json_lines_ignored(self):
        raw = "not json\n" + json.dumps({"type": "agent_end"}) + "\n{ broken"
        agent_end, _, _ = parse_stream(raw)
        self.assertTrue(agent_end)

    def test_final_silent_wins_over_progress_text(self):
        """HOR-002/WP-04B: earlier progress must not turn a final [SILENT] into SUCCESS."""
        raw = "\n".join([
            json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop",
                                                          "content": [{"type": "text", "text": "mengerjakan..."}]}}),
            json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop",
                                                          "content": [{"type": "text", "text": "[SILENT]"}]}}),
            json.dumps({"type": "agent_end"}),
        ])
        agent_end, stop, answer = parse_stream(raw)
        self.assertEqual(answer, "[SILENT]")
        self.assertNotEqual(classify(0, agent_end, stop, answer=answer), Outcome.SUCCESS)

    def test_non_object_json_is_ignored(self):
        self.assertEqual(parse_stream('["x"]\n123\n"teks"\nnull'), (False, None, ""))

    def test_agent_end_before_final_message_is_not_trusted(self):
        raw = "\n".join([
            json.dumps({"type": "agent_end"}),
            json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop",
                                                          "content": [{"type": "text", "text": "terlambat"}]}}),
        ])
        self.assertFalse(parse_stream(raw)[0])

    def test_malformed_message_shapes(self):
        raw = "\n".join([
            json.dumps({"type": "message_end", "message": None}),
            json.dumps({"type": "message_end", "message": {"role": "assistant", "content": "bukan list"}}),
            json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [None, {"type": "text", "text": "ok"}]}}),
        ])
        agent_end, _, answer = parse_stream(raw)
        self.assertEqual(answer, "ok")
        self.assertFalse(agent_end)


class LifecycleTests(unittest.TestCase):
    def test_timeout_kills_worker_and_reports(self):
        """A hanging worker is terminated, not left unmanaged."""
        tmp = tempfile.mkdtemp(prefix="adapter_hang_")
        script = Path(tmp) / "hang.py"
        script.write_text("import time\nprint('mulai', flush=True)\ntime.sleep(120)\n", encoding="utf-8")
        adapter = OmpAdapter(argv=[sys.executable, str(script)])
        live = adapter.spawn(req(tmp))
        t0 = time.time()
        code, timed_out = live.wait(2)
        self.assertTrue(timed_out)
        self.assertLess(time.time() - t0, 60)
        self.assertIsNotNone(live.proc.poll())     # process is gone
        res = adapter.parse(live, exit_code=code, timed_out=True)
        self.assertNotEqual(res.outcome, Outcome.SUCCESS)

    def test_cancel_is_idempotent(self):
        tmp = tempfile.mkdtemp(prefix="adapter_cancel_")
        script = Path(tmp) / "hang.py"
        script.write_text("import time\ntime.sleep(120)\n", encoding="utf-8")
        live = OmpAdapter(argv=[sys.executable, str(script)]).spawn(req(tmp))
        live.cancel()
        live.cancel()                              # second call must not raise
        self.assertIsNotNone(live.proc.poll())


class RequestValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="adapter_")

    def test_model_without_provider_is_rejected(self):
        argv = [sys.executable, "-c", "pass"]
        with self.assertRaises(AdapterError):
            OmpAdapter(argv=argv).spawn(req(self.tmp, model="deepseek-v4.1"))


class CleanupTests(unittest.TestCase):
    def test_output_files_are_preserved_in_isolated_dir(self):
        """Raw output must be kept for later inspection, inside the workspace."""
        tmp = tempfile.mkdtemp(prefix="adapter_out_")
        script = Path(tmp) / "fake_omp.py"
        script.write_text(
            "import json,sys\n"
            "print(json.dumps({'type':'message_end','message':{'role':'assistant','stopReason':'stop','content':[{'type':'text','text':'hasil'}]}}))\n"
            "print(json.dumps({'type':'agent_end'}))\n", encoding="utf-8")
        adapter = OmpAdapter(argv=[sys.executable, str(script)])
        live = adapter.spawn(req(tmp))
        self.assertGreaterEqual(live.pid, 1)
        code, timed_out = live.wait(60)
        self.assertEqual(code, 0)
        self.assertFalse(timed_out)
        raw, _ = live.persist()
        self.assertIn("agent_end", raw)
        self.assertTrue(Path(live.stdout_path).is_file())
        self.assertTrue(Path(live.stdout_path).is_relative_to(Path(tmp).resolve()))


def _omp_available() -> bool:
    """Never raises at import time: discovery must work without OMP installed."""
    try:
        return bool(find_omp())
    except AdapterError:
        return False


@unittest.skipUnless(_omp_available(), "OMP tidak terpasang: integration test dilewati")
class RealOmpDiscovery(unittest.TestCase):
    def test_omp_binary_is_found_absolutely(self):
        argv = find_omp()
        self.assertTrue(argv)
        self.assertTrue(Path(argv[0]).is_file() or argv[0].lower().endswith((".exe", ".cmd", ".bat")))


class ReaDiscoveryTests(unittest.TestCase):
    def test_rea_paths_exist_when_installed(self):
        try:
            node, entry = find_rea()
        except AdapterError:
            self.skipTest("REA tidak terpasang")
        self.assertTrue(Path(node).is_file())
        self.assertTrue(Path(entry).is_file())
        self.assertTrue(entry.endswith("rea.mjs"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
