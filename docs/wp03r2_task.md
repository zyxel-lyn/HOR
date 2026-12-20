You are doing WP-03R2 targeted corrections in an existing Python project.
Repository: D:\HOR_WT_V02   (branch feature/hor-v0.2-mission-engine)

Read the existing code first: src/hor/mission/{states,worker,selection,schema,store}.py and tests/mission/*.py
Run tests with: python -m unittest discover -s tests -t .

Do NOT rewrite the architecture. Do NOT touch anything outside D:\HOR_WT_V02. Do NOT access any BNB directory.
Do NOT use git commands that switch branches.

Fix exactly these defects, each with a regression test:

## HOR-012 cross-entity identity in the DATABASE
- `INSERT INTO evidence (task_id='B', run_id=<run milik A>)` is accepted today.
- Add DB triggers so that evidence.run_id's task_id must equal evidence.task_id, and the same for
  verifications, resource_locks, and leases (leases.task_id must equal runs.task_id of leases.run_id).
- Enforce on INSERT **and** UPDATE.
- Test both INSERT and UPDATE for each table.

## HOR-013 zero/negative execution budget
- `create_mission(max_tasks=0)` still allows a claim.
- Define semantics: `max_tasks` is an INVOCATION-SCOPED budget (max tasks processed per bounded runner
  invocation), stored on the mission and documented in the docstring. `0` means no work may be claimed
  in an invocation; `NULL` means unlimited.
- Enforce it at the claim boundary: if max_tasks is 0 (or tasks_done >= max_tasks) the claim must raise
  StoreError. Do not silently ignore a configured zero budget.
- Also reject negative values at mission creation (ValueError).

## HOR-018 dispatch marker before identity
- `record_identity()` currently succeeds while runs.dispatch_attempted_at is NULL.
- Require a committed dispatch marker before identity can be recorded: raise StoreError otherwise.
- Document that the adapter must NOT spawn another worker merely because a marker exists with no PID:
  a marker without a PID means the outcome is UNKNOWN (BLOCKED), never "never launched".

## HOR-019 usable migration of existing legacy tasks
- A DB created from the OLD schema at commit 1d2e607 that already contains a task migrates to
  "version 3" but priority, manifest_pos, retry_policy are NULL, and finish_run then fails because
  None is not a valid RetryPolicy.
- After ALTER TABLE ADD COLUMN, backfill existing rows with the documented defaults
  (priority=0, manifest_pos=0, retry_policy='never', attempts=0, max_attempts=2, deps='[]', status unchanged).
- A migration must produce a USABLE database, not merely add column names.
- Test an existing legacy task through claim -> dispatch marker -> identity -> completion.

## HOR-020 retry lifecycle
- With retry_policy=idempotent, a FAILED_RETRYABLE outcome raises TransitionError because
  RUNNING -> FAILED is illegal, and the transaction rolls back leaving task and run RUNNING.
- Correct the lifecycle WITHOUT inventing intermediate states: from RUNNING the legal next state is
  VERIFYING; do the retry decision after entering VERIFYING (VERIFYING -> FAILED is legal, then
  FAILED -> READY). Persist the finished run (status EXITED, result fields) in the same transaction.
- Prove: successful repeat-safe retry (task returns to READY and can be re-claimed), retry exhaustion
  (ends BLOCKED), and that the completed attempt's run row is persisted.

## HOR-021 re-arm guard
- `BLOCKED -> PENDING` bypasses the owner-only guard that protects `BLOCKED -> READY`.
- Apply the same recovery guard to EVERY transition that re-arms a blocked task (BLOCKED -> PENDING,
  BLOCKED -> READY): require an explicit owner resolution (actor in an owner set + non-empty reason).
- Test that actor="runner" is rejected and the task cannot be claimed automatically.

## HOR-022 verification provenance and types
- `verify_and_attach` accepts machine_ok="false"/semantic_ok="false" (truthy non-empty strings) and
  verifier="omp".
- Require real booleans/ints (reject strings), require machine_ok and semantic_ok to be truthy only
  when they are actual True/1, and reject a verifier drawn from the worker identities (omp/rea/hermes)
  as self-attestation: the verifier must be an independent verifier name.
- Bind the verification to the run: the run must belong to the task, be in EXITED state, and have the
  same artifact contract (the recorded run result must match the artifact path/hash being verified).
- Test rejection of: missing record, mismatched run, stale token, unsuccessful run, contradictory
  (machine_ok false), string-typed flags, worker self-attestation.

## HOR-023 premature mission finalisation
- `reconcile()` on a mission with a PENDING task immediately sets mission FAILED.
- Distinguish incomplete/resumable from genuine terminal failure: if tasks remain non-terminal
  (PENDING/READY/CLAIMED/DISPATCHED/RUNNING/VERIFYING), reconcile must NOT finalise. Keep the mission
  resumable (stay RUNNING or return to RUNNING with a reason) and return a status like "INCOMPLETE".
- Only finalise COMPLETED when all required tasks are VERIFIED, or FAILED when tasks are terminal but not
  successful (BLOCKED/PARTIAL/FAILED) AND the mission is not resumable.
- Do not convert a resumable mission into FAILED merely because an invocation ended.
- Preserve already-terminal missions unchanged.

## Rules
- Keep all existing valid tests. If an existing test encodes an invalid assumption, fix it and explain
  in the docstring why.
- New regression tests go in tests/mission/test_wp03r2_hardening.py (new file), using the real public
  MissionStore API.
- Every test must be a real test (no placeholder), and the full suite must pass.
- End your reply with the raw output of: python -m unittest discover -s tests -t .
