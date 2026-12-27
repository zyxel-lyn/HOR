"""Native end-to-end acceptance (WP-10 / HOR-038..040).

ONE master directive enters through the PUBLIC entrypoint (``herompea mission
submit``; the legacy ``hor`` command is an alias). Hermes runtime compiles it, dedependensikan task graph dijalankan
oleh OMP nyata, dan task yang mewajibkan REA diperiksa lewat MCP stdio nyata di
dalam lifecycle mission.

Negative test wajib: REA diinjeksi gagal pada task yang mensyaratkannya, dan
mission TIDAK boleh COMPLETED.

Usage: python scripts/native_acceptance.py [base_dir]
Exit 0 only when both the positive and the negative cases behave correctly.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hor.adapters.omp import OmpAdapter  # noqa: E402
from hor.adapters.rea import ReaAdapter  # noqa: E402
from hor.mission.directive import hermes_compile, validate_hermes_compilation  # noqa: E402
from hor.mission.runner import MissionRunner  # noqa: E402
from hor.mission.store import MissionStore  # noqa: E402

MODEL = "hrt/deepseek-v4.1-flash-1214"
DIRECTIVE = """# Direktif master

1. Tulis A.txt berisi: A:alpha
2. Tulis B.txt dari A.txt berisi: B:beta
3. Tulis C.txt dari B.txt berisi: C:final
"""


def rea_inspector(evidence_dir: Path, fail: bool = False):
    """Real REA MCP inspection; ``fail`` injects an unusable inspector."""
    def inspect(task_id: str, artifact: str) -> dict:
        if fail:
            raise TimeoutError("injeksi: REA timeout pada task yang mewajibkan REA")
        rea = ReaAdapter()
        res = rea.call_tool("inspect_artifact", {"path": str(evidence_dir)}, timeout=240)
        content = (res.get("content") or [{}])[0]
        data = json.loads(content.get("text", "{}")) if content.get("text") else {}
        if "error" in data:
            raise RuntimeError(f"REA menolak: {data['error'].get('code')}")
        identity = (data.get("subject") or {}).get("identity") or {}
        return {"evidence_id": data.get("evidence_id"),
                "subject_sha256": identity.get("sha256"),
                "operation": data.get("operation"),
                "inspector": "rea",
                "inspection_result": "ok",
                "artifact": artifact,
                "task_id": task_id,
                "evidence_path": str(evidence_dir)}
    return inspect


def run_case(base: Path, name: str, rea_fail: bool) -> dict:
    ws = base / name
    ws.mkdir(parents=True, exist_ok=True)
    db = ws / "mission.db"

    # 1. PUBLIC entrypoint: the directive comes from a file, not a constant.
    directive_file = ws / "directive.md"
    directive_file.write_text(DIRECTIVE, encoding="utf-8")
    r = subprocess.run([sys.executable, "-m", "hor.cli", "mission", "submit",
                        "--workspace", str(ws), "--database", str(db),
                        "--directive-file", str(directive_file), "--model", MODEL, "--json"],
                       capture_output=True, text=True, timeout=600,
                       env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, cwd=str(ROOT))
    if r.returncode != 0:
        return {"case": name, "submit_exit": r.returncode, "error": r.stderr[-400:]}
    submitted = json.loads(r.stdout)

    store = MissionStore(db)
    runner = MissionRunner(store, OmpAdapter(), str(ws), None, MODEL,
                           acceptance="deterministic", evidence_dir=str(ws / "evidence"))
    runner.inspection_required = {"C"}          # the final artifact must be REA-checked
    runner.inspector = rea_inspector(ws / "evidence", fail=rea_fail)

    plan = validate_hermes_compilation(
        hermes_compile(DIRECTIVE, model=MODEL), ws, DIRECTIVE)
    for t in plan.tasks:
        runner.register_artifact(t.task_id, t.artifact, expected_content=t.expected_content)

    res = runner.run(submitted["mission_id"], max_tasks=5, deadline_s=1200, task_timeout_s=300)
    out = {
        "case": name,
        "mission_id": submitted["mission_id"],
        "hermes_runtime": submitted["runtime"],
        "hermes_exit": submitted["hermes_exit"],
        "hermes_duration_s": submitted["hermes_duration_s"],
        "graph": {t.task_id: list(t.deps) for t in plan.tasks},
        "runner_status": res.status,
        "task_status": dict(store._con.execute("SELECT task_id, status FROM tasks").fetchall()),
        "runs": res.runs,
        "rea_evidence": [tuple(x) for x in store._con.execute(
            "SELECT task_id, kind, source, substr(sha256,1,12) FROM evidence WHERE kind='rea_inspection'")],
        "report": res.report_path,
        "receipts": [tuple(x) for x in store._con.execute("SELECT kind, status FROM delivery_receipts")],
    }
    store.close()
    return out


def main() -> int:
    base = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="native_")).resolve()
    base.mkdir(parents=True, exist_ok=True)
    positive = run_case(base, "positive", rea_fail=False)
    negative = run_case(base, "negative_rea_failure", rea_fail=True)

    print("=== POSITIVE ===")
    print(json.dumps({k: positive.get(k) for k in
                      ("runner_status", "task_status", "rea_evidence", "receipts", "graph")},
                     indent=2, default=str))
    print("=== NEGATIVE (REA gagal) ===")
    print(json.dumps({k: negative.get(k) for k in
                      ("runner_status", "task_status", "rea_evidence", "receipts")}, indent=2, default=str))

    pos_ok = (positive.get("runner_status") == "COMPLETED"
              and set(positive["task_status"].values()) == {"VERIFIED"}
              and bool(positive["rea_evidence"]))
    neg_ok = (negative.get("runner_status") != "COMPLETED"
              and negative["task_status"].get("C") != "VERIFIED"
              and not negative["rea_evidence"])
    print(f"positive_ok={pos_ok} negative_ok={neg_ok}")
    (base / "acceptance.json").write_text(json.dumps({"positive": positive, "negative": negative},
                                                    indent=2, default=str), encoding="utf-8")
    return 0 if (pos_ok and neg_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
