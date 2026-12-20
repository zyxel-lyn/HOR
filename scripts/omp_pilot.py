"""Real OMP synthetic mission pilot (WP-05A).

Three-task dependency chain executed by REAL OMP workers through the mission
runner. The verifier is a narrow deterministic fixture, not the WP-06 engine.

Usage: python scripts/omp_pilot.py [workspace]
Exit 0 only when the mission completes with all three tasks VERIFIED.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hor.adapters.omp import OmpAdapter  # noqa: E402
from hor.mission.runner import MissionRunner  # noqa: E402
from hor.mission.store import MissionStore  # noqa: E402


# Exact expected content: a prefix-only check would accept A:totally-wrong.
EXPECTED = {"A": "A:alpha", "B": "B:beta-selanjutnya", "C": "C:final"}


def fixture_verifier(task_id: str, run_id: str, path: str) -> tuple[bool, bool, str]:
    """Exact fixture acceptance for this pilot (not the general WP-06 engine).

    machine_ok: the artifact exists and its content is EXACTLY the expected line.
    semantic_ok: a deterministic stand-in for reviewer adjudication - here the
    expected content is the whole requirement, so it repeats the exact match and
    says so, rather than pretending a reviewer looked at it.
    """
    p = Path(path)
    if not p.is_file():
        return False, False, "artefak tidak ada"
    text = p.read_text(encoding="utf-8", errors="replace").strip()
    expected = EXPECTED[task_id]
    ok = text == expected
    return ok, ok, f"harap {expected!r}, dapat {text[:60]!r}"


TASKS = {
    "A": ("Buat file A.txt di direktori kerja berisi tepat satu baris: A:alpha. Jangan membuat file lain.",
          "A.txt"),
    "B": ("Baca A.txt di direktori kerja, lalu buat B.txt berisi tepat satu baris: B:beta-selanjutnya. "
          "Jangan mengubah A.txt.", "B.txt"),
    "C": ("Baca B.txt di direktori kerja, lalu buat C.txt berisi tepat satu baris: C:final. "
          "Jangan mengubah B.txt.", "C.txt"),
}


def main() -> int:
    ws = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="omp_pilot_")).resolve()
    ws.mkdir(parents=True, exist_ok=True)
    db = ws / "pilot.db"
    if db.exists():
        # WP-05B: never silently delete an existing mission database.
        raise SystemExit(f"database mission sudah ada: {db} (pilih workspace baru atau hapus manual)")

    store = MissionStore(db)
    mid = store.create_mission("omp-pilot", str(ws))
    for i, (tid, (instr, art)) in enumerate(TASKS.items()):
        store.add_task(mid, tid, f"Task {tid}", instr, deps=list(TASKS)[:i],
                       manifest_pos=i, assigned_agent="omp")

    adapter = OmpAdapter()
    runner = MissionRunner(store, adapter, str(ws), fixture_verifier,
                           "hrt/deepseek-v4.1-flash-1214", evidence_dir=str(ws / "evidence"))
    for tid, (_, art) in TASKS.items():
        runner.register_artifact(tid, str(ws / art))

    res = runner.run(mid, max_tasks=5, deadline_s=1200, task_timeout_s=300)
    out = {
        "mission_id": mid,
        "status": res.status,
        "processed": res.processed,
        "runs": res.runs,
        "transitions": [{"task": t, "from": f, "to": o, "at_s": s} for t, f, o, s in res.transitions],
        "continuation_latencies_s": res.continuation_latencies,
        "report_path": res.report_path,
        "artifacts": {a: hashlib.sha256((ws / a).read_bytes()).hexdigest()
                      for a in ("A.txt", "B.txt", "C.txt") if (ws / a).is_file()},
        "reason": res.reason,
    }
    print(json.dumps(out, indent=2))
    store.close()
    # Exit 0 only when every task genuinely reached VERIFIED and the mission
    # reconciled to COMPLETED. No credit for a partial run.
    return 0 if res.status == "COMPLETED" else 1


if __name__ == "__main__":
    sys.exit(main())
