"""Passive Data Quality, Defrost and Frost advisors. No actuator interfaces."""

try:
    from _hpi_native_provenance import capture as _np_capture
except ModuleNotFoundError as e:
    if e.name != '_hpi_native_provenance':
        raise
    from adaptive.native_provenance import capture as _np_capture
from collections import Counter, deque
from bisect import bisect_right
from statistics import median
import math
import time

MAX_ROWS = 2880
MAX_AGE = 86400
MAX_GAP = 65
MAX_FRAME_SKEW = 15
EPS = 1e-6


def number(x):
    return type(x) in (float, int) and math.isfinite(x)


def bounded(x, low, high):
    return float(x) if number(x) and low <= x <= high else None


def continuous(a, b):
    dt = b["mono"] - a["mono"]
    return (0 < dt <= MAX_GAP
            and abs(b["at"] - a["at"] - dt) <= 5)


def active(r):
    return (r.get("phase") == "co_run" and r.get("valid") is True
            and all(number(r.get(k)) for k in ("two", "twi", "target", "fact", "fset", "tao"))
            and min(r["fact"], r["fset"]) > 0)


def context(r):
    return (r.get("preset"), r.get("flimit"), r.get("target"), r.get("owner"))


def tail(rows, seconds):
    """Shortest contiguous sampled suffix spanning at least seconds."""
    if not rows:
        return []
    i = len(rows) - 1
    while i > 0 and rows[-1]["mono"] - rows[i]["mono"] < seconds:
        if not continuous(rows[i-1], rows[i]):
            return []
        i -= 1
    return rows[i:] if rows[-1]["mono"] - rows[i]["mono"] >= seconds else []


def stable(rows, minimum_hz=1):
    return (bool(rows) and all(active(r) and context(r) == context(rows[0])
                               and min(r["fact"], r["fset"]) >= minimum_hz for r in rows)
            and max(r["tao"] for r in rows)-min(r["tao"] for r in rows) <= 1+EPS)


def recovery_time(rows, predicate, origin):
    for i, r in enumerate(rows):
        w = tail(rows[:i+1], 300)
        if w and all(predicate(x) for x in w):
            return round(w[0]["mono"]-origin, 1)
    return None


def replay(rows, baseline, origin, closed):
    """First qualifying sample, not a command or a counterfactual temperature."""
    result = []
    for span in (.2, .4):
        for tolerance in (.3, .5, 1.0):
            item = dict(span_k=span, baseline_tolerance_k=tolerance,
                        candidate_at=None, lead_seconds=None, status="no_candidate")
            if baseline is None:
                item["status"] = "missing_baseline"
            else:
                for i, r in enumerate(rows):
                    w = tail(rows[:i+1], 300)
                    if not stable(w, 45):
                        continue
                    if (context(r)[2] != baseline["target"]
                            or abs(r["tao"]-baseline["tao"]) > 1+EPS):
                        continue
                    if (any(x["two"] < x["target"]+1-EPS
                            or x["twi"] < baseline["twi"]-tolerance-EPS for x in w)
                            or max(x["twi"] for x in w)-min(x["twi"] for x in w) > span+EPS
                            or w[0]["fact"]-r["fact"] > 3+EPS
                            or w[0]["fset"]-r["fset"] > 3+EPS):
                        continue
                    item.update(candidate_at=r["at"],
                                seconds_after_defrost=round(r["mono"]-origin, 1),
                                status="no_observed_reduction" if closed else "censored")
                    for j in range(i+1, len(rows)):
                        v = tail(rows[i+1:j+1], 180)
                        if (v and all(active(x) and x["target"] == r["target"]
                                      and x["fact"] <= r["fact"]-5+EPS
                                      and x["fset"] <= r["fset"]-5+EPS for x in v)):
                            item.update(status="observed_reduction",
                                        reduction_at=v[0]["at"],
                                        lead_seconds=round(v[0]["mono"]-r["mono"], 1),
                                        mode_changed=context(v[0]) != context(r))
                            break
                    break
            result.append(item)
    return result


def defrost_cycles(rows):
    cycles = []
    for i in range(1, len(rows)):
        a, b = rows[i-1], rows[i]
        if not (a.get("phase") == "defrost" and b.get("phase") == "co_run"
                and a.get("valid") and active(b) and continuous(a, b)):
            continue
        j = i-1
        while j > 0 and rows[j-1].get("phase") == "defrost" and continuous(rows[j-1], rows[j]):
            j -= 1
        # A trace starting mid-defrost or after a gap has no verified onset.
        known = j > 0 and active(rows[j-1]) and continuous(rows[j-1], rows[j])
        before = tail(rows[:j], 300) if known else []
        baseline = (dict(twi=median(r["twi"] for r in before),
                         tao=median(r["tao"] for r in before),
                         target=before[-1]["target"]) if stable(before) else None)
        post = [b]
        k = i+1
        while k < len(rows) and continuous(post[-1], rows[k]) and active(rows[k]):
            post.append(rows[k])
            k += 1
        closed = (k < len(rows) and rows[k].get("valid") is True
                  and rows[k].get("phase") == "defrost" and continuous(post[-1], rows[k]))
        end = b["mono"]
        overshoot = sum((x["two"]-x["target"] if x["two"]>x["target"] else 0
                         )*(y["mono"]-x["mono"])/60
                        for x,y in zip(post,post[1:]))
        cycles.append(dict(defrost_end=b["at"], onset_known=known,
                           duration_seconds=round(end-rows[j]["mono"],1) if known else None,
                           end_resolution_seconds=round(b["mono"]-a["mono"],1),
                           baseline=baseline, closed=closed,
                           recovery_seconds=round(post[-1]["mono"]-end,1),
                           two_recovered_seconds=recovery_time(post,lambda r:r["two"]>=r["target"],end),
                           twi_recovered_seconds=(recovery_time(post,lambda r:
                               r["target"]==baseline["target"] and
                               r["twi"]>=baseline["twi"]-.5-EPS,end) if baseline else None),
                           overshoot_k_minutes=round(overshoot,2),
                           max_surplus_k=round(max(r["two"]-r["target"] for r in post),2),
                           candidates=replay(post,baseline,end,closed)))
    return cycles[-16:]


def energy_window(w, intervals, meter, ends=None):
    """Join existing accepted energy intervals by their exact monotonic boundaries."""
    if not meter or not stable(w) or not all(continuous(a,b) for a,b in zip(w,w[1:])):
        return None
    start, end = w[0]["mono"], w[-1]["mono"]
    if any(not number(r.get("evap")) for r in w):
        return None
    if any(max(r[k] for r in w)-min(r[k] for r in w)>3+EPS for k in ("fact","fset")):
        return None
    cursor = start
    electricity = heat = 0.0
    used = 0
    # row: end, group, mode, duration, kWh, heat, wall, band, signed heat, session
    if ends is not None:
        intervals=intervals[bisect_right(ends,start+EPS):bisect_right(ends,end+EPS)]
    for row in intervals:
        if row[0] <= start+EPS or row[0] > end+EPS:
            continue
        t, group, mode, dt, e = row[:5]
        q = row[8]
        expected_mode = w[0]["preset"]+(" + FLimit" if w[0]["flimit"] else " / FLimit OFF")
        if (group != "co_run" or mode != expected_mode
                or not all(number(x) for x in (t,dt,e,q))
                or not 0<dt<=MAX_GAP or e<0 or q<0 or abs(t-dt-cursor)>.001):
            return None
        cursor=t
        electricity+=e
        heat+=q
        used+=1
    if abs(cursor-end)>.001 or not used or electricity<.05:
        return None
    duration=end-start
    return dict(at=w[-1]["at"], mono=end, start=start, seconds=duration,
                preset=w[0]["preset"], flimit=w[0]["flimit"], owner=w[0]["owner"],
                target=w[0]["target"], fact=median(r["fact"] for r in w),
                fset=median(r["fset"] for r in w), tao=median(r["tao"] for r in w),
                evap=median(r["evap"] for r in w),
                approach=median(r["tao"]-r["evap"] for r in w),
                power_kw=electricity*3600/duration, heat_kw=heat*3600/duration,
                energy_kwh=electricity, heat_kwh=heat, cop=heat/electricity)


def frost_report(rows, intervals, meter):
    windows, events = [], []
    ends=[r[0] for r in intervals]
    # The producer's monotonic intervals are ordered; fail closed if not.
    if any(not number(t) for t in ends) or any(b<=a for a,b in zip(ends,ends[1:])):
        return dict(windows=[],events=[],eligible_windows=0,meter_required=True,
                    frost_not_proven=True,reason="unordered_meter_intervals")
    segment = []
    reference = None
    low = 0
    for r in rows:
        if (not active(r) or (segment and (not continuous(segment[-1],r)
                                         or context(segment[-1])!=context(r)))):
            segment=[]
            reference=None
            low=0
        if not active(r):
            continue
        segment.append(r)
        if segment[-1]["mono"]-segment[0]["mono"] < 300:
            continue
        w=energy_window(segment,intervals,meter,ends)
        segment=[r]
        if w is None:
            reference=None
            low=0
            continue
        windows.append(w)
        low=low+1 if w["cop"]<2.2 else 0
        if reference is not None:
            matched=(abs(w["tao"]-reference["tao"])<=1+EPS
                     and abs(w["fact"]-reference["fact"])<=3+EPS
                     and abs(w["fset"]-reference["fset"])<=3+EPS
                     and abs(w["power_kw"]-reference["power_kw"])<=.15*reference["power_kw"]
                     and w["target"]==reference["target"]
                     and w["preset"]==reference["preset"] and w["flimit"]==reference["flimit"]
                     and w["owner"]==reference["owner"])
            if matched:
                decline=1-w["cop"]/reference["cop"] if reference["cop"]>0 else 0
                heat_decline=1-w["heat_kw"]/reference["heat_kw"] if reference["heat_kw"]>0 else 0
                if decline>=.2-EPS and heat_decline>=.2-EPS and w["approach"]-reference["approach"]>=2-EPS:
                    events.append(dict(kind="evaporator_degradation_candidate", at=w["at"],
                                       reference_at=reference["at"], cop=w["cop"],
                                       cop_reference=reference["cop"], decline_pct=round(100*decline,1),
                                       approach_rise_k=round(w["approach"]-reference["approach"],2)))
            else:
                reference=None
        if reference is None:
            reference=w
        if low==2:
            events.append(dict(kind="two_low_cop_windows",at=w["at"],cop=w["cop"]))
    return dict(windows=windows[-48:], events=events[-32:], eligible_windows=len(windows),
                meter_required=True, frost_not_proven=True)


# Additional read-only frame evidence. The legacy row validity and issues are
# deliberately unchanged, including the existing rounded-age gate.
def _frame_gate_evidence(row, frames, copied_at, previous, sizes, max_age):
    now = row['mono']
    issues = row['issues']
    reasons = []
    banks = {}
    exact_ages = {}
    stamps = {}
    copy_ok = number(copied_at) and copied_at >= now
    if not isinstance(frames, dict):
        reasons.append('copy_unavailable')
    else:
        for k in sizes:
            if k not in frames:
                banks[k] = 'missing_frame'
                continue
            entry = frames[k]
            stamp = entry[0] if isinstance(entry, (tuple, list)) and entry else None
            if not number(stamp):
                banks[k] = 'invalid_stamp'
                continue
            stamps[k] = stamp
            age = now-stamp
            exact_ages[k] = round(age, 4)
            if 'missing_or_stale_frames' in issues:
                gate_age = row.get('frame_ages', {}).get(k)
                if number(gate_age) and gate_age < 0:
                    banks[k] = ('newer_than_tick_at_copy' if copy_ok and stamp <= copied_at else
                                'future_at_copy' if copy_ok else 'negative_age_unclassified')
                elif number(gate_age) and gate_age > max_age:
                    banks[k] = 'stale_frame'
        if 'duplicate_frames' in issues and previous is not None:
            for k, old in zip(sizes, previous):
                if k in stamps and number(old) and stamps[k] <= old:
                    banks[k] = 'duplicate_frame'
        reasons.extend(sorted(set(banks.values())))
    if 'missing_or_stale_frames' in issues and not reasons:
        reasons.append('age_gate_unclassified')
    for flag in ('duplicate_frames', 'frame_skew', 'snapshot_unavailable',
                 'pending_or_target_mismatch', 'invalid_measurement'):
        if flag in issues:
            reasons.append(flag)
    if row.get('valid') is True and row.get('native_provenance_v1') is None:
        reasons.append('native_evidence_unconfirmed')
    if not reasons:
        reasons.append('frame_gate_pass' if row.get('valid') is True else 'unclassified')
    return dict(at=row['at'], reasons=reasons, banks=banks, exact_tick_ages_s=exact_ages,
                copy_delay_ms=round((copied_at-now)*1000, 3) if copy_ok else None,
                skew_s=round(max(stamps.values())-min(stamps.values()), 4) if len(stamps)==len(sizes) else None)


def frame_audit_view(runtime):
    # The existing Runtime.view owns its lock. No polling, I/O or new writes.
    out = dict(version='0.1', diagnostic_only=True, write_authorized=False,
               available=False, scope='last_240_retained_samples', sample_limit=240)
    try:
        h = getattr(runtime, '_diagnostic_advisors', None)
        rows = list(h.rows)[-240:] if h is not None else []
        obs = [r['frame_gate_v1'] for r in rows if isinstance(r.get('frame_gate_v1'), dict)]
        counts = Counter(k for e in obs for k in e['reasons'])
        by_bank = Counter(k+':'+reason for e in obs for k, reason in e['banks'].items())
        bad = [e for e in obs if e['reasons'] != ['frame_gate_pass']]
        delays = [e['copy_delay_ms'] for e in obs if number(e['copy_delay_ms'])]
        age = time.monotonic()-rows[-1]['mono'] if rows else None
        out.update(available=bool(obs), samples=len(rows), observed=len(obs),
                   current_age_s=round(age, 1) if number(age) and age >= 0 else None,
                   counts=dict(counts), bank_counts=dict(by_bank),
                   max_copy_delay_ms=max(delays) if delays else None,
                   latest=obs[-1] if obs else None,
                   latest_rejected=bad[-1] if bad else None)
    except Exception:
        out.update(available=False, reason='frame_audit_unavailable')
    return out


class DiagnosticAdvisors:
    def __init__(self):
        self.rows=deque(maxlen=MAX_ROWS)
        self.stamps=None
        self.last_meter=None
        self.meter_generation=None

    def add(self, row):
        if not all(number(row.get(k)) for k in ("mono","at")):
            return
        if self.rows and row["mono"]<=self.rows[-1]["mono"]:
            return
        while self.rows and row["mono"]-self.rows[0]["mono"]>MAX_AGE:
            self.rows.popleft()
        self.rows.append(dict(row))

    def capture(self, runtime, now):
        wall=time.time()
        row=dict(mono=now,at=wall,valid=False,phase="unknown",issues=[])
        frames=copied_at=None
        previous_stamps=self.stamps
        try:
            with runtime.frames_lock:
                frames=dict(runtime.frames)
                copied_at=time.monotonic()
            ages={k:round(now-frames[k][0],2) if k in frames else None for k in runtime.SIZES}
            row["frame_ages"]=ages
            if any(v is None or not 0<=v<=runtime.MAX_AGE for v in ages.values()):
                row["issues"].append("missing_or_stale_frames")
            else:
                stamps=tuple(frames[k][0] for k in runtime.SIZES)
                if self.stamps is not None and not all(a>b for a,b in zip(stamps,self.stamps)):
                    row["issues"].append("duplicate_frames")
                elif max(stamps)-min(stamps)>MAX_FRAME_SKEW:
                    row["issues"].append("frame_skew")
                else:
                    self.stamps=stamps
                    s,zone,curve,_=runtime.snapshot(frames)
                    row.update(target=bounded(s.target,6,65),two=bounded(s.supply_temp,-10,80),
                               twi=bounded(s.return_temp,-10,80),fact=bounded(s.hz,0,180),
                               fset=bounded(s.requested_hz,0,180),preset=s.mode,
                               flimit=s.relay,owner=runtime.control)
                    decoder=runtime.g["PyHaier"]
                    r241=list(frames["R241"][1])
                    try:
                        row["tao"]=bounded(decoder.GetTao(r241),-60,65)
                        row["evap"]=bounded(decoder.GetTSatPs(r241)[1],-80,80)
                    except (AttributeError,TypeError,ValueError,IndexError):
                        row["issues"].append("refrigerant_unavailable")
                    row["a4a"]=bool(frames["R141"][1][3]&0x0100)
                    co=bool(int(frames["R101"][1][0])&1 and int(frames["R101"][1][0])&4
                            and not int(frames["R101"][1][0])&2) and runtime.flag(runtime.raw("pch"))
                    row["phase"]=("fault" if s.error else "dhw" if s.dhw else
                                  "defrost" if co and s.defrost else
                                  "protection" if s.override or zone!="normal" else
                                  "co_run" if co and s.heating and min(s.hz,s.requested_hz)>0 else
                                  "co_idle" if co and s.hz==s.requested_hz==0 else "other")
                    if runtime.pending is not None or abs(curve-s.target)>.11:
                        row["issues"].append("pending_or_target_mismatch")
                    if any(row.get(k) is None for k in ("target","two","twi","fact","fset","tao")):
                        row["issues"].append("invalid_measurement")
                    row["valid"]=not any(x!="refrigerant_unavailable" for x in row["issues"])
                    row["native_provenance_v1"] = _np_capture(row, frames, s, curve)
        except Exception:
            row["issues"].append("snapshot_unavailable")
        try:
            row["frame_gate_v1"]=_frame_gate_evidence(row, frames, copied_at, previous_stamps, runtime.SIZES, runtime.MAX_AGE)
        except Exception:
            pass
        try:
            indoor=runtime.fresh_room_sensor("intemp",wall)
            row["indoor"]=bounded(indoor,-30,65)
            if row["indoor"] is None:
                row["issues"].append("indoor_unconfirmed")
        except Exception:
            row["issues"].append("indoor_unconfirmed")
        # Existing async meter poll only. Never access a new HA/MQTT source.
        try:
            e=runtime.energy
            with e.lock:
                last=e.last
                generation=e.generation
                cfg=dict(e.cfg)
                row["meter_generation"]=generation
                row["meter_source"]="counter" if cfg["enabled"] and cfg["energy"] else "other"
                row["flow_source"]=cfg["flow_source"]
                row["meter_age_s"]=round(now-last[0],1) if last else None
                if not cfg["enabled"] or not cfg["energy"] or not last or not 0<=now-last[0]<=cfg["interval"]+35:
                    row["issues"].append("meter_unconfirmed")
                elif number(last[2].get("energy")):
                    v=last[2]["energy"]
                    if self.last_meter and self.meter_generation==generation and last[0]>self.last_meter[0] and v<self.last_meter[1]-EPS:
                        row["issues"].append("counter_decreased")
                    if self.meter_generation!=generation or not self.last_meter or last[0]>self.last_meter[0]:
                        self.last_meter=(last[0],v)
                        self.meter_generation=generation
                else:
                    row["issues"].append("meter_unconfirmed")
        except Exception:
            row["issues"].append("meter_unconfirmed")
        self.add(row)

    def report(self, now, intervals=(), meter=False, generation=None):
        rows=[r for r in self.rows if 0<=now-r["mono"]<=MAX_AGE]
        q=Counter(issue for r in rows for issue in r.get("issues",[]))
        last=rows[-1] if rows else None
        # No mixing data across energy configuration changes.
        matched=[dict(r,valid=False) if r.get("meter_generation")!=generation else r for r in rows]
        return dict(available=bool(last), diagnostic_only=True,write_authorized=False,
                    retention_hours=24, retention="ram_only", samples=len(rows),
                    current_age_s=round(now-last["mono"],1) if last else None,
                    latest=dict(last) if last and now-last["mono"]<=MAX_GAP else None,
                    quality=dict(counts=dict(q),valid_samples=sum(r.get("valid") is True for r in rows),
                                 gaps=sum(not continuous(a,b) for a,b in zip(rows,rows[1:]))),
                    defrost=defrost_cycles(rows),
                    frost=frost_report(matched,intervals,meter),
                    chart=[{k:r.get(k) for k in ("at","valid","phase","two","twi","target","fact","fset","tao","evap")}
                           for r in rows[-241:]])


def record(runtime,now):
    try:
        if not hasattr(runtime,"_diagnostic_advisors"):
            runtime._diagnostic_advisors=DiagnosticAdvisors()
        runtime._diagnostic_advisors.capture(runtime,now)
    except Exception:
        # Diagnostic failure never escapes the control tick.
        pass


def report(runtime):
    try:
        history=getattr(runtime,"_diagnostic_advisors",None)
        if history is None:
            return dict(available=False,diagnostic_only=True,write_authorized=False)
        e=runtime.energy
        with e.lock:
            intervals=list(e.rows)
            meter=bool(e.cfg["enabled"] and e.cfg["energy"])
            generation=e.generation
        return history.report(time.monotonic(),intervals,meter,generation)
    except Exception:
        return dict(available=False,reason="diagnostics_unavailable",diagnostic_only=True,write_authorized=False)
