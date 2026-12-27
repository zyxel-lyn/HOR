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
| `max_attempts` | retry budget (default 2) |
| `retry_policy` | `never` (default) or `idempotent_task`; only the latter allows a retry |
| `expected_content` | exact expected artifact content |
| `priority`, `manifest_pos` | selection order |
| `resource_key` | mutual exclusion between tasks |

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
