# Evidence Model

## Three separate concepts

| Concept | Question answered | Produced by |
|---|---|---|
| **Worker execution success** | did the process end cleanly with a real answer? | the adapter, from raw process facts |
| **Machine verification** | is the artifact the expected one, from the expected run, unchanged? | `machine_verify()`, deterministic |
| **Independent semantic verification** | does the artifact mean what the task asked? | a reviewer identity that is not the worker |

Only machine verification passing **and** acceptance satisfied can lead to
VERIFIED. A worker can never attest its own output: the store rejects
`verifier` values that are worker identities (`omp`, `rea`, `hermes`).

## What is persisted for each piece of evidence

```
evidence
  evidence_id, task_id, run_id, mission_id        -- the binding
  kind       ('rea_inspection', ...)
  path, sha256, bytes                            -- artifact identity
  source     ('rea:inspect_artifact', ...)        -- inspector identity
  fencing_token, created_at, note                -- note holds the inspection result
```

Every evidence row is bound to mission, task and run, and database triggers
reject a row whose `run_id` belongs to another task (on INSERT and UPDATE).

## Verification records

```
verifications
  task_id, run_id, artifact_sha256
  machine_ok, semantic_ok      -- stored as integers, accepted only as booleans
  verifier                     -- independent identity
```

## Acceptance policy

A mission declares its policy explicitly in the manifest:

- `deterministic`: the requirement is fully checkable by machine, so the
  deterministic acceptance is the adjudication. This is recorded as
  `deterministic-acceptance-policy`, never as an independent reviewer.
- `semantic`: a reviewer is required. Without one, the task waits for
  adjudication and is not VERIFIED.

## REA inspection

REA inspects the mission directory (it rejects single `.txt` files). The
inspection result carries `evidence_id`, the subject identity digest, the
operation and the coverage. Herompea stores all of it in `evidence.note` and uses
the digest as the evidence hash.

An `evidence_id` alone is not proof that acceptance criteria are met: the
digest covers a snapshot of the directory, and the manifest binds each task to
its own expected artifact and content, which are checked separately.

## Reports

The final report is built from the whole persisted mission (mission row, tasks,
runs, evidence, verifications), written atomically (`tmp` + `os.replace`) with a
`report_sha256`. Delivery is tracked by an idempotent receipt with a stable key.
External exactly-once delivery is not claimed.
