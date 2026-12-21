# HOR v0.2.0-rc1 Release Notes

Release candidate. Not merged, not deployed. `main` stays at the v0.1.0-alpha
baseline until the Project Owner approves.

## What v0.2 adds

**A mission engine that continues on its own.** A mission is a durable plan in
SQLite. One invocation of the runner advances it task by task, dispatching the
next task immediately after the previous one is VERIFIED, so a single trigger is
enough for the whole chain.

| Area | Change |
|---|---|
| Persistent store | claims, leases, fencing tokens, evidence, receipts, missions, tasks, runs |
| Runner | bounded sequential execution with heartbeat, deadline accounting and bounded wait |
| Verification | machine verification pipeline plus a separate semantic reviewer interface |
| Recovery | crash-window classification from durable evidence, never from lease age |
| CLI | `hor mission create/start/status/resume/pause/stop/inspect/report/submit`, `hor doctor` |
| Native orchestration | Hermes runtime compiles a master directive into a validated manifest |
| Multi-agent integration | required REA inspection runs inside the mission lifecycle |
| Evidence | every inspection bound to mission, task, run, artifact hash, inspector and result |
| Adapters | OMP (real), Hermes (real), REA (real MCP stdio) |

## Verified in this release candidate

- 321 tests OK.
- Real OMP A -> B -> C continuation pilots (sequential, immediate continuation).
- Real recovery pilot: a new runner process continued B and C after an interruption, executing A only once.
- Native end-to-end acceptance through the public entrypoint: Hermes compiled the directive, OMP executed A -> B -> C, REA inspected task C inside the lifecycle.
- Negative acceptance: with an injected REA failure on a task that requires REA, the mission ended FAILED with C PARTIAL and no delivered report.

## Not in this release

| Item | Status |
|---|---|
| Watchdog / production cron | deferred, disabled |
| General semantic verification engine | interface only |
| Hermes/REA as task-executing workers | deferred |
| Exactly-once external delivery | not claimed |
| Parallel execution | not implemented |

See [Limitations](../v0.2/limitations.md) for the full list.

## Upgrade notes

See [Migration plan](../v0.2/migration-plan.md). Back up the mission database
before upgrading: v0.2 adds columns that v0.1 does not know about.

## Artifacts

```
uv build --out-dir <dir>     # hor-0.2.0rc1.tar.gz, hor-0.2.0rc1-py3-none-any.whl
```
