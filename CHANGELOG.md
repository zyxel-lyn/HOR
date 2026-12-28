# Changelog

## [Unreleased]

### Fixed
- `max_attempts` is validated as a positive integer before a mission or task is
  written. Booleans, decimals, `null`, objects, arrays and out-of-range values
  are refused with exit 1, so a mission can no longer be left `RUNNING` by a
  value that makes `claim()` raise `TypeError` while `mission start` reports
  `BOUNDED` and exits 0. A legacy row that still holds a non-integer value is
  refused in a controlled way at claim time: the mission is persisted as
  `BLOCKED` with its reason and the CLI exits 2; recovery stays an owner
  decision (`mission resolve`). Values are never replaced with a default.
- `mission create --manifest` stores `inspection_required`. The persisted task
  policy is the base gate for required inspections, so a missing, corrupt or
  disagreeing manifest cannot lower it, and inspection evidence must belong to
  the same mission.
- Claim refusals are classified: bounded stop (`BudgetExhausted` -> `BOUNDED`,
  exit 0), transient contention (`ClaimContention` -> mission stays `RUNNING`),
  material failure (persisted `BLOCKED`, exit 2).
- `immediate()` is nesting-safe through SQLite savepoints; a failing task
  addition no longer leaves a partial mission behind.

### Changed
- Project identity renamed from HOR to Herompea. The public name, repository
  URL, Python distribution name and primary console script are now `herompea`.
- `pyproject.toml`: `name = "herompea"`, Homepage/Repository/Issues/Changelog
  point to `https://github.com/zyxel-lyn/Herompea`.
- CLI help text uses the invoked command name (`herompea` by default).

### Kept for compatibility
- `hor` console script stays as an alias of `hor.cli:main`.
- Python import path `hor`, environment variables `HOR_*`, the SQLite schema,
  mission lifecycle, agent adapters and verification gate are unchanged.
- Entries for 0.2.0 and earlier keep the historical HOR name.

All notable changes to HOR are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versioning follows [SemVer](https://semver.org/).

## [0.2.0] - 2026-12-22

Mission engine release: the native multi-agent mission engine with
automatic continuation, controlled owner resolution, pause/resume,
persistent SQLite state and evidence verification.

### Added
- `hor.mission`: mission engine (directive compilation, planning, runner,
  store, verification, recovery, state machine with guards).
- Native Hermes planner: the directive is compiled by the real Hermes runtime
  and validated deterministically (format, types, graph legality, coverage).
- OMP executor and REA inspector adapters; a required REA inspection happens
  inside the lifecycle, before any adjudication.
- `hor mission` CLI: create, submit, start, status, pause, resume, stop,
  report, inspect, resolve.
- Controlled owner resolution (`mission resolve`) with explicit task and run
  IDs, process-identity checks, fencing, dependency and retry-budget guards.
- Failure-cause diagnostics kept separate from execution outcome.

### Fixed
- HOR-F01/F02: a PAUSED mission can be resumed again.
- HOR-F03: `mission report` no longer suggests start/resume for a terminal mission.
- HOR-F04: an orphaned run can be adjudicated by the owner; raw run facts are kept.

### Verified
- 430 automated tests: 428 passed, 1 skipped, 1 failed (the failure needs a working
  default Hermes model configuration; the same path passes with an explicit model).
- Native Hermes x OMP x REA runtime acceptance: mission 096950e5, three tasks
  VERIFIED with three real REA inspections.
## [0.1.0-alpha] - 2026-12-18

First functional MVP release.

### Added
- `hor.routing`: task classification and agent routing (OMP, REA, serial
  OMP->REA, or Hermes).
- `hor.config`: portable environment-based configuration with validation.
- Unit tests for routing and configuration (10 tests).
- Documentation: README, PANDUAN (Indonesian), SECURITY, CONTRIBUTING.
- Example configuration `config/hor.example.env`.

### Verified integrations
- Hermes -> OMP delegation: PASS.
- OMP -> REA over MCP (`rea` 7.1.0, 285 tools): PASS.
- End-to-end HOR chain: PASS.
- UAT OMP-ONLY (9/9) and UAT INTEGRATED (8/8): PASS.

### Licensing
- Original HOR code is now licensed under Apache License 2.0 (`LICENSE`,
  `NOTICE`, `pyproject.toml`). Third-party components keep their own licenses.

### Known issues
- AC6: **static PASS** (ACL audit of 14,940 REA objects: Read & Execute
  only) and **runtime PASS** (write attempt by the OMP account denied with
  `ERROR_ACCESS_DENIED`, win32 5, no probe left).
- AC6 artifact defect: `ac6.identity.txt` is written before the identity value
  is assigned, so it is 0 bytes. Identity remains evidenced by the JSON record
  and stage log. Fix pending.
- Windows-only; Linux and macOS untested.
