"""Herompea agent routing: decide which specialist handles a task.

Pure decision logic, no side effects. The orchestrator (Hermes) calls
``route`` and then delegates through the matching adapter.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Agent(str, Enum):
    """The three agents that make up Herompea."""

    HERMES = "hermes"
    OMP = "omp"
    REA = "rea"


class TaskKind(str, Enum):
    """Coarse classification of a user request."""

    CODING = "coding"
    REVERSE_ENGINEERING = "reverse_engineering"
    MIXED = "mixed"
    GENERAL = "general"


# Keyword sets are deliberately small and readable. They are a heuristic,
# and the orchestrator may always override the result.
_CODING = (
    "code", "coding", "implement", "build", "app", "application", "bug", "fix",
    "refactor", "test", "tests", "unit test", "cli", "script", "function",
    "module", "class", "debug", "compile", "lint", "kode", "aplikasi", "perbaiki",
)
_RE = (
    "reverse engineering", "reverse-engineer", "binary", "disassemble", "metadata",
    "artifact", "artefak", "malware", "pe file", "elf", "apk", "firmware", "opcode",
    "decompile", "struktur binary",
)


@dataclass(frozen=True)
class Route:
    """A routing decision."""

    kind: TaskKind
    agents: tuple[Agent, ...]
    reason: str

    @property
    def primary(self) -> Agent:
        return self.agents[0]


def classify(text: str) -> TaskKind:
    """Classify a request as coding, reverse engineering, mixed or general."""
    low = (text or "").lower()
    has_code = any(k in low for k in _CODING)
    has_re = any(k in low for k in _RE)
    if has_code and has_re:
        return TaskKind.MIXED
    if has_re:
        return TaskKind.REVERSE_ENGINEERING
    if has_code:
        return TaskKind.CODING
    return TaskKind.GENERAL


def route(text: str) -> Route:
    """Return the routing decision for a user request.

    Coding goes to OMP, authorized reverse engineering goes to REA, mixed
    work is serialised as OMP then REA, and everything else stays with
    Hermes. Hermes always verifies the result independently.
    """
    kind = classify(text)
    if kind is TaskKind.CODING:
        return Route(kind, (Agent.OMP,), "software engineering task -> OMP")
    if kind is TaskKind.REVERSE_ENGINEERING:
        return Route(kind, (Agent.REA,), "artifact analysis task -> REA")
    if kind is TaskKind.MIXED:
        return Route(kind, (Agent.OMP, Agent.REA), "build first, then inspect the artifact -> OMP then REA")
    return Route(kind, (Agent.HERMES,), "planning/coordination -> Hermes")
