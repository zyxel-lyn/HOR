"""Worker adapter contract (HOR v0.2).

One interface, three adapters (hermes, omp, rea). The runner never inspects
adapter internals; it only reads WorkerResult.

Design note (WP-02): this module defines the contract and the *classification*
rules. Adapters are implemented in WP-03.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class WorkerKind(str, Enum):
    OMP = "omp"
    REA = "rea"
    HERMES = "hermes"


class Outcome(str, Enum):
    """How a finished worker attempt must be treated by the runner."""

    SUCCESS = "SUCCESS"              # exit 0, agent_end, stop=stop
    FAILED_RETRYABLE = "FAILED"      # deterministic failure, no side effect
    OUTCOME_UNKNOWN = "UNKNOWN"      # may have had a side effect -> BLOCKED
    TIMEOUT = "TIMEOUT"              # killed by deadline
    CANCELLED = "CANCELLED"          # owner stop


@dataclass(frozen=True)
class WorkerRequest:
    """What the runner sends to an adapter."""

    task_id: str
    instruction: str
    workspace: str                   # absolute
    kind: WorkerKind
    provider_model: str | None = None # explicit, e.g. hrt/deepseek-v4.1-flash-1214
    timeout_s: int = 400
    attempt: int = 1
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class WorkerResult:
    """What an adapter returns. Self-report only: the runner verifies."""

    run_id: str
    ok: bool                         # execution success ONLY, never VERIFIED
    outcome: Outcome
    exit_code: int | None = None
    agent_end: bool = False
    final_stop_reason: str | None = None
    worker_pid: int | None = None
    worker_created_epoch_ms: int | None = None
    answer: str = ""
    artifacts: tuple[str, ...] = ()   # paths the worker claims it produced
    errors: tuple[str, ...] = ()
    duration_s: float | None = None


def classify(exit_code: int | None, agent_end: bool,
             final_stop_reason: str | None, timed_out: bool = False,
             cancelled: bool = False) -> Outcome:
    """Map raw process facts to an Outcome.

    A non-zero exit or a missing agent_end means the worker may have done
    partial work, so the outcome is UNKNOWN, never silently retried.
    """
    if cancelled:
        return Outcome.CANCELLED
    if timed_out:
        return Outcome.TIMEOUT
    if exit_code == 0 and agent_end and final_stop_reason == "stop":
        return Outcome.SUCCESS
    if exit_code not in (None, 0):
        return Outcome.FAILED_RETRYABLE
    return Outcome.OUTCOME_UNKNOWN


def is_verified(result: WorkerResult, artifact_verified: bool) -> bool:
    """VERIFIED needs execution success AND a verified artifact.

    ``result.ok`` alone proves only that the worker ran.
    """
    return result.ok and result.outcome is Outcome.SUCCESS and artifact_verified
