# Security Policy

## Supported versions

| Version | Supported |
|---|---|
| 0.2.x | Yes (best effort, current stable line) |
| 0.1.x-alpha | No (superseded; pre-mission-engine) |

Herompea is an early-stage research/engineering project; the current supported
release line is 0.2.x. It has not undergone a formal security audit.

## Reporting a vulnerability

Open a private security advisory on the GitHub repository, or contact the
maintainer directly. Please do not file a public issue for an unfixed
vulnerability. Include:

- affected component and version,
- a minimal reproduction,
- the impact you observed.

## Security model and boundaries

Herompea orchestrates agents that run **on the same machine under different Windows
accounts**. The boundaries that currently apply:

- The OMP account (`omp_runner`) is a standard user with **no administrator
  rights** and no membership in local groups beyond the built-in ones.
- REA's installation directory grants that account **Read & Execute only**; it
  is not writable on the validation machine (see known limitations).
- Herompea never asks for, stores, or prints passwords. The user types their own
  credentials through the local Windows authentication prompt.
- Provider credentials live in the agent's own configuration (for example
  `models.yml`), never in this repository.
- There is no automatic provider fallback: a failing provider is reported, not
  silently replaced.

## Known security limitations

- **AC6: static PASS, runtime PASS.**
  - *Static:* an ACL audit of all 14,940 objects in the REA installation shows
    the OMP account holds only Read & Execute (`0x1200A9`) with no Deny ACE;
    nothing grants write, delete, or permission change.
  - *Runtime:* a write attempt by that non-administrator account against the
    REA installation was refused by the kernel with `ERROR_ACCESS_DENIED`
    (win32 5), and no probe file remained.
  - *Residual:* `ac6.identity.txt` is 0 bytes due to a write-order defect in
    the helper; identity is still evidenced by the JSON record and stage log.
    The AC6 evidence files are not part of the v0.2.0 tree, so this entry is a
    reported result, not an artifact shipped with the release.
  - Herompea is still a functional MVP, not production-hardened: no production
    testing has been performed.
- Account isolation is **account-level, not kernel-level**. It is not a sandbox:
  the OMP process can still reach anything the `omp_runner` account can reach.
- The OMP agent runs shell commands as part of its work. A prompt-level
  "read-only" instruction is **not** a security control; OS permissions are.
- Evidence files may contain machine paths. Review before sharing.
- The v0.2.0 release notes disclose that a `rea_credentials.json` file is
  written with default permissions (umask); on Windows only the user profile
  ACL protects it. Herompea's own source does not create or read that file.

## Hardening recommendations

- Run OMP under a dedicated standard account (as done here).
- Keep the REA installation read-only for that account.
- Prefer explicit provider/model selection over implicit defaults.
- Review `git status` before every commit; never `git add -A` in a shared tree.
