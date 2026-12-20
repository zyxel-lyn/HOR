"""Worker contract tests: structured result and retry safety (HOR-002, HOR-003)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.worker import (  # noqa: E402
    Outcome, RetryPolicy, WorkerResult, classify, is_verified, may_retry,
)


def wr(ok, outcome, **kw):
    return WorkerResult(run_id="r1", ok=ok, outcome=outcome, **kw)


class Hor002StructuredResultTests(unittest.TestCase):
    """A clean process exit is not a task success."""

    def test_clean_exit_with_answer_is_success(self):
        self.assertIs(classify(0, True, "stop", answer="hasil kerja"), Outcome.SUCCESS)

    def test_empty_answer_is_not_success(self):
        self.assertIs(classify(0, True, "stop", answer=""), Outcome.EMPTY_OUTPUT)

    def test_whitespace_answer_is_not_success(self):
        self.assertIs(classify(0, True, "stop", answer="   \n "), Outcome.EMPTY_OUTPUT)

    def test_silent_sentinel_is_not_success(self):
        for s in ("[SILENT]", " [SILENT] ", "[silent]", "SILENT"):
            self.assertIs(classify(0, True, "stop", answer=s), Outcome.EMPTY_OUTPUT, s)

    def test_exit0_agent_end_stop_but_no_answer_is_empty(self):
        # exact Planner counterexample: exit 0 + agent_end + stop, no output
        self.assertIs(classify(0, True, "stop"), Outcome.EMPTY_OUTPUT)

    def test_missing_agent_end_is_unknown(self):
        self.assertIs(classify(0, False, None, answer="x"), Outcome.OUTCOME_UNKNOWN)

    def test_error_stop_reason_is_unknown(self):
        self.assertIs(classify(0, True, "error", answer="x"), Outcome.OUTCOME_UNKNOWN)


class Hor003RetrySafetyTests(unittest.TestCase):
    """Nonzero exit proves nothing about side effects."""

    def test_nonzero_exit_defaults_to_unknown(self):
        self.assertIs(classify(1, True, "stop", answer="x"), Outcome.OUTCOME_UNKNOWN)

    def test_unknown_is_never_retried(self):
        self.assertFalse(may_retry(Outcome.OUTCOME_UNKNOWN, RetryPolicy.NEVER))
        self.assertFalse(may_retry(Outcome.OUTCOME_UNKNOWN, RetryPolicy.IDEMPOTENT_TASK))

    def test_retry_only_with_proof_or_idempotency(self):
        self.assertIs(classify(1, False, None, retry_policy=RetryPolicy.PROVEN_NO_SIDE_EFFECT),
                      Outcome.FAILED_RETRYABLE)
        self.assertIs(classify(1, False, None, retry_policy=RetryPolicy.IDEMPOTENT_TASK),
                      Outcome.FAILED_RETRYABLE)
        self.assertTrue(may_retry(Outcome.FAILED_RETRYABLE, RetryPolicy.IDEMPOTENT_TASK))

    def test_timeout_is_not_retryable_by_default(self):
        self.assertFalse(may_retry(Outcome.TIMEOUT, RetryPolicy.NEVER))

    def test_kill_does_not_imply_no_side_effect(self):
        # A cancelled worker still maps to CANCELLED, never to a retryable state.
        self.assertIs(classify(0, True, "stop", cancelled=True), Outcome.CANCELLED)


class VerifiedTests(unittest.TestCase):
    def test_ok_alone_is_not_verified(self):
        self.assertFalse(is_verified(wr(True, Outcome.SUCCESS), False, None))

    def test_needs_artifact_and_record(self):
        self.assertFalse(is_verified(wr(True, Outcome.SUCCESS), True, None))
        self.assertFalse(is_verified(wr(True, Outcome.SUCCESS), False, "vr-1"))
        self.assertTrue(is_verified(wr(True, Outcome.SUCCESS), True, "vr-1"))

    def test_empty_output_never_verified(self):
        self.assertFalse(is_verified(wr(True, Outcome.EMPTY_OUTPUT), True, "vr-1"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
