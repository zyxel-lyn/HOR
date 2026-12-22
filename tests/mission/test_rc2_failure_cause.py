"""RC2 (WP-RC2-04): klasifikasi penyebab kegagalan TIDAK mengubah retry eligibility."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.failure_cause import (  # noqa: E402
    FailureCause, classify_cause, is_retry_eligible)
from hor.mission.worker import Outcome, RetryPolicy, classify, may_retry  # noqa: E402


class FailureCauseTests(unittest.TestCase):
    def test_provider_evidence_required(self):
        # stop reason error SENDIRIAN bukan bukti provider
        self.assertIs(classify_cause(1, True, "error"), FailureCause.UNKNOWN_CAUSE)
        # bukti eksplisit -> PROVIDER_FAILURE
        self.assertIs(classify_cause(1, True, "error", provider_evidence="429 kuota"),
                      FailureCause.PROVIDER_FAILURE)

    def test_timeout_has_priority(self):
        self.assertIs(classify_cause(None, False, None, timed_out=True), FailureCause.TIMEOUT)

    def test_cancelled_has_priority(self):
        self.assertIs(classify_cause(1, False, "error", cancelled=True), FailureCause.CANCELLED)

    def test_task_failure_when_verification_failed(self):
        self.assertIs(classify_cause(0, True, "stop", verification_failed=True),
                      FailureCause.TASK_FAILURE)

    def test_unknown_when_no_evidence(self):
        self.assertIs(classify_cause(1, False, None), FailureCause.UNKNOWN_CAUSE)

    def test_diagnostic_never_authorises_retry(self):
        # inti WP-04: sebab kegagalan bukan izin retry
        for c in FailureCause:
            self.assertFalse(is_retry_eligible(c), c)

    def test_outcome_unchanged_by_cause(self):
        # outcome RC1 untuk provider error tetap OUTCOME_UNKNOWN
        o = classify(1, True, "error", answer="", retry_policy=RetryPolicy.NEVER)
        self.assertIs(o, Outcome.OUTCOME_UNKNOWN)
        self.assertFalse(may_retry(o, RetryPolicy.NEVER))
        self.assertIs(classify_cause(1, True, "error", provider_evidence="API error"),
                      FailureCause.PROVIDER_FAILURE)


if __name__ == "__main__":
    unittest.main()
