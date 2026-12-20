"""OMP adapter (WP-04A).

Uses OMP's supported programmatic interface: ``omp -p <prompt> --mode json
--cwd <dir> --model <provider>/<id>``. The JSON stream is parsed for
``agent_end`` and the last assistant ``stopReason``; the raw stream is written
to disk by HOR so nothing is lost or invented.

Platform fact (measured, not assumed): on this Windows install OMP exits with
STATUS_STACK_BUFFER_OVERRUN (0xC0000409) when stdout is redirected straight to a
FILE handle, and runs normally when stdout is a PIPE. The adapter therefore
captures through a pipe and persists the bytes itself.

No provider fallback: the model must be explicit (``provider/model``).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from hor.mission.worker import (
    Outcome, RetryPolicy, WorkerKind, WorkerRequest, WorkerResult, classify,
)
from hor.adapters.base import AdapterError, WorkerHandle, process_identity, read_text

DEFAULT_MODEL = "hrt/deepseek-v4.1-flash-1214"


def find_omp() -> list[str]:
    """Return the argv prefix that runs OMP, or raise AdapterError."""
    exe = os.environ.get("HOR_OMP_CLI")
    if exe:
        args = os.environ.get("HOR_OMP_ARGS", "")
        return [exe] + (args.split() if args else [])
    found = shutil.which("omp")
    if found:
        return [found]
    if sys.platform == "win32":
        bun = Path(os.environ.get("HOR_BUN", r"C:\Users\Public\.bun\bin\bun.exe"))
        cli = Path(os.environ.get("HOR_OMP_ENTRY", r"D:\omp\node_modules\@oh-my-pi\pi-coding-agent\dist\cli.js"))
        if bun.is_file() and cli.is_file():
            return [str(bun), str(cli)]
    raise AdapterError("OMP tidak ditemukan: set HOR_OMP_CLI (dan HOR_OMP_ARGS bila perlu)")


def parse_stream(raw: str) -> tuple[bool, str | None, str]:
    """Extract (agent_end, final_stop_reason, answer) from an OMP JSON stream."""
    agent_end = False
    stop: str | None = None
    texts: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = msg.get("type")
        if t == "agent_end":
            agent_end = True
        elif t == "message_end":
            m = msg.get("message") or {}
            if m.get("role") == "assistant":
                stop = m.get("stopReason")
                for block in (m.get("content") or []):
                    if isinstance(block, dict) and block.get("type") == "text":
                        texts.append(str(block.get("text", "")))
    return agent_end, stop, "\n".join(texts).strip()


class LiveWorker:
    """A running child: pipe capture persisted to disk, plus a real wait()."""

    def __init__(self, proc: subprocess.Popen, stdout_path: str, stderr_path: str,
                 run_id: str, created_ms: int, kind: WorkerKind):
        self.proc = proc
        self.run_id = run_id
        self.created_ms = created_ms
        self.kind = kind
        self.stdout_path = stdout_path
        self.stderr_path = stderr_path
        self._chunks: list[bytes] = []
        self._t_out = threading.Thread(target=self._drain, args=(proc.stdout, self._chunks), daemon=True)
        self._err_chunks: list[bytes] = []
        self._t_err = threading.Thread(target=self._drain, args=(proc.stderr, self._err_chunks), daemon=True)
        self._t_out.start()
        self._t_err.start()

    @staticmethod
    def _drain(stream, sink: list[bytes]) -> None:
        if stream is None:
            return
        for chunk in iter(lambda: stream.read(4096), b""):
            sink.append(chunk)

    @property
    def pid(self) -> int:
        return self.proc.pid

    def wait(self, timeout_s: int) -> tuple[int | None, bool]:
        """Return (exit_code, timed_out). Kills on timeout."""
        try:
            code = self.proc.wait(timeout=timeout_s)
            self._t_out.join(10)
            self._t_err.join(10)
            return code, False
        except subprocess.TimeoutExpired:
            self.cancel()
            return self.proc.wait(timeout=30), True

    def cancel(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def persist(self) -> tuple[str, str]:
        """Write the captured bytes to disk (raw output preserved)."""
        out = b"".join(self._chunks)
        err = b"".join(self._err_chunks)
        Path(self.stdout_path).write_bytes(out)
        Path(self.stderr_path).write_bytes(err)
        return out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


class OmpAdapter:
    kind = WorkerKind.OMP

    def __init__(self, argv: list[str] | None = None):
        self.argv = argv or find_omp()

    def spawn(self, req: WorkerRequest) -> LiveWorker:
        model = req.provider_model or DEFAULT_MODEL
        if "/" not in model:
            raise AdapterError(f"model '{model}' tanpa prefix provider: fallback tidak diizinkan")
        run_id = str(uuid.uuid4())
        out_dir = Path(req.workspace) / ".hor_runs" / run_id
        out_dir.mkdir(parents=True, exist_ok=True)
        cmd = [*self.argv, "-p", req.instruction, "--mode", "json",
               "--cwd", req.workspace, "--model", model]
        if req.attempt > 1:
            cmd += ["--no-session"]
        env = dict(os.environ, **(req.env or {}))
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, env=env, cwd=req.workspace)
        return LiveWorker(proc, str(out_dir / "omp.stdout.jsonl"), str(out_dir / "omp.stderr.txt"),
                          run_id, process_identity(proc.pid), self.kind)

    def parse(self, live: LiveWorker, exit_code: int | None, timed_out: bool = False,
              cancelled: bool = False, req: WorkerRequest | None = None) -> WorkerResult:
        raw, err = live.persist()
        agent_end, stop, answer = parse_stream(raw)
        policy = req.retry_policy if req else RetryPolicy.NEVER
        outcome = classify(exit_code, agent_end, stop, answer=answer, timed_out=timed_out,
                           cancelled=cancelled, retry_policy=policy)
        return WorkerResult(run_id=live.run_id, ok=outcome is Outcome.SUCCESS,
                            outcome=outcome, exit_code=exit_code, agent_end=agent_end,
                            final_stop_reason=stop, answer=answer, worker_pid=live.pid,
                            worker_created_epoch_ms=live.created_ms,
                            errors=(() if outcome is Outcome.SUCCESS
                                    else (err[:300] or outcome.value,)))
