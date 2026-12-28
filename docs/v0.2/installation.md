# Installation

## Requirements

| Requirement | Notes |
|---|---|
| Python 3.10+ | minimum from `requires-python` in `pyproject.toml`; tested on 3.14 |
| `psutil` | optional; tried first for process identity on every platform. On Windows a PowerShell fallback is used when it is absent. Behaviour on non-Windows platforms is not measured |
| OMP | only needed to execute tasks (`herompea mission start`) |
| REA | only needed when a task requires inspection (`mission submit` compiles an inspection requirement; `mission create --manifest` does not store one) |
| Hermes CLI | only needed for `herompea mission submit` (directive compilation) |

## Install

```bash
git clone https://github.com/zyxel-lyn/Herompea.git
cd Herompea
pip install -e .          # or: uv pip install -e .
```

This installs the `herompea` command and keeps `hor` as a compatibility alias;
both point to `hor.cli:main`.

## Verify

```bash
herompea doctor --database "$PWD/mission.db" --workspace "$PWD"
python -m unittest discover -s tests -t .
```

The deterministic suite does not need a model provider or a network:

```bash
python -m pytest tests/mission -q -p no:cacheprovider --tb=short -rs
```

After R5 engine stabilization it reports 455 passed and 2 skipped. Both skips
are explicit opt-in guards that name themselves: `HOR_REAL_HERMES=1` runs the
real Hermes integration and `HOR_INTEGRATION=1` runs the OMP integration.
The v0.2.0 release run (430 tests, 428 passed, 1 skipped, 1 failed) is kept in
`docs/RELEASE_NOTES_v0.2.0.md`; the failure was that `hermes -z` call without an
explicit model, and the deterministic variant now drives a fake executable.

`herompea doctor` prints one line per check and exits 2 when any performed check
fails. It checks that the `--database` path is absolute, that its parent
directory exists, and that the database file exists; only when that file already
exists does it try to open it as a mission store. Workspace existence and
writability are checked only when `--workspace` is given, and are left out
otherwise. The OMP check is launcher discovery through `find_omp()`: an explicit
`HOR_OMP_CLI` is accepted without testing whether that executable exists, so
`[OK] OMP tersedia` is not proof that OMP can run. `doctor` never creates a
missing database, never launches a worker, and does not check Hermes or REA.

## Migrating from HOR

Herompea is the current name of the project previously published as HOR. Three
items changed and three did not:

| Item | HOR (old) | Herompea (new) |
|---|---|---|
| Distribution name | `hor` | `herompea` |
| Primary console script | `hor` | `herompea` |
| Compatibility console script | none | `hor` (same `hor.cli:main`) |
| Python import package | `hor` | `hor` (unchanged) |
| Environment variables | `HOR_*` | `HOR_*` (unchanged) |
| Database schema | version 0.2.0 | version 0.2.0 (unchanged) |

### Coexistence is not supported

Both distributions install the same `hor/` package tree and the same `hor`
launcher, so they cannot share one environment. Installing `herompea` over an
existing `hor` install does not fail, but the two distributions end up owning
the same files. Measured consequences:

- Uninstalling the old `hor` distribution afterwards deletes module files that
  `herompea` still registers. `import hor` then fails with
  `ModuleNotFoundError: No module named 'hor'`, the `hor` script disappears and
  `herompea --help` exits 1 with the same error.
- Installing the old `hor` distribution last overwrites the launcher, so
  `herompea --help` prints `usage: hor ...` instead of its own usage line.

Do not rely on a mixed environment. Pick one of the two procedures below.

### Migrate an existing HOR installation

Run these commands in the environment where the old distribution is installed,
and from a Herompea source checkout:

```bash
python -m pip uninstall hor
python -m pip install -e .
herompea --help
hor --help
```

`pip uninstall hor` removes only the distribution of this project. It does not
touch the unrelated package of the same name on PyPI, which is a different
project and must never be used as the source of a HOR or Herompea installation.

`pip install -e .` installs from the current checkout. Use `pip install
herompea` instead once a release is available on an index you trust; at the time
of writing nothing is published.

Expected result: `herompea --help` prints `usage: herompea [-h] {mission,doctor} ...`
and `hor --help` prints `usage: hor [-h] {mission,doctor} ...`, both exit 0, and
`python -c "import hor; print(hor.__version__)"` prints `0.2.0`.

### Recover an environment that already has both

If both distributions are present, remove both before installing again:

```bash
python -m pip uninstall hor herompea
python -m pip install -e .
herompea --help
hor --help
```

This path was measured: after removing both and reinstalling the new
distribution, both commands work again and `import hor` resolves to `herompea`.

### What does not change

Configuration stays identical. `HOR_WORKSPACE`, `HOR_EVIDENCE_DIR`,
`HOR_OMP_CLI`, `HOR_REA_*` and the other `HOR_*` variables keep their names, and
`config/hor.example.env` keeps its path. The mission database schema, the mission
lifecycle and every CLI subcommand are unchanged, so an existing database opens
as before.

## Environment variables

| Variable | Purpose |
|---|---|
| `HOR_OMP_CLI` / `HOR_OMP_ARGS` | explicit OMP launcher (otherwise found on PATH) |
| `HOR_BUN` / `HOR_OMP_ENTRY` | fallback Windows launcher for OMP |
| `HOR_HERMES_CLI` | explicit Hermes launcher |
| `HOR_REA_DIR` | REA installation (auto-detected under `%LOCALAPPDATA%\rea`) |
| `HOR_REA_NODE` / `HOR_REA_ENTRY` | explicit REA node and script |

No provider is hardcoded. A worker model is always passed explicitly as
`provider/model`, and Herompea never falls back to another provider silently.
