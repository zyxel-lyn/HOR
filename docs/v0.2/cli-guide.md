# CLI Guide

Every command needs an explicit mission id and an absolute database path
(except `create`/`submit`/`doctor`, which create or inspect one). `--json` is
available everywhere.

Exit codes: `0` success, `1` usage error reported by the command itself,
`2` refused by the engine or rejected by the argument parser.

## Create a mission

```bash
# from a task-graph manifest (validated before anything is written)
hor mission create --name demo --workspace D:\work\demo --database D:\work\demo\mission.db \
    --manifest manifest.json

# one master directive, compiled by the Hermes runtime (file or stdin)
hor mission submit --workspace D:\work\demo --database D:\work\demo\mission.db \
    --directive-file directive.md --model hrt/deepseek-v4.1-flash-1214
```

`manifest.json`:

```json
{"tasks": [
  {"task_id": "A", "instruction": "Tulis A.txt berisi: A:alpha", "expected_content": "A:alpha"},
  {"task_id": "B", "instruction": "Tulis B.txt dari A.txt berisi: B:beta", "deps": ["A"], "expected_content": "B:beta"}
]}
```

A manifest is refused (exit 1) for a duplicate id, a self-dependency, an
unknown dependency or a cycle, and no mission is written.

## Execute

```bash
hor mission start  --mission-id <id> --database <db> --max-tasks 5 --deadline 900
hor mission resume --mission-id <id> --database <db> --max-tasks 5
```

`resume` runs the same engine and the same recovery logic. Only one runner may
own a mission at a time; ownership is recorded in the database itself, so a
second runner is refused even from another process or working directory
(exit 2). A terminal mission is refused.

## Observe

```bash
hor mission status  --mission-id <id> --database <db>     # task counts, deps, attempts
hor mission inspect --mission-id <id> --database <db>     # runs, evidence, recovery verdict
hor mission report  --mission-id <id> --database <db>     # durable report, integrity-checked
hor doctor --database <db> --workspace <dir>
```

`report` verifies the stored hash and mission identity, records the payload
path and hash in the store, and never launches a worker.

## Lifecycle control

```bash
hor mission pause  --mission-id <id> --database <db> --reason "maintenance"
hor mission resume --mission-id <id> --database <db> --max-tasks 3
hor mission stop   --mission-id <id> --database <db>
```

`pause` stops new dispatch. `stop` never touches a worker it cannot confirm.

## Example session (A -> B -> C, real OMP)

```
$ hor mission start --mission-id 5e7c76f4-... --database mission.db --max-tasks 3
status: COMPLETED
  A: READY -> CLAIMED (0.835s)      A: DISPATCHED -> RUNNING (1.525s)    A: VERIFYING -> VERIFIED (12.127s)
  B: READY -> CLAIMED (12.128s)     B: DISPATCHED -> RUNNING (12.721s)   B: VERIFYING -> VERIFIED (21.019s)
  C: READY -> CLAIMED (21.02s)      C: DISPATCHED -> RUNNING (21.603s)   C: VERIFYING -> VERIFIED (33.918s)

$ hor mission report --mission-id 5e7c76f4-... --database mission.db
laporan: ...\evidence\mission-report-5e7c76f4.json
  mission : 5e7c76f4-...  COMPLETED
  hash    : f167f8c4... (terverifikasi)
  - A VERIFIED   - B VERIFIED   - C VERIFIED
```
