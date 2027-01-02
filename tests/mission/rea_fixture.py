"""WP-E test fixture: a REAL REA subject snapshot, per the ``_rea_inspector`` contract.

``snapshot_dir`` (hor.cli) creates ``<ws>/.hor_subjects/<run_id>/<stem>/`` holding a
copy of the artifact and ``MANIFEST.json`` with ``{artifact_path, artifact_sha256,
run_id, task_stem, members:[{path, sha256, bytes}]}``; the membership digest is
``sha256("".join(path+sha256))`` over the members. Tests that need valid
``rea_inspection`` evidence build the same thing instead of a fake path/sha.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path


def make_subject(ws, run_id: str, artifact: str, *, task_id: str = "A",
                 fencing_token=1, operation: str = "inspect_artifact"):
    """Write a real subject snapshot and return the inspection ``note`` dict."""
    art = Path(artifact).resolve()
    snap = Path(ws) / ".hor_subjects" / run_id / art.stem
    if snap.is_dir():
        shutil.rmtree(snap)
    snap.mkdir(parents=True, exist_ok=True)
    shutil.copy2(art, snap / art.name)
    members = []
    for f in sorted(snap.rglob("*")):
        if f.is_file():
            members.append({"path": f.relative_to(snap).as_posix(),
                            "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
                            "bytes": f.stat().st_size})
    manifest = {"artifact_path": str(art),
                "artifact_sha256": members[0]["sha256"] if members else None,
                "run_id": run_id, "task_stem": art.stem, "members": members}
    (snap / "MANIFEST.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    digest = hashlib.sha256(
        "".join(m["path"] + m["sha256"] for m in members).encode()).hexdigest()
    return {"evidence_id": "ev_1", "inspection_result": "ok", "task_id": task_id,
            "mission_id": None, "run_id": run_id, "fencing_token": fencing_token,
            "inspector": "rea", "operation": operation,
            "subject_path": str(snap), "subject_sha256": digest,
            "artifact_path": str(art), "membership_digest": digest}


def add_valid_evidence(store, ws, claim, *, task_id: str | None = None,
                       artifact: str | None = None) -> str:
    """Attach a rea_inspection evidence row whose snapshot really exists on disk."""
    tid = task_id or claim.task_id
    art = artifact or str(Path(ws) / f"{tid}.txt")
    note = make_subject(ws, claim.run_id, art, task_id=tid,
                        fencing_token=claim.fencing_token)
    note["mission_id"] = store.get_task(tid)["mission_id"]
    return store.add_evidence(claim.run_id, claim.fencing_token, "rea_inspection", art,
                              note["subject_sha256"], "rea:inspect_artifact",
                              note=json.dumps(note))
