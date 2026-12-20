"""Evidence verification (WP-06).

Three separate concepts, never merged:

1. **Worker execution success** - the process ended cleanly with a real answer
   (``WorkerResult.outcome is SUCCESS``). It proves nothing about the output.
2. **Machine verification** - deterministic checks over the artifact and its
   provenance (:func:`machine_verify`). A computer can decide these.
3. **Independent semantic verification** - a reviewer adjudicates whether the
   artifact means what the task asked (:class:`Reviewer`). It is never
   produced by the worker that wrote the artifact.

Only 2 and 3 together may lead a task to VERIFIED, and the store is what
enforces that boundary.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

# Identities that execute tasks. They may never adjudicate their own output.
WORKER_IDENTITIES = frozenset({"omp", "rea", "hermes", "hor-fixture-verifier"})

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass
class MachineCheck:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class MachineVerdict:
    ok: bool
    checks: list[MachineCheck] = field(default_factory=list)
    artifact_sha256: str | None = None
    artifact_path: str | None = None

    def failed(self) -> list[str]:
        return [c.name for c in self.checks if not c.ok]


@dataclass(frozen=True)
class VerificationRequest:
    """Everything a machine check needs, all of it from the store."""

    mission_id: str
    task_id: str
    run_id: str
    workspace: str
    run_task_id: str
    run_mission_id: str
    run_status: str
    worker_identity: str | None
    artifact_path: str
    expected_sha256: str | None = None
    expected_content: str | None = None
    baseline_sha256: str | None = None
    already_accepted: tuple[str, ...] = ()      # hashes seen before


class Reviewer(Protocol):
    """Independent semantic reviewer. Implementations must not be workers."""

    identity: str

    def adjudicate(self, request: VerificationRequest, content: str) -> tuple[bool, str]: ...


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _contained(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def machine_verify(request: VerificationRequest) -> MachineVerdict:
    """Deterministic checks. No model, no reviewer, no worker input."""
    checks: list[MachineCheck] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append(MachineCheck(name, ok, detail))

    # identity
    add("task_id_matches", request.run_task_id == request.task_id,
        f"run={request.run_task_id} task={request.task_id}")
    add("mission_id_matches", request.run_mission_id == request.mission_id,
        f"run={request.run_mission_id} mission={request.mission_id}")
    add("run_id_present", bool(request.run_id))
    add("run_exited", request.run_status == "EXITED", request.run_status)

    # artifact path: absolute, inside the workspace, expected name
    art = Path(request.artifact_path)
    add("artifact_path_absolute", art.is_absolute(), str(art))
    add("workspace_containment", _contained(art, Path(request.workspace)),
        f"{art} dalam {request.workspace}")

    # artifact existence and content
    exists = art.is_file()
    add("artifact_exists", exists, str(art))
    verdict = MachineVerdict(ok=False, checks=checks, artifact_path=str(art))
    if not exists:
        verdict.ok = False
        return verdict

    data = art.read_bytes()
    actual = hashlib.sha256(data).hexdigest()
    verdict.artifact_sha256 = actual
    add("sha256_format", bool(_SHA256.match(actual)), actual[:16])

    if request.expected_sha256 is not None:
        add("sha256_matches", actual == request.expected_sha256.lower(),
            f"{actual[:16]} vs {request.expected_sha256[:16]}")
    if request.baseline_sha256 is not None:
        add("freshness_vs_baseline", actual != request.baseline_sha256,
            "artefak berbeda dari baseline")
    if request.expected_content is not None:
        text = data.decode("utf-8", "replace").strip()
        add("exact_content", text == request.expected_content.strip(),
            f"harap {request.expected_content.strip()!r}, dapat {text[:60]!r}")

    # provenance
    add("worker_identity_known", request.worker_identity not in (None, ""),
        str(request.worker_identity))
    # provenance: the verifier identity is checked by the store, not here, because
    # only the store knows which identity wrote the artifact.
    add("provenance_recorded", bool(request.run_id and request.run_task_id), "run+task tercatat")

    # reused evidence: the same artifact may not be accepted twice
    add("evidence_not_reused", actual not in request.already_accepted, actual[:16])

    verdict.ok = all(c.ok for c in checks)
    return verdict
