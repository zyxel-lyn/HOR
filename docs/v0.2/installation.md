# Installation

## Requirements

| Requirement | Notes |
|---|---|
| Python 3.10+ | minimum from `requires-python` in `pyproject.toml`; tested on 3.14 |
| `psutil` | optional; tried first for process identity on every platform. On Windows a PowerShell fallback is used when it is absent. Behaviour on non-Windows platforms is not measured |
| OMP | only needed to execute tasks (`hor mission start`) |
| REA | only needed when a task requires inspection (`mission submit` compiles an inspection requirement; `mission create --manifest` does not store one) |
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

`python -m unittest discover -s tests -t .` on the v0.2.0 baseline reported 430
tests, 428 passed, 1 skipped and 1 failed
(`tests.mission.test_final_correction.SubmitEndToEnd.test_submit_persists_the_plan`,
which invokes `hermes -z` without an explicit model).

`hor doctor` prints one line per check and exits 2 when any performed check
fails. It checks that the `--database` path is absolute, that its parent
directory exists, and that the database file exists; only when that file already
exists does it try to open it as a mission store. Workspace existence and
writability are checked only when `--workspace` is given, and are left out
otherwise. The OMP check is launcher discovery through `find_omp()`: an explicit
`HOR_OMP_CLI` is accepted without testing whether that executable exists, so
`[OK] OMP tersedia` is not proof that OMP can run. `doctor` never creates a
missing database, never launches a worker, and does not check Hermes or REA.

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
