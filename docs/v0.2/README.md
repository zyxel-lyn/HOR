# Herompea v0.2 Documentation

| Document | Contents |
|---|---|
| [Architecture overview](architecture-overview.md) | layers, agent roles, execution model |
| [Runtime contract](runtime-contract.md) | what each agent actually supports |
| [Mission lifecycle](mission-lifecycle.md) | states, one invocation, crash windows |
| [Installation](installation.md) | requirements, install, environment |
| [Quick start (Bahasa Indonesia)](quick-start.id.md) | langkah pertama dengan PowerShell dan fixture sintetis |
| [CLI guide](cli-guide.md) | every command with examples |
| [Configuration](configuration.md) | mission, task and environment settings |
| [Recovery guide](recovery-guide.md) | how recovery decides, what the owner can rely on |
| [Evidence model](evidence-model.md) | the three verification concepts and what is persisted |
| [Limitations](limitations.md) | what is not implemented, and what exists instead |
| [Migration plan](migration-plan.md) | v0.1.0-alpha -> v0.2 |

Every document distinguishes a capability that really exists from one that is
deferred. If a document and the code disagree, the code and the test suite win,
and the document is a bug.
