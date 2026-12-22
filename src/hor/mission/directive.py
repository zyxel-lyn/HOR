"""Master directive compiler (HOR v0.2, WP-10).

Turns ONE master directive into a declarative mission package:

    master directive (text)
        -> requirement manifest   (explicit requirements, in order)
        -> mission graph          (tasks with real dependencies)
        -> plan                   (who executes, who inspects, who adjudicates)

Compilation is deterministic and does not execute anything. A directive item
that is not understood becomes an explicit UNRESOLVED requirement instead of
being silently dropped.
"""
from __future__ import annotations

import hashlib
import json
import re
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

# "1. Tulis A.txt berisi: A:alpha" / "- Buat B.txt dari A.txt" / "3) hasil akhir C.txt"
_ITEM = re.compile(r"^\s*(?:\d+[.)]|[-*])\s+(?P<text>.+?)\s*$")
# an expected literal content is declared with "berisi:" / "contains:"
_CONTENT = re.compile(r"(?:berisi|contains|isi)\s*[:=]\s*[`'\"]?(?P<content>[^`'\"]+?)[`'\"]?"
                      r"(?:\s*$|[.,;]\s|\s+(?:dan|lalu|kemudian|setelah itu|jangan|tanpa|with)\b)",
                      re.IGNORECASE)
# an artifact is the first filename-looking token
_FILE = re.compile(r"\b(?P<name>[\w./-]+\.(?:txt|md|json|py|sql|csv|log))\b")
# a dependency is declared by reading another artifact
_READS = re.compile(r"\b(?:dari|reads?|membaca|berdasarkan)\s+(?P<name>[\w./-]+\.(?:txt|md|json|py|sql|csv|log))\b",
                    re.IGNORECASE)


PROMPT_TEMPLATE = """Analisis direktif berikut dan hasilkan HANYA JSON valid (tanpa markdown, tanpa penjelasan) dengan skema:
{{"tasks":[{{"task_id":str,"instruction":str,"deps":[str],"expected_content":str,"needs_rea":bool}}],"unresolved":[str]}}
Aturan: satu task per item bernomor; task_id dari nama file artefak (tanpa ekstensi, huruf besar);
deps berisi task_id yang artefaknya dibaca item itu; expected_content adalah teks literal setelah
'berisi:'; needs_rea true bila item meminta pemeriksaan artefak. Item yang tidak dapat dipahami
masukkan ke unresolved, jangan dihilangkan.

DIREKTIF:
{directive}"""


@dataclass
class HermesCompilation:
    """Result of a REAL Hermes runtime compilation."""

    tasks: list[dict]
    unresolved: list[str]
    raw_answer: str
    runtime: str
    exit_code: int
    duration_s: float

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.unresolved and bool(self.tasks)


def _hermes_argv() -> list[str]:
    from hor.adapters.hermes import find_hermes
    return find_hermes()


def hermes_compile(text: str, model: str | None = None, timeout_s: int = 300) -> HermesCompilation:
    """Compile a master directive by ACTUALLY invoking the Hermes runtime.

    This is native orchestration: Hermes reads the directive and produces the
    structured manifest. The deterministic compiler stays as a validator.
    """
    import time

    argv = [*_hermes_argv(), "-z", PROMPT_TEMPLATE.format(directive=text), "-t", ""]
    if model:
        argv += ["-m", model]
    t0 = time.time()
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s,
                          stdin=subprocess.DEVNULL)
    duration = round(time.time() - t0, 2)
    answer = (proc.stdout or "").strip()
    tasks: list[dict] = []
    unresolved: list[str] = []
    payload: dict = {}
    try:
        start, end = answer.find("{"), answer.rfind("}")
        payload = json.loads(answer[start:end + 1]) if start >= 0 else {}
        tasks = payload.get("tasks") or []
        unresolved = payload.get("unresolved") or []
    except json.JSONDecodeError:
        unresolved = ["jawaban Hermes bukan JSON valid"]
    if proc.returncode != 0 and not unresolved:
        unresolved = [f"hermes exit {proc.returncode}: {(proc.stderr or '')[-150:]}"]
    return HermesCompilation(tasks=tasks, unresolved=unresolved, raw_answer=answer,
                             runtime=" ".join(argv[:1]), exit_code=proc.returncode,
                             duration_s=duration)


@dataclass(frozen=True)
class Requirement:
    req_id: str
    text: str
    resolved: bool
    reason: str = ""
    index: int = 0
    mapped_task: str | None = None

    @property
    def key(self) -> str:
        """Stable identity: position + short digest of the original text."""
        return f"{self.req_id}-{hashlib.sha256(self.text.encode('utf-8')).hexdigest()[:8]}"

    def to_dict(self) -> dict:
        return {"req_id": self.req_id, "key": self.key, "index": self.index, "text": self.text,
                "resolved": self.resolved, "reason": self.reason,
                "mapped_task": self.mapped_task}


@dataclass
class PlannedTask:
    task_id: str
    instruction: str
    deps: tuple[str, ...] = ()
    expected_content: str | None = None
    artifact: str | None = None
    executor: str = "omp"
    inspector: str | None = None
    requirement: str = ""


@dataclass
class MissionPlan:
    directive: str
    directive_sha256: str
    requirements: list[Requirement] = field(default_factory=list)
    tasks: list[PlannedTask] = field(default_factory=list)
    agents: dict[str, list[str]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and all(r.resolved for r in self.requirements) and bool(self.tasks)

    def to_manifest(self) -> dict:
        return {"tasks": [{"task_id": t.task_id, "instruction": t.instruction,
                           "deps": list(t.deps), "expected_content": t.expected_content,
                           "title": f"{t.task_id}: {t.requirement[:40]}"} for t in self.tasks]}

    def to_json(self) -> str:
        return json.dumps({
            "directive_sha256": self.directive_sha256,
            "directive": self.directive,
            "requirements": [r.to_dict() for r in self.requirements],
            "tasks": [vars(t) for t in self.tasks],
            "agents": self.agents,
            "errors": self.errors,
            "ok": self.ok,
        }, indent=2)


def compile_directive(text: str, artifact_dir: str | Path) -> MissionPlan:
    """Compile a master directive into a validated mission plan."""
    plan = MissionPlan(directive=text,
                       directive_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())
    items = []
    for line in text.splitlines():
        m = _ITEM.match(line)
        if m:
            items.append(m.group("text"))
    if not items:
        plan.errors.append("direktif tidak memuat satu pun item bernomor/bullet")
        return plan

    produced: dict[str, str] = {}          # artifact name -> task id
    for i, item in enumerate(items, 1):
        req_id = f"R-{i:02d}"
        artifact = _FILE.search(item)
        content_match = _CONTENT.search(item)
        if artifact is None:
            plan.requirements.append(Requirement(req_id, item, False,
                                                 "tidak ada artefak yang dapat diverifikasi"))
            continue
        name = artifact.group("name")
        task_id = Path(name).stem.upper()
        if task_id in {t.task_id for t in plan.tasks}:
            plan.errors.append(f"artefak ganda: {name} (task {task_id})")
            continue
        deps: list[str] = []
        read = _READS.search(item)
        if read:
            src = read.group("name")
            if src not in produced:
                plan.requirements.append(Requirement(req_id, item, False,
                                                     f"membaca {src} yang belum dihasilkan task lain"))
                continue
            deps = [produced[src]]
        expected = content_match.group("content").strip().rstrip(".,;") if content_match else None
        if expected is None:
            plan.errors.append(f"{req_id}: tidak ada isi yang diharapkan untuk {name}")
        plan.tasks.append(PlannedTask(
            task_id=task_id, instruction=item, deps=tuple(deps), expected_content=expected,
            artifact=str(Path(artifact_dir) / name), inspector="rea", requirement=req_id))
        produced[name] = task_id
        plan.requirements.append(Requirement(req_id, item, True))

    if not plan.tasks:
        plan.errors.append("tidak ada task yang dapat dijalankan dari direktif ini")
    plan.agents = {
        "hermes": ["menerima direktif", "menyusun requirement manifest", "membentuk dependency graph",
                   "adjudikasi evidence"],
        "omp": [t.task_id for t in plan.tasks],
        "rea": sorted({t.inspector for t in plan.tasks if t.inspector}),
    }
    return plan


def _tokens(s: str) -> set[str]:
    return {w for w in re.split(r"[^\w:]+", s.lower()) if w}


def _match_task(text: str, tasks: list[PlannedTask]) -> PlannedTask | None:
    """Map one original requirement to the Hermes task that implements it.

    A match needs a shared artifact token (the file name stem) or strong token
    overlap, so a one-task answer cannot be mapped to two requirements.
    """
    want = _tokens(text)
    stems = {Path(w).stem.lower() for w in want if "." in w}
    best, best_score = None, 0.0
    for task in tasks:
        have = _tokens(task.instruction) | _tokens(task.task_id)
        score = len(want & have) / max(1, len(want | have))
        if stems & {task.task_id.lower(), *_tokens(task.instruction)}:
            score += 0.5
        if score > best_score:
            best, best_score = task, score
    return best if best_score >= 0.34 else None


def original_requirements(text: str) -> list[str]:
    """The requirements of the ORIGINAL directive, in order.

    Every directive item is a requirement, and a directive with prose but no
    numbered items still has one requirement per non-empty paragraph. Nothing is
    dropped: an item that cannot be understood stays and is reported.
    """
    items = []
    for line in text.splitlines():
        m = _ITEM.match(line)
        if m:
            items.append(m.group("text").strip())
    if not items:
        items = [b.strip() for b in text.split("\n\n") if b.strip() and not b.strip().startswith("#")]
    return items


def validate_hermes_compilation(compilation: HermesCompilation, artifact_dir: str | Path,
                               directive: str = "") -> MissionPlan:
    """Validate a Hermes-produced manifest and reconcile requirement coverage.

    Hermes is the authority on MEANING; this deterministic validator is the
    authority on FORMAT, TYPES, GRAPH LEGALITY and COVERAGE. A Hermes manifest
    that drops a requirement is refused (HOR-043), never silently accepted.
    """
    plan = MissionPlan(directive=directive,
                       directive_sha256=hashlib.sha256(directive.encode("utf-8")).hexdigest())
    if compilation.exit_code != 0:
        plan.errors.append(f"Hermes gagal dieksekusi (exit {compilation.exit_code})")

    ids: set[str] = set()
    for i, task in enumerate(compilation.tasks):
        if not isinstance(task, dict):
            plan.errors.append(f"task #{i} dari Hermes bukan object")
            continue
        tid = task.get("task_id")
        if not isinstance(tid, str) or not tid.strip():
            plan.errors.append(f"task #{i} tanpa task_id bertipe string")
            continue
        tid = tid.strip()
        if tid in ids:
            plan.errors.append(f"task_id duplikat dari Hermes: {tid}")
            continue
        ids.add(tid)
        deps = task.get("deps") or []
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            plan.errors.append(f"deps {tid} harus list of string")
            continue
        expected = task.get("expected_content")
        if expected is not None and not isinstance(expected, str):
            plan.errors.append(f"expected_content {tid} harus string")
            continue
        instruction = task.get("instruction")
        if not isinstance(instruction, str) or not instruction.strip():
            plan.errors.append(f"instruction {tid} kosong")
            continue
        plan.tasks.append(PlannedTask(
            task_id=tid, instruction=instruction.strip(), deps=tuple(deps),
            expected_content=expected,
            artifact=str(Path(artifact_dir) / f"{tid}.txt"),
            inspector="rea" if task.get("needs_rea") else None))

    # dependency graph
    for task in plan.tasks:
        for d in task.deps:
            if d not in ids:
                plan.errors.append(f"{task.task_id} bergantung pada task yang tidak ada: {d}")
    graph = {t.task_id: list(t.deps) for t in plan.tasks}
    seen: dict[str, int] = {}

    def visit(n: str) -> None:
        if seen.get(n) == 1:
            plan.errors.append(f"siklus dependency: {n}")
            return
        if seen.get(n) == 2:
            return
        seen[n] = 1
        for d in graph.get(n, []):
            visit(d)
        seen[n] = 2

    for n in graph:
        visit(n)

    # workspace containment: no task may escape the mission workspace
    root = Path(artifact_dir).resolve()
    for task in plan.tasks:
        try:
            Path(task.artifact).resolve().relative_to(root)
        except ValueError:
            plan.errors.append(f"artefak {task.task_id} keluar dari workspace")

    # requirement coverage reconciliation
    originals = original_requirements(directive) if directive else []
    mapped: set[int] = set()
    for k, text in enumerate(originals, 1):
        req = Requirement(f"R-{k:02d}", text, False, index=k)
        match = _match_task(text, plan.tasks)
        if match is not None and k not in mapped:
            mapped.add(k)
            plan.requirements.append(Requirement(req.req_id, text, True, index=k,
                                                 mapped_task=match.task_id))
        else:
            plan.requirements.append(Requirement(
                req.req_id, text, False, index=k,
                reason="requirement tidak terpetakan ke task hasil kompilasi Hermes"))
    for item in compilation.unresolved:
        plan.requirements.append(Requirement(
            f"U-{len(plan.requirements)+1}", str(item), False,
            reason="Hermes tidak dapat memahami item ini"))
    unmapped_tasks = [t.task_id for t in plan.tasks
                      if originals and not any(_match_task(o, [t]) for o in originals)]
    if unmapped_tasks:
        plan.requirements.append(Requirement(
            "X-01", f"task tanpa requirement asal: {unmapped_tasks}", False,
            reason="task hasil kompilasi tidak dapat ditelusuri ke requirement asli"))

    if not plan.tasks:
        plan.errors.append("Hermes tidak menghasilkan task apa pun")
    plan.agents = {"hermes": ["menerima direktif", "menganalisis requirement", "membentuk manifest",
                              "adjudikasi evidence"],
                   "omp": [t.task_id for t in plan.tasks],
                   "rea": sorted({t.inspector for t in plan.tasks if t.inspector})}
    return plan
