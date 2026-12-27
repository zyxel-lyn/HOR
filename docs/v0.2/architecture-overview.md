# Herompea v0.2: Architecture Overview

Herompea is a mission execution engine. A mission is a durable plan in SQLite, and
the engine advances it task by task without needing another trigger from the
owner.

## Layers

```
hor/
  cli.py                 the `herompea` command line (alias `hor`)
  routing.py             which agent does what
  config.py              configuration loading
  adapters/              runtime contracts (base, omp, hermes, rea)
  mission/
    directive.py         master directive -> requirement manifest + task graph
    schema.py            SQLite schema, triggers, migration
    store.py             persistent store: claims, leases, fencing, evidence
    states.py            legal state machine
    selection.py         dependency-aware task selection
    worker.py            worker request/result contract, outcome classification
    verify.py            machine verification + semantic reviewer interface
    runner.py            bounded sequential runner (one invocation)
    recovery.py          crash-window classification after an interruption
```

## What each agent actually does

| Agent | Role in Herompea v0.2 | Proven interface |
|---|---|---|
| **Hermes** | Orchestrator and adjudicator: receives the master directive, compiles it into a manifest and graph, reviews evidence | `hermes -z <prompt>` (non-interactive) |
| **OMP** | Implementation worker: edits files in an isolated workspace and returns a structured result | `omp -p <task> --mode json --cwd <dir> --model <provider>/<id>` |
| **REA** | Artifact inspector: produces signed-off evidence for supported artifacts over MCP | MCP stdio: `initialize`, `notifications/initialized`, `tools/list`, `tools/call` |

The engine never assumes one agent can do another's job. REA is not a coding
worker, and OMP is never allowed to declare its own output verified.

## Execution model

- One bounded invocation of the runner processes tasks until a bound is hit
  (`max_tasks`, mission deadline) or the mission ends.
- Continuation is immediate inside the invocation: the next eligible task is
  dispatched as soon as the previous one is VERIFIED.
- Cron is not part of the normal path. A watchdog is optional and disabled.
- The process is not a daemon: state lives in SQLite, so any later invocation
  resumes from what is persisted.

## Design principles encoded in code

1. The store, not the caller, decides outcomes.
2. A worker's self-report is never verification.
3. Unknown side effects are never retried automatically.
4. A live owner's claim is never taken over.
5. Every refusal is explicit and recorded.
