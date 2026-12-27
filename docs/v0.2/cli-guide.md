# CLI Guide

Every mission subcommand takes an absolute `--database` path. `mission create`
and `mission submit` do not need a mission id, because they create the mission;
`doctor` is a top-level command and needs none either. Every other mission
subcommand requires `--mission-id`. `--json` is available everywhere.

Except for `mission create` and `mission submit`, every mission subcommand opens
the store before it validates anything, so when `--database` points at a file
that does not exist yet the store is created first and the command fails
afterwards. Measured: `start`, `resume`, `pause`, `stop`, `status`, `inspect`
and `report` exit 1 with `mission tidak ditemukan`; `resolve` exits 2 with
`StoreError: mission tidak ada`. All eight leave the database behind, provided its
parent directory already exists; if the parent directory is missing the store
cannot be created and the command exits 1 with `direktori database tidak ada`
without creating anything. `doctor` behaves differently: it refuses a missing
database (exit 2) and creates nothing.

Exit codes: `0` success, `1` usage error reported by the command itself,
`2` refused by the engine or rejected by the argument parser.

## Create a mission

```bash
# from a task-graph manifest (validated before anything is written)
herompea mission create --name demo --workspace D:\work\demo --database D:\work\demo\mission.db \
    --manifest manifest.json

# one master directive, compiled by the Hermes runtime (file or stdin)
herompea mission submit --workspace D:\work\demo --database D:\work\demo\mission.db \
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
herompea mission start  --mission-id <id> --database <db> --max-tasks 5 --deadline 900
herompea mission resume --mission-id <id> --database <db> --max-tasks 5
```

`resume` runs the same engine and the same recovery logic. Only one runner may
own a mission at a time; ownership is recorded in the database itself, so a
second runner is refused even from another process or working directory
(exit 2). A terminal mission is refused.

## Observe

```bash
herompea mission status  --mission-id <id> --database <db>     # task counts, deps, attempts
herompea mission inspect --mission-id <id> --database <db>     # runs, evidence, recovery verdict
herompea mission report  --mission-id <id> --database <db>     # durable report, integrity-checked
herompea doctor --database <db> --workspace <dir>
```

`report` verifies the stored hash and mission identity, records the payload
path and hash in the store, and never launches a worker.

## Lifecycle control

```bash
herompea mission pause  --mission-id <id> --database <db> --reason "maintenance"
herompea mission resume --mission-id <id> --database <db> --max-tasks 3
herompea mission stop   --mission-id <id> --database <db>
```

`pause` stops new dispatch. `stop` never touches a worker it cannot confirm.

## Example session (A -> B -> C, real OMP)

```
$ herompea mission start --mission-id 5e7c76f4-... --database mission.db --max-tasks 3
status: COMPLETED
  A: READY -> CLAIMED (0.835s)      A: DISPATCHED -> RUNNING (1.525s)    A: VERIFYING -> VERIFIED (12.127s)
  B: READY -> CLAIMED (12.128s)     B: DISPATCHED -> RUNNING (12.721s)   B: VERIFYING -> VERIFIED (21.019s)
  C: READY -> CLAIMED (21.02s)      C: DISPATCHED -> RUNNING (21.603s)   C: VERIFYING -> VERIFIED (33.918s)

$ herompea mission report --mission-id 5e7c76f4-... --database mission.db
laporan: ...\evidence\mission-report-5e7c76f4.json
  mission : 5e7c76f4-...  COMPLETED
  hash    : f167f8c4... (terverifikasi)
  - A VERIFIED   - B VERIFIED   - C VERIFIED
```
