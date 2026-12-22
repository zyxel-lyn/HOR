"""Integration tests that need the REAL OMP runtime.

They are skipped (not failed) when OMP is not available, so the unit suite
stays portable: a missing runtime is never faked as execution success.
Run them explicitly with HOR_INTEGRATION=1 on a machine that has OMP.
"""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from hor.adapters.omp import find_omp  # noqa: E402


def _omp_available() -> bool:
    try:
        find_omp()
        return True
    except Exception:  # noqa: BLE001
        return False


@unittest.skipUnless(os.environ.get("HOR_INTEGRATION") == "1",
                     "integration: set HOR_INTEGRATION=1")
@unittest.skipUnless(_omp_available(), "integration: OMP tidak tersedia")
class OmpRuntime(unittest.TestCase):
    def test_omp_reports_its_version(self):
        import subprocess
        argv = find_omp()
        out = subprocess.run(argv + ["--version"], capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr[-300:])
        self.assertTrue((out.stdout or out.stderr).strip())


if __name__ == "__main__":
    unittest.main(verbosity=2)
