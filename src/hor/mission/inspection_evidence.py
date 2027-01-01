"""Shared REA inspection evidence verification (R5-V1 round 3, WP-E).

One implementation, used by the runner before it accepts an inspection
(``MissionRunner._inspection_problem``) and by the shared finalization gate
(``MissionStore.missing_required_inspections``). It verifies the inspection
against the real on-disk snapshot contract of ``hor.cli._rea_inspector``:
the note is the inspection JSON, ``subject_path`` is a directory inside the
mission workspace holding ``MANIFEST.json`` whose members match byte-for-byte,
the artifact's current hash matches the manifest, and the optional
``membership_digest`` recomputes from the manifest members.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

SUCCESS_RESULTS = ("ok", "success", "passed", "complete", "complete-within-view")
REQUIRED_FIELDS = ("evidence_id", "inspection_result", "task_id", "mission_id", "run_id",
                   "fencing_token", "inspector", "operation", "subject_path", "subject_sha256")


def _member_bytes(entry) -> int | None:
    """Size claimed by a manifest member, or None when the claim is unusable.

    A malformed manifest must surface as a verification gap, never as an
    uncaught ValueError/TypeError that the CLI maps to EXIT_USAGE.
    """
    raw = entry.get("bytes", -1)
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    try:
        return int(str(raw))
    except (TypeError, ValueError):
        return None


def membership_digest_of(members) -> str:
    """The digest ``hor.cli._rea_inspector.snapshot_dir`` returns."""
    return hashlib.sha256("".join(str(m["path"]) + str(m["sha256"]) for m in members)
                          .encode()).hexdigest()


def inspection_problem(inspection, *, task_id: str, artifact: str, mission_id: str,
                       run_id: str, fencing_token, artifact_sha256: str,
                       known_hashes, workspace: str, evidence_dir: str) -> str | None:
    """Why this inspection cannot support VERIFIED (None when it can).

    Every required identity is REQUIRED: a missing field is a refusal, not a
    field that is skipped. Nothing is invented on REA's behalf. Any missing,
    unreadable or inconsistent disk state is a refusal with a reportable reason.
    """
    if not isinstance(inspection, dict):
        return "bukan object"
    missing = [f for f in REQUIRED_FIELDS if inspection.get(f) in (None, "")]
    if missing:
        return f"field wajib hilang: {','.join(missing)}"
    result = str(inspection["inspection_result"]).lower()
    if result not in SUCCESS_RESULTS:
        return f"hasil inspeksi bukan keberhasilan ({result})"
    if inspection["inspector"] != "rea":
        return f"inspector bukan rea ({inspection['inspector']!r})"
    if str(inspection["operation"]) != "inspect_artifact":
        return f"operation bukan inspect_artifact ({inspection['operation']!r})"
    if inspection["task_id"] != task_id:
        return f"task_id tidak cocok ({inspection['task_id']!r} != {task_id!r})"
    for field, want in (("mission_id", mission_id), ("run_id", run_id),
                        ("fencing_token", fencing_token)):
        if str(inspection[field]) != str(want):
            return f"{field} tidak cocok ({inspection[field]!r} != {want!r})"
    sha = inspection["subject_sha256"]
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", sha):
        return "subject_sha256 bukan SHA-256 heksadesimal 64 karakter"
    known = {artifact_sha256} | {h for h in known_hashes if h}
    if sha.lower() in known:
        return "subject hash sama dengan artefak/hash yang sudah diterima: evidence stale atau reused"
    subject = Path(str(inspection["subject_path"]))
    try:
        subject.resolve().relative_to(Path(workspace).resolve())
    except ValueError:
        return "subject di luar workspace"
    ev_root = Path(evidence_dir).resolve()
    try:
        subject.resolve().relative_to(ev_root)
        return "subject berada di folder evidence, bukan artefak target"
    except ValueError:
        pass
    if subject.resolve() == Path(artifact).resolve():
        return "subject adalah artefak task itu sendiri, bukan pemeriksaan independen"
    if not subject.is_dir():
        return "subject bukan direktori atau tidak ada di disk"
    # Membership: the subject manifest must contain exactly this artifact.
    manifest_file = subject / "MANIFEST.json"
    if not manifest_file.is_file():
        return "subject tanpa MANIFEST.json: keanggotaan tidak dapat dibuktikan"
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "MANIFEST.json tidak valid atau tidak terbaca"
    if not isinstance(manifest, dict):
        return "MANIFEST.json tidak valid"
    members = manifest.get("members")
    if not isinstance(members, list) or not members:
        return "manifest subject tanpa daftar anggota"
    try:
        artifact_sha = hashlib.sha256(Path(artifact).read_bytes()).hexdigest()
        artifact_size = Path(artifact).stat().st_size
    except OSError:
        return "artefak tidak dapat dibaca di disk"
    # The manifest is a claim, not proof: every listed member must EXIST in
    # the snapshot with the recorded path, size and SHA-256.
    listed: dict[str, dict] = {}
    for m in members:
        if not isinstance(m, dict) or not m.get("path") or not m.get("sha256"):
            return "entri manifest subject malformed"
        listed[str(m["path"]).replace("\\", "/")] = m
    if any(_member_bytes(m) is None for m in listed.values()):
        return "entri manifest subject dengan ukuran tidak valid"
    if not any(m.get("sha256") == artifact_sha and _member_bytes(m) == artifact_size
               for m in listed.values()):
        return "artefak tidak ada di dalam subject manifest (keanggotaan tidak terbukti)"
    actual: dict[str, dict] = {}
    try:
        for f in sorted(subject.rglob("*")):
            if f.is_file() and f.name != "MANIFEST.json":
                rel = f.relative_to(subject).as_posix()
                data = f.read_bytes()
                actual[rel] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    except OSError:
        return "subject tidak dapat dibaca di disk"
    missing = sorted(set(listed) - set(actual))
    if missing:
        return f"file di manifest subject HILANG dari snapshot: {missing}"
    extra = sorted(set(actual) - set(listed))
    if extra:
        return f"file di snapshot tidak tercatat di manifest: {extra}"
    for rel, real in actual.items():
        want = listed[rel]
        if real["sha256"] != str(want["sha256"]).lower():
            return f"isi file BERUBAH: {rel} (manifest {str(want['sha256'])[:12]} != aktual {real['sha256'][:12]})"
        if _member_bytes(want) != real["bytes"]:
            return f"ukuran file berbeda: {rel} (manifest {want.get('bytes')} != aktual {real['bytes']})"
    if manifest.get("run_id") not in (None, run_id):
        return "manifest subject milik run lain"
    if manifest.get("artifact_sha256") not in (None, artifact_sha):
        return "hash artefak di manifest berbeda dengan artefak sekarang"
    digest = inspection.get("membership_digest")
    if digest not in (None, ""):
        if str(digest).lower() != membership_digest_of(listed.values()):
            return "membership_digest tidak cocok dengan hitungan ulang anggota"
    return None
