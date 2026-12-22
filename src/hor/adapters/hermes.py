"""Hermes adapter (WP-04A).

Uses only Hermes's supported non-interactive interface: ``hermes -z <prompt>``
(one-shot, prints only the answer). It does not simulate autonomous execution
through conversational prompts.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

from hor.mission.worker import Outcome, RetryPolicy, WorkerKind, WorkerRequest, WorkerResult, classify
from hor.adapters.base import AdapterError, WorkerHandle, process_identity, read_text


def find_hermes() -> list[str]:
    exe = os.environ.get("HOR_HERMES_CLI")
    if exe:
        # A launcher may be a full command line ("<python>" "<script>"): split it
        # into argv, otherwise Windows tries to run the whole string as one file.
        import shlex
        parts = shlex.split(exe, posix=False)
        parts = [p[1:-1] if len(p) > 1 and p[0] == p[-1] == '"' else p for p in parts]
        return parts or [exe]
    found = shutil.which("hermes")
    if found:
        return [found]
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        candidate = Path(local) / "hermes" / "bin" / "hermes.exe" if local else None
        if candidate is not None and candidate.is_file():
            return [str(candidate)]
    raise AdapterError("hermes tidak ditemukan: set HOR_HERMES_CLI")


class HermesAdapter:
    kind = WorkerKind.HERMES

    def __init__(self, argv: list[str] | None = None, extra_args: list[str] | None = None):
        self.argv = argv or find_hermes()
        # Provider/model are chosen explicitly; no silent fallback.
        self.extra_args = extra_args or []

    def spawn(self, req: WorkerRequest) -> WorkerHandle:
        if req.provider_model and "/" not in req.provider_model:
            raise AdapterError(f"model '{req.provider_model}' tanpa prefix provider")
        run_id = str(uuid.uuid4())
        out_dir = Path(req.workspace) / ".hor_runs" / run_id
        out_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = str(out_dir / "hermes.stdout.txt")
        stderr_path = str(out_dir / "hermes.stderr.txt")
        cmd = [*self.argv, "-z", req.instruction, *self.extra_args]
        if req.provider_model:
            provider, _, model = req.provider_model.partition("/")
            cmd += ["-m", model, "--provider", provider]
        env = dict(os.environ, **(req.env or {}))
        with open(stdout_path, "wb") as so, open(stderr_path, "wb") as se:
            proc = subprocess.Popen(cmd, stdout=so, stderr=se, stdin=subprocess.DEVNULL,
                                    env=env, cwd=req.workspace, shell=False)
        return WorkerHandle(run_id=run_id, pid=proc.pid,
                            created_epoch_ms=process_identity(proc.pid),
                            stdout_path=stdout_path, stderr_path=stderr_path, kind=self.kind)

    def parse(self, handle: WorkerHandle, exit_code: int | None,
              timed_out: bool = False, cancelled: bool = False,
              req: WorkerRequest | None = None) -> WorkerResult:
        answer = read_text(handle.stdout_path).strip()
        policy = req.retry_policy if req else RetryPolicy.NEVER
        # hermes -z has no agent_end event; a clean exit with a real answer is success.
        agent_end = exit_code == 0
        stop = "stop" if exit_code == 0 else None
        outcome = classify(exit_code, agent_end, stop, answer=answer,
                           timed_out=timed_out, cancelled=cancelled, retry_policy=policy)
        return WorkerResult(run_id=handle.run_id, ok=outcome is Outcome.SUCCESS,
                            outcome=outcome, exit_code=exit_code, agent_end=agent_end,
                            final_stop_reason=stop, answer=answer,
                            worker_pid=handle.pid,
                            worker_created_epoch_ms=handle.created_epoch_ms,
                            errors=(() if outcome is Outcome.SUCCESS
                                    else (read_text(handle.stderr_path)[:300] or outcome.value,)))
