# Contributing

## Setup

```powershell
git clone https://github.com/zyxel-lyn/Herompea.git
cd Herompea
pip install -e ".[dev]"
Copy-Item config\hor.example.env .env
```

## Running the tests

```powershell
python -m unittest tests.test_routing -v
# or, with pytest
python -m pytest -q
```

## Guidelines

- Keep machine-specific paths out of the code; read them from configuration.
- Do not commit secrets, `.env` files, agent caches, or session logs.
- Preserve the agent boundaries: Hermes orchestrates, OMP codes, REA analyses.
- Never claim an agent succeeded without evidence (`agent_end=True`,
  an MCP `evidence_id`, or a re-run test).
- Document a new limitation instead of hiding it.
- One focused change per pull request.

## Commit messages

Conventional style: `feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `chore:`.
