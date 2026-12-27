# ADR-001: Bounded External Mission Runner with Actual Worker Completion Detection

- **Status:** Accepted (WP-02 design)
- **Date:** 2026-12-20
- **Supersedes:** nothing
- **Related:** WP-01 runtime capability discovery

## Context

Herompea v0.1 orchestrates Hermes, OMP and REA, but has no mission engine. The
previous BNB supervisor (`supervisor_tick.py`) relied on a cron tick to
continue a mission, and WP-01 forensics found concrete defects:

- the `pid` stored on a run was the **calling process** (the gateway), not the
  worker, so "RUNNING" could be claimed with no worker ever launched;
- `pid_alive()` checked only the PID number, so a reused PID could look alive;
- the tick marked a task IN PROGRESS *before* any worker started (pre-run waiting);
- `[SILENT]` agent responses hid failures;
- two queue files existed with no reconciliation.

WP-01 also established that Hermes can invoke workers, track their real PIDs,
read their exit status, and kill them (capabilities 6 and 8 SUPPORTED), and that
OMP exposes a structured JSON stream with `agent_end` and `stopReason`.

## Decision

Use a **bounded external mission runner** that:
1. is invoked once by Hermes and loops over tasks **itself**,
2. detects completion of each worker through its **actual process result**
   (exit code + structured stream), never through a prompt, self-triggered
   cron, or a new message from the Project Owner,
3. keeps a **persistent SQLite store** for state even though no permanent
   daemon runs,
4. treats cron only as a **watchdog / recovery fallback**, never as the
   primary continuation mechanism.

Parallel execution is explicitly deferred until sequential continuation is
proven stable.

## Consequences

**Positive:** no dependency on tick cadence; worker identity is recorded and
verifiable; state survives a crash; recovery is bounded and explicit.

**Negative / accepted costs:** the runner holds a process for the duration of
a mission (bounded by a deadline); a crash window exists between a worker's
side effect and the state commit, which is handled by marking the task
BLOCKED rather than re-running it (see the recovery matrix).

## Alternatives rejected

| Option | Why rejected |
|---|---|
| Prompt-driven self-continuation | Cannot be verified; the agent can claim progress without a worker |
| Self-triggered cron | Recursion risk the existing prompt already forbids; hides failures |
| Waiting for a new Project Owner message | Not autonomous; violates the sequential goal |
| Permanent daemon supervisor | Adds a new always-on failure point before the bounded runner is proven |
