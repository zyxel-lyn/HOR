# Configuration

Herompea is configured by explicit arguments and a small number of environment
variables. There is no hidden default provider and no silent fallback.

## Per mission (stored in SQLite)

| Field | Meaning |
|---|---|
| `workspace` | absolute directory where workers run and artifacts are written |
| `max_tasks` | invocation-scoped execution budget; `NULL` = unlimited, `0` = no work accepted |
| `deadline_at` | optional mission deadline; a claim past it is refused |

## Per task

| Field | Meaning |
|---|---|
| `deps` | task ids that must be VERIFIED first |
| `max_attempts` | retry budget (default 2); must be a positive integer, anything else is refused at `mission create` and at claim time |
| `inspection_required` | JSON boolean; `true` persists `1` and makes an `rea_inspection` evidence row mandatory for that task. The persisted policy cannot be lowered by a missing, corrupt or foreign manifest |
| `retry_policy` | `never` (default) or `idempotent_task`; only the latter allows a retry |
| `expected_content` | exact expected artifact content |
| `priority`, `manifest_pos` | selection order |
| `resource_key` | mutual exclusion between tasks |

## Claim refusals

Three outcomes are reported differently: a bounded stop (mission deadline or
`max_tasks` budget used up) ends the invocation as `BOUNDED` with exit 0; a
transient contention (lease held, dependency not yet VERIFIED, resource lock,
task not in a claimable state, mission no longer RUNNING, or SQLite
`SQLITE_BUSY` (5) / `SQLITE_LOCKED` (6) including extended codes such as
`SQLITE_BUSY_SNAPSHOT` (517)) leaves the mission `RUNNING`; a material refusal
(retries exhausted, a legacy non-integer budget row, or any other SQLite error
such as `no such table`, `attempt to write a readonly database` or
`disk I/O error`) persists the mission as `BLOCKED` and exits 2. The same
SQLite classification applies to the post-claim writes the runner makes before
the worker is identified: the dispatch marker and the worker identity record
(`record_identity`). The attempt manifest itself is written as JSON on disk
only, so it does not touch SQLite; a non-SQLite store error at
`record_identity` is material too. A material error there also cancels the
worker, persists the mission as `BLOCKED`, and exits 2. A SQLite error without
`sqlite_errorcode` counts as transient only when its message names the database
as locked or busy (`database is locked`, `database table is locked`,
`database is busy`); `no such table: busy_tasks` is material. A transient error
after the claim records the run facts best effort and returns the task to the
queue, leaving the mission `RUNNING` and the invocation `BOUNDED` (exit 0).

`BLOCKED` is a holding state, not a dead end: the owner reopens it with
`mission reopen --mission-id <id> --reason <text>`, which records a
`resolution` event. Reopen is refused while the recovery plan holds any verdict
other than `REARM_SAFE` or `RESOLVED_BY_OWNER` (`OWNER_DECIDES`, `FACTS_UNKNOWN`,
or `BLOCKED` for a run that already recorded a worker identity), with one
exception: a run still `DISPATCHED` with `worker_pid IS NULL` (no identified
worker) is closed as `ABORTED`, its lease released, and its task returned to
`READY` for the next claim. Reopen never stops a worker or changes ownership
itself. `mission resolve` adjudicates an exited run (`rearm` / `cancel` /
`accept-partial`); it does not move a mission out of `BLOCKED`.

## Environment

| Variable | Default | Effect |
|---|---|---|
| `HOR_OMP_CLI`, `HOR_OMP_ARGS` | discovered on PATH | OMP launcher |
| `HOR_BUN`, `HOR_OMP_ENTRY` | `%USERPROFILE%\.bun\bin\bun.exe`, `D:\omp\...\cli.js` | Windows fallback |
| `HOR_HERMES_CLI` | discovered on PATH | Hermes launcher |
| `HOR_REA_DIR` | `%LOCALAPPDATA%\rea` | REA installation |
| `HOR_REA_NODE`, `HOR_REA_ENTRY` | from `HOR_REA_DIR` | explicit REA process |

## Model selection

Always explicit, as `provider/model` (for example
`hrt/deepseek-v4.1-flash-1214`). A model without a provider prefix is rejected
before any worker starts. If a provider fails, Herompea reports the failure; it does
not switch providers.

## Runner state

`missions.runner_pid` / `runner_created_ms` hold the current runner ownership
inside the database. It is cleared when the invocation ends, and a stale entry
is ignored only after the recorded process is confirmed dead by creation time.

## Database

One SQLite file per mission (WAL mode, foreign keys on, busy timeout 5 s).
`herompea doctor` reports the schema version and whether the file opens.
