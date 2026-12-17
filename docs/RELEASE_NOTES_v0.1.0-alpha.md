# HOR v0.1.0-alpha

**Multi-Agent Orchestration Framework integrating Hermes, Oh My Pi, and REA.**

First functional MVP. Windows-only, alpha quality.

## What works

| Capability | Status |
|---|---|
| Hermes -> OMP delegation | PASS |
| OMP -> REA over MCP | PASS (`rea` 7.1.0, 285 tools) |
| End-to-end HOR chain | PASS |
| Routing logic + unit tests | PASS (10 tests) |
| Persistent routing across sessions | PASS (`skills.auto_load`) |

## Install

```powershell
git clone https://github.com/zyxel-lyn/HOR.git
cd HOR
pip install -e .
```

Configure with `config/hor.example.env`, then install the routing skill as
described in `docs/INSTALL_ROUTING.md`.

## What's in the box

- `src/hor/`: configuration loader and agent routing.
- `tests/`: unit tests for both.
- `skills/hor-agent-routing/`: the Hermes skill that makes routing permanent.
- `config/hor.example.env`: portable configuration template.
- Documentation: README, SECURITY, CONTRIBUTING, CHANGELOG, INSTALL_ROUTING.

## Known limitations

- **Windows only.** Linux and macOS are untested.
- **AC6 is BLOCKED**: the runtime proof that the REA installation rejects
  writes from the OMP account could not complete because the PowerShell
  execution policy for that account denies script execution. Static
  verification passed. Do not treat write-isolation as fully validated.
- Routing is heuristic (keyword based).
- `omp.cmd` resolves Bun from `%USERPROFILE%`, so another account must call
  `bun.exe` by absolute path.
- Provider availability varies (`hrt` responds, `bns` has shown upstream 503).
  There is no automatic fallback by design.

## Dependencies

Hermes, Oh My Pi and REA are external dependencies and are **not** bundled.
Install each from its own distribution and follow its license.

## License

Original HOR code: license pending owner approval (Apache-2.0 recommended).
