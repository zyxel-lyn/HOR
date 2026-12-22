"""RC2 (WP-RC2-05): diagnostik mission gagal dan kontrak exit code.

Dibuktikan pada mission FAILED nyata dari pilot, dibandingkan dengan mission
COMPLETED yang memang punya laporan.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))


def hor(*args, cwd=None):
    env = dict(os.environ, PYTHONPATH=str(SRC))
    return subprocess.run([sys.executable, "-m", "hor.cli", *args], cwd=cwd or ROOT,
                          capture_output=True, text=True, timeout=180, env=env)


class ReportDiagnostics(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rc2rep_")
        self.db = os.path.join(self.tmp, "m.db")

    def _mission(self, tasks):
        import json
        mp = os.path.join(self.tmp, "manifest.json")
        json.dump({"tasks": tasks}, open(mp, "w"), indent=1)
        r = hor("mission", "create", "--name", "uji", "--workspace", self.tmp,
                "--database", self.db, "--manifest", mp)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.split("mission dibuat: ")[1].split()[0]

    def test_failed_mission_report_message_is_not_misleading(self):
        mid = self._mission([{"task_id": "A", "instruction": "tulis A.txt berisi: x",
                              "expected_content": "x"}])
        # paksa terminal FAILED lewat store langsung (tanpa menjalankan worker)
        from hor.mission.store import MissionStore
        from hor.mission.states import MissionState
        s = MissionStore(self.db)
        s.mission_to(mid, MissionState.RUNNING, "test", "mulai")
        s.mission_to(mid, MissionState.RECONCILING, "test", "rekonsiliasi")
        s.mission_to(mid, MissionState.FAILED, "test", "gagal")
        s.close()

        r = hor("mission", "report", "--mission-id", mid, "--database", self.db)
        self.assertEqual(r.returncode, 2)                      # kontrak exit: DITOLAK
        self.assertNotIn("start/resume dulu", r.stderr)        # pesan lama yang menyesatkan
        self.assertIn("tidak ada laporan final", r.stderr)
        self.assertIn("mission status", r.stderr)

    def test_exit_code_contract(self):
        # 1 = pemakaian salah / target tidak ditemukan (kontrak RC1, test_cli.py menegaskannya)
        r = hor("mission", "status")
        self.assertNotEqual(r.returncode, 0)
        r = hor("mission", "status", "--mission-id", "tidak-ada", "--database", self.db)
        self.assertEqual(r.returncode, 1)
        self.assertIn("tidak ditemukan", r.stderr)
        # 2 = DITOLAK: mission terminal tanpa laporan final
        mid = self._mission([{"task_id": "A", "instruction": "tulis A.txt berisi: x",
                              "expected_content": "x"}])
        from hor.mission.store import MissionStore
        from hor.mission.states import MissionState
        s = MissionStore(self.db)
        s.mission_to(mid, MissionState.RUNNING, "test", "mulai")
        s.mission_to(mid, MissionState.RECONCILING, "test", "rekonsiliasi")
        s.mission_to(mid, MissionState.FAILED, "test", "gagal")
        s.close()
        r = hor("mission", "report", "--mission-id", mid, "--database", self.db)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
