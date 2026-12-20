# Traceability Matrix HOR-001 .. HOR-019

Every row: the counterexample, where the fix lives, and the test that would
fail without it. "Repro" = reproduced by Hermes on the stated commit before
the correction.

| ID | Counterexample | Fix location | Regression test | Repro |
|---|---|---|---|---|
| HOR-001 | `CLAIMED -> RUNNING` with no worker identity | `states.py` (table + `guard_task_running`), `schema.py` trigger | `test_states.py::Hor001RunningGuardTests`, `test_schema.py::IdentityTests` | yes |
| HOR-002 | empty / `[SILENT]` output = SUCCESS | `worker.py::classify` | `test_worker.py::Hor002StructuredResultTests` | yes |
| HOR-003 | nonzero exit implied retry | `worker.py::may_retry`, `RetryPolicy` | `test_worker.py::Hor003RetrySafetyTests` | yes |
| HOR-004 | lease accepted with an old run's token | `schema.py` fencing triggers, `store._assert_active_token` | `test_schema.py::FencingTests` | yes |
| HOR-005 | fixture `deps=()` for A, B, C | `selection.py` strict rule | `test_sequential_fixture.py::DependencyChainTests` | yes |
| HOR-006 | bounded run = mission FAILED | runner semantics + `test_bounded_run_is_resumable_not_failed` | same | yes |
| HOR-007 | unique receipt = delivered | `store.py` receipt lifecycle | `test_store.py::DeliveryAndReconciliationTests` | yes |
| HOR-008 | empty PID = never launched | `recovery-matrix.md`, dispatch marker | `recovery-matrix.md` rows 2/3 | design |
| HOR-009 | `task_to()` reached RUNNING without a run | `store.py::task_to`, `record_identity` | `test_wp03r_review.py::Hor009GuardedApi`, `test_store_hardening.py` | yes |
| HOR-010 | contradictory SUCCESS + fake artifact = VERIFIED | `store.py::finish_run` (recompute), `verify_and_attach` | `test_wp03r_review.py::Hor010FalseVerified` | yes |
| HOR-011 | old run mutated with new run's token | `store._assert_active_token` (run_id, task, mission, lifecycle) | `test_wp03r_review.py::Hor011Fencing` | yes |
| HOR-012 | cross-entity identity mismatch | same + DB triggers | `test_schema.py::CrossEntityTests` | schema |
| HOR-013 | claim after deadline / over budget | `store.claim` | `test_wp03r_review.py::Hor013Bounds` | yes |
| HOR-014 | claim when retries exhausted | `store.claim` | `test_store_hardening.py` | yes |
| HOR-015 | COMPLETED with open requirements | `store.mission_to` guard | `test_wp03r_review.py::Hor016Reconciliation` | yes |
| HOR-016 | reconcile overwrote terminal state | `store.reconcile` | `test_wp03r_review.py::Hor016Reconciliation.test_reconcile_does_not_overwrite_terminal` | yes |
| HOR-017 | delivered receipt returned to pending; missing receipt accepted | `store.mark_receipt` | `test_wp03r_review.py::Hor017Receipts` | yes |
| HOR-018 | `dispatch_attempted_at` had no store operation | `store.mark_dispatch_attempted` | `test_wp03r_review.py::Hor018DispatchMarker` | yes |
| HOR-019 | legacy schema reported v3 while `tasks.priority` was missing | `schema.py::apply_schema` (completeness check) | `test_wp03r_review.py::Hor019Migration` | yes |

## Evidence levels

| Level | Meaning |
|---|---|
| schema | enforced by SQLite itself (triggers, constraints, FKs) |
| fixture / unit | pure logic and the store against real temp databases |
| runtime | real OMP/REA worker processes: **not in this work package** |

WP-03R is proven at schema and fixture/unit level. Automatic continuation with
real workers is still unproven.
