# Changelog

All notable changes to HOR are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versioning follows [SemVer](https://semver.org/).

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

### Known issues
- AC6 (REA write-isolation runtime proof): **BLOCKED** by the PowerShell
  execution policy for the OMP account. Static verification passed.
- Windows-only; Linux and macOS untested.
