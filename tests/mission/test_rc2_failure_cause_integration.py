"""RC2-IA02: failure cause akurat - stop reason error BUKAN bukti provider.

Dibuktikan lewat jalur store (mark_run_facts) dan CLI, bukan dengan memock verdict.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.failure_cause import (  # noqa: E402
    FailureCause, classify_cause, is_retry_eligible)
from hor.mission.states import MissionState  # noqa: E402
from hor.mission.store import MissionStore, RunFacts  # noqa: E402
from hor.mission.worker import Outcome, RetryPolicy, classify, may_retry  # noqa: E402


class PureClassification(unittest.TestCase):
    def test_generic_stop_error_is_not_provider_failure(self):
        # tanpa bukti eksplisit -> UNKNOWN, bukan PROVIDER_FAILURE
        self.assertIs(classify_cause(1, True, "error"), FailureCause.UNKNOWN_CAUSE)

    def test_explicit_provider_evidence(self):
        self.assertIs(classify_cause(1, True, "error", provider_evidence="API error: model tidak tersedia"),
                      FailureCause.PROVIDER_FAILURE)

    def test_timeout_and_cancel(self):
        self.assertIs(classify_cause(None, False, None, timed_out=True), FailureCause.TIMEOUT)
        self.assertIs(classify_cause(1, False, "error", cancelled=True), FailureCause.CANCELLED)

    def test_verification_failure_is_task_failure(self):
        self.assertIs(classify_cause(0, True, "stop", verification_failed=True),
                      FailureCause.TASK_FAILURE)

    def test_diagnostic_never_authorises_retry(self):
        for c in FailureCause:
            self.assertFalse(is_retry_eligible(c), c)


class ThroughStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rc2ia02_")
        self.store = MissionStore(os.path.join(self.tmp, "m.db"))
        self.mid = self.store.create_mission("ia02", self.tmp)
        self.store.add_task(self.mid, "A", "Task A", "kerjakan A", manifest_pos=0,
                            retry_policy=RetryPolicy.NEVER)
        self.store.mission_to(self.mid, MissionState.RUNNING, "test", "mulai")
        self.claim = self.store.claim("A")

    def tearDown(self):
        self.store.close()

    def test_stop_error_without_evidence_is_not_labelled_provider(self):
        facts = RunFacts(exit_code=1, agent_end=True, final_stop_reason="error")
        self.store.mark_run_facts(self.claim.run_id, self.claim.fencing_token, facts)
        run = self.store.get_run(self.claim.run_id)
        self.assertEqual(run["outcome"], Outcome.OUTCOME_UNKNOWN.value)
        self.assertNotIn("PROVIDER_FAILURE", run["error"] or "")
        self.assertEqual(self.store.get_task("A")["status"], "BLOCKED")   # tidak diulang

    def test_provider_evidence_recorded(self):
        facts = RunFacts(exit_code=1, agent_end=True, final_stop_reason="error",
                         provider_evidence="API error: 429 kuota habis")
        self.store.mark_run_facts(self.claim.run_id, self.claim.fencing_token, facts)
        run = self.store.get_run(self.claim.run_id)
        self.assertIn("failure_cause=PROVIDER_FAILURE", run["error"] or "")
        # outcome dan retry TIDAK berubah
        self.assertEqual(run["outcome"], Outcome.OUTCOME_UNKNOWN.value)
        self.assertEqual(self.store.get_task("A")["status"], "BLOCKED")

    def test_timeout_cause_recorded(self):
        facts = RunFacts(exit_code=None, agent_end=False, final_stop_reason=None, timed_out=True)
        self.store.mark_run_facts(self.claim.run_id, self.claim.fencing_token, facts)
        self.assertIn("failure_cause=TIMEOUT", self.store.get_run(self.claim.run_id)["error"] or "")

    def test_unknown_outcome_is_never_retried(self):
        facts = RunFacts(exit_code=1, agent_end=False, final_stop_reason=None)
        self.store.mark_run_facts(self.claim.run_id, self.claim.fencing_token, facts)
        o = classify(1, False, None, retry_policy=RetryPolicy.NEVER)
        self.assertIs(o, Outcome.OUTCOME_UNKNOWN)
        self.assertFalse(may_retry(o, RetryPolicy.NEVER))


if __name__ == "__main__":
    unittest.main()
