# WP-02 Acceptance Criteria (design stage)

WP-02 is a **design** milestone, so its criteria are about artifacts and
proofs, not runtime behaviour. WP-03's runtime criteria are listed separately.

## WP-02 criteria

| # | Criterion | Evidence | Status |
|---|---|---|---|
| 1 | ADR records the bounded external runner decision | `docs/architecture/ADR-001-mission-runner.md` | PASS |
| 2 | SQLite schema covers missions, tasks, runs, leases, evidence, delivery receipts | `docs/architecture/schema-v0.2.sql` (plus `events`) | PASS |
| 3 | Schema enforces fencing, single lease, idempotent delivery, FKs | executed in memory: 5/5 invariants rejected/allowed correctly | PASS |
| 4 | State machine documented with a valid transition table | `docs/architecture/state-machine.md` | PASS |
| 5 | Transition table is machine-checkable and exhaustively tested | `tests/mission/test_states.py`: every from/to pair classified | PASS |
| 6 | Dependency-aware sequential selection | `src/hor/mission/selection.py` + 10 tests | PASS |
| 7 | Worker request/result contract with outcome classification | `src/hor/mission/worker.py` + 10 tests | PASS |
| 8 | `RunResult.ok` never implies VERIFIED | `test_ok_alone_is_not_verified` | PASS |
| 9 | Recovery matrix covers each crash window | `docs/architecture/recovery-matrix.md` (14 windows) | PASS |
| 10 | Sequential A→B→C→report continuation proven on a fixture | `tests/mission/test_sequential_fixture.py` | PASS |
| 11 | Unknown outcome blocks instead of retrying | `test_unknown_outcome_blocks_and_never_retries` | PASS |
| 12 | Bounded execution honoured | `test_one_call_runs_all_tasks_bounded` | PASS |
| 13 | Full test suite green on the development branch | `python -m unittest discover -s tests -t .` → 46 tests OK | PASS |
| 14 | No change to BNB, main, or production runtime | worktree `D:\HOR_WT_V02`; `main` still `1503145` | PASS |
| 15 | Real worker adapter implemented | deferred to WP-03 | **NOT IN SCOPE** |

## WP-03 runtime criteria (to be implemented)

| # | Criterion |
|---|---|
| R1 | Runner spawns a real OMP worker and records its actual pid + creation time |
| R2 | A task reaches RUNNING only after that identity is committed |
| R3 | Kill/recover of a stale lease never re-executes an unknown side effect |
| R4 | Mission completes only after all required tasks are VERIFIED |
| R5 | Final report delivered exactly once (idempotent receipt) |
| R6 | Pause/resume/stop observed at task boundaries |
| R7 | Deadline kill leaves the task BLOCKED, not READY |
| R8 | SQLite survives a simulated crash at each of the 14 recovery windows |
