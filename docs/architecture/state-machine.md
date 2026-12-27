# State Machines and Valid Transitions (Herompea v0.2)

Three nested state machines. Every transition is written to `events` with the
actor and a reason, inside the same transaction as the state change.

## 1. Mission states

| State | Meaning | Terminal |
|---|---|---|
| `PENDING` | created, not started | no |
| `RUNNING` | runner is executing tasks | no |
| `PAUSED` | owner paused; runner exits at the next boundary | no |
| `BLOCKED` | no task can progress (dependency cycle, all blocked) | no |
| `RECONCILING` | all tasks terminal, verifying requirements | no |
| `COMPLETED` | reconciliation passed, report delivered | yes |
| `COMPLETED_WITH_LIMITATIONS` | reconciled with documented non-success tasks | yes |
| `FAILED` | unrecoverable error | yes |
| `STOPPED` | owner stopped it | yes |

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> RUNNING: start
    RUNNING --> PAUSED: pause
    PAUSED --> RUNNING: resume
    RUNNING --> BLOCKED: no progress possible
    BLOCKED --> RUNNING: unblocked
    RUNNING --> RECONCILING: all tasks terminal
    RECONCILING --> COMPLETED: requirements reconciled
    RECONCILING --> FAILED: reconciliation mismatch
    RUNNING --> FAILED: unrecoverable
    RUNNING --> STOPPED: stop
    PAUSED --> STOPPED: stop
    BLOCKED --> STOPPED: stop
    PAUSED --> PAUSED: deadline exceeded
    COMPLETED --> [*]
    FAILED --> [*]
    STOPPED --> [*]
```

**Invariant:** `RECONCILING -> COMPLETED` only if every required requirement is
VERIFIED or explicitly NOT APPLICABLE. A mission never jumps from `RUNNING`
straight to `COMPLETED`.

## 2. Task states

| State | Meaning | Terminal |
|---|---|---|
| `PENDING` | waiting for dependencies | no |
| `READY` | dependencies satisfied, selectable | no |
| `CLAIMED` | lease taken, worker not yet launched | no |
| `DISPATCHED` | process created; identity may not be recorded yet | no |
| `RUNNING` | worker identity is *evidenced* (pid + creation time + run_id) | no |
| `VERIFYING` | worker finished, verification in progress | no |
| `VERIFIED` | artifact exists and passed machine + semantic verification | yes |
| `PARTIAL` | work done but no verified artifact | yes |
| `BLOCKED` | outcome unknown or retries exhausted; **never auto-retried** | yes |
| `NOT_APPLICABLE` | explicitly not needed | yes |
| `FAILED` | worker failed deterministically, retry allowed | no |
| `CANCELLED` | killed by timeout or owner stop; maps to BLOCKED | no |

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> READY: deps VERIFIED
    READY --> CLAIMED: atomic claim + lease
    CLAIMED --> DISPATCHED: process created
    DISPATCHED --> RUNNING: worker identity (pid+created+run_id) recorded
    DISPATCHED --> BLOCKED: dispatch outcome unknown
    DISPATCHED --> CANCELLED: killed
    CLAIMED --> READY: launch failed, no side effect
    CLAIMED --> BLOCKED: dispatch may have happened
    RUNNING --> VERIFYING: worker exited
    VERIFYING --> VERIFIED: artifact verified
    VERIFYING --> PARTIAL: no artifact
    VERIFYING --> FAILED: deterministic failure
    VERIFYING --> BLOCKED: outcome unknown
    FAILED --> READY: retry allowed (attempts < max)
    FAILED --> BLOCKED: retries exhausted
    BLOCKED --> READY: owner resolves explicitly
```

**Critical invariant:** a task moves to `RUNNING` only when the run row holds a
real worker `worker_pid` **and** `worker_created_epoch_ms`. Otherwise it stays
`CLAIMED` and the claim is released.

## 3. Run states

| State | Meaning |
|---|---|
| `DISPATCHED` | process created, identity not yet recorded |
| `RUNNING` | worker alive, identity recorded |
| `EXITED` | process ended, exit code captured |
| `LOST` | runner died while the run was active (crash window) |
| `CANCELLED` | killed by timeout or owner stop |
| `ORPHANED` | process ended but the runner never recorded the result |

## 4. Valid transition table (machine-checkable)

`allowed = {(from, to)}`. Any transition outside this set is rejected and logged.

| Entity | From | Allowed to |
|---|---|---|
| Mission | PENDING | RUNNING, STOPPED |
| Mission | RUNNING | PAUSED, BLOCKED, RECONCILING, FAILED, STOPPED |
| Mission | PAUSED | RUNNING, STOPPED |
| Mission | BLOCKED | RUNNING, STOPPED |
| Mission | RECONCILING | COMPLETED, COMPLETED_WITH_LIMITATIONS, FAILED |
| Mission | COMPLETED / FAILED / STOPPED | (none) |
| Task | PENDING | READY, NOT_APPLICABLE |
| Task | READY | CLAIMED, BLOCKED |
| Task | CLAIMED | DISPATCHED, READY, BLOCKED |
| Task | DISPATCHED | RUNNING, BLOCKED, CANCELLED |
| Task | RUNNING | VERIFYING, BLOCKED, CANCELLED |
| Task | VERIFYING | VERIFIED, PARTIAL, FAILED, BLOCKED |
| Task | FAILED | READY, BLOCKED |
| Task | CANCELLED | BLOCKED |
| Task | BLOCKED | READY |
| Task | VERIFIED / PARTIAL / NOT_APPLICABLE | (none) |
| Run | DISPATCHED | RUNNING, LOST, CANCELLED |
| Run | RUNNING | EXITED, LOST, CANCELLED, ORPHANED |
| Run | EXITED / LOST / CANCELLED / ORPHANED | (none) |

## 5. Guard rules (checked on every transition)

1. `Task READY -> CLAIMED` requires: no live lease on the task, all `deps`
   VERIFIED, mission RUNNING, deadline not exceeded.
2. `Task DISPATCHED -> RUNNING` requires a run row with non-null `worker_pid`,
   `worker_created_epoch_ms` **and** `run_id` (guard_task_running; DB trigger
   trg_running_requires_identity). `CLAIMED -> RUNNING` is illegal.
3. `Task VERIFYING -> VERIFIED` requires an evidence row with `kind='artifact'`
   whose `sha256` matches the file on disk at verification time.
4. `RunResult.ok == true` permits `VERIFYING` but **never** `VERIFIED` by itself.
5. A task whose outcome is unknown (runner crashed) becomes `BLOCKED`, never
   `READY`. Retry requires an idempotency contract (HOR-003).
7. Every worker mutation must present the CURRENT fencing token (HOR-004).
8. `NOT_APPLICABLE` requires an adjudication and an adjudicator (HOR-005).
6. `Mission -> COMPLETED` requires a non-empty manifest and every required
   task VERIFIED.
