# Recovery Matrix (Herompea v0.2)

Every crash window, what state the store can show, and what the runner may do
next. The rule that dominates: **an unknown outcome with a possible side
effect is never re-executed automatically.**

Legend: `pid` = worker pid recorded in `runs`; `created` = worker creation time.

| # | Crash window | Store shows | Side effect possible? | Action | Task ends as |
|---|---|---|---|---|---|
| 1 | Before claim commit | task READY | no | nothing to recover | READY |
| 2 | After claim, before worker launch **and dispatch provably not attempted** | task CLAIMED, run DISPATCHED, `pid` NULL, no dispatch marker | no | release lease, mark run LOST | READY |
| 3 | After process create, before `pid` recorded (or dispatch attempted, result unknown) | run DISPATCHED, `pid` NULL, **dispatch marker present** | **yes** | do NOT conclude the worker never ran from an empty PID: mark BLOCKED, ask the owner | **BLOCKED** |
| 4 | After `pid` + `created` recorded, worker running | run RUNNING, `pid` set | in progress | check pid **and** creation time: alive -> adopt/heartbeat; dead -> go to #5 | RUNNING or #5 |
| 5 | Worker exited, result not committed | run RUNNING, `pid` dead | **yes** | do NOT retry; mark run ORPHANED | **BLOCKED** |
| 6 | After result commit, before verification | run EXITED, task VERIFYING | yes, already done | verify artifact; if verified -> VERIFIED else PARTIAL | VERIFIED / PARTIAL |
| 7 | During verification | task VERIFYING | yes | re-run verification (idempotent, read-only) | VERIFIED / PARTIAL |
| 8 | After VERIFIED, before next task claim | task VERIFIED | no | continue with next task | VERIFIED |
| 9 | Lease expired, worker alive | run RUNNING, `pid` alive | in progress | **do not reclaim**; wait or extend by owner | RUNNING |
| 10 | Lease expired, worker dead | run RUNNING, `pid` dead | maybe | same as #5 | **BLOCKED** |
| 11 | PID reused by another process | `pid` alive but creation time differs | **yes** | treat as dead -> #5; never kill on creation time alone, only with proven ownership | **BLOCKED** |
| 12 | Runner killed while paused | mission PAUSED | no | exit | PAUSED |
| 13 | Deadline exceeded mid-worker | run RUNNING | yes | kill the worker, mark CANCELLED | **BLOCKED** (never auto-retry) |
| 14 | Store corrupt / unreadable | n/a | unknown | refuse to run, report | **BLOCKED** |

## Dispatch marker (HOR-008)

An empty PID has two possible meanings, and persisted state alone cannot tell
them apart. The store therefore records an explicit dispatch marker:

| Marker | Meaning | Recovery |
|---|---|---|
| `runs.dispatch_attempted_at IS NULL` | the launch was never attempted | safe: READY |
| `runs.dispatch_attempted_at IS NOT NULL` | a process may exist | UNKNOWN -> BLOCKED |

The marker is written in the same transaction that creates the run row,
**before** the process is spawned. A crash after that point is always treated
as a possible side effect.

## Liveness rule (replaces a bare PID check)

```python
def worker_alive(pid, created_epoch_ms) -> bool:
    if pid is None or created_epoch_ms is None:
        return False                      # never claim RUNNING without identity
    proc = psutil.Process(pid)             # or Win32_Process by pid
    return int(proc.create_time() * 1000) == int(created_epoch_ms)
```

A matching PID with a different creation time is a **different process**
(PID reuse), so it counts as dead.

## Recovery entry points

- **Runner startup:** scan missions in `RUNNING`/`PAUSED` whose runs are active,
  apply the matrix, log each decision to `events` with `actor='watchdog'`.
- **Cron watchdog (fallback only):** same scan; it must never start new work
  while a live runner lease exists.

## Owner-only resolutions

These require an explicit owner action, never automatic:
- `BLOCKED -> READY` (after the owner checks whether the side effect happened),
- killing a stuck but alive worker,
- clearing a corrupt store.
