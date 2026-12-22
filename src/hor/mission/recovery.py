"""Recovery engine (WP-07).

Recovers a mission from persisted state after an interruption. It never decides
from lease age or from a bare PID: it reconstructs what is actually known about
each in-flight run and classifies it.

The ten crash windows and how each is recognised (evidence -> verdict):

1. after claim, before dispatch marker      -> no marker            -> REARM_SAFE
2. after dispatch marker, before spawn      -> marker, no identity  -> BLOCKED (worker may exist)
3. after spawn, before identity recorded    -> marker, no identity  -> BLOCKED (same as 2)
4. worker still running                    -> identity + alive     -> OWNER_DECIDES
5. worker exited, result not persisted      -> identity + dead      -> FACTS_UNKNOWN
6. result persisted, before verification    -> run EXITED           -> CONTINUE (verification pending)
7. after verification, before next claim    -> task VERIFIED        -> CONTINUE
8. after last task VERIFIED, pre-reconcile  -> mission RUNNING       -> RECONCILE
9. after reconcile, before report          -> mission COMPLETED     -> REPORT_ONLY
10. after report, before receipt updated    -> receipt pending      -> DELIVER_ONLY

Unknown outcome is BLOCKED, never a blind retry: repeating a worker that may
have produced side effects is worse than stopping.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum

from .states import MissionState, TaskState

# Verdicts
REARM_SAFE = "REARM_SAFE"          # nothing was spawned: safe to return the task to the queue
BLOCKED = "BLOCKED"                # a worker may exist: never retry automatically
OWNER_DECIDES = "OWNER_DECIDES"    # worker is alive: pause/stop policy applies
FACTS_UNKNOWN = "FACTS_UNKNOWN"    # worker is gone but its result was never persisted
RESOLVED_BY_OWNER = "RESOLVED_BY_OWNER"  # owner sudah mengadjudikasi run ini: bukan in-flight
CONTINUE = "CONTINUE"              # state is consistent: just keep running
RECONCILE = "RECONCILE"            # all tasks settled: reconcile the mission
REPORT_ONLY = "REPORT_ONLY"        # mission final: rebuild the report if missing
DELIVER_ONLY = "DELIVER_ONLY"      # report exists: finish the receipt


@dataclass
class RunVerdict:
    run_id: str
    task_id: str
    verdict: str
    reason: str
    worker_pid: int | None = None
    worker_alive: bool | None = None
    pid_reused: bool | None = None


@dataclass
class RecoveryPlan:
    mission_id: str
    mission_status: str
    verdicts: list[RunVerdict] = field(default_factory=list)
    next_action: str = CONTINUE
    notes: list[str] = field(default_factory=list)

    def blocked(self) -> list[RunVerdict]:
        return [v for v in self.verdicts if v.verdict in (BLOCKED, FACTS_UNKNOWN)]


class IdentityState(str, Enum):
    """Hasil pemeriksaan identitas proses, empat keadaan yang tidak boleh dicampur."""

    DEAD_CONFIRMED = "DEAD_CONFIRMED"   # proses terbukti tidak ada
    ALIVE = "ALIVE"                     # proses ada dengan creation time yang cocok
    PID_REUSED = "PID_REUSED"           # PID ada tetapi milik proses LAIN
    IDENTITY_UNKNOWN = "IDENTITY_UNKNOWN"  # tidak dapat dibaca (akses ditolak, dll)


def _pid_state(pid: int | None, created_epoch_ms: int | None) -> tuple[bool, bool]:
    """Return (alive, reused) untuk kompatibilitas pemanggil lama.

    Dibangun di atas :func:`pid_identity`; hanya untuk kode lama.
    Kode baru WAJIB memakai pid_identity agar IDENTITY_UNKNOWN tidak bisa
    tertukar dengan DEAD_CONFIRMED.
    """
    st = pid_identity(pid, created_epoch_ms)
    return st in (IdentityState.ALIVE, IdentityState.IDENTITY_UNKNOWN), \
        st is IdentityState.PID_REUSED


def pid_identity(pid: int | None, created_epoch_ms: int | None) -> IdentityState:
    """Klasifikasi identitas proses secara konservatif.

    Aturan keras: kegagalan MEMBACA identitas bukan bukti proses MATI.
    Hanya ProcessGone (proses terbukti tidak ada) yang menghasilkan DEAD_CONFIRMED.
    """
    if not pid:
        # Tidak ada identitas tercatat: tidak dapat diklaim mati.
        return IdentityState.IDENTITY_UNKNOWN
    from hor.adapters.base import AdapterError, ProcessGone, process_identity
    try:
        actual = process_identity(int(pid))
    except ProcessGone:
        return IdentityState.DEAD_CONFIRMED
    except AdapterError:
        return IdentityState.IDENTITY_UNKNOWN     # akses ditolak / powershell gagal
    except Exception:  # noqa: BLE001
        return IdentityState.IDENTITY_UNKNOWN
    if created_epoch_ms is None:
        # PID ada tetapi creation time tidak tercatat: tidak dapat memastikan milik siapa.
        return IdentityState.IDENTITY_UNKNOWN
    if abs(actual - created_epoch_ms) <= 2000:    # toleransi beda API
        return IdentityState.ALIVE
    return IdentityState.PID_REUSED


def plan_recovery(con: sqlite3.Connection, mission_id: str,
                  pid_state=_pid_state) -> RecoveryPlan:
    """Classify every in-flight run of a mission. Read-only."""
    m = con.execute("SELECT * FROM missions WHERE mission_id=?", (mission_id,)).fetchone()
    if m is None:
        raise ValueError(f"mission tidak ada: {mission_id}")
    plan = RecoveryPlan(mission_id=mission_id, mission_status=m["status"])

    runs = con.execute(
        "SELECT run_id, task_id, status, worker_pid, worker_created_epoch_ms, "
        "dispatch_attempted_at, exit_code, outcome, owner_decision, owner_resolved_at "
        "FROM runs WHERE mission_id=? "
        "ORDER BY started_at", (mission_id,)).fetchall()
    for r in runs:
        if r["status"] not in ("ACTIVE", "RUNNING", "DISPATCHED", "WAITING"):
            continue
        if r["owner_decision"] is not None:
            # Owner sudah mengadjudikasi run ini (cancel/accept-partial/rearm).
            # Bukan lagi pekerjaan in-flight: recovery tidak boleh BLOCKED karenanya.
            plan.verdicts.append(RunVerdict(
                r["run_id"], r["task_id"], RESOLVED_BY_OWNER,
                f"owner sudah memutuskan: {r['owner_decision']} pada {r['owner_resolved_at']}",
                worker_pid=r["worker_pid"], worker_alive=False))
            continue
        if r["dispatch_attempted_at"] is None:
            plan.verdicts.append(RunVerdict(r["run_id"], r["task_id"], REARM_SAFE,
                                           "claim tercatat tanpa dispatch marker: belum ada worker"))
            continue
        alive, reused = pid_state(r["worker_pid"], r["worker_created_epoch_ms"])
        if r["worker_pid"] is None:
            plan.verdicts.append(RunVerdict(r["run_id"], r["task_id"], BLOCKED,
                                           "dispatch marker ada tanpa identitas worker: worker mungkin ada",
                                           worker_pid=None, worker_alive=None))
        elif reused:
            plan.verdicts.append(RunVerdict(r["run_id"], r["task_id"], FACTS_UNKNOWN,
                                           "PID sudah dipakai proses lain: worker lama hilang tanpa hasil",
                                           worker_pid=r["worker_pid"], worker_alive=False, pid_reused=True))
        elif alive:
            plan.verdicts.append(RunVerdict(r["run_id"], r["task_id"], OWNER_DECIDES,
                                           "worker masih hidup: identitas terkonfirmasi",
                                           worker_pid=r["worker_pid"], worker_alive=True))
        else:
            plan.verdicts.append(RunVerdict(r["run_id"], r["task_id"], FACTS_UNKNOWN,
                                           "worker sudah mati tetapi fakta eksekusi belum tersimpan",
                                           worker_pid=r["worker_pid"], worker_alive=False))

    # Mission-level next action from settled state.
    tasks = con.execute("SELECT status FROM tasks WHERE mission_id=?", (mission_id,)).fetchall()
    open_tasks = [t["status"] for t in tasks if t["status"] not in
                  ("VERIFIED", "PARTIAL", "BLOCKED", "NOT_APPLICABLE", "CANCELLED")]
    if plan.blocked():
        plan.next_action = BLOCKED
    elif any(v.verdict == OWNER_DECIDES for v in plan.verdicts):
        plan.next_action = OWNER_DECIDES
    elif m["status"] == MissionState.COMPLETED.value:
        receipt = con.execute("SELECT status FROM delivery_receipts WHERE mission_id=?",
                              (mission_id,)).fetchone()
        plan.next_action = DELIVER_ONLY if receipt and receipt["status"] != "delivered" else REPORT_ONLY
    elif not tasks:
        plan.next_action = CONTINUE
    elif open_tasks:
        plan.next_action = CONTINUE
    else:
        plan.next_action = RECONCILE
    return plan


def apply_recovery(store, plan: RecoveryPlan, actor: str = "recovery") -> list[str]:
    """Apply only the safe verdicts. BLOCKED/FACTS_UNKNOWN/OWNER_DECIDES mutate nothing."""
    from .store import StoreError

    actions: list[str] = []
    for v in plan.verdicts:
        if v.verdict == REARM_SAFE:
            # HOR-033: use the dedicated rearm operation, never finish_run - an
            # execution that never happened must not be recorded as one.
            try:
                target = store.rearm_undispatched(v.run_id, actor=actor)
                actions.append(f"{v.task_id}: run {v.run_id[:8]} di-rearm ke {target} "
                               "(belum pernah dispatch, attempt tidak dihitung)")
            except StoreError as e:
                actions.append(f"{v.task_id}: GAGAL rearm run {v.run_id[:8]}: {e}")
        elif v.verdict in (BLOCKED, FACTS_UNKNOWN):
            actions.append(f"{v.task_id}: run {v.run_id[:8]} BLOCKED ({v.reason}) - tidak diulang otomatis")
        elif v.verdict == OWNER_DECIDES:
            actions.append(f"{v.task_id}: run {v.run_id[:8]} worker pid {v.worker_pid} masih hidup - menunggu keputusan owner")
    return actions
