# Native Runtime Contract

What Herompea v0.2 can actually rely on, per agent. Anything not listed is **not**
supported, and Herompea must not pretend otherwise.

## Hermes

| Capability | Status | Interface / evidence |
|---|---|---|
| Non-interactive one-shot execution | SUPPORTED | `hermes -z "<prompt>"`, prints only the answer |
| Model selection | SUPPORTED | `-m <model>`, provider resolved from config |
| Toolset restriction | SUPPORTED | `-t ""` disables tools |
| Interactive sessions, gateway, MCP, cron | NOT USED by the engine | out of scope here |

Notes: `--provider nine-router` is rejected as an unknown provider; the active
provider comes from configuration (`hermes model` shows it). Herompea therefore
passes only `-m` and never invents a provider name.

## OMP

| Capability | Status | Interface / evidence |
|---|---|---|
| Programmatic execution | SUPPORTED | `omp -p <task> --mode json --cwd <dir> --model <provider>/<id>` |
| Structured JSON stream | SUPPORTED | `message_end` / `agent_end` events, last assistant message is the answer |
| Explicit provider/model | REQUIRED | no silent fallback |
| Session reuse on retry | AVOIDED | `--no-session` from attempt 2 |
| stdout redirected to a FILE handle | **UNSUPPORTED on this install** | exits with STATUS_STACK_BUFFER_OVERRUN `0xC0000409`; a PIPE works, so Herompea captures through a pipe and writes the bytes itself |

## REA

| Capability | Status | Interface / evidence |
|---|---|---|
| MCP stdio server | SUPPORTED | `node <rea>\node*\node.exe <rea>\cli\node_modules\rea-agents\scripts\rea.mjs mcp` |
| Tool discovery | SUPPORTED | `tools/list` returns 285 tools (REA 7.1.0) |
| `inspect_artifact` on directories, archives, packages, firmware, packed executables | SUPPORTED | returns `evidence_id`, subject identity digest, coverage |
| `inspect_artifact` on a single `.txt` file | **UNSUPPORTED** | `target_unavailable: unsupported binary format` |
| Clean shutdown | SUPPORTED | closing stdin exits 0 |

## Deliberately deferred

| Capability | Status |
|---|---|
| Watchdog / production cron | DEFERRED, disabled by default |
| Hermes or REA as task-executing workers | DEFERRED until their contracts are tested as workers |
| General semantic verification engine | INTERFACE only (WP-06 scope) |
| Exactly-once external delivery | NOT CLAIMED (transport does not support idempotency) |
