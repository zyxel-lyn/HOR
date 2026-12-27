"""Worker adapters (Herompea v0.2, WP-04A).

Each adapter turns a :class:`WorkerRequest` into a real child process, captures
its identity (pid + creation time), reads its structured output, and classifies
the result. The runner treats every adapter result as a self-report and
verifies it independently.

This layer is isolated: it never talks to the mission scheduler.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from hor.mission.worker import Outcome, WorkerKind, WorkerRequest, WorkerResult, classify


class AdapterError(RuntimeError):
    """Raised when an adapter cannot honour a request."""


class ProcessGone(AdapterError):
    """Proses terbukti tidak ada (bukan sekadar tidak dapat dibaca).

    Dibedakan dari AdapterError biasa agar pemanggil tidak pernah menyimpulkan
    "mati" dari kegagalan pembacaan identitas.
    """

    def __init__(self, pid: int) -> None:
        super().__init__(f"proses {pid} tidak ada")
        self.pid = pid


@dataclass(frozen=True)
class WorkerHandle:
    """A launched worker process and where its raw output goes."""

    run_id: str
    pid: int
    created_epoch_ms: int
    stdout_path: str
    stderr_path: str
    kind: WorkerKind


class Adapter(Protocol):
    """The single interface the runner depends on."""

    kind: WorkerKind

    def spawn(self, req: WorkerRequest) -> WorkerHandle: ...

    def parse(self, handle: WorkerHandle, exit_code: int | None,
              timed_out: bool = False, cancelled: bool = False) -> WorkerResult: ...


def process_identity(pid: int) -> int:
    """Creation time in epoch ms for ``pid``.

    Used to defeat PID reuse: a matching PID with a different creation time is a
    different process.

    Raises ProcessGone when the process provably does not exist, and
    AdapterError when its identity merely cannot be read (access denied,
    powershell failure). The two are never merged: "cannot tell" is not "dead".
    """
    try:
        import psutil  # type: ignore
        try:
            return int(psutil.Process(pid).create_time() * 1000)
        except psutil.NoSuchProcess as e:
            raise ProcessGone(pid) from e
        except psutil.Error as e:
            raise AdapterError(f"tidak dapat membaca creation time pid {pid}: {e}") from e
    except ImportError:
        pass
    if __import__("sys").platform == "win32":
        import os
        import subprocess
        # Absolute path: PATH may be empty or altered, which is not an OMP problem.
        root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
        exe = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if not exe.is_file():
            raise AdapterError(f"process_identity: powershell tidak ditemukan di {exe}")
        # PowerShell needs a usable environment to load its assemblies, so an
        # emptied PATH (a test sandbox) is repaired here rather than crashing.
        env = dict(os.environ)
        env.setdefault("SystemRoot", root)          # PowerShell needs it to start
        env.setdefault("WINDIR", root)
        path_parts = [p for p in (env.get("PATH") or "").split(os.pathsep) if p]
        for needed in (str(Path(root) / "System32"), str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0")):
            if needed not in path_parts:
                path_parts.append(needed)
        env["PATH"] = os.pathsep.join(path_parts)
        try:
            out = subprocess.run(
                [str(exe), "-NoProfile", "-NonInteractive", "-Command",
                 f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CreationDate.ToFileTimeUtc()"],
                capture_output=True, text=True, timeout=60, env=env, encoding="utf-8", errors="replace")
        except (OSError, subprocess.SubprocessError) as e:
            raise AdapterError(f"process_identity: gagal menjalankan powershell: {e}") from e
        raw = out.stdout.strip()
        if not raw.isdigit():
            # powershell berjalan tetapi tidak memberi creation time.
            # Ini TIDAK membuktikan proses tidak ada: proses yang tidak ada dan
            # proses yang tidak boleh dibaca menghasilkan keluaran yang sama.
            # Hanya bukti eksplisit yang boleh menghasilkan ProcessGone.
            raise AdapterError(
                f"tidak dapat membaca creation time pid {pid} "
                f"(exit {out.returncode}, stdout {raw[:40]!r}, stderr {(out.stderr or '').strip()[:80]!r})")
        # FILETIME (100ns sejak 1601) -> epoch ms
        return int(raw) // 10000 - 11644473600000
    raise AdapterError("process_identity: platform tidak didukung")


def read_text(path: str, limit: int = 200_000) -> str:
    p = Path(path)
    if not p.is_file():
        return ""
    return p.read_text(encoding="utf-8", errors="replace")[:limit]


def classify_result(req: WorkerRequest, stdout: str, exit_code: int | None,
                    agent_end: bool, final_stop_reason: str | None,
                    timed_out: bool = False, cancelled: bool = False) -> WorkerResult:
    """Common result construction shared by every adapter."""
    answer = stdout.strip()
    outcome = classify(exit_code, agent_end, final_stop_reason, answer=answer,
                       timed_out=timed_out, cancelled=cancelled,
                       retry_policy=req.retry_policy)
    return WorkerResult(run_id="", ok=outcome is Outcome.SUCCESS, outcome=outcome,
                        exit_code=exit_code, agent_end=agent_end,
                        final_stop_reason=final_stop_reason, answer=answer)
