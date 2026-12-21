"""Native multi-agent mission pilot (WP-10).

ONE master directive is compiled by Hermes, executed by REAL OMP workers and
inspected by REAL REA (MCP stdio). Nothing is mocked.

Flow: directive -> compilation -> dependency graph -> OMP delegation ->
REA inspection -> verification gate -> immediate continuation -> final report.

Usage: python scripts/multiagent_pilot.py [workspace]
Exit 0 only when every task is VERIFIED and the mission is COMPLETED.
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hor.adapters.omp import OmpAdapter  # noqa: E402
from hor.adapters.rea import ReaAdapter  # noqa: E402
from hor.mission.directive import compile_directive  # noqa: E402
from hor.mission.runner import MissionRunner  # noqa: E402
from hor.mission.store import MissionStore  # noqa: E402

MODEL = "hrt/deepseek-v4.1-flash-1214"

MASTER_DIRECTIVE = """# Direktif master: laporan sintetis tiga agen

1. Tulis A.txt berisi: A:alpha
2. Tulis B.txt dari A.txt berisi: B:beta
3. Tulis C.txt dari B.txt berisi: C:final
"""


def rea_inspect(path: str) -> dict:
    """Real REA inspection through MCP stdio.

    REA's inspect_artifact accepts an archive, package, DIRECTORY, firmware or
    packed executable. A single .txt file is rejected as unsupported, so the
    mission directory is inspected (its digest covers the artifacts).
    """
    rea = ReaAdapter()
    result = rea.call_tool("inspect_artifact", {"path": path}, timeout=240)
    content = (result.get("content") or [{}])[0]
    data = json.loads(content.get("text", "{}")) if content.get("text") else {}
    if "error" in data:
        raise RuntimeError(f"REA menolak {path}: {data['error'].get('code')} "
                           f"{data['error'].get('message', '')[:120]}")
    identity = (data.get("subject") or {}).get("identity") or {}
    return {"evidence_id": data.get("evidence_id"),
            "subject_sha256": identity.get("sha256"),
            "subject_kind": identity.get("kind"),
            "operation": data.get("operation"),
            "confidence": data.get("confidence")}


def main() -> int:
    ws = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="multiagent_")).resolve()
    ws.mkdir(parents=True, exist_ok=True)
    db = ws / "pilot.db"
    if db.exists():
        raise SystemExit(f"database sudah ada: {db}")

    # 1. Hermes: compile the directive (no execution)
    plan = compile_directive(MASTER_DIRECTIVE, ws)
    print("=== KOMPILASI (Hermes) ===")
    print(f"  ok={plan.ok} task={[t.task_id for t in plan.tasks]} deps={[t.deps for t in plan.tasks]}")
    if not plan.ok:
        print("  GAGAL:", plan.errors)
        return 1

    # 2. mission + graph
    store = MissionStore(db)
    mid = store.create_mission("multiagent", str(ws))
    for i, t in enumerate(plan.tasks):
        store.add_task(mid, t.task_id, f"Task {t.task_id}", t.instruction,
                       deps=list(t.deps), manifest_pos=i, expected_content=t.expected_content,
                       assigned_agent="omp")

    runner = MissionRunner(store, OmpAdapter(), str(ws), None, MODEL,
                           acceptance="deterministic", evidence_dir=str(ws / "evidence"))
    for t in plan.tasks:
        runner.register_artifact(t.task_id, t.artifact, expected_content=t.expected_content)

    # 3. run: OMP executes, verification gate decides, continuation is automatic
    res = runner.run(mid, max_tasks=5, deadline_s=1200, task_timeout_s=300)

    # 4. REA inspects each verified artifact (real MCP)
    print("=== PEMERIKSAAN REA ===")
    rea_evidence: dict[str, dict] = {}
    # One real REA inspection of the mission directory: its digest covers
    # every artifact, so each task is bound to that evidence.
    try:
        ev = rea_inspect(str(ws))
    except Exception as e:  # noqa: BLE001 - reported honestly, never faked
        print(f"  REA GAGAL: {e}")
        ev = {}
    for t in plan.tasks:
        status = store.get_task(t.task_id)["status"]
        if status == "VERIFIED" and Path(t.artifact).is_file() and ev.get("evidence_id"):
            rea_evidence[t.task_id] = ev
        print(f"  {t.task_id}: status={status} rea={'ada' if t.task_id in rea_evidence else 'TIDAK ADA'}")
    print(f"  REA evidence_id={str(ev.get('evidence_id'))[:24]}... sha={str(ev.get('subject_sha256'))[:16]}")

    # 5. consolidated report
    report = {
        "master_directive_sha256": plan.directive_sha256,
        "mission_id": mid,
        "compiled_requirements": [vars(r) for r in plan.requirements],
        "dependency_graph": {t.task_id: list(t.deps) for t in plan.tasks},
        "agents": plan.agents,
        "runner_status": res.status,
        "runs": res.runs,
        "continuation_latencies_s": res.continuation_latencies,
        "task_status": dict(store._con.execute("SELECT task_id, status FROM tasks").fetchall()),
        "rea_evidence": rea_evidence,
        "artifacts_sha256": {t.task_id: hashlib.sha256(Path(t.artifact).read_bytes()).hexdigest()
                             for t in plan.tasks if Path(t.artifact).is_file()},
        "leases": store._con.execute("SELECT COUNT(*) FROM leases").fetchone()[0],
        "receipts": [tuple(x) for x in store._con.execute("SELECT kind, status FROM delivery_receipts")],
        "report_path": res.report_path,
    }
    out = ws / "evidence" / "multiagent-report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print("=== HASIL ===")
    print(json.dumps({k: report[k] for k in ("mission_id","runner_status","task_status","artifacts_sha256")},
                     indent=2, default=str))
    print("  rea evidence:", {k: str(v["evidence_id"])[:16] for k, v in rea_evidence.items()})
    print("  laporan:", out)
    store.close()

    all_verified = set(report["task_status"].values()) == {"VERIFIED"}
    rea_ok = len(rea_evidence) == len(plan.tasks) and all(
        (e or {}).get("evidence_id") for e in rea_evidence.values())
    print(f"  ringkasan: verified={all_verified} rea={rea_ok} runner={res.status}")
    return 0 if (all_verified and rea_ok and res.status == "COMPLETED") else 1


if __name__ == "__main__":
    sys.exit(main())
