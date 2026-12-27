# Mission Runner: Pseudocode (Herompea v0.2)

Bounded external mission runner. Sequential continuation, no cron dependency.
This is a **design document**, not executable code.

```
# ------------------------------------------------------------------ entry
def run_mission(mission_id, deadline_s=1500, max_tasks=5):
    store = open_store(WAL)                       # SQLite, FK on
    m = store.mission(mission_id)
    assert m.status in (RUNNING, PAUSED)          # never start a terminal mission
    if m.status == PAUSED: return "MISSION PAUSED"

    recover_on_start(store, m)                    # apply recovery matrix

    t_start = monotonic()
    processed = 0

    while processed < max_tasks and monotonic() - t_start < deadline_s:

        # ---- 0. owner control is checked at every boundary -------------
        m = store.reload(mission_id)
        if m.status == PAUSED:  return "MISSION PAUSED"
        if m.status == STOPPED: return "MISSION STOPPED"

        # ---- 1. reconcile terminal missions ---------------------------
        tasks = store.tasks(mission_id)
        if all_terminal(tasks):
            return finalize(store, m, tasks)

        # ---- 2. dependency-aware selection ----------------------------
        sel = select_next(views(tasks))            # VERIFIED deps only
        if sel.chosen is None:
            if detect_cycle(tasks): store.mission_to(m, BLOCKED, "dependency cycle")
            return "NO READY TASK: " + sel.reason

        t = sel.chosen

        # ---- 3. atomic claim + lease + fencing ------------------------
        with store.immediate_transaction():        # BEGIN IMMEDIATE
            if store.live_lease(t.task_id): return "LEASED"
            token = store.next_fencing_token(t.task_id)   # from fencing_counters
            run_id = uuid4()
            store.insert_run(run_id, t.task_id, attempt=t.attempts+1,
                             fencing_token=token, status=DISPATCHED,
                             dispatch_attempted_at=None)   # HOR-008 marker
            store.insert_lease(t.task_id, run_id,
                               owner_pid=os.getpid(),
                               owner_created_epoch_ms=proc_self_created(),
                               fencing_token=token, expires=now+LEASE)
            store.task_to(t, CLAIMED, actor="runner")
            store.task_attempts_inc(t)                      # counts toward the bound

        # ---- 4. dispatch the worker (marker written BEFORE spawn) -----
        req = WorkerRequest(task_id=t.task_id, instruction=t.instruction,
                            workspace=m.workspace, kind=choose_adapter(t),
                            provider_model=DEFAULT_MODEL, timeout_s=400,
                            attempt=t.attempts, retry_policy=t.retry_policy)
        with store.immediate_transaction():
            guard(store.lease_token(t.task_id) == token)    # fencing, current token
            store.mark_dispatch_attempted(run_id, token)    # HOR-008
        proc = adapter_spawn(req)                  # real process

        # ---- 5. record REAL identity, else never RUNNING --------------
        try:
            pid, created = proc.pid, proc.create_time_ms()
            with store.immediate_transaction():
                guard(store.lease_token(t.task_id) == token)   # fencing
                store.run_identity(run_id, pid, created)
                guard_task_running(WorkerIdentity(pid, created, run_id))  # HOR-001
                store.task_to(t, DISPATCHED, actor="runner")
                store.task_to(t, RUNNING, actor="runner")       # only now
        except Exception:
            proc.kill()                                        # does not undo side effects
            store.task_to(t, BLOCKED, "outcome dispatch tidak diketahui")
            continue

        # ---- 6. wait for actual completion --------------------------
        exit_code, timed_out = proc.wait(timeout=req.timeout_s)
        result = adapter_parse(proc)               # agent_end, stopReason
        outcome = classify(exit_code, result.agent_end,
                           result.final_stop_reason, answer=result.answer,
                           timed_out=timed_out, cancelled=owner_stopped(),
                           retry_policy=t.retry_policy)   # HOR-002 / HOR-003

        with store.immediate_transaction():
            guard(store.lease_token(t.task_id) == token)
            store.run_finish(run_id, exit_code, result, outcome)
            store.release_lease(t.task_id)

            # ---- 7. outcome handling --------------------------------
            if outcome is SUCCESS:
                store.task_to(t, VERIFYING, actor="runner")
            elif may_retry(outcome, t.retry_policy) and t.attempts < t.max_attempts:
                store.task_to(t, READY, "gagal, retry diizinkan kontrak idempoten")
                continue
            else:                                  # UNKNOWN / TIMEOUT / CANCELLED
                store.task_to(t, BLOCKED, "outcome tidak diketahui: tidak diulang")
                continue

        # ---- 8. verification: machine, then semantic ----------------
        v = machine_verify(t, result)                # artifact exists + sha256 match
        s = semantic_verify(t, result, v)            # independent check
        with store.immediate_transaction():
            if v.ok and s.ok:
                store.add_evidence(t, run_id, "artifact", v.path, v.sha256, source=req.kind)
                store.task_to(t, VERIFIED, actor="verifier")
            elif v.path is None:
                store.task_to(t, PARTIAL, "tidak ada artefak")
            else:
                store.task_to(t, FAILED, "verifikasi gagal")
        processed += 1

    return "BOUND REACHED"                          # deadline or max_tasks


# --------------------------------------------------------------- finalize
def finalize(store, m, tasks):
    with store.immediate_transaction():
        store.mission_to(m, RECONCILING, actor="runner")
        ok, pending = mission_may_complete({t.task_id: t.status for t in required(tasks)})
        store.mission_reconciled(m, ok)
        if not ok: store.mission_to(m, FAILED, f"requirement belum beres: {pending}")
        else:      store.mission_to(m, COMPLETED, "semua requirement terverifikasi")
    report = write_report(store, m)                 # never invented numbers
    deliver_once(store, m, "final_report", key=f"{m.mission_id}:final",
                 payload=report)                    # idempotent receipt
    return "MISSION COMPLETED"


# ------------------------------------------------------------ deliver once
def deliver_once(store, m, kind, key, payload):
    with store.immediate_transaction():
        if store.receipt_exists(m.mission_id, kind, key):
            return "already delivered"             # idempotent
        store.receipt_insert(m.mission_id, kind, key, status="pending")
    try:
        send(payload)
        store.receipt_mark(m.mission_id, kind, key, "delivered")
    except Exception as e:
        store.receipt_mark(m.mission_id, kind, key, "failed", str(e))
```

## Notes tying pseudocode to invariants

| Step | Invariant enforced |
|---|---|
| 5 | Gateway PID is never used: identity comes from the spawned process |
| 4-5 | A claim is not RUNNING without dispatch evidence (DISPATCHED state) |
| 4 | An empty PID after a dispatch attempt means UNKNOWN, not "never ran" |
| 6-7 | `RunResult.ok` permits VERIFYING, never VERIFIED |
| 7 | Unknown outcome -> BLOCKED; retry needs an idempotency contract |
| 2 | Next task only when dependencies are VERIFIED |
| finalize | Mission cannot COMPLETE before reconciliation |
| deliver_once | Idempotent delivery via unique receipt key |
| every boundary | Pause/stop respected without killing in-flight work |
