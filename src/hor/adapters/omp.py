"""OMP adapter (WP-04A).

Uses OMP's supported programmatic interface: ``omp -p <prompt> --mode json
--cwd <dir> --model <provider>/<id>``. The JSON stream is parsed for
``agent_end`` and the last assistant ``stopReason``; the raw stream is written
to disk by Herompea so nothing is lost or invented.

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
# Bounded capture: the pipe is drained to disk, never accumulated in memory.
MAX_CAPTURE_BYTES = 64 * 1024 * 1024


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
    """Extract (agent_end, final_stop_reason, answer) from an OMP JSON stream.

    Only the LAST assistant message is the answer: earlier progress text must
    not turn a final ``[SILENT]`` into a success. Non-object JSON lines are
    ignored, and an ``agent_end`` seen before the last message is not trusted.
    """
    agent_end_at: int | None = None
    stop: str | None = None
    last_text: str | None = None
    last_index = -1
    for index, line in enumerate(raw.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(msg, dict):        # non-object JSON: skip safely
            continue
        t = msg.get("type")
        if t == "agent_end":
            agent_end_at = index
        elif t == "message_end":
            m = msg.get("message")
            if not isinstance(m, dict) or m.get("role") != "assistant":
                continue
            stop = m.get("stopReason")
            blocks = m.get("content")
            texts = [str(b.get("text", "")) for b in (blocks or [])
                     if isinstance(b, dict) and b.get("type") == "text"]
            if texts:
                last_text = "\n".join(texts)
                last_index = index
    answer = (last_text or "").strip()
    # agent_end must come after the final message it closes.
    agent_end = agent_end_at is not None and agent_end_at > last_index
    return agent_end, stop, answer


class LiveWorker:
    """A running child: pipe capture persisted to disk, plus a real wait()."""

    def __init__(self, proc: subprocess.Popen, stdout_path: str, stderr_path: str,
                 run_id: str, created_ms: "int | None", kind: WorkerKind, max_bytes: int = MAX_CAPTURE_BYTES):
        self.proc = proc
        self.run_id = run_id
        self.created_ms = created_ms
        self.kind = kind
        self.stdout_path = stdout_path
        self.stderr_path = stderr_path
        # Written as they arrive: raw output exists while the worker still runs,
        # and a crash keeps whatever was captured (HOR-023).
        self._out = open(stdout_path, "ab", buffering=0)
        self._err = open(stderr_path, "ab", buffering=0)
        self.capture = {"bytes": 0, "truncated": False, "errors": []}
        self._lock = threading.Lock()
        self._t_out = threading.Thread(target=self._drain, args=(proc.stdout, self._out), daemon=True)
        self._t_err = threading.Thread(target=self._drain, args=(proc.stderr, self._err), daemon=True)
        self._t_out.start()
        self._t_err.start()

    def _drain(self, stream, sink) -> None:
        """Copy a pipe to disk with a size cap. Never buffers the whole output."""
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    break
                with self._lock:
                    if self.capture["bytes"] >= MAX_CAPTURE_BYTES:
                        self.capture["truncated"] = True
                        continue
                    allowed = chunk[:MAX_CAPTURE_BYTES - self.capture["bytes"]]
                    sink.write(allowed)
                    self.capture["bytes"] += len(allowed)
                    if len(allowed) < len(chunk):
                        self.capture["truncated"] = True
        except (OSError, ValueError) as e:
            with self._lock:
                self.capture["errors"].append(str(e)[:200])

    @property
    def pid(self) -> int:
        return self.proc.pid

    def poll(self, seconds: float) -> tuple[int | None, bool]:
        """Wait up to ``seconds`` WITHOUT cancelling. Returns (code, finished)."""
        if seconds <= 0:
            code = self.proc.poll()
            return code, code is not None
        try:
            return self.proc.wait(timeout=seconds), True
        except subprocess.TimeoutExpired:
            return None, False

    def wait(self, timeout_s: int) -> tuple[int | None, bool]:
        """Return (exit_code, timed_out). The worker is always reaped."""
        try:
            code = self.proc.wait(timeout=timeout_s)
            self._t_out.join(10)
            self._t_err.join(10)
            return code, False
        except subprocess.TimeoutExpired:
            self.cancel()
            try:
                return self.proc.wait(timeout=30), True
            except subprocess.TimeoutExpired:
                return None, True        # never hang: caller sees "no exit code"

    def cancel(self) -> None:
        """Terminate, then kill if needed. Never leaves an unmanaged worker."""
        if self.proc.poll() is not None:
            return
        try:
            self.proc.terminate()
            self.proc.wait(timeout=10)
            return
        except subprocess.TimeoutExpired:
            pass
        except OSError:
            pass
        try:
            self.proc.kill()
            self.proc.wait(timeout=10)
        except (subprocess.TimeoutExpired, OSError):
            pass                     # reported by the caller via exit_code=None

    def close_streams(self) -> None:
        self._t_out.join(30)
        self._t_err.join(30)
        for f in (self._out, self._err):
            try:
                f.close()
            except OSError:
                pass

    def capture_status(self) -> dict:
        """What was captured: complete, truncated, or failed."""
        with self._lock:
            status = dict(self.capture)
        status["complete"] = not status["truncated"] and not status["errors"]
        return status

    def persist(self) -> tuple[str, str]:
        """Return the raw output already on disk (no rewrite, bounded memory)."""
        self.close_streams()
        out = Path(self.stdout_path).read_text(encoding="utf-8", errors="replace")
        err = Path(self.stderr_path).read_text(encoding="utf-8", errors="replace")
        return out, err


class OmpAdapter:
    kind = WorkerKind.OMP

    def __init__(self, argv: list[str] | None = None):
        self.argv = argv or find_omp()

    def spawn(self, req: WorkerRequest) -> LiveWorker:
        model = req.provider_model or DEFAULT_MODEL
        if "/" not in model:
            raise AdapterError(f"model '{model}' tanpa prefix provider: fallback tidak diizinkan")
        # HOR-022: one canonical run id, owned by the persistent store.
        run_id = req.run_id or str(uuid.uuid4())
        out_dir = Path(req.workspace) / ".hor_runs" / run_id
        out_dir.mkdir(parents=True, exist_ok=True)
        cmd = [*self.argv, "-p", req.instruction, "--mode", "json",
               "--cwd", req.workspace, "--model", model]
        if req.attempt > 1:
            cmd += ["--no-session"]
        env = dict(os.environ, **(req.env or {}))
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, env=env, cwd=req.workspace)
        # A fast process can already be gone: an unreadable creation time means
        # "identity not available", not a failed spawn. The exit code and the
        # capture decide the outcome; a missing identity is never assumed alive.
        try:
            created = process_identity(proc.pid)
        except AdapterError:
            created = None
        return LiveWorker(proc, str(out_dir / "omp.stdout.jsonl"), str(out_dir / "omp.stderr.txt"),
                          run_id, created, self.kind)

    def parse(self, live: LiveWorker, exit_code: int | None, timed_out: bool = False,
              cancelled: bool = False, req: WorkerRequest | None = None) -> WorkerResult:
        raw, err = live.persist()
        agent_end, stop, answer = parse_stream(raw)
        policy = req.retry_policy if req else RetryPolicy.NEVER
        outcome = classify(exit_code, agent_end, stop, answer=answer, timed_out=timed_out,
                           cancelled=cancelled, retry_policy=policy)
        # HOR-031: an incomplete capture is never a success, even when the
        # parser found agent_end - the stream we read may be missing the end.
        capture = live.capture_status()
        if outcome is Outcome.SUCCESS and not capture["complete"]:
            outcome = Outcome.OUTCOME_UNKNOWN
            err = (err or "") + f"\ncapture tidak lengkap: truncated={capture['truncated']} " \
                               f"errors={capture['errors']}"
        return WorkerResult(run_id=live.run_id, ok=outcome is Outcome.SUCCESS,
                            outcome=outcome, exit_code=exit_code, agent_end=agent_end,
                            final_stop_reason=stop, answer=answer, worker_pid=live.pid,
                            worker_created_epoch_ms=live.created_ms,
                            errors=(() if outcome is Outcome.SUCCESS
                                    else (err[:300] or outcome.value,)))
