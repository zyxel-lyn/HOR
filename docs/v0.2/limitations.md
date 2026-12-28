# Limitations

Honest list of what Herompea v0.2 does **not** do. Each item says what exists
instead, so nothing here is mistaken for a finished capability.

## Not implemented

| Item | Status | What exists instead |
|---|---|---|
| General semantic verification engine | INTERFACE only | `Reviewer` protocol; a mission must declare a deterministic acceptance policy or wait for adjudication |
| Watchdog / production cron | DEFERRED, disabled | bounded invocation with deadline; the owner or an external scheduler decides when to run again |
| Hermes and REA as task-executing workers | DEFERRED | Hermes orchestrates and adjudicates; REA inspects evidence |
| Exactly-once external delivery | NOT CLAIMED | idempotent receipt with a stable key; the transport decides actual delivery |
| Parallel task execution | NOT IMPLEMENTED | sequential continuation only (WP-10 pilot: A -> B -> C berurutan) |
| Crash recovery for every window during an active worker | PARTIAL | windows are classified; unknown outcomes block instead of retrying |

## Known platform constraints

- OMP on this Windows install crashes when stdout is a FILE handle; Herompea captures through a PIPE.
- REA `inspect_artifact` rejects a single `.txt` file; Herompea inspects the mission directory.
- Hermes rejects an invented provider name; Herompea passes only `-m`.
- Empty pilot directories can stay locked by a process handle on Windows; git does not track them, so nothing is committed.

## Known limitations of the tests

- Deterministic fixtures prove the engine's logic, not OMP's judgement.
- OMP can produce a wrong artifact content; the verification gate rejects it (this happened in a real pilot and was correctly refused).
- A green suite is not proof that a spec is met: acceptance criteria are mapped to tests explicitly in each work package report.
- Real Hermes and OMP integration are not part of the deterministic suite: they are opt-in (`HOR_REAL_HERMES=1`, `HOR_INTEGRATION=1`) and report themselves as NOT EXECUTED, never as a silent pass or skip.
