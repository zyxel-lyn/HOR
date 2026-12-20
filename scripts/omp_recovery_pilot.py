"""Recovery pilot with real OMP workers (WP-07).

Mission A->B->C runs with actual OMP workers. The runner is deliberately
interrupted after A is VERIFIED (bounded invocation), then a NEW runner process
resumes from SQLite and finishes B and C. Proves recovery and continuation
together, without re-running A.

Usage: python scripts/omp_recovery_pilot.py [workspace]
Exit 0 only when the mission completes and A ran exactly once.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hor.adapters.omp import OmpAdapter  # noqa: E402
from hor.mission.runner import MissionRunner  # noqa: E402
from hor.mission.store import MissionStore  # noqa: E402

EXPECTED = {"A": "A:alpha", "B": "B:beta-selanjutnya", "C": "C:final"}
TASKS = {
    "A": "Buat file A.txt di direktori kerja berisi tepat satu baris: A:alpha. Jangan membuat file lain.",
    "B": "Baca A.txt di direktori kerja, lalu buat B.txt berisi tepat satu baris: B:beta-selanjutnya. Jangan mengubah A.txt.",
    "C": "Baca B.txt di direktori kerja, lalu buat C.txt berisi tepat satu baris: C:final. Jangan mengubah B.txt.",
}
MODEL = "hrt/deepseek-v4.1-flash-1214"


def make_runner(store, ws):
    ws = Path(ws)
    r = MissionRunner(store, OmpAdapter(), str(ws), None, MODEL, acceptance="deterministic",
                      evidence_dir=str(ws / "evidence"))
    for tid in TASKS:
        r.register_artifact(tid, str(ws / f"{tid}.txt"), expected_content=EXPECTED[tid])
    return r


def main() -> int:
    ws = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="omp_recovery_")).resolve()
    ws.mkdir(parents=True, exist_ok=True)
    db = ws / "pilot.db"
    if db.exists():
        raise SystemExit(f"database sudah ada: {db}")

    store = MissionStore(db)
    mid = store.create_mission("omp-recovery", str(ws))
    for i, tid in enumerate(TASKS):
        store.add_task(mid, tid, f"Task {tid}", TASKS[tid], deps=list(TASKS)[:i],
                       manifest_pos=i, assigned_agent="omp")

    # --- invocation 1: only A, then the invocation ends (simulated interruption)
    first = make_runner(store, ws).run(mid, max_tasks=1, deadline_s=600, task_timeout_s=300)
    a_verified = store.get_task("A")["status"] == "VERIFIED"
    runs_after_first = store._con.execute("SELECT COUNT(*) FROM runs WHERE task_id='A'").fetchone()[0]
    pid_after_crash = store._con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    store.close()

    if not a_verified:
        print(json.dumps({"phase": "1", "status": first.status, "A": store}, default=str)[:400])
        return 1

    # --- invocation 2: a NEW process resumes from the same SQLite file
    resume_code = f'''
import sys, json
sys.path.insert(0, r"{ROOT / 'src'}")
sys.path.insert(0, r"{ROOT}")
from scripts.omp_recovery_pilot import make_runner, TASKS
from hor.mission.store import MissionStore
st = MissionStore(r"{db}")
res = make_runner(st, r"{ws}").run(r"{mid}", max_tasks=5, deadline_s=900, task_timeout_s=300)
print(json.dumps({{"status": res.status, "processed": res.processed,
                  "recovery_actions": res.recovery_actions,
                  "runs": res.runs, "report": res.report_path}}))
st.close()
'''
    r = subprocess.run([sys.executable, "-c", resume_code], capture_output=True, text=True, timeout=1200)
    if r.returncode != 0:
        print("resume gagal:", r.stderr[-800:])
        return 1
    resumed = json.loads(r.stdout.strip().splitlines()[-1])

    store = MissionStore(db)
    out = {
        "mission_id": mid,
        "phase1": {"status": first.status, "A": "VERIFIED"},
        "phase2": resumed,
        "a_runs": store._con.execute("SELECT COUNT(*) FROM runs WHERE task_id='A'").fetchone()[0],
        "task_status": dict(store._con.execute("SELECT task_id, status FROM tasks").fetchall()),
        "artifacts_sha256": {t: hashlib.sha256((ws / f"{t}.txt").read_bytes()).hexdigest()
                            for t in TASKS if (ws / f"{t}.txt").is_file()},
        "leases": store._con.execute("SELECT COUNT(*) FROM leases").fetchone()[0],
        "locks": store._con.execute("SELECT COUNT(*) FROM resource_locks").fetchone()[0],
        "receipts": [tuple(x) for x in store._con.execute(
            "SELECT kind, status FROM delivery_receipts").fetchall()],
    }
    print(json.dumps(out, indent=2, default=str))
    ok = (out["task_status"] == {"A": "VERIFIED", "B": "VERIFIED", "C": "VERIFIED"}
          and out["a_runs"] == 1 and out["leases"] == 0 and out["locks"] == 0)
    store.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
