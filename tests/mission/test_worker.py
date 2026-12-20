"""Worker contract and outcome classification tests (HOR v0.2 WP-02)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.worker import (  # noqa: E402
    Outcome, WorkerResult, classify, is_verified,
)


def wr(ok, outcome, **kw):
    return WorkerResult(run_id="r1", ok=ok, outcome=outcome, **kw)


class ClassifyTests(unittest.TestCase):
    def test_clean_success(self):
        self.assertIs(classify(0, True, "stop"), Outcome.SUCCESS)

    def test_nonzero_exit_is_retryable_not_success(self):
        self.assertIs(classify(1, True, "stop"), Outcome.FAILED_RETRYABLE)

    def test_missing_agent_end_is_unknown(self):
        # Stream truncated: the worker may have done partial work.
        self.assertIs(classify(0, False, None), Outcome.OUTCOME_UNKNOWN)

    def test_error_stop_reason_is_unknown(self):
        self.assertIs(classify(0, True, "error"), Outcome.OUTCOME_UNKNOWN)

    def test_timeout_wins(self):
        self.assertIs(classify(None, False, None, timed_out=True), Outcome.TIMEOUT)

    def test_cancel_wins(self):
        self.assertIs(classify(0, True, "stop", cancelled=True), Outcome.CANCELLED)


class VerifiedTests(unittest.TestCase):
    def test_ok_alone_is_not_verified(self):
        # RunResult.ok only proves the worker ran.
        self.assertFalse(is_verified(wr(True, Outcome.SUCCESS), artifact_verified=False))

    def test_verified_needs_artifact(self):
        self.assertTrue(is_verified(wr(True, Outcome.SUCCESS), artifact_verified=True))

    def test_not_ok_never_verified(self):
        self.assertFalse(is_verified(wr(False, Outcome.OUTCOME_UNKNOWN), artifact_verified=True))

    def test_success_outcome_required(self):
        self.assertFalse(is_verified(wr(True, Outcome.FAILED_RETRYABLE), artifact_verified=True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
