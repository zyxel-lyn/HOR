"""Master directive compiler (Herompea v0.2, WP-10).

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


_REA_WORDS = re.compile(r"\b(rea|inspect|inspeksi|periksa)\b", re.IGNORECASE)


def parse_literal(text: str) -> tuple[str, str | None]:
    """Baca kriteria acceptance literal dari satu requirement.

    Mengembalikan ('ok', nilai), ('unsupported', None) bila ada kata
    'berisi'/'contains'/'isi' tetapi literalnya tidak dapat dibaca aman,
    atau ('absent', None) bila memang tidak ada kriteria.
    """
    m = re.search(r"(?:berisi|contains|isi)\s*[:=]?\s*[`'\"]([^`'\"]+)[`'\"]", text, re.IGNORECASE)
    if m:
        return ("ok", m.group(1).strip())
    m = _CONTENT.search(text)
    if m:
        return ("ok", m.group("content").strip().rstrip(".,;"))
    if re.search(r"\b(?:berisi|contains|isi)\b", text, re.IGNORECASE):
        m2 = re.search(r"(?:berisi|contains|isi)\s+(\S+)\s*$", text, re.IGNORECASE)
        if m2 and re.fullmatch(r"[\w.\-/]+:[\w.\-/]+", m2.group(1)):
            return ("ok", m2.group(1))
        return ("unsupported", None)
    return ("absent", None)


def owner_acceptance(directive: str) -> dict[str, str]:
    """Literal acceptance criteria the Owner wrote, per artifact.

    These are the Owner's words, extracted verbatim. Hermes may not replace
    them: a compiled task that disagrees is refused before dispatch.
    """
    out: dict[str, str] = {}
    for text in original_requirements(directive):
        stem = _artifact_of(text)
        form, value = parse_literal(text)
        if stem and form == "ok":
            if stem in out and out[stem] != value:
                out[stem] = ""          # contradictory Owner criteria: unusable
            else:
                out[stem] = value
        elif stem and form == "unsupported":
            out[stem] = ""              # unreadable Owner criteria: unusable
    return out


def _owner_requires_rea(directive: str, task_id: str) -> bool:
    """An Owner requirement for REA is not Hermes's to drop.

    If the directive asks for REA inspection of the task's artifact, the
    inspection stays required even when Hermes answers needs_rea=false.
    """
    for text in original_requirements(directive):
        if _artifact_of(text) == task_id and _REA_WORDS.search(text):
            return True
    return False


def _artifact_of(text: str) -> str | None:
    m = _FILE.search(text)
    return Path(m.group("name")).stem.upper() if m else None


def _match_tasks(text: str, tasks: list[PlannedTask]) -> tuple[list[PlannedTask], str]:
    """Which tasks implement one original requirement.

    Not text similarity: the requirement's artifact must be the task's own
    artifact, and any task that also reads that artifact as a dependency is
    included only when it explicitly consumes it. Returns (tasks, problem).
    """
    stem = _artifact_of(text)
    if stem is None:
        return [], "requirement tanpa artefak yang dapat dipetakan"
    own = [t for t in tasks if t.task_id == stem]
    if not own:
        return [], f"tidak ada task untuk artefak {stem}"
    if len(own) > 1:
        return [], f"mapping ambigu: {len(own)} task untuk artefak {stem}"
    return own, ""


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
    # Prose requirements must not vanish just because the directive also has a
    # numbered list: every substantive paragraph outside the list is kept.
    listed = {i.lower() for i in items}
    for block in text.split("\n\n"):
        b = " ".join(block.split())
        if not b or b.startswith("#") or _ITEM.match(b) or b.lower() in listed:
            continue
        if any(b.lower() in i.lower() for i in listed):
            continue
        items.append(b)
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
        owner_expected = owner_acceptance(directive).get(tid) if directive else None
        if owner_expected is not None:
            if not owner_expected:
                plan.errors.append(f"{tid}: acceptance criteria Owner bertentangan")
            elif expected is not None and expected != owner_expected:
                plan.errors.append(
                    f"{tid}: Hermes mengubah acceptance criteria Owner "
                    f"({expected!r} != {owner_expected!r})")
            expected = owner_expected   # the Owner's literal criterion wins
        plan.tasks.append(PlannedTask(
            task_id=tid, instruction=instruction.strip(), deps=tuple(deps),
            expected_content=expected,
            artifact=str(Path(artifact_dir) / f"{tid}.txt"),
            inspector="rea" if (task.get("needs_rea")
                                or _owner_requires_rea(directive, tid)) else None))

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
    claims: dict[str, list[int]] = {}
    for k, text in enumerate(originals, 1):
        matched, problem = _match_tasks(text, plan.tasks)
        if matched:
            claims.setdefault(matched[0].task_id, []).append(k)
        plan.requirements.append(Requirement(
            f"R-{k:02d}", text, bool(matched), reason=problem, index=k,
            mapped_task=matched[0].task_id if matched else None))
    # One task may satisfy several requirements ONLY when each mapping is
    # explicit (the requirement names that task's artifact). A task claimed by
    # requirements with different artifacts is a guess, so all of them fail.
    for task_id, ks in claims.items():
        if len(ks) > 1:
            stems = {_artifact_of(originals[k - 1]) for k in ks}
            if len(stems) > 1:
                for k in ks:
                    r = plan.requirements[k - 1]
                    plan.requirements[k - 1] = Requirement(
                        r.req_id, r.text, False, index=k,
                        reason=f"mapping ambigu: task {task_id} diklaim beberapa artefak {sorted(stems)}")

    for item in compilation.unresolved:
        plan.requirements.append(Requirement(
            f"U-{len(plan.requirements)+1}", str(item), False,
            reason="Hermes tidak dapat memahami item ini"))
    mapped_ids = {r.mapped_task for r in plan.requirements if r.resolved}
    unmapped_tasks = [t.task_id for t in plan.tasks if originals and t.task_id not in mapped_ids]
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
