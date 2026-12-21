# Installation

## Requirements

| Requirement | Notes |
|---|---|
| Python 3.11+ | tested on 3.14 |
| `psutil` | optional; used for process identity on non-Windows |
| OMP | only needed to execute tasks (`hor mission start`) |
| REA | only needed when a manifest requires inspection |
| Hermes CLI | only needed for `hor mission submit` (directive compilation) |

## Install

```bash
git clone https://github.com/zyxel-lyn/HOR.git
cd HOR
pip install -e .          # or: uv pip install -e .
```

This installs the `hor` command (`hor.cli:main`).

## Verify

```bash
hor doctor --database "$PWD/mission.db" --workspace "$PWD"
python -m unittest discover -s tests -t .
```

`hor doctor` checks the database path, the workspace, OMP availability and
whether the database opens. It exits 2 if anything is missing, and it never
creates work.

## Environment variables

| Variable | Purpose |
|---|---|
| `HOR_OMP_CLI` / `HOR_OMP_ARGS` | explicit OMP launcher (otherwise found on PATH) |
| `HOR_BUN` / `HOR_OMP_ENTRY` | fallback Windows launcher for OMP |
| `HOR_HERMES_CLI` | explicit Hermes launcher |
| `HOR_REA_DIR` | REA installation (auto-detected under `%LOCALAPPDATA%\rea`) |
| `HOR_REA_NODE` / `HOR_REA_ENTRY` | explicit REA node and script |

No provider is hardcoded. A worker model is always passed explicitly as
`provider/model`, and HOR never falls back to another provider silently.
