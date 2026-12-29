# Herompea

**English** | [Bahasa Indonesia](README.id.md)

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![Requires Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB)](pyproject.toml)
[![Stable release v0.2.0](https://img.shields.io/github/v/release/zyxel-lyn/Herompea?label=stable%20release&color=2ea44f)](https://github.com/zyxel-lyn/Herompea/releases/tag/v0.2.0)

**Verification-First AI Agent Orchestration Engine**

Local, evidence-driven AI agent orchestration with structured execution,
artifact inspection, and verifiable outcomes.

**Orchestrate agents. Verify artifacts.** Herompea (formerly HOR) coordinates the
agents a mission actually needs on one machine, and accepts an artifact only
after a deterministic check passes. A mission does not always use all three
agents, and a directive does not succeed automatically:

> `hor` is kept as a compatibility alias for the primary `herompea` command.

| Agent | Role |
|---|---|
| **Hermes** | Orchestrator: requirement analysis, planning, task decomposition, agent selection, independent verification, final reporting |
| **OMP** (Oh My Pi) | Primary coding agent: implementation, debugging, refactoring, testing |
| **REA** | Primary reverse-engineering agent: authorized artifact analysis over MCP |

Status: **v0.2.0 stable**. The mission engine is released; see
[Known limitations](#known-limitations) for what it does not claim.
Release notes: [docs/RELEASE_NOTES_v0.2.0.md](docs/RELEASE_NOTES_v0.2.0.md).
Indonesian quick start: [docs/v0.2/quick-start.id.md](docs/v0.2/quick-start.id.md).

The v0.2 mission engine (persistent store, automatic continuation, recovery,
evidence verification, mission CLI) is documented in
[docs/v0.2](docs/v0.2/README.md).

## Features

- Keyword-based task routing (`hor.routing`) that decides OMP, REA, a serial
  OMP→REA chain, or Hermes itself.
- Portable configuration (`hor.config`): every machine-specific path comes from
  an environment variable, validated at startup.
- Three supported workflows: OMP-ONLY, REA-ONLY, and INTEGRATED.
- Agent routing installs permanently through a Hermes skill listed in
  `skills.auto_load`, so it survives restarts without repeating instructions.

## Architecture

```mermaid
flowchart TD
    U[Client] --> H[Hermes<br/>orchestrator]
    H -->|coding task| O[OMP<br/>coding agent]
    H -->|artifact analysis| R[REA<br/>reverse engineering]
    O -->|build result| H
    R -->|MCP evidence| H
    H -->|verified report| U
    O -.->|optional MCP| R

    subgraph Herompea
        H
        O
        R
    end
```

Routing rules:

| Task | Agents |
|---|---|
| Software engineering | OMP |
| Authorized reverse engineering | REA |
| Mixed (build then inspect) | OMP, then REA (serial) |
| Planning, coordination, verification | Hermes |

## Agent responsibilities

- **Hermes** never takes over a specialist's job silently. If OMP or REA fails,
  Hermes reports the real error instead of quietly doing the work itself.
- **OMP** receives a narrow task, an absolute workspace path, and an explicit
  provider/model. No silent fallback to another provider.
- **REA** is reachable only through its MCP server (`rea`, stdio) and is limited
  to artifacts the user is authorized to inspect.

## Requirements

- Windows 10/11 (the only tested platform).
- Python 3.10+ (the `requires-python` minimum; tested on 3.14 on Windows 11).
- `psutil` (optional): tried first for process identity on every platform; on
  Windows a PowerShell fallback is used when it is absent. Behaviour on other
  platforms is not measured.
- Hermes installed and configured (`HERMES_HOME`).
- OMP installed with a reachable model gateway (for coding workflows).
- REA installed with its node runtime and `rea.mjs` entrypoint (for artifact
  analysis).

## Installation

```powershell
git clone https://github.com/zyxel-lyn/Herompea.git
cd Herompea
pip install -e .
```

This installs two console scripts from the same `hor.cli:main` entry point: the
primary `herompea` command and the compatibility alias `hor`. The Python import
path is still `hor`, so `from hor import load_config` and `python -m hor.cli`
keep working.

Optional development dependencies:

```powershell
pip install -e ".[dev]"
```

Hermes, OMP and REA are **external dependencies**: install them from their own
distributions. Herompea does not vendor them.

### Migrating an existing HOR installation

Herompea was previously named HOR and its Python distribution was named `hor`.
The new distribution is `herompea`, but it still ships the same `hor` import
package and both console scripts, `herompea` and the compatibility alias `hor`.

The two distributions cannot coexist in one environment: they claim the same
`hor/` module tree and the same `hor` launcher, so whichever is installed last
overwrites the shared files. Uninstall the old distribution first, then install
Herompea from its checkout:

```bash
python -m pip uninstall hor
python -m pip install -e .
herompea --help
hor --help
```

If an environment already holds both distributions, remove both and install
Herompea again:

```bash
python -m pip uninstall hor herompea
python -m pip install -e .
herompea --help
hor --help
```

The package named `hor` on PyPI is a different, unrelated project. Never use it
as the source of a HOR or Herompea installation. The `HOR_*` environment
variables and `config/hor.example.env` are unchanged by the rename. Full
procedure: [docs/v0.2/installation.md](docs/v0.2/installation.md#migrating-from-hor).

## Configuration

All settings come from environment variables (see `config/hor.example.env`).
Paths must be absolute; relative values are rejected with `ConfigError`.

Herompea does **not** read `.env` by itself. `load_config()` reads `os.environ` only,
so the variables must be exported into the shell session before you run Herompea.
Copying the example file and loading it by hand works:

```powershell
Copy-Item config\hor.example.env .env
# edit the paths in .env; HOR_WORKSPACE is mandatory and must be absolute
Get-Content .env | Where-Object { $_ -match '^\s*[^#\s][^=]*=' } | ForEach-Object {
  $k, $v = $_ -split '=', 2
  Set-Item -Path "Env:$($k.Trim())" -Value $v.Trim()
}
```

That snippet was run on Windows 11 with PowerShell 5.1, with the paths already
edited to that machine: after it, `HOR_WORKSPACE` is set and `load_config()`
returns without error. With only `HOR_WORKSPACE` set, `cfg.warnings` lists the
missing OMP and REA configuration; Herompea still loads.

The run applies **after the paths in the copied file have been edited to match
your system**. Loading successfully only means the variables are set and the
configured paths are absolute; `load_config()` does not check that those
directories, executables or model files exist, with one exception: a
`HOR_WORKSPACE` that is not an existing directory is rejected. A value such as
`C:/Users/<user>/AppData/Local/hermes` taken straight from
`config/hor.example.env` loads without error while the directory does not exist.
A successful load is therefore not evidence that Hermes, OMP or REA are
installed or usable. `herompea doctor` answers part of that question only: it checks
the database path, whether the database file exists, and, when `--workspace` is
given, that the directory exists and is writable. It accepts a configured
`HOR_OMP_CLI` without testing that the file exists. It checks neither Hermes nor
REA.

Running Herompea without installing the package: the package has no `__main__` module,
so `python -m hor` fails. Use the module entry point from the repository root
with `$env:PYTHONPATH = "src"`:

```powershell
$env:PYTHONPATH = "src"
python -m hor.cli --help
```

| Variable | Required | Meaning |
|---|---|---|
| `HOR_WORKSPACE` | yes | Shared workspace for the three agents |
| `HOR_EVIDENCE_DIR` | no | Evidence output (default `<workspace>/evidence`) |
| `HERMES_HOME` | no | Hermes installation directory |
| `HOR_OMP_CLI` / `HOR_OMP_MODELS` | for OMP | OMP executable and model catalog |
| `HOR_REA_DIR` / `HOR_REA_NODE` / `HOR_REA_ENTRY` | for REA | REA installation, node runtime, MCP entrypoint |
| `HOR_PROVIDER` / `HOR_MODEL` | no | Routing defaults (`hrt`, `hrt/deepseek-v4.1-flash-1214`) |

The `HOR_*` prefix is unchanged by the rebranding: every variable name and the
`config/hor.example.env` file keep working as before.

## Quick start

Prerequisite: `HOR_WORKSPACE` must be set to an existing absolute directory
(see Configuration). Without it `load_config()` raises
`ConfigError: environment variable HOR_WORKSPACE is required`.

```python
from hor import load_config
from hor.routing import route

cfg = load_config()
print(cfg.workspace, cfg.warnings)

decision = route("Build a CLI todo app with unit tests")
print(decision.primary, decision.agents, decision.reason)
# Agent.OMP (<Agent.OMP: 'omp'>,) software engineering task -> OMP
```

Install the persistent routing skill so new Hermes sessions route
automatically:

```powershell
# copy skills/hor-agent-routing into your Hermes skills directory and add it to
# skills.auto_load in config.yaml (see docs/INSTALL_ROUTING.md)
```

## Usage examples

**OMP-ONLY** (software development)

```powershell
python "$env:HERMES_HOME\skills\hermes-omp-delegation\scripts\run_omp.py" `
  --task "Build a CLI inventory app with pytest tests" `
  --repo "D:\HOR\shared\my-app" --model hrt/deepseek-v4.1-flash-1214 --timeout 400
```

**REA-ONLY** (authorized artifact analysis)

```powershell
node "$env:HOR_REA_NODE" "$env:HOR_REA_ENTRY" mcp
# then send tools/list, or tools/call inspect_artifact with an authorized path
```

**INTEGRATED** (development then artifact analysis): run the OMP task first,
then point REA at the produced directory.

## Mission engine and Mission CLI

v0.2.0 ships a mission engine with a command line front end. The engine keeps
persistent SQLite state (missions, tasks, runs, leases, fencing tokens, evidence
and verifications), so a mission survives interruption and can be inspected or
recovered later.

How a mission runs:

1. **Planning (Hermes).** `herompea mission submit` compiles one master directive
   into a validated task graph through the Hermes runtime. A graph with a
   duplicate id, an unknown dependency, a cycle or an empty instruction is
   refused before anything is written.
2. **Execution (OMP).** `herompea mission start` dispatches ready tasks to OMP as
   separate worker processes. Each task runs only after its dependencies are
   VERIFIED, so continuation needs no extra trigger.
3. **Inspection (REA), where configured.** A task marked `inspection_required`
   gets a REA `inspect_artifact` inspection of its artifact snapshot before
   adjudication. This applies to tasks compiled by `mission submit`; see the
   limitation below for `mission create --manifest`.
4. **Evidence verification.** A task becomes VERIFIED only when the artifact
   exists inside the workspace, its SHA-256 is recorded and the acceptance
   check passes. With the CLI's deterministic acceptance policy the expected
   content is compared literally; the semantic policy needs a reviewer and
   otherwise leaves the task waiting for adjudication.
5. **Owner-controlled recovery.** An orphaned or blocked run is resolved by the
   owner with `herompea mission reopen` using an explicit mission id and reason. Herompea does
   not retry an unknown outcome blindly.

CLI surface (from `hor.cli.build_parser()`):

| Command | Purpose |
|---|---|
| `herompea mission create` | create a mission, optionally from a task manifest |
| `herompea mission submit` | compile a directive into tasks (Hermes runtime) |
| `herompea mission start` / `resume` | run the engine; one runner per mission |
| `herompea mission status` / `inspect` / `report` | observe tasks, runs, evidence, report |
| `herompea mission pause` / `stop` | lifecycle control (pause stops new dispatch) |
| `herompea mission reopen` | owner reopens a mission parked `BLOCKED` (explicit mission id and reason) |
| `herompea mission resolve` | owner adjudication of an exited run: rearm / cancel / accept-partial |
| `herompea doctor` | check the database path, parent directory and file (opening it if present), optional workspace access, and OMP launcher discovery |

Every command takes `--database <abs path>` and (except `create`/`submit`/`doctor`)
`--mission-id <id>`. `--json` is available everywhere. Exit codes: 0 success,
1 usage error reported by the command itself, 2 refused by the engine or
rejected by the argument parser (the same code is returned when a started
mission ends in a status other than COMPLETED, BOUNDED or PAUSED). See
[docs/v0.2/cli-guide.md](docs/v0.2/cli-guide.md) for examples and the manifest
format.

`herompea doctor` was run on a fresh workspace: with no database yet it exits 2 and
prints the missing checks; after `mission create` it exits 0 with
`database dapat dibuka: 1 mission, schema 3`. `doctor` creates nothing.

`mission create --manifest` validates every task before anything is written:
`task_id`, `instruction` and `deps` (duplicate id, unknown dependency,
self-dependency, cycle, non-object task), `max_attempts`, and
`inspection_required`. `max_attempts` is an integer contract: a positive whole
number, never a boolean, a decimal, `null`, an object or an array, and never
above the SQLite storage limit. `"banana"` and `""` are refused with exit 1
before a mission or a task exists. `inspection_required` must be a JSON boolean;
`true` is stored as `1` on the task row and is the persistent policy that makes
an inspection mandatory for that task. `expected_content` is stored as given.
The instruction check on this path tests truthiness, so a whitespace-only string
is accepted here, while `mission submit` strips it.

A mission or task already in the database is not repaired: a row written by an
older version that still holds a non-integer `max_attempts` is refused at claim
time in a controlled way (exit 2, no traceback), and the mission is persisted as
`BLOCKED` with the reason. Recovery is an owner decision through
`mission reopen`. Values are never replaced with a default.

Claim refusals have three distinct outcomes, and the CLI reports them
differently. A **bounded stop** (the mission deadline passed, or the `max_tasks`
budget is used up) ends the invocation normally: `status: BOUNDED`, exit 0. A
**transient contention** (another actor holds the lease, a dependency is not
VERIFIED yet, a resource lock is held, the task is not in a claimable state)
leaves the mission `RUNNING` so the next invocation picks the work up again. A
**material refusal** (retries exhausted, a legacy row that cannot be used)
persists the mission as `BLOCKED` and the CLI exits 2.

Required inspection is gated on the persisted task policy, not on a file that can
disappear: a VERIFIED task whose `inspection_required` is `1` stays unaccepted
until an `rea_inspection` evidence row exists for the same mission and run, and a missing,
corrupt or disagreeing manifest cannot drop that requirement. Only a manifest
that adds the requirement is honoured.

## Testing status

Automated suite after R5 engine stabilization (deterministic — no network, no model provider):

```powershell
python -m pytest tests/mission -q -p no:cacheprovider --tb=short -rs
```

Result of that run: **484 collected, 482 passed, 2 skipped** (`SubmitEndToEnd` real-Hermes variant is opt-in via `HOR_REAL_HERMES=1`; `test_omp_integration` is opt-in via `HOR_INTEGRATION=1`). Both skips are reported explicitly — never silently skipped or passed.

The deterministic `SubmitEndToEnd::test_submit_persists_the_plan` now runs through a fake Hermes executable (`HOR_HERMES_CLI`) and asserts the persisted plan directly from the disposable SQLite database: `plan_json`, `directive_sha256`, task ids/deps/`expected_content`/`inspection_required` all stored. The old failure ("Hermes tidak menghasilkan task apa pun" exit 2 from the real default model) is gone from the default run.

The fixed defects:
- `max_attempts` is a positive-integer contract; `"banana"` / `""` / booleans / decimals are refused with exit 1 before anything is written. A legacy row holding a non-integer is refused at claim time: `mission` persists `BLOCKED`, CLI exits 2, recovery via `mission reopen`.
- `mission create --manifest` stores `inspection_required` (`true` → `1` on the task row). The persisted policy is the base inspection gate; a missing, corrupt or foreign manifest cannot lower it, and evidence must belong to the same mission.
- Claim refusals are three distinct outcomes: bounded stop → `BOUNDED` exit 0; transient contention (lease held, dependency not VERIFIED, resource lock, task not claimable, mission no longer RUNNING, SQLite `SQLITE_BUSY`/`SQLITE_LOCKED` including extended codes such as 517) → mission stays `RUNNING`; material refusal (retries exhausted, legacy non-integer budget row, any other SQLite error such as `no such table`, readonly database or disk I/O error) → mission persists `BLOCKED`, CLI exits 2. The same SQLite classification applies to the post-claim writes (dispatch marker, `record_identity`) — the attempt manifest is a JSON file on disk and never touches SQLite — and a non-SQLite store error at `record_identity` is material too; a code-less SQLite error counts as transient only when its message names the database as locked or busy (`database is locked`, `database table is locked`, `database is busy`; `no such table: busy_tasks` is material). A transient post-claim error records the run facts best effort and returns the task to the queue (`RUNNING`, `BOUNDED`, exit 0). A `BLOCKED` mission is reopened by the owner with `mission reopen --mission-id <id> --reason <text>`; reopen is refused unless every in-flight run is `REARM_SAFE` or `RESOLVED_BY_OWNER`, except a run still `DISPATCHED` with no `worker_pid`, which the reopen closes as `ABORTED` and returns to `READY`; `mission submit` stores the workspace in `tasks.artifact_dir`.
- `immediate()` is nesting-safe via SQLite savepoints; a failing task addition leaves no partial mission.
- `docs/architecture/schema-v0.2.sql` is now generated from `src/hor/mission/schema.py` (schema_version 3) by `render_ddl()` and locked by `DocParityTests` (line-exact parity plus executable-doc equivalence; `.gitattributes` pins the file to LF so a Windows checkout cannot drift it).

```powershell
python -m unittest tests.test_routing   # routing subset only, not the whole suite
```
runs 10 tests and passes.

See [docs/RELEASE_NOTES_v0.2.0.md](docs/RELEASE_NOTES_v0.2.0.md) for the native Hermes x OMP x REA runtime acceptance record and its limitations.

## Known limitations

- **Windows only.** Linux and macOS are untested; no claim is made.
- **Real integration is opt-in.** `HOR_REAL_HERMES=1` (real Hermes CLI + model) and `HOR_INTEGRATION=1` (OMP) are not exercised by the default deterministic run; they report themselves as NOT EXECUTED.
- **REA installation isolation (AC6): reported PASS, evidence not in this repository.** On the validation machine the REA installation granted the separate OMP account Read & Execute only, and a write attempt from that account was refused by the operating system. The detailed AC6 evidence files are not part of the v0.2.0 tree, so the claim is reported here as status, not as a reproducible artifact. The AC6 helper has a known documentation defect (a zero-byte identity file written before the value is assigned).
- **Routing is heuristic.** Keyword matching is intentionally simple; ambiguous
  requests may need an explicit agent name.
- **OMP launcher quirk.** `omp.cmd` resolves Bun from `%USERPROFILE%`, so a
  different account must invoke `bun.exe` by absolute path (AC2b).
- **Provider availability varies.** `hrt` responds; `bns` has shown upstream
  503 errors. There is no automatic fallback by design.
- **REA supports binaries, not PHP/MySQL web stacks.** For a PHP/CodeIgniter
  project, `inspect_artifact` (directory inventory) is the only meaningful tool.

## Roadmap

- Fix the AC6 evidence helper defect (identity file written before its value).
- Prove the OMP-account MCP handshake end to end.
- Broaden routing beyond keyword heuristics.
- Add CI for the unit tests.

## Third-party acknowledgments

Herompea integrates, but does not redistribute, the following projects:

- **Hermes** (Nous Research) — orchestrator runtime.
- **Oh My Pi (OMP)** — coding agent CLI.
- **REA** (`rea-agents`) — reverse-engineering MCP server.

Their licenses are their own. Users must install each from its official
distribution and comply with its terms. No third-party code is vendored in
this repository.

## License

Original Herompea code (formerly HOR) is licensed under the **Apache License, Version 2.0**
(see `LICENSE`). You may not use this project except in compliance with the
License.

Third-party components are **not** included in this repository and keep their
own licenses:

| Component | Role | Included here |
|---|---|---|
| Hermes (Nous Research) | orchestrator runtime | no, installed separately |
| Oh My Pi (OMP) | coding agent CLI | no, installed separately |
| REA (`rea-agents`) | reverse-engineering MCP server | no, installed separately |

Herompea claims no ownership over third-party code. See `NOTICE` for attribution.
