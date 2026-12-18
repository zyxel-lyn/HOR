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
