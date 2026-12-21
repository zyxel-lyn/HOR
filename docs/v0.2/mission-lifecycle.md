# Mission Lifecycle

## Task states

```
PENDING -> READY -> CLAIMED -> DISPATCHED -> RUNNING -> VERIFYING -> VERIFIED
                        |            |          |          |
                        |            |          |          +-> PARTIAL   (verification refused)
                        |            |          +------------> BLOCKED   (unknown outcome)
                        |            +-----------------------> BLOCKED   (spawn failed)
                        +------------------------------------> READY     (rearmed, never dispatched)
                                                    VERIFYING -> FAILED -> READY (retry allowed)
                                                    * -> CANCELLED
BLOCKED -> PENDING/READY only by an owner resolution with a reason
```

Guarded transitions: a task cannot enter RUNNING (or any dispatch or
verification state) through the generic transition method. It must go through
`claim`, `record_identity`, `mark_run_facts`/`finish_run` and
`verify_and_attach`, each of which checks identity, lease and fencing token.

## Mission states

```
PENDING -> RUNNING -> COMPLETED
             |  \--> PAUSED -> RUNNING
             |  \--> STOPPED
             \-----> FAILED
```

`reconcile()` is the only way to reach a terminal success state. A mission with
tasks still able to progress stays RUNNING and is reported `INCOMPLETE`
(shown as `BOUNDED` for one invocation), never FAILED just because an
invocation ended.

## One invocation

```
run(mission_id):
  recover: classify in-flight runs, rearm only never-dispatched claims,
           refuse to touch a live owner
  resume verification for tasks already VERIFYING with a finished run
  repeat until a bound is hit:
     select dependency-ready task -> claim -> dispatch marker -> spawn worker
     -> record identity -> bounded wait + heartbeat -> persist facts
     -> machine verify -> required REA inspection -> adjudicate
     -> VERIFIED -> immediately select the next task
  reconcile -> (only if fully verified) write one atomic report + receipt
```

## Crash windows and recovery

| Window | Evidence | Verdict |
|---|---|---|
| claim, no marker | no dispatch marker | `REARM_SAFE` (attempt restored) |
| marker, no identity | marker only | `BLOCKED` (a worker may exist) |
| spawned, identity lost | marker + pid | `FACTS_UNKNOWN` unless the pid is confirmed alive |
| worker alive | identity + creation time | `OWNER_DECIDES` (never taken over) |
| result persisted | run EXITED | `CONTINUE` (verification resumes) |
| all settled | mission RUNNING | `RECONCILE` |
| mission final | report missing / receipt pending | `REPORT_ONLY` / `DELIVER_ONLY` |

PID reuse is detected by comparing process creation time, never by the PID
alone. An identity that cannot be determined is treated as alive.
