# WP-02R: Correction Matrix (HOR-001 .. HOR-008)

Planner audit of `1d2e607` reproduced counterexamples. Each row states the
counterexample, the correction, and where it is now proven.

| ID | Counterexample (reproduced) | Correction | Proof |
|---|---|---|---|
| **HOR-001** | `task(CLAIMED, RUNNING)` returned RUNNING with no worker identity | `CLAIMED -> RUNNING` removed from the legal table (now `CLAIMED -> DISPATCHED`); `guard_task_running()` requires pid + creation time + run_id; DB trigger `trg_running_requires_identity` | `test_states.py::Hor001RunningGuardTests`, `test_schema.py::IdentityTests` |
| **HOR-002** | Empty / `[SILENT]` output classified SUCCESS with exit 0, agent_end, stop=stop | `classify()` takes the answer and returns `EMPTY_OUTPUT` for empty or sentinel text; structured result per adapter is required | `test_worker.py::Hor002StructuredResultTests` (incl. the exact counterexample) |
| **HOR-003** | Non-zero exit implied retry | Default for unknown outcome is `OUTCOME_UNKNOWN`; retry only via `RetryPolicy.IDEMPOTENT_TASK` or `PROVEN_NO_SIDE_EFFECT`; `may_retry()` enforces it; cancellation never becomes retryable | `test_worker.py::Hor003RetrySafetyTests` |
| **HOR-004** | Lease accepted with a token matching an old run while a newer run had a higher token | `fencing_counters` table; trigger requires the lease token to equal the **current** counter; monotonic trigger; evidence stores its token | `test_schema.py::FencingTests` (5 cases) |
| **HOR-005** | Fixture A, B, C all had `deps=()` | Real chain A -> B -> C; B unclaimable before A VERIFIED, C before B; plus A BLOCKED, missing dep, cycle, unadjudicated NOT_APPLICABLE | `test_sequential_fixture.py::DependencyChainTests` (9 tests) |
| **HOR-006** | Hitting `max_tasks` implied mission failure | Bounded run keeps mission RUNNING and resumes from persisted state; attempts (incl. retries) count toward the bound | `test_bounded_run_is_resumable_not_failed` |
| **HOR-007** | Unique receipt treated as proof of delivery | Receipt lifecycle `pending / delivered / failed / unknown`, `transport_idempotent` flag, retry never re-runs the mission | `test_schema.py::DeliveryTests`, `test_sequential_fixture.py::DeliveryLifecycleTests` |
| **HOR-008** | Pre-launch and post-launch-pre-PID had identical persisted state | Empty PID is not proof of no dispatch: outcome is UNKNOWN unless dispatch evidence exists; lease stores owner creation time; never kill on creation time alone | `recovery-matrix.md` rows 2/3/11 (revised) |

## Additional design consistency

| Requirement | How it is met |
|---|---|
| Align state machine, schema, pseudocode, recovery matrix | Same state names in all four; `COMPLETED_WITH_LIMITATIONS` added |
| Map dispatch, completion, retry, cancellation, pause | Task states `DISPATCHED`, `RUNNING`, `VERIFYING`, `FAILED`->`READY`, `CANCELLED`; mission `PAUSED` |
| Empty manifest needs an explicit decision | `mission_may_complete({})` returns False |
| No COMPLETED on a successful subset | `test_subset_success_is_not_completion` |
| NOT_APPLICABLE needs adjudication | `guard_not_applicable()` + DB trigger |
| Store dependency, agent, priority, manifest position, resource identity | `tasks.deps/assigned_agent/priority/manifest_pos/resource_key`, `resource_locks` |
| No illegal transition in pseudocode | `CLAIMED -> DISPATCHED -> RUNNING` only |
| No runtime claim based on fixtures | Every report distinguishes schema / fixture / runtime |

## Evidence levels

| Level | What it proves | What it does not |
|---|---|---|
| Schema (SQLite) | the database refuses forbidden states | that the runner reaches those states correctly |
| Fixture / unit | the pure logic and state machines behave | that a real worker process behaves the same |
| Runtime | actual worker processes under the real OS | nothing beyond the tested paths |

WP-02R is proven at the first two levels only. Automatic continuation in
production is **not** proven by mock workers.
