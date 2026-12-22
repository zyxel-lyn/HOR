# HOR v0.2.0 Stable - Release Notes

Released: 2026-12-22
Validated commit: `4c55ab8ca1c4330fc4c28fde9709f57e8f205ca0`

HOR v0.2.0 is the first release of the **mission engine**: a persistent,
multi-agent execution engine that plans a directive into dependent tasks,
dispatches them to OMP, inspects artifacts with REA, verifies evidence and
continues automatically.

## Highlights

- **Automatic continuation.** One trigger runs the whole mission; each verified
  task releases the next dependent task with no extra trigger.
- **Controlled owner resolution.** An orphaned or blocked run is adjudicated by
  the owner through `mission resolve` with explicit task and run IDs, never by
  blind retry.
- **Pause / resume.** A paused mission can be resumed (HOR-F01/F02 fixed).
- **Persistent SQLite state.** Missions, tasks, runs, leases, fencing tokens,
  evidence and verifications survive interruption.
- **Evidence verification.** A task is VERIFIED only with a real artifact whose
  SHA-256 matches, and a required REA inspection happens before adjudication.

## Verified runtime acceptance

Native **Hermes x OMP x REA** acceptance on an isolated mission:

| Item | Value |
|---|---|
| Mission | `096950e5-a229-4370-a162-28dde9e5080a` |
| Tasks | 3, dependency A -> B -> C, all VERIFIED |
| REA inspections | 3 (`kind=rea_inspection`, `source=rea:inspect_artifact`) |
| Executor / inspector | OMP / REA for every task, `inspection_required=1` |
| Continuation | automatic, no additional trigger |
| Mission | COMPLETED, CLI exit 0 |
| Consolidated report SHA-256 | `61c92a7d998d1b6dcfb121f5b1d21abe080c0ab04b6a3783d3e943e2e5ffc562` |

## Test status

430 automated tests collected: **428 passed, 1 skipped, 1 failed**.

The single failure is `test_final_correction::SubmitEndToEnd::test_submit_persists_the_plan`.
It runs `hermes -z` without a model, so it depends on the machine's default Hermes
model configuration, which on the validation machine pointed at an unavailable
model. The same path passes through the native CLI with an explicit model
(`mission submit` exit 0, plan persisted, all requirements resolved). The test was
not disabled or skipped.

## Independent safety audit

The safety properties below were audited independently and are covered by tests:

- Process identity has four verdicts (`DEAD_CONFIRMED`, `ALIVE`, `PID_REUSED`,
  `IDENTITY_UNKNOWN`); an identity that cannot be read is never treated as dead.
- Owner resolution refuses to act while a worker or runner may still be alive,
  on stale fencing tokens, on exhausted retry budgets, and on VERIFIED tasks.
- Raw execution facts and evidence are preserved; the owner decision is stored
  separately.
- `rearm` requires `may_retry(outcome, retry_policy)`; a known outcome is not
  automatically safe to repeat.
- Terminal missions are immutable.

## Known limitations

- Windows only; Linux and macOS are untested.
- The credential file `rea_credentials.json` is written with default
  permissions (umask); on Windows only the user profile ACL protects it.
- Routing is heuristic (keyword based).
- REA's evidence `subject_sha256` is the digest of the directory snapshot sent
  to REA, while the stored path points at the artifact; the two hashes are not
  expected to match.
- Provider availability varies; `hrt` responds, `bns` has shown upstream errors.
  There is no automatic fallback by design.

## Validated runtime configuration

- Windows 11, Python 3.14 (test runner via `uv run --with pytest`).
- Hermes with `HAROUTER` provider at `http://127.0.0.1:20128/v1`.
- Explicit model for every runtime call: `hrt/deepseek-v4.1-flash-1214`.
- OMP at `C:\Users\user\.bun\bin\omp.EXE`.
- REA 7.1.0 with its bundled Node 24 runtime.
