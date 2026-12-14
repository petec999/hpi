# Appended to the pinned runtime by build_native_frame_trial.py.
# No controller or GPIO writes. All new activity is confined to the observer.
_NFW_TRIAL_ID = "v01-a7af93fb-20261214"
_NFW_DIR = "/var/lib/haierpi-native-research"


def _nfw_start(runtime):
    """Called once from the ordinary Adaptive tick, never from serial ingress."""
    if getattr(runtime, "_nfw_attempted", False):
        return
    runtime._nfw_attempted = True
    try:
        runtime._nfw_producer_lock = threading.Lock()
        runtime._nfw_watch = _NFW_FrameWatch(
            _NFW_DIR, trial_id=_NFW_TRIAL_ID, max_duration_s=21600)
        runtime._nfw_watch.start()
    except Exception as exc:
        runtime._nfw_error = type(exc).__name__


def _nfw_offer(runtime):
    """Copy the existing cache after Runtime.note releases frames_lock."""
    watch = getattr(runtime, "_nfw_watch", None)
    if watch is None or watch.state != "running" or watch.stop.is_set():
        return
    now = time.monotonic()
    if watch.last_offer is not None and 0 <= now-watch.last_offer < 1:
        return
    lock = getattr(runtime, "_nfw_producer_lock", None)
    if lock is None or not lock.acquire(blocking=False):
        watch.adapter_skipped += 1
        return
    try:
        if not runtime.frames_lock.acquire(blocking=False):
            watch.adapter_skipped += 1
            return
        try:
            # The cache contains immutable tuples; do not hold its lock while
            # formatting, reading context, or submitting the sample.
            frames = dict(runtime.frames)
        finally:
            runtime.frames_lock.release()
        banks = {k: v[1] for k, v in frames.items()}
        stamps = {k: v[0] for k, v in frames.items()}
        context = {"owner": getattr(runtime, "control", None)}
        # Best-effort cached context only. No fresh GPIO or device transaction.
        # GPIO FLimit remains an independent HA history channel if absent here.
        for key, raw in (("outside_c", "outtemp"), ("inside_c", "intemp"),
                         ("heat_demand", "heatdemand"),
                         ("cool_demand", "cooldemand")):
            context[key] = runtime.raw(raw)
        watch.offer(banks, stamps, context, mono=time.monotonic(), wall=time.time())
    except Exception:
        watch.adapter_errors += 1
    finally:
        lock.release()


def _nfw_summary(runtime):
    try:
        w = getattr(runtime, "_nfw_watch", None)
        if w is None:
            return {"state": "not_started",
                    "error": getattr(runtime, "_nfw_error", None),
                    "diagnostic_only": True, "write_authorized": False}
        return dict(w.summary(), diagnostic_only=True, write_authorized=False)
    except Exception:
        return {"state": "summary_unavailable",
                "diagnostic_only": True, "write_authorized": False}
