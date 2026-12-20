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

## WP-03 (store) criteria

| # | Criterion | Proof |
|---|---|---|
| S1 | Mission creation and loading | `test_mission_and_tasks_persist` |
| S2 | Persistent requirement manifest | `test_dependency_graph_persists_after_reopen` |
| S3 | Task storage with dependency graph | `test_unknown_dependency_rejected` |
| S4 | Atomic task claim | `test_two_connections_claim_same_task`, `test_two_threads_claim_same_task`, `test_two_processes_claim_same_task` |
| S5 | Run identity and attempt tracking | `test_record_identity_sets_running` |
| S6 | Monotonic fencing token | `test_fencing_monotonic`, `test_stale_token_rejected_after_new_claim` |
| S7 | Lease ownership and heartbeat | `StoreBase` claims + `heartbeat` guard tests |
| S8 | Guarded state transition | `test_running_without_identity_rejected` |
| S9 | Evidence record binding | `test_success_with_artifact_is_verified_with_evidence` |
| S10 | Durable event log | `test_event_log_is_durable` |
| S11 | Delivery receipt lifecycle | `test_receipt_lifecycle`, `test_invalid_receipt_status_rejected` |
| S12 | Resource lock records | `test_resource_lock_conflict` |
| S13 | Persistence after restart | `test_restart_reopen` |
| S14 | Transaction rollback | `test_rollback_on_error`, `test_failed_claim_leaves_no_partial_lease` |
| S15 | Mission reconciliation vs manifest | `test_reconciliation_fails_with_pending_tasks`, `test_reconciliation_completes_when_all_verified` |

Schema version: **3** (migration path covered by `schema.migrate`).
