# Recovery Guide

## When to use it

After an interruption (crash, killed process, power loss, manual stop) open the
mission again. Recovery runs automatically at the start of `start`/`resume`; it
is not a separate command.

```bash
herompea mission inspect --mission-id <id> --database <db>   # see the verdicts first
herompea mission resume  --mission-id <id> --database <db> --max-tasks 5
```

## What recovery decides

It reconstructs what is actually known about each in-flight run from durable
evidence, never from lease age or a bare PID.

| Verdict | Meaning | What Herompea does |
|---|---|---|
| `REARM_SAFE` | claimed, never dispatched | closes the run as ABORTED, restores the attempt, task back to READY |
| `BLOCKED` | dispatch marker exists but identity is unknown | stops; a worker may exist |
| `FACTS_UNKNOWN` | worker gone, result never persisted | stops; no blind retry |
| `OWNER_DECIDES` | worker still alive (verified by creation time) | stops; the owner decides |
| `CONTINUE` | state is consistent | runs normally, resuming verification if needed |
| `RECONCILE` | every task settled | reconciles the mission |
| `REPORT_ONLY` / `DELIVER_ONLY` | mission final | writes or completes the report/receipt only |

## Rules the owner can rely on

- A claim whose runner is alive is **never** taken over.
- An unidentified process is **never** killed.
- An unknown outcome is **never** retried automatically when it could have
  side effects.
- A task already VERIFIED is **never** executed again.
- Repeated interruptions before dispatch do not consume the retry budget: the
  aborted runs stay as evidence and the attempt is restored.

## Resolving a BLOCKED task

`BLOCKED` is a deliberate stop, not a failure to hide. After checking the
evidence yourself:

```bash
# the owner, with a reason, decides to continue
python -c "from hor.mission.store import MissionStore; from hor.mission.states import TaskState; \
s = MissionStore(r'<db>'); s.task_to('<task>', TaskState.READY, 'owner', 'diperiksa manual: aman'); s.close()"
```

Only an owner resolution can re-arm a blocked task, and it must give a reason.

## What is not covered

Full crash recovery during an active OMP run (WP-07 scope), watchdog automation,
and recovery of external side effects: a worker killed mid-write may already
have changed the workspace, which is why its outcome is treated as unknown.
