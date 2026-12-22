"""RC2 corrective: failure_cause TERINTEGRASI dengan runtime dan evidence persisten.

Bukan hanya helper: fakta run yang disimpan harus memuat failure_cause tanpa
mengubah outcome maupun retry eligibility.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hor.mission.states import MissionState  # noqa: E402
from hor.mission.store import MissionStore, RunFacts  # noqa: E402
from hor.mission.worker import Outcome, RetryPolicy  # noqa: E402


class IntegratedFailureCause(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rc2fc_")
        self.store = MissionStore(os.path.join(self.tmp, "m.db"))
        self.mid = self.store.create_mission("fc", self.tmp)
        self.store.add_task(self.mid, "A", "Task A", "kerjakan A", manifest_pos=0,
                            retry_policy=RetryPolicy.NEVER)
        self.store.mission_to(self.mid, MissionState.RUNNING, "test", "mulai")

    def tearDown(self):
        self.store.close()

    def _run(self):
        claim = self.store.claim("A")
        return claim.run_id, claim.fencing_token

    def test_provider_error_recorded_without_retry(self):
        rid, tok = self._run()
        facts = RunFacts(exit_code=1, agent_end=True, final_stop_reason="error", answer="")
        status = self.store.mark_run_facts(rid, tok, facts)

        run = self.store.get_run(rid)
        # outcome TIDAK berubah oleh diagnostik
        self.assertEqual(run["outcome"], Outcome.OUTCOME_UNKNOWN.value)
        # diagnostik TERSIMPAN dan dapat dibaca ulang (evidence persisten)
        self.assertIn("failure_cause=PROVIDER_FAILURE", run["error"] or "")
        # tidak diulang otomatis
        self.assertEqual(status, "BLOCKED")
        self.assertEqual(self.store.get_task("A")["status"], "BLOCKED")

    def test_timeout_cause_recorded(self):
        rid, tok = self._run()
        facts = RunFacts(exit_code=None, agent_end=False, final_stop_reason=None, timed_out=True)
        self.store.mark_run_facts(rid, tok, facts)
        run = self.store.get_run(rid)
        self.assertIn("failure_cause=TIMEOUT", run["error"] or "")

    def test_no_cause_note_when_unknown(self):
        rid, tok = self._run()
        facts = RunFacts(exit_code=1, agent_end=False, final_stop_reason=None)
        self.store.mark_run_facts(rid, tok, facts)
        run = self.store.get_run(rid)
        self.assertNotIn("failure_cause", run["error"] or "")


if __name__ == "__main__":
    unittest.main()
