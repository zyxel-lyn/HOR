# Migration Plan

From HOR v0.1.0-alpha (the released baseline, `1503145`) to v0.2.

## Compatibility

| Area | v0.1.0-alpha | v0.2 | Breaking? |
|---|---|---|---|
| CLI | none | `herompea mission ...`, `herompea doctor` | additive |
| Database schema | version 3 | version 3 + added columns and a partial UNIQUE index | **auto-migrated** |
| Public Python API | `MissionStore` basics | same methods, stricter guards | behaviour change |
| OMP output capture | file redirect | pipe + Herompea-written files | internal |
| Worker model | implicit default | explicit `provider/model` required | **caller must pass it** |

## Schema migration

The store migrates on open:

1. Missing columns are added from the canonical declarations.
2. Required defaults are backfilled into legacy rows and the result is
   validated (`_backfill_and_validate`).
3. A migration that cannot be made safe raises instead of reporting success:
   the database is never deleted and never silently "upgraded".

Legacy rows are then usable end to end (claim, dispatch, identity,
completion).

## Caller changes required

| Change | Action |
|---|---|
| `WorkerRequest` now carries `run_id` | pass the canonical run id from the store |
| `MissionRunner.register_artifact` takes `expected_content` | declare the exact expected artifact |
| Verification flags must be booleans | pass `True`/`False`, not `1` or `"false"` |
| A semantic mission needs a reviewer | otherwise use an explicit `deterministic` policy |
| `add_task(... expected_content=...)` | declare the expected content in the task row |

## Deployment

No merge, deployment or release is performed by Herompea v0.2 development itself.
The development branch is `feature/hor-v0.2-mission-engine`; `main` stays at the
released baseline until the Project Owner approves.

## Rollback

The released v0.1.0-alpha is a tag. Keep a copy of the mission database before
upgrading: a v0.2 database has extra columns that v0.1 does not know about.
