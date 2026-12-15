"""Read-only evidence from successive HA collector generations.

No HA calls, no control, no synthesis of report times. A collector snapshot is
not itself a new room measurement. The caller must independently verify the
collector, Supervisor continuity and Recorder coverage for each window.
"""
from datetime import datetime
import math

SOURCE = "sensor.temperature_and_humidity_sensor_5_temperatura"

def _epoch(x):
    if type(x) in (int, float) and math.isfinite(x):
        return float(x)
    if isinstance(x, str):
        d = datetime.fromisoformat(x.replace("Z", "+00:00"))
        if d.tzinfo is not None:
            return d.timestamp()
    raise ValueError("invalid_timestamp")

def _value(x):
    if isinstance(x, bool):
        raise ValueError("invalid_temperature")
    n = float(x)
    if not math.isfinite(n) or not -40 <= n <= 80:
        raise ValueError("invalid_temperature")
    return n

def snapshot(collector):
    """Extract an unchanged sensor report from one coherent collector object."""
    a = collector["attributes"]
    if (a.get("schema") != 1 or a.get("diagnostic_only") is not True
            or a.get("write_authorized") is not False
            or a.get("intervention_authorized") is not False
            or a.get("status") != "raw_only"):
        raise ValueError("collector_contract")
    cap = _epoch(collector["state"])
    end = _epoch(a["window_end"])
    if end % 300 or not 0 <= cap-end <= 300:
        raise ValueError("collector_generation")
    room = a["context"]["room"]
    if room["entity_id"] != SOURCE or room["unit"] != "°C":
        raise ValueError("room_source")
    report = _epoch(room["last_reported"])
    if report > cap:
        raise ValueError("future_report")
    return dict(capture_id=collector["state"], captured_at=cap,
                source=SOURCE, reported_at=report, value_c=_value(room["state"]))

def windows(snapshots, start, end):
    """Strict candidates only; never qualifies control or comfort by itself.

    Duplicate reports across generations are deduplicated. Conflicting
    observations fail closed; identical temperature with a genuinely distinct
    last_reported timestamp is permitted. Empty windows are explicitly missing.
    """
    start, end = _epoch(start), _epoch(end)
    if end-start != 3600 or start % 300 or len(snapshots)>288:
        raise ValueError("window_contract")
    seen, reports = {}, {}
    for raw in snapshots:
        x = snapshot(raw)
        gen, cap, t, v = (x[k] for k in ("capture_id","captured_at","reported_at","value_c"))
        if gen in seen and seen[gen] != x:
            raise ValueError("generation_conflict")
        seen[gen] = x
        if t in reports and reports[t]["value_c"] != v:
            raise ValueError("report_conflict")
        # A late snapshot cannot retrospectively qualify a window when
        # it was not captured within that window's following collection period.
        if t not in reports or cap < reports[t]["captured_at"]:
            reports[t] = x
    result=[]
    for i in range(12):
        a,b=start+300*i,start+300*(i+1)
        candidates=[x for t,x in reports.items() if a<t<=b and t<=x["captured_at"]<=b+300]
        latest=max(candidates,key=lambda x:x["reported_at"],default=None)
        result.append(dict(start=a,end=b,status="strict_candidate" if latest else "missing_report",
                           report=latest))
    return dict(diagnostic_only=True,write_authorized=False,intervention_authorized=False,
                candidate_windows=sum(x["report"] is not None for x in result),windows=result,
                qualification="requires_independent_supervisor_recorder_and_comfort_checks")
