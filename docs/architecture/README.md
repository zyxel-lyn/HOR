# Herompea v0.2 Mission Engine: WP-02 Design Package

WP-02 is a **design** milestone: no runtime engine is shipped in it. This index
lists every artifact and the proof behind each claim.

## Deliverables

| Deliverable | File |
|---|---|
| Architecture Decision Record | [ADR-001-mission-runner.md](ADR-001-mission-runner.md) |
| State machine + transition table | [state-machine.md](state-machine.md) |
| Executable transition tables | `src/hor/mission/states.py` |
| Persistent SQLite schema | [schema-v0.2.sql](schema-v0.2.sql) |
| Dependency-aware selection | `src/hor/mission/selection.py` |
| Worker adapter contract | `src/hor/mission/worker.py` |
| Recovery matrix (crash windows) | [recovery-matrix.md](recovery-matrix.md) |
| Runner pseudocode | [runner-pseudocode.md](runner-pseudocode.md) |
| Acceptance criteria | [wp02-acceptance.md](wp02-acceptance.md) |
| WP-02R correction matrix | [wp02r-correction-matrix.md](wp02r-correction-matrix.md) |
| WP-03 store implementation | `src/hor/mission/{schema,store}.py`, `tests/mission/test_store.py` |
| WP-03 implementation plan | [wp03-plan.md](wp03-plan.md) |

## Design summary

The runner is invoked **once** by Hermes and loops over tasks itself. It detects
worker completion from the **actual process result** (exit code + structured
`agent_end`/`stopReason`), never from a prompt, a self-triggered cron, or a new
message from the Project Owner. SQLite persists state; cron is only a watchdog.

Sequential continuation is proven first:

```
Task A -> Execute -> Verify
      -> Task B -> Execute -> Verify
      -> Task C -> Execute -> Verify
      -> Final Report
```

## Proof

Every design table that can be checked without a runtime **is** checked:

| Claim | Proof |
|---|---|
| Transition table is complete and closed | exhaustive from/to test per entity |
| Schema enforces invariants | executed in SQLite: fencing mismatch, double lease, duplicate receipt, FK violation all rejected |
| Unknown outcome never retried | state + fixture tests |
| `ok` never means VERIFIED | `test_ok_alone_is_not_verified` |
| Sequential A→B→C without extra messages | `test_a_b_c_sequential_without_extra_messages` |
| Bounded execution | `test_one_call_runs_all_tasks_bounded` |

Test count on this branch: **46 tests OK**
(`python -m unittest discover -s tests -t .`), of which 36 are new for the
mission engine and 10 are the v0.1 regression suite.

## Out of scope

- Real OMP/REA worker adapters (WP-03).
- Parallel execution (after sequential is stable).
- Anything touching BNB, `main`, or the production runtime.
