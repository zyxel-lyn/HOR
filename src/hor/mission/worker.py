"""Worker adapter contract (Herompea v0.2).

WP-02R changes:
- HOR-002: a structured result is required. Empty output or a ``[SILENT]``
  sentinel is never a success, even with exit 0, ``agent_end`` and
  ``stopReason=stop``.
- HOR-003: retry is allowed only when the failure is provably repeat-safe or
  the task declares a valid idempotency contract. Otherwise the outcome is
  UNKNOWN, which the runner maps to BLOCKED.
- Killing a worker does not undo a side effect that already happened.

Design-only module; adapters are implemented in their own work package.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

SILENT_SENTINELS = ("[SILENT]", "[silent]", "SILENT", "")


class WorkerKind(str, Enum):
    OMP = "omp"
    REA = "rea"
    HERMES = "hermes"


class Outcome(str, Enum):
    """How a finished worker attempt must be treated by the runner."""

    SUCCESS = "SUCCESS"                # structured, non-empty result
    EMPTY_OUTPUT = "EMPTY"             # exit fine but no usable result (HOR-002)
    FAILED_RETRYABLE = "FAILED"        # provably safe to repeat (HOR-003)
    OUTCOME_UNKNOWN = "UNKNOWN"        # may have had a side effect -> BLOCKED
    TIMEOUT = "TIMEOUT"
    CANCELLED = "CANCELLED"


class RetryPolicy(str, Enum):
    """HOR-003: who decides whether a failed attempt may be repeated."""

    NEVER = "never"                   # default for unknown outcomes
    IDEMPOTENT_TASK = "idempotent"     # task contract says repeating is safe
    PROVEN_NO_SIDE_EFFECT = "no_side_effect"


@dataclass(frozen=True)
class WorkerRequest:
    task_id: str
    instruction: str
    workspace: str
    kind: WorkerKind
    provider_model: str | None = None
    timeout_s: int = 400
    attempt: int = 1
    retry_policy: RetryPolicy = RetryPolicy.NEVER
    env: dict[str, str] = field(default_factory=dict)
    # HOR-022: the canonical run id comes from the persistent store, so the
    # request, the raw log directory, the evidence and the worker identity all
    # share one identity. Adapters must not invent their own.
    run_id: str | None = None


@dataclass(frozen=True)
class WorkerResult:
    """Self-report from an adapter. The runner verifies independently."""

    run_id: str
    ok: bool                          # execution success ONLY, never VERIFIED
    outcome: Outcome
    exit_code: int | None = None
    agent_end: bool = False
    final_stop_reason: str | None = None
    answer: str = ""
    artifacts: tuple[str, ...] = ()
    worker_pid: int | None = None
    worker_created_epoch_ms: int | None = None
    errors: tuple[str, ...] = ()
    duration_s: float | None = None

    @property
    def has_usable_output(self) -> bool:
        return bool(self.answer) and self.answer.strip() not in SILENT_SENTINELS


def classify(exit_code: int | None, agent_end: bool, final_stop_reason: str | None,
             answer: str = "", timed_out: bool = False, cancelled: bool = False,
             retry_policy: RetryPolicy = RetryPolicy.NEVER) -> Outcome:
    """Map raw process facts to an Outcome.

    Order matters: cancellation and timeout first, then the structured-result
    check (HOR-002), then retry safety (HOR-003).
    """
    if cancelled:
        return Outcome.CANCELLED
    if timed_out:
        return Outcome.TIMEOUT

    process_finished = exit_code == 0 and agent_end and final_stop_reason == "stop"
    if process_finished:
        # HOR-002: the process ending cleanly is not a task success.
        if not answer or answer.strip() in SILENT_SENTINELS:
            return Outcome.EMPTY_OUTPUT
        return Outcome.SUCCESS

    # Non-zero exit or truncated stream: a side effect may already exist.
    # HOR-003: only repeat when it is provably safe.
    if retry_policy is RetryPolicy.PROVEN_NO_SIDE_EFFECT:
        return Outcome.FAILED_RETRYABLE
    if retry_policy is RetryPolicy.IDEMPOTENT_TASK:
        return Outcome.FAILED_RETRYABLE
    return Outcome.OUTCOME_UNKNOWN


def may_retry(outcome: Outcome, retry_policy: RetryPolicy) -> bool:
    """A retry needs a repeatable outcome AND an authorising policy."""
    if outcome is Outcome.FAILED_RETRYABLE:
        return retry_policy in (RetryPolicy.IDEMPOTENT_TASK, RetryPolicy.PROVEN_NO_SIDE_EFFECT)
    return False


def is_verified(result: WorkerResult, artifact_verified: bool,
                verification_record_id: str | None) -> bool:
    """VERIFIED needs execution success AND a verified artifact AND a record."""
    return (result.ok and result.outcome is Outcome.SUCCESS
            and artifact_verified and bool(verification_record_id))
