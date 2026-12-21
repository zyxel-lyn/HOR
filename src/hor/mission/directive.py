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
from dataclasses import dataclass, field
from pathlib import Path

# "1. Tulis A.txt berisi: A:alpha" / "- Buat B.txt dari A.txt" / "3) hasil akhir C.txt"
_ITEM = re.compile(r"^\s*(?:\d+[.)]|[-*])\s+(?P<text>.+?)\s*$")
# an expected literal content is declared with "berisi:" / "contains:"
_CONTENT = re.compile(r"(?:berisi|contains|isi)\s*[:=]\s*[`'\"]?(?P<content>[^`'\"]+?)[`'\"]?\s*$",
                      re.IGNORECASE)
# an artifact is the first filename-looking token
_FILE = re.compile(r"\b(?P<name>[\w./-]+\.(?:txt|md|json|py|sql|csv|log))\b")
# a dependency is declared by reading another artifact
_READS = re.compile(r"\b(?:dari|reads?|membaca|berdasarkan)\s+(?P<name>[\w./-]+\.(?:txt|md|json|py|sql|csv|log))\b",
                    re.IGNORECASE)


@dataclass(frozen=True)
class Requirement:
    req_id: str
    text: str
    resolved: bool
    reason: str = ""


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
            "requirements": [vars(r) for r in self.requirements],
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
        expected = content_match.group("content").strip() if content_match else None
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
