"""Read-only native modulation observer, v0.2.

Input: the session-scoped, digest-validated result of provenance_export.consume_views.
No actuator, control, configuration or HA interfaces. No change to existing guard.
"""
import argparse
import json
from math import isfinite
from statistics import median

MAX_ROWS = 2880
MAX_GAP_S = 65
CLOCK_TOL_S = 5
SETTLE_S = 900
LOW_HZ = 25.0
HIGH_HZ = 35.0
STABLE_S = 300
MAX_TRACK_S = 600
OPTIONAL = frozenset(("indoor_unconfirmed", "meter_unconfirmed", "refrigerant_unavailable"))
PRESETS = ("quiet", "eco", "turbo")


def num(x):
    return type(x) in (float, int) and isfinite(x)


def context(r):
    return (r["owner"], r["preset"], r["flimit"], r["target"])


def active(r):
    """Technical evidence only: optional issues do not qualify an intervention."""
    if not isinstance(r, dict):
        return False
    issues = r.get("issues")
    return (r.get("valid") is True
            and r.get("phase") == "co_run"
            and r.get("owner") in ("auto", "shadow", "manual", "legacy")
            and r.get("preset") in PRESETS and type(r.get("flimit")) is bool
            and r.get("a4a") is False
            and isinstance(issues, list)
            and all(isinstance(x, str) and x in OPTIONAL for x in issues)
            and all(num(r.get(k)) for k in ("at", "mono", "target", "two", "twi", "fact", "fset", "tao"))
            and 6 <= r["target"] <= 65 and -10 <= r["two"] <= 80 and -10 <= r["twi"] <= 80
            and -40 <= r["tao"] <= 45
            and 0 < min(r["fact"], r["fset"]) <= max(r["fact"], r["fset"]) <= 180)


def continuous(a, b):
    dt = b["mono"] - a["mono"]
    return 0 < dt <= MAX_GAP_S and abs(b["at"] - a["at"] - dt) <= CLOCK_TOL_S


def band(r):
    if abs(r["fact"] - r["fset"]) > 2:
        return "transition"
    if max(r["fact"], r["fset"]) <= LOW_HZ:
        return "low"
    if min(r["fact"], r["fset"]) >= HIGH_HZ:
        return "high"
    return "transition"


def segment_rows(rows):
    """Never interpolate across invalid rows, context shifts or clock gaps."""
    out, current = [], []
    for r in rows:
        if not active(r):
            if current:
                out.append((current, "unqualified_row"))
                current = []
            continue
        if current:
            if not continuous(current[-1], r) or context(current[-1]) != context(r):
                why = "context_changed" if continuous(current[-1], r) else "gap_or_clock"
                out.append((current, why))
                current = []
        current.append(r)
    if current:
        out.append((current, "capture_end"))
    return out


def _near_high(rows, bands, start, step, reference):
    """Find high in the neighboring flank; do not jump another low episode."""
    i = start
    while 0 <= i < len(rows):
        if abs(rows[i]["mono"] - reference) > MAX_TRACK_S or bands[i] == "low":
            break
        if bands[i] == "high":
            return rows[i]
        i += step
    return None


def _stable_low_windows(rows):
    """Windowed criterion: early transients must not hide a later settled bout."""
    left=0
    any_stable=latest_stable=False
    for right in range(len(rows)):
        while left+1<right and rows[right]["mono"]-rows[left+1]["mono"]>=STABLE_S:
            left+=1
        w=rows[left:right+1]
        latest_stable=(len(w)>=3 and w[-1]["mono"]-w[0]["mono"]>=STABLE_S
            and all(r["two"]>=r["target"] and r["two"]>=r["twi"] for r in w)
            and all(max(r[k] for r in w)-min(r[k] for r in w)<=3 for k in ("fact","fset")))
        any_stable |= latest_stable
    return any_stable,latest_stable


def low_episodes(rows, terminal):
    """Low-bout duration is a lower bound between observed samples, not interpolation."""
    bands = [band(r) for r in rows]
    episodes = []
    i = 0
    while i < len(rows):
        if bands[i] != "low":
            i += 1
            continue
        lo = i
        while i + 1 < len(rows) and bands[i + 1] == "low":
            i += 1
        hi = i
        a, b = rows[lo], rows[hi]
        prior = _near_high(rows, bands, lo - 1, -1, a["mono"])
        later = _near_high(rows, bands, hi + 1, 1, b["mono"])
        span = b["mono"] - a["mono"]
        observed_entry, observed_exit = lo > 0, hi + 1 < len(rows)
        # A hidden threshold crossing could occur between samples; duration is conservative.
        stable, stable_latest = _stable_low_windows(rows[lo:hi+1])
        episodes.append(dict(start_at=a["at"], last_low_at=b["at"], observed_s=round(span, 3),
            samples=hi-lo+1, left_censored=not observed_entry, right_censored=not observed_exit,
            end_reason="left_low_band" if observed_exit else terminal,
            stable_sufficient_low=stable, stable_sufficient_latest=stable_latest,
            high_low_high=prior is not None and later is not None and hi-lo >= 2 and span >= 60,
            reaccelerated_at=later["at"] if later is not None else None,
            entry_from_high_s=round(a["mono"]-prior["mono"],3) if prior is not None else None,
            return_to_high_s=round(later["mono"]-b["mono"],3) if later is not None else None,
            entry_two_minus_target_k=round(a["two"]-a["target"], 3),
            exit_two_minus_target_k=round(b["two"]-b["target"], 3),
            median_tao_c=median(r["tao"] for r in rows[lo:hi+1]),
            min_supply_margin_k=round(min(r["two"]-r["target"] for r in rows[lo:hi+1]), 3)))
        i += 1
    return episodes


def assess_latest(rows, episodes):
    latest = rows[-1]
    result = dict(status="hold", reason="collecting_context", existing_power_review=False,
                  technical_only=True, comfort_confirmed=(latest.get("quality") == "qualified" and latest.get("issues") == []))
    if len(rows) < 3:
        return result
    stable_now = bool(episodes and episodes[-1]["last_low_at"] == latest["at"]
                      and episodes[-1]["stable_sufficient_latest"])
    if stable_now:
        result["reason"] = "stable_low_native_hold"
        return result
    if latest["two"] < latest["target"]:
        result["reason"] = "supply_below_target"
        return result
    # Look back no more than 180 seconds for ongoing down-ramp.
    window = [r for r in rows if latest["mono"]-r["mono"] <= 180]
    if len(window)>=3 and window[-1]["mono"]-window[0]["mono"]>=60 and all(
        window[0][k]-latest[k]>=5 for k in ("fact","fset")):
        result["reason"] = "native_downramp_hold"
        return result
    if latest["mono"] - rows[0]["mono"] < SETTLE_S:
        return result
    if latest["preset"] == "quiet" and latest["flimit"] is True:
        # Minimum verified envelope. No artificial further reduction or demand/curve write.
        recurrent = [e for e in episodes if e["high_low_high"]
                     and e["start_at"] >= latest["at"] - 1800]
        if len(recurrent) >= 2:
            result.update(status="review_only", reason="recurrent_native_pattern_unclassified_at_minimum",
                          recent_completed_waves=len(recurrent))
        else:
            result["reason"] = "minimum_available_envelope"
        return result
    # Preserve the existing power advisor's gate; never invent a second writer.
    if (latest["owner"] in ("auto","shadow") and result["comfort_confirmed"]
            and latest.get("power_status") == "review_only" and type(latest.get("variants")) is int
            and latest["variants"] > 0):
        result.update(status="review_only",reason="evaluate_existing_power_review_for_low_modulation",
                      existing_power_review=True)
        return result
    result["reason"] = "no_qualified_existing_power_review"
    return result


def analyze(replay):
    """Consume only verified single-session replay, not directly HA/raw rows."""
    if (not isinstance(replay, dict) or replay.get("diagnostic_only") is not True
        or replay.get("write_authorized") is not False
        or not all(isinstance(replay.get(k),str) and len(replay[k])==32
                   and all(c in "0123456789abcdef" for c in replay[k])
                   for k in ("session_id","capture_id"))
        or not num(replay.get("captured_at"))
        or not isinstance(replay.get("rows"),list) or not 1<=len(replay["rows"])<=MAX_ROWS):
        raise ValueError("verified replay envelope required")
    rows = replay["rows"]
    if any(not isinstance(r,dict) or not num(r.get("at")) or r["at"]>replay["captured_at"]+5 for r in rows):
        raise ValueError("invalid row time")
    if any(b["at"]<=a["at"] for a,b in zip(rows,rows[1:])):
        raise ValueError("unordered capture")
    segments = segment_rows(rows)
    groups = {}
    all_episodes = []
    latest = dict(status="hold", reason="latest_unqualified", technical_only=True)
    for segment,end in segments:
        key = context(segment[0])
        group = groups.setdefault(key,dict(owner=key[0],preset=key[1],flimit=key[2],target_c=key[3],
            samples=0,covered_s=0.0,low_adjacent_s=0.0,high_adjacent_s=0.0,completed_waves=0,
            stable_low_bouts=0,complete_low_bouts=0,maximum_low_observed_s=0,comfort_confirmed_rows=0,
            complete_wave_low_s=[],wave_exit_margin_k=[]))
        group["samples"]+=len(segment)
        group["covered_s"]+=segment[-1]["mono"]-segment[0]["mono"]
        group["comfort_confirmed_rows"]+=sum(r.get("quality")=="qualified" and r.get("issues")==[] for r in segment)
        for a,b in zip(segment,segment[1:]):
            if band(a)==band(b)=="low":
                group["low_adjacent_s"]+=b["mono"]-a["mono"]
            if band(a)==band(b)=="high":
                group["high_adjacent_s"]+=b["mono"]-a["mono"]
        episodes=low_episodes(segment,end)
        for e in episodes:
            group["completed_waves"]+=int(e["high_low_high"])
            group["stable_low_bouts"]+=int(e["stable_sufficient_low"])
            group["complete_low_bouts"]+=int(not e["left_censored"] and not e["right_censored"])
            group["maximum_low_observed_s"]=max(group["maximum_low_observed_s"],e["observed_s"])
            if e["high_low_high"]:
                group["complete_wave_low_s"].append(e["observed_s"])
                group["wave_exit_margin_k"].append(e["exit_two_minus_target_k"])
            all_episodes.append(dict(e,owner=key[0],preset=key[1],flimit=key[2],target_c=key[3]))
        if segment[-1] is rows[-1]:
            if 0 <= replay["captured_at"]-rows[-1]["at"] <= MAX_GAP_S:
                latest=assess_latest(segment,episodes)
            else:
                latest=dict(status="hold",reason="capture_latest_stale",technical_only=True)
    for g in groups.values():
        for k in ("covered_s","low_adjacent_s","high_adjacent_s"):
            g[k]=round(g[k],3)
        g["median_completed_wave_low_s"]=median(g["complete_wave_low_s"]) if g["complete_wave_low_s"] else None
    return dict(schema=1,version="0.2",diagnostic_only=True,write_authorized=False,
        intervention_authorized=False,native_protection_policy="do_not_suppress_unclassified_native_cycles",oil_return_status="unconfirmed",capture_id=replay["capture_id"],session_id=replay["session_id"],
        captured_at=replay["captured_at"],samples=len(rows),qualified_technical_rows=sum(g["samples"] for g in groups.values()),
        segments=len(segments),groups=list(groups.values()),episodes=all_episodes,
        latest=latest,thresholds=dict(low_hz=LOW_HZ,high_hz=HIGH_HZ,stable_s=STABLE_S,
        gap_s=MAX_GAP_S,settle_s=SETTLE_S),
        interpretation="Observational thresholds; no causal savings or authorization. Adjacent-band duration is a lower bound.")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("verified_replay",help="local JSON output of provenance_export.consume_views")
    args=parser.parse_args()
    with open(args.verified_replay,encoding="utf-8") as f:
        report=analyze(json.load(f))
    print(json.dumps(report,indent=2,allow_nan=False))

if __name__=="__main__":
    main()
