"""The ``herompea`` command line (WP-08); ``hor`` stays as a compatibility alias.

Operates the real engine and the real persistent store: nothing is simulated.
Every command takes an explicit mission id, workspace and database, supports
human-readable and ``--json`` output, and returns a meaningful exit code.

Exit codes:
  0  success
  1  usage error reported by the command itself (bad argument value,
     unknown mission, missing manifest)
  2  refused by the engine (blocked, live owner, unsafe state) or
     rejected by the argument parser
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from .adapters.base import AdapterError
from .mission.recovery import BLOCKED, OWNER_DECIDES, plan_recovery
from .mission.runner import MissionRunner
from .mission.states import MissionState, TaskState, TransitionError, mission_may_complete
from .mission.store import MissionStore, StoreError

EXIT_OK, EXIT_USAGE, EXIT_REFUSED, EXIT_FAILED = 0, 1, 2, 3
TERMINAL = {MissionState.COMPLETED.value, MissionState.FAILED.value, MissionState.STOPPED.value}


class CliError(Exception):
    def __init__(self, message: str, code: int = EXIT_USAGE):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------- helpers
def _store(args) -> MissionStore:
    db = Path(args.database)
    if not db.is_absolute():
        raise CliError(f"database harus path absolut: {db}")
    if not db.parent.is_dir():
        raise CliError(f"direktori database tidak ada: {db.parent}")
    return MissionStore(db)


def _mission(store: MissionStore, mission_id: str) -> sqlite3.Row:
    try:
        return store.get_mission(mission_id)
    except Exception as e:  # noqa: BLE001
        raise CliError(f"mission tidak ditemukan: {mission_id}") from e


def _emit(args, human: str, data: dict) -> None:
    if args.json:
        print(json.dumps(data, indent=2, default=str))
    else:
        print(human)


def _runner(store: MissionStore, mission: sqlite3.Row, args) -> MissionRunner:
    from .adapters.omp import OmpAdapter
    ws = Path(mission["workspace"])
    if not ws.is_dir():
        raise CliError(f"workspace mission tidak ada: {ws}")
    # Only commands that may execute work get a real adapter.
    may_run = (getattr(args, "subcommand", None) in ("start", "resume")
               or (getattr(args, "subcommand", None) == "submit" and getattr(args, "run", False)))
    adapter = OmpAdapter() if may_run else _NoAdapter()
    r = MissionRunner(store, adapter, str(ws), None,
                      getattr(args, "model", None) or "hrt/deepseek-v4.1-flash-1214",
                      acceptance="deterministic", evidence_dir=str(ws / "evidence"))
    for row in store.tasks(mission["mission_id"]):
        art = row["artifact_path"] or str(Path(ws) / f"{row['task_id']}.txt")
        # The expected content is part of the task row, so the manifest is complete
        # and the exact-content check cannot be skipped by a missing parameter.
        r.register_artifact(row["task_id"], art,
                            expected_content=row["expected_content"] or None)
        # HOR-041: the persisted policy decides, so a restart cannot lose it.
        if row["inspection_required"]:
            r.inspection_required.add(row["task_id"])
    if r.inspection_required:
        r.inspector = _rea_inspector(store, mission["mission_id"], ws)
    return r


def _rea_inspector(store: MissionStore, mission_id: str, ws: Path):
    """REA inspection through the real MCP contract, bound to one mission."""
    import hashlib

    from .adapters.rea import ReaAdapter

    def snapshot_dir(artifact: str, run_id: str) -> tuple[str, str, str]:
        """A per-run subject directory holding exactly the artifact.

        It lives under the workspace (never inside the evidence root, which the
        runner refuses by design), and its manifest records the artifact that
        REA actually inspected, so membership can be verified afterwards.
        """
        art = Path(artifact).resolve()
        snap = Path(ws) / ".hor_subjects" / run_id / art.stem
        if snap.is_dir():
            import shutil
            shutil.rmtree(snap)
        snap.mkdir(parents=True, exist_ok=True)
        import shutil as _sh
        _sh.copy2(art, snap / art.name)
        members = []
        for f in sorted(snap.rglob("*")):
            if f.is_file():
                members.append({"path": f.relative_to(snap).as_posix(),
                                "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
                                "bytes": f.stat().st_size})
        manifest = {"artifact_path": str(art), "artifact_sha256": members[0]["sha256"] if members else None,
                    "run_id": run_id, "task_stem": art.stem, "members": members}
        (snap / "MANIFEST.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        digest = hashlib.sha256("".join(m["path"] + m["sha256"] for m in members).encode()).hexdigest()
        return str(snap), digest, str(art)

    def inspect(task_id: str, artifact: str, context: dict | None = None) -> dict:
        context = context or {}
        run_id = context.get("run_id") or "run"
        subject_dir, membership_digest, artifact_path = snapshot_dir(artifact, run_id)
        rea = ReaAdapter()
        res = rea.call_tool("inspect_artifact", {"path": subject_dir}, timeout=240)
        content = (res.get("content") or [{}])[0]
        data = json.loads(content.get("text", "{}")) if content.get("text") else {}
        if "error" in data:
            return {"inspection_result": "failed", "error": data["error"].get("code"),
                    "task_id": task_id}
        identity = (data.get("subject") or {}).get("identity") or {}
        coverage = (data.get("normalized_result") or {}).get("coverage") or {}
        return {
            "evidence_id": data.get("evidence_id"),
            "inspection_result": "ok",
            "task_id": task_id,
            "mission_id": context.get("mission_id") or mission_id,
            "run_id": run_id,
            "fencing_token": context.get("fencing_token"),
            "operation": data.get("operation"),
            "inspector": "rea",
            "subject_path": subject_dir,
            "subject_sha256": identity.get("sha256"),
            "artifact_path": artifact_path,
            "membership_digest": membership_digest,
            "coverage": coverage,
        }

    return inspect


class _NoAdapter:
    """For commands that must never launch a worker (report, inspect, status)."""

    from .mission.worker import WorkerKind
    kind = WorkerKind.OMP

    def spawn(self, req):  # noqa: ARG002
        raise CliError("command ini tidak boleh menjalankan worker", EXIT_REFUSED)

    def parse(self, *a, **k):  # noqa: ARG002
        raise CliError("command ini tidak boleh menjalankan worker", EXIT_REFUSED)


def _acquire_runner(store: MissionStore, mission_id: str) -> None:
    """Persistent runner ownership, stored in the mission database itself.

    A lock file in a temp directory does not stop a second runner started from a
    different process or working directory; the database does.
    """
    from .adapters.base import process_identity
    me = os.getpid()
    created = process_identity(me)
    with store.immediate():
        row = store._con.execute("SELECT runner_pid, runner_created_ms FROM missions "
                                "WHERE mission_id=?", (mission_id,)).fetchone()
        if row is None:
            raise CliError(f"mission tidak ditemukan: {mission_id}")
        pid, created_ms = row["runner_pid"], row["runner_created_ms"]
        if pid:
            alive = False
            if pid != me:
                try:
                    alive = abs(process_identity(pid) - (created_ms or 0)) <= 2000
                except Exception:  # noqa: BLE001
                    alive = False
            else:
                alive = True
            if alive:
                raise CliError(f"runner lain (pid {pid}) masih aktif untuk mission ini", EXIT_REFUSED)
        store._con.execute("UPDATE missions SET runner_pid=?, runner_created_ms=? WHERE mission_id=?",
                           (me, created, mission_id))


def _release_runner(store: MissionStore, mission_id: str) -> None:
    with store.immediate():
        store._con.execute("UPDATE missions SET runner_pid=NULL, runner_created_ms=NULL "
                           "WHERE mission_id=? AND runner_pid=?", (mission_id, os.getpid()))


def _load_manifest_file(path: str) -> dict:
    p = Path(path)
    if not p.is_file():
        raise CliError(f"manifest tidak ada: {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise CliError(f"manifest bukan JSON valid: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        raise CliError("manifest harus object dengan kunci 'tasks' berupa list")
    return data


def _coerce_max_attempts(value, tid: str) -> int:
    """R5-01: integer positif sebagai kontrak utama. Tolak boolean, desimal,
    null, objek, array, string numerik, dan nilai di luar kapasitas SQLite."""
    if isinstance(value, bool):
        raise CliError(f"max_attempts {tid} harus integer positif, bukan boolean")
    if value is None:
        raise CliError(f"max_attempts {tid} tidak boleh null")
    if isinstance(value, float):
        raise CliError(f"max_attempts {tid} tidak boleh desimal")
    if not isinstance(value, int):
        raise CliError(f"max_attempts {tid} harus integer positif")
    if value <= 0:
        raise CliError(f"max_attempts {tid} harus positif (diberi {value})")
    if value > 9223372036854775807:
        raise CliError(f"max_attempts {tid} melebihi kapasitas penyimpanan SQLite")
    return value


def _coerce_inspection_required(value, tid: str) -> bool:
    """R5-02: inspeksi wajib boolean asli. Tolak 'true'/'false', angka, null."""
    if value is None:
        raise CliError(f"inspection_required {tid} tidak boleh null")
    if not isinstance(value, bool):
        raise CliError(f"inspection_required {tid} harus boolean (true/false)")
    return value


def _validate_tasks(tasks: list[dict]) -> list[dict]:
    """Validate the task graph BEFORE anything is written."""
    ids: set[str] = set()
    for i, task in enumerate(tasks):
        if not isinstance(task, dict):
            raise CliError(f"task #{i} bukan object")
        for key in ("task_id", "instruction"):
            if not task.get(key):
                raise CliError(f"task #{i} tanpa {key}")
        tid = task["task_id"]
        if tid in ids:
            raise CliError(f"task_id duplikat: {tid}")
        ids.add(tid)
        deps = task.get("deps") or []
        if not isinstance(deps, list):
            raise CliError(f"deps {tid} harus list")
        if tid in deps:
            raise CliError(f"task {tid} bergantung pada dirinya sendiri")
        task["max_attempts"] = _coerce_max_attempts(
            task.get("max_attempts", 2), tid)
        task["inspection_required"] = _coerce_inspection_required(
            task.get("inspection_required", False), tid)
    for task in tasks:
        for d in task.get("deps") or []:
            if d not in ids:
                raise CliError(f"dependency tidak dikenal: {d} (task {task['task_id']})")
    graph = {t["task_id"]: list(t.get("deps") or []) for t in tasks}
    state: dict[str, int] = {}

    def visit(n: str) -> None:
        if state.get(n) == 1:
            raise CliError(f"siklus dependency terdeteksi di {n}")
        if state.get(n) == 2:
            return
        state[n] = 1
        for d in graph[n]:
            visit(d)
        state[n] = 2

    for n in graph:
        visit(n)
    return tasks


def cmd_create(args) -> int:
    ws = Path(args.workspace).resolve()
    if not ws.is_dir():
        raise CliError(f"workspace tidak ada: {ws}")
    tasks = _validate_tasks(_load_manifest_file(args.manifest)["tasks"]) if args.manifest else []
    store = _store(args)
    try:
        # R5-01: mission + tasks are one atomic unit; a late task failure
        # leaves no partial mission behind.
        mid = store.create_mission_with_tasks(
            args.name, str(ws), tasks, max_tasks=args.max_tasks)
    finally:
        store.close()
    _emit(args, f"mission dibuat: {mid}\n  task: {len(tasks)}",
          {"mission_id": mid, "workspace": str(ws), "tasks": [t["task_id"] for t in tasks]})
    return EXIT_OK


def _run_engine(args, mission_id: str | None = None) -> int:
    """start, resume and submit --run: the same real engine and ownership."""
    mission_id = mission_id or args.mission_id
    store = _store(args)
    try:
        m = _mission(store, mission_id)
        if m["status"] in TERMINAL:
            raise CliError(f"mission sudah terminal: {m['status']}", EXIT_REFUSED)
        _acquire_runner(store, mission_id)
        try:
            r = _runner(store, m, args)
            res = r.run(mission_id, max_tasks=args.max_tasks, deadline_s=args.deadline,
                        task_timeout_s=args.task_timeout)
        finally:
            _release_runner(store, mission_id)
    finally:
        store.close()
    human = [f"status: {res.status}"]
    if res.recovery_actions:
        human += ["recovery:"] + [f"  {a}" for a in res.recovery_actions]
    human += [f"  {t}: {f} -> {o} ({s}s)" for t, f, o, s in res.transitions]
    _emit(args, "\n".join(human),
          {"status": res.status, "processed": res.processed, "reason": res.reason,
           "runs": res.runs, "report": res.report_path,
           "recovery_actions": res.recovery_actions,
           "transitions": [{"task": t, "from": f, "to": o, "at_s": s} for t, f, o, s in res.transitions]})
    return EXIT_OK if res.status in ("COMPLETED", "BOUNDED", "PAUSED") else EXIT_REFUSED


def cmd_start(args) -> int:
    return _run_engine(args)


def cmd_resume(args) -> int:
    return _run_engine(args)


def cmd_submit(args) -> int:
    """herompea mission submit: ONE master directive -> a validated mission.

    Hermes runtime compiles the directive (native orchestration); the
    deterministic compiler validates types, graph, containment and requirement
    coverage. The resulting execution plan is PERSISTED and is the single source
    of truth: start, resume and recovery never recompile the directive.

    With --run the same command finishes the whole lifecycle, up to the final
    report, from that one directive.
    """
    from .mission.directive import hermes_compile, validate_hermes_compilation

    if args.directive_file:
        text = Path(args.directive_file).read_text(encoding="utf-8")
    else:
        text = sys.stdin.read()
    if not text.strip():
        raise CliError("direktif kosong")
    ws = Path(args.workspace).resolve()
    if not ws.is_dir():
        raise CliError(f"workspace tidak ada: {ws}")

    # One compilation per mission, and this is it.
    comp = hermes_compile(text, model=args.model)
    plan = validate_hermes_compilation(comp, ws, text)
    if not plan.ok:
        raise CliError("direktif tidak dapat dijalankan: " + "; ".join(plan.errors or
                       [f"{r.req_id}: {r.reason}" for r in plan.requirements if not r.resolved]),
                       EXIT_REFUSED)

    store = _store(args)
    try:
        # R5 fix: mission + every task is ONE transaction. A late task
        # validation failure rolls the whole unit back: no partial mission.
        plan_tasks = [
            {"task_id": t.task_id, "title": t.task_id, "instruction": t.instruction,
             "deps": list(t.deps), "manifest_pos": i,
             "expected_content": t.expected_content,
             "inspection_required": t.inspector is not None}
            for i, t in enumerate(plan.tasks)]
        mid = store.create_mission_with_tasks(
            args.name or "submitted", str(ws), plan_tasks, max_tasks=args.max_tasks)
        out = ws / "evidence" / "directive-plan.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(plan.to_json(), encoding="utf-8")
        directive_path = Path(args.directive_file).resolve() if args.directive_file else None
        if directive_path is None:
            directive_path = out.parent / "directive.md"
            directive_path.write_text(text, encoding="utf-8")
        store.set_execution_plan(
            mid, directive_path=str(directive_path), directive_sha256=plan.directive_sha256,
            plan={"tasks": [vars(t) for t in plan.tasks],
                  "requirements": [r.to_dict() for r in plan.requirements],
                  "agents": plan.agents, "hermes_runtime": comp.runtime,
                  "hermes_exit": comp.exit_code, "hermes_duration_s": comp.duration_s},
            plan_path=str(out), compiled_by=comp.runtime)
    finally:
        store.close()
    _emit(args, f"mission dibuat dari direktif: {mid}\n"
                f"  runtime: {comp.runtime} ({comp.duration_s}s, exit {comp.exit_code})\n"
                f"  task: " + " ".join(f"{t.task_id}({'>'.join(t.deps) or '-'})" for t in plan.tasks) +
                f"\n  requirement: {len(plan.requirements)} (semua resolved)\n  plan: {out}",
          {"mission_id": mid, "runtime": comp.runtime, "hermes_exit": comp.exit_code,
           "hermes_duration_s": comp.duration_s, "directive_sha256": plan.directive_sha256,
           "tasks": [vars(t) for t in plan.tasks],
           "requirements": [r.to_dict() for r in plan.requirements],
           "plan_path": str(out)})
    if not getattr(args, "run", False):
        return EXIT_OK
    # --run: continue the SAME lifecycle to the final report.
    return _run_engine(args, mission_id=mid)


def cmd_status(args) -> int:
    """Mission status. Read-only: never mutates a persisted row.

    R5-V1 (WP-F follow-up): the persisted status is not a verdict on the
    evidence NOW. For a terminal COMPLETED mission the same gate is re-checked
    read-only and a gap is reported as `verdict (validasi kini)` with exit 2.
    """
    store = _store(args)
    try:
        m = _mission(store, args.mission_id)
        tasks = store.tasks(args.mission_id)
        ws = Path(m["workspace"])
        verdict, pending = m["status"], []
        if MissionState(m["status"]) in (MissionState.COMPLETED,
                                        MissionState.COMPLETED_WITH_LIMITATIONS):
            ok, open_ids = mission_may_complete(
                {t["task_id"]: TaskState(t["status"]) for t in tasks})
            gaps = list(open_ids)
            if ok:
                gaps = [tid for tid, _reason in store.required_inspection_gaps(
                    args.mission_id, str(ws / "evidence"))]
            if gaps:
                verdict, pending = "STALE_COMPLETED", gaps
    finally:
        store.close()
    counts: dict[str, int] = {}
    for t in tasks:
        counts[t["status"]] = counts.get(t["status"], 0) + 1
    deps = {t["task_id"]: json.loads(t["deps"] or "[]") for t in tasks}
    lines = [f"mission {m['mission_id']}  {m['status']}  ({m['name']})",
             f"  workspace: {m['workspace']}",
             f"  task: {len(tasks)}  " + " ".join(f"{k}={v}" for k, v in sorted(counts.items()))]
    for t in tasks:
        blocked = [d for d in deps[t["task_id"]] if d]
        lines.append(f"  - {t['task_id']:<6} {t['status']:<10} attempt {t['attempts']}/{t['max_attempts']}"
                     + (f"  deps: {','.join(blocked)}" if blocked else ""))
    gaps = list(pending or [])
    if gaps:
        lines.append(f"  verdict (validasi kini): {verdict}")
        lines.append("  gap: " + ", ".join(gaps))
    _emit(args, "\n".join(lines),
          {"mission": dict(m), "tasks": [dict(t) for t in tasks], "counts": counts,
           "verdict": verdict, "gaps": gaps})
    return EXIT_OK if not gaps else EXIT_REFUSED


def cmd_pause(args) -> int:
    return _lifecycle(args, MissionState.PAUSED)


def cmd_stop(args) -> int:
    return _lifecycle(args, MissionState.STOPPED)


def cmd_reconcile(args) -> int:
    """Finalisasi lewat gerbang yang sama dengan runner (MissionStore.reconcile).

    verdict dari store adalah sumber kebenaran: tidak ditafsirkan ulang dan
    StoreError tidak ditangkap di sini (main() memetakannya ke EXIT_REFUSED).
    Exit 0 hanya bila mission benar-benar selesai.

    R5-V1 (WP-F): the persisted mission status (DB) is reported separately
    from the verdict of the validation NOW; a gap never yields exit 0.
    """
    store = _store(args)
    try:
        m = _mission(store, args.mission_id)
        ws = Path(m["workspace"])
        if not ws.is_dir():
            raise CliError(f"workspace mission tidak ada: {ws}")
        verdict, pending = store.reconcile(
            args.mission_id, actor="owner", evidence_dir=str(ws / "evidence"))
        m = _mission(store, args.mission_id)
    finally:
        store.close()
    gaps = list(pending or [])
    persisted_status = m["status"]
    ok = verdict in ("COMPLETED", "COMPLETED_WITH_LIMITATIONS") and not gaps
    # persisted: the validation verdict IS the stored status; False means the
    # verdict is a validation-only result (e.g. STALE_COMPLETED).
    persisted = ok and verdict == persisted_status
    human = [f"mission {m['mission_id']}",
             f"  status (persisted): {persisted_status}",
             f"  verdict (validasi kini): {verdict}"]
    if gaps:
        human.append("  gap: " + ", ".join(gaps))
    _emit(args, "\n".join(human),
          {"mission_id": m["mission_id"], "status": persisted_status,
           "persisted_status": persisted_status, "verdict": verdict,
           "persisted": persisted, "gaps": gaps})
    return EXIT_OK if ok else EXIT_REFUSED


def cmd_resolve(args) -> int:
    """Keputusan pemilik atas satu run yang sudah EXITED (rearm/cancel/accept-partial).

    Bukan retry otomatis: pemilik harus menyebut task, run, keputusan dan alasan.
    Store menolak bila run bukan run aktif, worker masih hidup, atau mission terminal.
    """
    store = _store(args)
    try:
        status = store.resolve_task(args.mission_id, args.task_id, args.run_id,
                                    args.decision, args.reason)
    finally:
        store.close()
    _emit(args, f"task {args.task_id} -> {status} (keputusan owner: {args.decision})",
          {"mission_id": args.mission_id, "task_id": args.task_id,
           "run_id": args.run_id, "decision": args.decision, "status": status})
    return EXIT_OK


def _lifecycle(args, target: MissionState) -> int:
    store = _store(args)
    try:
        m = _mission(store, args.mission_id)
        cur = MissionState(m["status"])
        if cur is target:
            _emit(args, f"mission sudah {target.value}",
                  {"mission_id": args.mission_id, "status": target.value, "changed": False})
            return EXIT_OK
        if cur.value in TERMINAL and target is MissionState.STOPPED:
            _emit(args, f"mission sudah terminal: {cur.value}",
                  {"mission_id": args.mission_id, "status": cur.value, "changed": False})
            return EXIT_OK
        if cur.value in TERMINAL:
            raise CliError(f"mission terminal ({cur.value}) tidak dapat menjadi {target.value}",
                           EXIT_REFUSED)
        if target is MissionState.STOPPED:
            # Stop only cleans up a worker whose identity is confirmed; it never
            # kills an unconfirmed process.
            plan = plan_recovery(store._con, args.mission_id)
            for v in plan.verdicts:
                if v.verdict == OWNER_DECIDES and v.worker_alive:
                    raise CliError(f"worker pid {v.worker_pid} masih hidup dan terkonfirmasi; "
                                   "hentikan dari runner pemiliknya", EXIT_REFUSED)
        store.mission_to(args.mission_id, target, "owner", args.reason)
    finally:
        store.close()
    _emit(args, f"mission {args.mission_id}: {cur.value} -> {target.value}",
          {"mission_id": args.mission_id, "from": cur.value, "to": target.value, "changed": True})
    return EXIT_OK


def cmd_report(args) -> int:
    """Print the durable report. Never launches a worker.

    Checks identity and integrity against the persistent store, and records the
    payload path and hash there so delivery can be retried later.
    """
    import hashlib

    store = _store(args)
    try:
        m = _mission(store, args.mission_id)
        ws = Path(m["workspace"])
        path = Path(m["report_path"]) if m["report_path"] else \
            ws / "evidence" / f"mission-report-{args.mission_id[:8]}.json"
        if not path.is_file():
            # Mission terminal yang gagal tidak akan pernah punya laporan final:
            # menyarankan "start/resume" untuk mission itu adalah pesan yang salah.
            if MissionState(m["status"]).value in TERMINAL:
                raise CliError(
                    f"mission {m['status']}: tidak ada laporan final. "
                    f"periksa dengan: mission status / mission inspect", EXIT_REFUSED)
            raise CliError(f"laporan belum ada: {path} (jalankan start/resume dulu)", EXIT_REFUSED)
        raw = path.read_bytes()
        data = json.loads(raw)
        stored = data.get("report_sha256")
        payload = dict(data)
        payload.pop("report_sha256", None)
        actual = hashlib.sha256(json.dumps(payload, indent=2, default=str).encode("utf-8")).hexdigest()
        if stored != actual:
            raise CliError(f"laporan rusak: hash tersimpan {stored} != hitung {actual}", EXIT_REFUSED)
        if data.get("mission", {}).get("mission_id") != args.mission_id:
            raise CliError("laporan milik mission lain: identitas tidak cocok", EXIT_REFUSED)
        # R5-V1 (WP-F follow-up): the report is a claim about the evidence
        # at completion time. If the gate no longer holds NOW, refuse instead
        # of serving a COMPLETED report with exit 0.
        if MissionState(m["status"]) in (MissionState.COMPLETED,
                                        MissionState.COMPLETED_WITH_LIMITATIONS):
            ok_now, open_ids = mission_may_complete(
                {t["task_id"]: TaskState(t["status"]) for t in store.tasks(args.mission_id)})
            gaps_now = list(open_ids)
            if ok_now:
                gaps_now = [tid for tid, _reason in store.required_inspection_gaps(
                    args.mission_id, str(ws / "evidence"))]
            if gaps_now:
                raise CliError(
                    "laporan '%s' tidak lagi didukung evidence (STALE_COMPLETED); gap: %s"
                    % (m["status"], ", ".join(gaps_now)), EXIT_REFUSED)
        with store.immediate():
            store._con.execute("UPDATE missions SET report_path=?, report_sha256=? WHERE mission_id=?",
                               (str(path), actual, args.mission_id))
    finally:
        store.close()
    if args.json:
        print(json.dumps(data, indent=2, default=str))
    else:
        print(f"laporan: {path}")
        print(f"  mission : {args.mission_id}  {data['mission']['status']}")
        print(f"  hash    : {actual} (terverifikasi)")
        for t in data["tasks"]:
            print(f"  - {t['task_id']:<6} {t['status']:<10} attempt {t['attempts']}/{t['max_attempts']}")
        for r in data["runs"]:
            print(f"    run {r['run_id'][:8]} pid={r['worker_pid']} exit={r['exit_code']} {r['outcome']}")
    return EXIT_OK


def cmd_inspect(args) -> int:
    store = _store(args)
    try:
        m = _mission(store, args.mission_id)
        con = store._con
        runs = [dict(r) for r in con.execute(
            "SELECT run_id, task_id, attempt, adapter, worker_pid, worker_created_epoch_ms, status, "
            "exit_code, outcome, dispatch_attempted_at FROM runs WHERE mission_id=? ORDER BY started_at",
            (args.mission_id,))]
        evidence = [dict(r) for r in con.execute(
            "SELECT task_id, run_id, kind, sha256, bytes FROM evidence WHERE mission_id=?",
            (args.mission_id,))]
        verifications = [dict(r) for r in con.execute(
            "SELECT task_id, run_id, machine_ok, semantic_ok, verifier FROM verifications "
            "WHERE task_id IN (SELECT task_id FROM tasks WHERE mission_id=?)", (args.mission_id,))]
        receipts = [dict(r) for r in con.execute(
            "SELECT kind, idempotency_key, status, attempts FROM delivery_receipts WHERE mission_id=?",
            (args.mission_id,))]
        leases = con.execute("SELECT COUNT(*) FROM leases WHERE task_id IN "
                             "(SELECT task_id FROM tasks WHERE mission_id=?)", (args.mission_id,)).fetchone()[0]
        plan = plan_recovery(con, args.mission_id)
    finally:
        store.close()
    data = {"mission": dict(m), "runs": runs, "evidence": evidence, "verifications": verifications,
            "receipts": receipts, "leases": leases,
            "recovery": {"next_action": plan.next_action,
                         "verdicts": [vars(v) for v in plan.verdicts]}}
    human = [f"mission {m['mission_id']}  {m['status']}",
             f"  recovery berikutnya: {plan.next_action}",
             f"  lease aktif: {leases}  receipt: {len(receipts)}  evidence: {len(evidence)}",
             f"  run: {len(runs)}  verifikasi: {len(verifications)}"]
    for r in runs:
        human.append(f"  run {r['run_id'][:8]} {r['task_id']:<5} attempt {r['attempt']} pid={r['worker_pid']} "
                     f"exit={r['exit_code']} {r['outcome']} marker={'ya' if r['dispatch_attempted_at'] else 'tidak'}")
    for v in plan.verdicts:
        human.append(f"  ! {v.task_id}: {v.verdict} - {v.reason}")
    _emit(args, "\n".join(human), data)
    return EXIT_OK


def cmd_doctor(args) -> int:
    checks: list[tuple[str, bool, str]] = []
    ws = Path(args.workspace) if args.workspace else None
    db = Path(args.database)
    checks.append(("database path absolut", db.is_absolute(), str(db)))
    checks.append(("direktori database ada", db.parent.is_dir(), str(db.parent)))
    checks.append(("database ada", db.is_file(), str(db)))
    if ws:
        checks.append(("workspace ada", ws.is_dir(), str(ws)))
        checks.append(("workspace dapat ditulis", os.access(ws, os.W_OK), str(ws)))
    try:
        from .adapters.omp import find_omp
        omp = find_omp()
        checks.append(("OMP tersedia", True, " ".join(omp)))
    except Exception as e:  # noqa: BLE001
        checks.append(("OMP tersedia", False, str(e)[:120]))
    if db.is_file():
        try:
            st = MissionStore(db)
            n = st._con.execute("SELECT COUNT(*) FROM missions").fetchone()[0]
            v = st._con.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
            st.close()
            checks.append(("database dapat dibuka", True, f"{n} mission, schema {v[0] if v else '?'}"))
        except Exception as e:  # noqa: BLE001
            checks.append(("database dapat dibuka", False, str(e)[:120]))
    ok = all(c[1] for c in checks)
    human = "\n".join(f"  [{'OK' if c[1] else '--'}] {c[0]}: {c[2]}" for c in checks)
    _emit(args, ("doctor: semua siap\n" if ok else "doctor: ada masalah\n") + human,
          {"ok": ok, "checks": [{"name": n, "ok": o, "detail": d} for n, o, d in checks]})
    return EXIT_OK if ok else EXIT_REFUSED


# ----------------------------------------------------------------------- parser
CONSOLE_NAMES = ("herompea", "hor")


def prog_name(default: str = "herompea") -> str:
    """Show the name the command was invoked with.

    ``herompea`` is the primary console script and ``hor`` is kept as a
    compatibility alias; both map to ``hor.cli:main``. Reading argv[0] keeps
    the help text honest for either entry point, and falls back to the new name
    for ``python -m hor.cli`` and direct calls.
    """
    name = os.path.basename(sys.argv[0] or "").lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return name if name in CONSOLE_NAMES else default


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=prog_name(), description="Herompea mission CLI")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp, need_mission: bool = True) -> None:
        if need_mission:
            sp.add_argument("--mission-id", required=True, help="Mission ID eksplisit")
        sp.add_argument("--database", required=True, help="Path absolut file SQLite mission")
        sp.add_argument("--json", action="store_true", help="Keluaran JSON")

    create = sub.add_parser("mission", help="operasi mission")
    msub = create.add_subparsers(dest="subcommand", required=True)

    sp = msub.add_parser("create", help="buat mission baru")
    sp.add_argument("--name", required=True)
    sp.add_argument("--workspace", required=True)
    sp.add_argument("--max-tasks", type=int, default=None)
    sp.add_argument("--manifest", default=None, help="JSON: {\"tasks\": [...]} divalidasi sebelum ditulis")
    common(sp, need_mission=False)
    sp.set_defaults(func=cmd_create)

    sp = msub.add_parser("submit", help="satu direktif master -> mission tervalidasi (Hermes runtime)")
    sp.add_argument("--workspace", required=True)
    sp.add_argument("--name", default=None)
    sp.add_argument("--max-tasks", type=int, default=None)
    sp.add_argument("--model", default=None, help="model Hermes eksplisit")
    sp.add_argument("--directive-file", default=None, help="file direktif (default: stdin)")
    sp.add_argument("--run", action="store_true", help="selesaikan lifecycle sampai laporan final")
    sp.add_argument("--deadline", type=int, default=1800)
    sp.add_argument("--task-timeout", type=int, default=300)
    common(sp, need_mission=False)
    sp.set_defaults(func=cmd_submit)

    for name, fn, extra in (("start", cmd_start, True), ("status", cmd_status, False),
                            ("pause", cmd_pause, False), ("resume", cmd_resume, True),
                            ("stop", cmd_stop, False), ("report", cmd_report, False),
                            ("inspect", cmd_inspect, False),
                            ("reconcile", cmd_reconcile, False)):
        sp = msub.add_parser(name)
        common(sp)
        sp.add_argument("--reason", default="diminta owner")
        if extra:                       # commands that may run the engine
            sp.add_argument("--max-tasks", type=int, default=5)
            sp.add_argument("--deadline", type=int, default=900)
            sp.add_argument("--task-timeout", type=int, default=300)
            sp.add_argument("--model", default=None, help="provider/model eksplisit")
        sp.set_defaults(func=fn)

    # Keputusan pemilik atas satu run yang EXITED (bukan retry otomatis).
    rv = msub.add_parser("resolve", help="owner: rearm/cancel/accept-partial satu run EXITED")
    common(rv)
    rv.add_argument("--task-id", required=True)
    rv.add_argument("--run-id", required=True)
    rv.add_argument("--decision", required=True, choices=["rearm", "cancel", "accept-partial"])
    rv.add_argument("--reason", required=True)
    rv.set_defaults(func=cmd_resolve)

    doc = sub.add_parser("doctor", help="periksa kesiapan environment")
    doc.add_argument("--database", required=True)
    doc.add_argument("--workspace", default=None)
    doc.add_argument("--json", action="store_true")
    doc.set_defaults(func=cmd_doctor)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "mission" and not hasattr(args, "func"):
        print(f"gunakan: {prog_name()} mission {{create,start,status,pause,resume,stop,report,inspect,reconcile}}",
              file=sys.stderr)
        return EXIT_USAGE
    try:
        return args.func(args)
    except CliError as e:
        print(f"error: {e}", file=sys.stderr)
        return e.code
    except (StoreError, TransitionError, AdapterError, sqlite3.DatabaseError,
              OSError, subprocess.SubprocessError) as e:  # noqa: BLE001
        # Engine refusals (TransitionError, StoreError, ...) are reported as a
        # refusal with a real message, never as a traceback.
        print(f"ditolak: {type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_REFUSED
    except ValueError as e:  # noqa: BLE001
        # Invalid argument values (e.g. --max-tasks -1, non-boolean manifest
        # field) are usage errors: exit 1, never a traceback.
        print(f"error: {e}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
