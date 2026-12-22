# HOR

**Hermes × Oh My Pi × REA** — a multi-agent orchestration framework.

HOR coordinates three specialised agents on one machine so that a single
natural-language request reaches the right specialist automatically:

| Agent | Role |
|---|---|
| **Hermes** | Orchestrator: requirement analysis, planning, task decomposition, agent selection, independent verification, final reporting |
| **OMP** (Oh My Pi) | Primary coding agent: implementation, debugging, refactoring, testing |
| **REA** | Primary reverse-engineering agent: authorized artifact analysis over MCP |

Status: **v0.2.0 stable**. The mission engine is released; see
[Known limitations](#known-limitations) for what it does not claim.
Release notes: [docs/RELEASE_NOTES_v0.2.0.md](docs/RELEASE_NOTES_v0.2.0.md).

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

    subgraph HOR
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
- Python 3.10+.
- Hermes installed and configured (`HERMES_HOME`).
- OMP installed with a reachable model gateway (for coding workflows).
- REA installed with its node runtime and `rea.mjs` entrypoint (for artifact
  analysis).

## Installation

```powershell
git clone https://github.com/<owner>/HOR.git
cd HOR
pip install -e .
```

Optional development dependencies:

```powershell
pip install -e ".[dev]"
```

Hermes, OMP and REA are **external dependencies**: install them from their own
distributions. HOR does not vendor them.

## Configuration

All settings come from environment variables (see `config/hor.example.env`).
Paths must be absolute; relative values are rejected with `ConfigError`.

```powershell
Copy-Item config\hor.example.env .env
# edit .env, then load it into your shell
```

| Variable | Required | Meaning |
|---|---|---|
| `HOR_WORKSPACE` | yes | Shared workspace for the three agents |
| `HOR_EVIDENCE_DIR` | no | Evidence output (default `<workspace>/evidence`) |
| `HERMES_HOME` | no | Hermes installation directory |
| `HOR_OMP_CLI` / `HOR_OMP_MODELS` | for OMP | OMP executable and model catalog |
| `HOR_REA_DIR` / `HOR_REA_NODE` / `HOR_REA_ENTRY` | for REA | REA installation, node runtime, MCP entrypoint |
| `HOR_PROVIDER` / `HOR_MODEL` | no | Routing defaults (`hrt`, `hrt/deepseek-v4.1-flash-1214`) |

## Quick start

```python
from hor import load_config
from hor.routing import route

cfg = load_config()
print(cfg.workspace, cfg.warnings)

decision = route("Build a CLI todo app with unit tests")
print(decision.primary, decision.agents, decision.reason)
# Agent.OMP  (Agent.OMP,)  software engineering task -> OMP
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

## Testing status

| Component | Status | Evidence |
|---|---|---|
| Hermes → OMP delegation | PASS | runner reported `agent_end=True`, `stop=stop` |
| OMP → REA via MCP | PASS | OMP returned `rea` 7.1.0 with 285 tools |
| End-to-end HOR | PASS | OMP wrote the result file, Hermes re-read it |
| UAT OMP-ONLY | PASS | 9/9 tests, independently re-run by Hermes |
| UAT INTEGRATED | PASS | 8/8 tests, REA `inspect_artifact` returned an `evidence_id` |
| Unit tests (`tests/`) | PASS | `python -m unittest tests.test_routing` → 10 tests OK |
| AC6 static (REA write-isolation, ACL audit) | **PASS** | 14,940 objects audited: Read & Execute only, 0 objects grant write/modify/delete |
| AC6 runtime (write attempt as OMP account) | **PASS** | `omp_runner`, pid 27232: `create_succeeded=false`, `win32_error=5` (ERROR_ACCESS_DENIED), no probe left. Run 20261218_060752, 19/19 artifacts |

Reproduce the unit tests:

```powershell
python -m unittest tests.test_routing -v
```

## Known limitations

- **Windows only.** Linux and macOS are untested; no claim is made.
- **AC6: static PASS and runtime PASS**, with one documentation artifact
  defect.
  - *Static (ACL audit):* all 14,940 objects in the REA installation grant the
    OMP account only Read & Execute (`0x1200A9`, no Deny ACE); nothing grants
    write, delete, or permission change.
  - *Runtime:* the OMP process attempted to create a file inside the REA
    installation and the kernel refused it with `ERROR_ACCESS_DENIED`
    (win32 5) while running as the non-administrator OMP account. No probe file
    remained. Acceptance criteria were met.
  - *Known defect (documented, not hidden):* `ac6.identity.txt` is 0 bytes,
    because the helper writes it before assigning the identity value. The
    actual process identity is still recorded in `ac6.api.json` and in the
    stage log (`IDENTITY_CAPTURED`), so the evidence is not lost.

- **Routing is heuristic.** Keyword matching is intentionally simple; ambiguous
  requests may need an explicit agent name.
- **OMP launcher quirk.** `omp.cmd` resolves Bun from `%USERPROFILE%`, so a
  different account must invoke `bun.exe` by absolute path (AC2b).
- **Provider availability varies.** `hrt` responds; `bns` has shown upstream
  503 errors. There is no automatic fallback by design.
- **REA supports binaries, not PHP/MySQL web stacks.** For a PHP/CodeIgniter
  project, `inspect_artifact` (directory inventory) is the only meaningful tool.

## Roadmap

- Fix the `ac6.identity.txt` write-order defect in the AC6 script.
- Prove `omp_runner`-context MCP handshake end to end.
- Add a CLI (`hor route`, `hor run`) on top of the library.
- Broaden routing beyond keyword heuristics.
- Add CI for the unit tests.

## Third-party acknowledgments

HOR integrates, but does not redistribute, the following projects:

- **Hermes** (Nous Research) — orchestrator runtime.
- **Oh My Pi (OMP)** — coding agent CLI.
- **REA** (`rea-agents`) — reverse-engineering MCP server.

Their licenses are their own. Users must install each from its official
distribution and comply with its terms. No third-party code is vendored in
this repository.

## License

Original HOR code is licensed under the **Apache License, Version 2.0**
(see `LICENSE`). You may not use this project except in compliance with the
License.

Third-party components are **not** included in this repository and keep their
own licenses:

| Component | Role | Included here |
|---|---|---|
| Hermes (Nous Research) | orchestrator runtime | no, installed separately |
| Oh My Pi (OMP) | coding agent CLI | no, installed separately |
| REA (`rea-agents`) | reverse-engineering MCP server | no, installed separately |

HOR claims no ownership over third-party code. See `NOTICE` for attribution.
