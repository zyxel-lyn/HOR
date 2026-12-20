You are implementing WP-03R hardening in an existing Python project. Repository: D:\HOR_WT_V02

## Project layout
- Package source: src/hor/mission/
  - states.py    : enums MissionState, TaskState, RunState; legal transition tables; guards (guard_task_running, guard_worker_mutation, guard_verified, guard_not_applicable); WorkerIdentity dataclass
  - worker.py    : WorkerRequest, WorkerResult, Outcome enum, RetryPolicy, classify(), may_retry(), is_verified()
  - selection.py : dependency-aware task selection
  - schema.py    : SCHEMA_VERSION (currently 3), apply_schema(con), installed_version(con), migrate(con, from_version)
  - store.py     : class MissionStore (SQLite persistent store)
- Tests: tests/mission/test_*.py  (unittest; run with: python -m unittest discover -s tests -t .)

## Environment
- Windows, Python 3.14. Use pathlib and forward-slash paths like C:/Users/... where needed.
- Do NOT touch any path outside D:\HOR_WT_V02. Do NOT modify main branch, do NOT run git commands that change branches.
- Do NOT access any directory named BNB or anything under D:\Wildanun Mukhallid.
- Do NOT print or store credentials.

## Task: fix these defects in store.py / schema.py / states.py (targeted corrections, NOT a rewrite)

### A. Guarded Store API (prevents PENDING->READY->CLAIMED->DISPATCHED->RUNNING without a run)
- `MissionStore.task_to()` is a generic transition method that currently allows a task to reach RUNNING with no run record.
- Restrict it: a task may only enter RUNNING via `record_identity()` which must have a real active run with recorded worker identity (pid + creation time + run_id).
- In `finish_run()`, do NOT fabricate intermediate states. If the task is still CLAIMED and the worker actually ran, that is an unknown-outcome case: go to BLOCKED with a clear reason, not DISPATCHED->RUNNING invented.
- Every authoritative transition must be guarded in the store itself.

### B. No false VERIFIED
- `finish_run(run_id, token, facts, artifact_path=..., artifact_sha256=...)` currently trusts `facts.outcome=SUCCESS` and marks VERIFIED when path/hash strings are present, even when exit_code=1, agent_end=False, answer="".
- Recompute the outcome from raw facts with `worker.classify(exit_code, agent_end, final_stop_reason, answer=answer, ...)` and ignore any caller-supplied outcome that contradicts it.
- `finish_run` must persist execution results and, at most, move the task to VERIFYING. It must NOT set VERIFIED.
- Add a SEPARATE guarded method `verify_and_attach(task_id, run_id, token, verification)` where verification carries machine_ok, semantic_ok, artifact_sha256 and the artifact must exist on disk and its sha256 must match the recorded value. Only this method may set VERIFIED (plus the verification record + evidence row).
- Never auto-set machine_ok=1/semantic_ok=1 just because path and hash strings are non-empty.
- The verification record must be produced independently (passed in), with a `verifier` name.

### C. Fencing and ownership
- `_assert_active_token(task_id, token)` only compares the token. It must also require: the lease's run_id == the run being mutated, the run's task_id == task_id, the run's mission_id == lease's mission, the token == run.fencing_token, and token == the current fencing counter value, and the run's lifecycle status is still active (DISPATCHED/RUNNING).
- Apply to: record_identity, heartbeat, finish_run, add_evidence, and the new dispatch marker.
- Ensure lease/evidence/verification/resource_locks cannot reference unrelated task/run identities (DB triggers already cover some; extend if needed).
- Remove public unrestricted fencing mutation: `next_fencing_token` must not be part of the public API (make it private and only called inside claim).

### D. Execution bounds
- `claim()` must reject when the mission deadline has passed (missions.deadline_at < now).
- Define semantics: `max_tasks` = maximum tasks processed in ONE bounded run invocation; `max_attempts` = per-task attempt limit. Enforce retry exhaustion during claim (attempts >= max_attempts -> StoreError), not just at completion.
- BLOCKED -> READY requires an explicit owner resolution: add a parameter like `resolution`/`actor` and require the actor to be an owner, plus a non-empty resolution reason.

### E. Mission reconciliation
- `mission_to()` must reject COMPLETED / COMPLETED_WITH_LIMITATIONS / FAILED unless the mission is in RECONCILING and the required tasks are satisfied.
- `reconcile()` must not overwrite a terminal state (STOPPED / FAILED / COMPLETED / COMPLETED_WITH_LIMITATIONS): if already terminal, return it unchanged.
- A bounded run ending must NOT turn a resumable mission into FAILED.

### F. Durable delivery
- Receipt transitions must be validated: pending -> delivered/failed/unknown; delivered is terminal (never back to pending); failed/unknown -> pending (retry) is allowed.
- `mark_receipt` on a missing receipt must raise StoreError.
- Unknown delivery outcome must be representable.

### G. Durable dispatch marker
- Add `mark_dispatch_attempted(run_id, token)` that is fenced (same checks as C) and commits dispatch_attempted_at. It must be called BEFORE spawning a worker.
- Identity recording and completion must respect the dispatch lifecycle.
- Missing PID alone must be classified as UNKNOWN, never as "worker never launched".

### H. Schema migration
- A database created from the OLD schema (tables exist, no schema_meta, or schema_meta says an older version) is currently reported as version 3 while missing columns (e.g. tasks.priority). Fix `migrate()`/`apply_schema()` so it:
  - inspects actual columns against the expected schema (completeness check), not just the version number;
  - adds missing columns with ALTER TABLE;
  - preserves existing records;
  - runs atomically (single transaction) or documents a safe replacement transaction;
  - rejects an UNSUPPORTED/unknown schema by raising, instead of silently upgrading its version metadata.

## Constraints
- Keep every existing behaviour that is legitimately correct; do not delete valid tests. If a test encodes an invalid assumption, correct it and explain why in the test docstring.
- All tests must be real unit tests using the public MissionStore API where applicable.
- Add regression tests for each counterexample above in tests/mission/test_store_hardening.py (new file).
- Full suite must pass: `python -m unittest discover -s tests -t .`
- Do not use grep/tail to hide a failing exit code.

## Deliverable
Report: the files you changed, a short summary of each fix, and the final test output (Ran N tests / OK).
