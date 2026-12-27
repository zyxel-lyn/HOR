# WP-03 Implementation Plan

Scope: turn the WP-02 design into a working bounded mission runner.
Sequential only; parallel execution stays deferred.

## Milestones

| # | Deliverable | Files | Exit criterion |
|---|---|---|---|
| M1 | SQLite store | `src/hor/mission/store.py` | schema applies; claim/lease/fencing/receipt round-trip tests green |
| M2 | Worker adapters | `src/hor/mission/adapters/{omp,rea,hermes}.py` | fake adapter + one real OMP smoke in an isolated fixture |
| M3 | Runner loop | `src/hor/mission/runner.py` | A→B→C→report on a real workspace, bounded |
| M4 | Recovery | `src/hor/mission/recovery.py` | 14 windows simulated by killing the runner at each point |
| M5 | CLI | `src/hor/mission/cli.py` (`herompea mission start/status/pause/resume/stop`) | pause/resume/stop honoured |
| M6 | Watchdog | cron job (fallback only) | never starts work while a runner lease is live |
| M7 | Docs | update README, CHANGELOG | documented behaviour matches tests |

## M1 details (store)

```python
class Store:
    def __init__(self, path): ...            # WAL, FK on, busy_timeout
    @contextmanager
    def immediate(self):                    # BEGIN IMMEDIATE ... COMMIT
        ...
    def next_fencing_token(self, task_id) -> int
    def claim(self, task_id, adapter, model) -> Run            # atomic
    def record_identity(self, run_id, pid, created_ms, token)  # fenced
    def finish_run(self, run_id, exit_code, agent_end, stop, outcome, token)
    def task_to(self, task_id, new_state, actor, reason)
    def add_evidence(self, ...)
    def receipt(self, mission_id, kind, key) -> bool
```

Tests: double claim rejected; stale token rejected; receipt duplicate rejected;
crash mid-transaction leaves no partial lease.

## M2 details (adapters)

```python
class Adapter(Protocol):
    def spawn(self, req: WorkerRequest) -> WorkerHandle: ...
    def parse(self, handle) -> WorkerResult: ...
```
- `OmpAdapter`: `bun.exe <cli.js> -p <instruction> --mode json --cwd <workspace>`.
- `ReaAdapter`: stdio JSON-RPC (`initialize`, `tools/list`, `tools/call`).
- `HermesAdapter`: `hermes -z <instruction>`.

Each returns the real `pid` and creation time; the runner never guesses them.

## M3 details (runner)

Implement the pseudocode in `runner-pseudocode.md`. Order of tasks is
deterministic (manifest position). One task at a time.

## M4 details (recovery)

A test harness kills the runner at each of the 14 windows in
`recovery-matrix.md`, then restarts it and asserts the resulting task state.
Expected: no window ever yields an automatic re-execution of an unknown side
effect.

## M5 details (CLI)

```
herompea mission start --name <n> --workspace <path> --queue <file> [--deadline 1500] [--max-tasks 5]
herompea mission status <mission_id>
herompea mission pause|resume|stop <mission_id>
```

## Risks

| Risk | Mitigation |
|---|---|
| Crash between worker side effect and commit | BLOCKED + owner resolution (never auto-retry) |
| PID reuse misread as alive | compare process creation time |
| Provider outage mid-mission | explicit failure, no fallback; mission BLOCKED |
| SQLite lock contention with watchdog | `BEGIN IMMEDIATE`, busy_timeout, lease ownership |
| Execution-policy restrictions on another account | documented; ask administrator, never bypass |

## Definition of done

All WP-03 runtime criteria R1-R8 pass, plus the existing 46 tests stay green.
