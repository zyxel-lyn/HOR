# Installing Persistent Agent Routing

Herompea's routing becomes permanent by installing one Hermes skill and listing it
in `skills.auto_load`. Hermes renders every auto-loaded skill into the system
prompt at session start, so the rules apply to every new session, including
after a restart, without the user repeating any Herompea instruction.

## 1. Install the skill

Copy `skills/hor-agent-routing/` into your Hermes skills directory:

```powershell
Copy-Item -Recurse skills\hor-agent-routing "$env:HERMES_HOME\skills\"
```

## 2. Register it for auto-load

Add it under `skills.auto_load` in `$env:HERMES_HOME\config.yaml`:

```yaml
skills:
  auto_load:
    - hor-agent-routing
```

Keep the file's existing line endings when editing (the shipped file may be
CRLF). Verify the YAML still parses:

```powershell
py -c "import yaml; print(yaml.safe_load(open('config.yaml', encoding='utf-8'))['skills']['auto_load'])"
```

## 3. Verify it is loaded at startup

Open a **new** Hermes session and check the prompt size or ask:

```
hermes prompt-size
```

The loaded skills are listed in the session's skills block. The routing rules
should appear without you pasting any prompt.

The skill folder name `hor-agent-routing` is kept from before the rename so the
`auto_load` entry and every existing install keep working.

## 4. Uninstall

Remove the entry from `skills.auto_load` (and optionally delete the skill
folder). The next session stops loading it.
