"""REA adapter (WP-04A).

Speaks the MCP stdio transport directly: spawn ``node rea.mjs mcp``, send
``initialize``, ``notifications/initialized``, then ``tools/list`` or
``tools/call``, and shut down cleanly by closing stdin (the server exits 0).

Only authorized local artifacts are ever passed to it.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

from hor.mission.worker import Outcome, RetryPolicy, WorkerKind, WorkerRequest, WorkerResult, classify
from hor.adapters.base import AdapterError, WorkerHandle, process_identity, read_text

PROTOCOL_VERSION = "2024-11-05"


def find_rea() -> tuple[str, str]:
    """Return (node_exe, rea_mjs) from environment or the local installation."""
    rea_dir = os.environ.get("HOR_REA_DIR")
    node = os.environ.get("HOR_REA_NODE")
    entry = os.environ.get("HOR_REA_ENTRY")
    if node and entry:
        return node, entry
    if not rea_dir:
        # Standard local installation (per-user), so no env var is required.
        for candidate in (Path(os.environ.get("LOCALAPPDATA", "")) / "rea", Path.home() / "rea"):
            if candidate.is_dir() and list(candidate.glob("cli/node_modules/rea-agents/scripts/rea.mjs")):
                rea_dir = str(candidate)
                break
    if rea_dir:
        base = Path(rea_dir)
        nodes = sorted(base.glob("node*/node-*/node.exe"))
        entries = sorted(base.glob("cli/node_modules/rea-agents/scripts/rea.mjs"))
        if nodes and entries:
            return str(nodes[0]), str(entries[0])
    raise AdapterError("REA tidak ditemukan: set HOR_REA_NODE dan HOR_REA_ENTRY (atau HOR_REA_DIR)")


class ReaAdapter:
    kind = WorkerKind.REA

    def __init__(self, node: str | None = None, entry: str | None = None, timeout_s: int = 120):
        n, e = find_rea()
        self.node = node or n
        self.entry = entry or e
        self.timeout_s = timeout_s

    # ------------------------------------------------------------- transport
    def _rpc(self, proc: subprocess.Popen, payload: dict, want_id: int,
             timeout: float) -> dict:
        proc.stdin.write(json.dumps(payload) + "\n")
        proc.stdin.flush()
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == want_id:
                return msg
        raise AdapterError(f"tidak ada respons untuk id={want_id}")

    def call_tool(self, tool: str, arguments: dict, timeout: float | None = None) -> dict:
        """Run one MCP tool call in a fresh stdio session and return its result."""
        timeout = timeout or self.timeout_s
        env = dict(os.environ)
        proc = subprocess.Popen([self.node, self.entry, "mcp"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, bufsize=1, env=env,
                                cwd=str(Path(self.entry).parents[3]))
        try:
            self._rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                             "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                        "clientInfo": {"name": "hor", "version": "0.2"}}}, 1, timeout)
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            proc.stdin.flush()
            res = self._rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                   "params": {"name": tool, "arguments": arguments}}, 2, timeout)
            if "error" in res:
                raise AdapterError(f"MCP error: {res['error']}")
            return res.get("result", {})
        finally:
            try:
                proc.stdin.close()          # clean shutdown: server exits 0
            except Exception:  # noqa: BLE001
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()

    # ------------------------------------------------------------- adapter
    def spawn(self, req: WorkerRequest) -> WorkerHandle:
        run_id = str(uuid.uuid4())
        out_dir = Path(req.workspace) / ".hor_runs" / run_id
        out_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = str(out_dir / "rea.result.json")
        stderr_path = str(out_dir / "rea.stderr.txt")
        proc = subprocess.Popen([self.node, self.entry, "mcp"], stdin=subprocess.PIPE,
                                stdout=open(stdout_path, "wb"), stderr=open(stderr_path, "wb"),
                                cwd=str(Path(self.entry).parents[3]))
        return WorkerHandle(run_id=run_id, pid=proc.pid,
                            created_epoch_ms=process_identity(proc.pid),
                            stdout_path=stdout_path, stderr_path=stderr_path, kind=self.kind)

    def parse(self, handle: WorkerHandle, exit_code: int | None,
              timed_out: bool = False, cancelled: bool = False,
              req: WorkerRequest | None = None) -> WorkerResult:
        raw = read_text(handle.stdout_path)
        agent_end, stop, answer = False, None, raw.strip()
        outcome = classify(exit_code, agent_end, stop, answer=answer, timed_out=timed_out,
                           cancelled=cancelled,
                           retry_policy=req.retry_policy if req else RetryPolicy.NEVER)
        return WorkerResult(run_id=handle.run_id, ok=outcome is Outcome.SUCCESS,
                            outcome=outcome, exit_code=exit_code, answer=answer,
                            worker_pid=handle.pid,
                            worker_created_epoch_ms=handle.created_epoch_ms)
