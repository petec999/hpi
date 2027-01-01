"""Adaptive integration with a single bounded local CH trial."""
import threading
import time
import math
import json
import os
import tempfile
from pathlib import Path
from _hpi_adaptive_energy import EnergyMonitor
from _hpi_diagnostic_advisors import record as _da_record, report as _da_report
from _hpi_diagnostic_advisors import frame_audit_view as _da_frame_audit_view
from _hpi_unified_history import project as _unified_build, record as _uh_record, report as _uh_report
from _hpi_unified_up_recheck import apply as _uur_apply
from _hpi_adaptive_policy import Regulator, Sample, LEVELS, Learning, STOP_HYSTERESIS, HysteresisObserver, AdaptiveReport, NativeThresholds, RegisterWatch, DefrostTrace, HeaterCounter, OperationMonitor, PassiveInsights, ExperimentGuard, ContinuousTrial, CapacityLearning

class _IndoorEvent:
    """HA event state, independent of successful API poll time."""
    # Preserve the physical report time. A successful poll only confirms
    # HA still holds the state, not that the room device transmitted.
    MAX_HOLD = 7200  # Adaptive decisions, including the one-shot lease
    STATE_HOLD = 12 * 3600  # HA state accepted by the core indoor reader

    def __init__(self, g):
        self.g = g
        self.sample = None
        self.fetch = g['_hpi_ha_number']
        self.lock = threading.Lock()

    def read(self, url, headers, minimum, maximum, timeout, *, with_report=False):
        if with_report and (minimum, maximum) == (-40., 80.):
            cfg = self.g['config']['HOMEASSISTANT']
            entity = cfg['insidesensor']
            if url == cfg['HAADDR'] + ':' + cfg['HAPORT'] + '/api/states/' + entity:
                # Runtime-only reference for read-only independent Airwell guard.
                self._minus_ha_probe = (url.rsplit('/api/states/',1)[0], dict(headers))
                with self.lock:
                    try:
                        with self.g['requests'].get(url, headers=headers, timeout=timeout) as response:
                            response.raise_for_status()
                            if response.status_code != 200:
                                raise ValueError('HA unexpected HTTP status')
                            return self.accept(entity, response.json())
                    except Exception:
                        self.sample = None
                        raise
        return self.fetch(url, headers, minimum, maximum, timeout, with_report=with_report)

    def accept(self, entity, data):
        from datetime import datetime
        if not isinstance(data, dict) or data.get('entity_id') != entity:
            raise ValueError('HA unexpected room entity')
        attrs = data.get('attributes')
        if (not isinstance(attrs, dict) or attrs.get('restored')
                or attrs.get('unit_of_measurement') != '°C'
                or attrs.get('device_class') != 'temperature'):
            raise ValueError('HA invalid room attributes')
        raw = data.get('state')
        if not isinstance(raw, (str, int, float)) or isinstance(raw, bool):
            raise ValueError('HA invalid room state')
        value = float(raw)
        if not math.isfinite(value) or not -40 <= value <= 80:
            raise ValueError('HA invalid room value')
        stamp = data.get('last_reported') or data.get('last_updated')
        if not isinstance(stamp, str):
            raise ValueError('HA missing report time')
        dt = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        now = time.time()
        if dt.utcoffset() is None or not -5 <= now-dt.timestamp() <= self.STATE_HOLD:
            raise ValueError('HA room report outside event limit')
        result = round(value, 1), min(now, dt.timestamp())
        self.sample = (*result, time.monotonic(), entity)
        return result

    def valid(self, row, wall, limit, *, observation=False):
        sample = self.sample
        return bool(sample and sample[3] == self.g['config']['HOMEASSISTANT']['insidesensor']
                    and sample[:2] == (row.get('value'), row.get('ts'))
                    and 0 <= time.monotonic()-sample[2] <= min(limit, 180)
                    and 0 <= wall-sample[1] <= (self.STATE_HOLD if observation else self.MAX_HOLD))

    def report(self):
        sample = self.sample
        if not sample:
            return dict(state='no_valid_poll')
        age = time.time()-sample[1]
        limit = self.g['_hpi_ha_temp_max_age']()
        row = self.g.get('_temp_primary',{}).get('intemp',{})
        ok = self.valid(row, time.time(), limit, observation=True)
        state = 'reported' if age <= limit else 'held'
        if age > self.MAX_HOLD:
            state = 'held_observation'
        return dict(state=state if ok else 'expired', state_hold_s=self.STATE_HOLD,
                    report_age_s=int(age), poll_age_s=int(time.monotonic()-sample[2]),
                    limit_s=limit, hold_s=self.MAX_HOLD)


def _install_indoor_event(runtime):
    # The embedded runtime can be constructed before the input helpers exist.
    g = runtime.g
    if (not hasattr(runtime, '_indoor_event') and callable(g.get('_hpi_ha_number'))
            and callable(g.get('_hpi_ha_temp_max_age'))):
        reader = _IndoorEvent(g)
        runtime._indoor_event = reader
        g['_hpi_ha_number'] = reader.read


class SelectionBlocked(ValueError):
    """Safe, fixed activation reason exposed to authenticated UI."""

class InactiveCircuit(SelectionBlocked):
    """Fresh pump data confirms that CO is switched off and no circuit is active."""

class HeaterReductionWatch:
    """Record Auto decisions made during a sustained CO heater request."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.start = self.last = self.context = None
        self.announced = False
        self.last_proposal = None

    def observe(self, report, sample, frame_at, decision, water_gap, water_minutes, trend_band):
        if sample.target - sample.supply_temp < water_gap:
            self.reset()
            return
        context = (sample.target, water_gap, water_minutes)
        if self.context != context or not 0 <= frame_at - self.last <= 65:
            self.reset()
            self.start = frame_at
            self.context = context
        self.last = frame_at
        minutes = (frame_at - self.start) / 60
        if minutes < water_minutes or decision is None or decision.supply_trend is None:
            return
        # The regulator reports the slope of target minus supply.
        supply_rise = -decision.supply_trend
        if supply_rise > trend_band:
            self.last_proposal = None
            return
        readings = (f"A4A i niedobór przez {minutes:.0f} min CO. "
                    f"Zasilanie {sample.supply_temp:g}°C, zadana {sample.target:g}°C, "
                    f"trend {supply_rise:+.2f} K/min, Fact/Fset {sample.hz:g}/{sample.requested_hz:g} Hz.")
        if not self.announced:
            report.event("heater_co_shortfall", "auto", readings)
            self.announced = True
        if decision.reason not in ("reduce before overshoot", "probe lower capacity"):
            self.last_proposal = None
            return
        proposal = (decision.current, decision.proposed, decision.risk)
        if proposal != self.last_proposal:
            def label(index):
                mode, limited = LEVELS[index]
                return mode.capitalize() + (" + FLimit" if limited else " / FLimit OFF")
            stop = decision.risk == "cycling_risk"
            reason = "Ochrona przed STOP" if stop else "Redukcja proponowana przez Auto"
            detail = f"{reason}: {label(decision.current)} → {label(decision.proposed)}. {readings}"
            report.event("heater_stop_reduction" if stop else "heater_reduction", "auto", detail)
            self.last_proposal = proposal

class CapacityResponse:
    """Follow an acknowledged Auto increase through two observation deadlines."""
    def __init__(self):
        self.pending=None
        self.active=[]

    @staticmethod
    def readings(sample,power):
        if sample is None:
            return {}
        return {"fact_hz":sample.hz,"fset_hz":sample.requested_hz,"two_c":sample.supply_temp,
                "target_c":sample.target,"two_minus_target_k":round(sample.supply_temp-sample.target,2),
                "power_kw":power}

    def issue(self,issued,before,requested,power,increase):
        for row in self.active:
            row["flags"].add("another_command")
        self.pending=(issued,before,requested,power) if increase else None

    @staticmethod
    def emit(report,row,stage,now,values):
        data=dict(values,id=row["id"],stage=stage,elapsed_s=round(now-row["start"],1),
                  flags=sorted(row["flags"]),before=row["before"],after=row["after"])
        report.event("capacity_response","auto",json.dumps(data,separators=(",",":"),allow_nan=False),
                     wall=row["wall"]+now-row["start"])

    def confirm(self,report,issued,now,sample):
        proposal,self.pending=self.pending,None
        if proposal is None or proposal[0]!=issued:
            return
        _,before,requested,power=proposal
        if requested!=(sample.mode,sample.relay):
            return
        label=lambda s:s.mode+(" + FLimit" if s.relay else " / OFF")
        row={"id":str(time.time_ns()),"start":now,"wall":time.time(),"last":now,"next":300,
             "target":before.target,"setting":requested,"flags":set(),
             "before":label(before),"after":label(sample)}
        self.emit(report,row,"before",issued,self.readings(before,power))
        self.active.append(row)

    def observe(self,report,now,sample,power,owner,frame_at):
        for row in self.active[:]:
            flags=row["flags"]
            if owner!="auto":
                flags.add("owner_changed")
            if sample is None or now-row["last"]>65:
                flags.add("telemetry_gap")
            row["last"]=now
            if sample is not None:
                if sample.defrost:
                    flags.add("defrost")
                if not sample.defrost and min(sample.hz,sample.requested_hz)==0:
                    flags.add("compressor_stop")
                if sample.dhw or sample.error or sample.override or not sample.heating:
                    flags.add("outside_normal_heating")
                if abs(sample.target-row["target"])>.25:
                    flags.add("target_changed")
                if (sample.mode,sample.relay)!=row["setting"]:
                    flags.add("setting_changed")
            while now>=row["start"]+row["next"]:
                due=row["start"]+row["next"]
                ready=sample is not None and frame_at is not None and frame_at>=due
                if not ready and now-due<60:
                    break
                valid=ready and now-due<=60
                if not valid:
                    flags.add("missing_checkpoint")
                self.emit(report,row,"+5min" if row["next"]==300 else "+15min",
                          now,self.readings(sample,power) if valid else {})
                if row["next"]==900:
                    self.active.remove(row)
                    break
                row["next"]=900


def summarize_capacity_effects(records):
    """Describe sampled response to acknowledged increases; never tune policy.

    Compare the pre-command reading with the existing +5/+15 min checkpoints.
    A checkpoint is not a continuous window or a causal estimate. Flags, a
    changed target, missing samples or ambiguous IDs invalidate classification.
    """
    stages = {"before", "+5min", "+15min"}
    groups = {}
    for row in records:
        if not isinstance(row, dict):
            continue
        ident, stage = row.get("id"), row.get("stage")
        if not isinstance(ident, str) or not ident or not isinstance(stage, str) or stage not in stages:
            continue
        groups.setdefault(ident, {}).setdefault(stage, []).append(row)

    def number(row, key):
        value = row.get(key)
        return float(value) if type(value) in (int, float) and math.isfinite(value) else None

    def delta(a, b, key):
        x, y = number(a, key), number(b, key)
        return round(y - x, 3) if x is not None and y is not None else None

    def gap(row):
        two, target = number(row, "two_c"), number(row, "target_c")
        return round(two - target, 3) if two is not None and target is not None else None

    def flags(row):
        value = row.get("flags")
        return set(value) if isinstance(value, list) and all(isinstance(v, str) for v in value) else {"invalid_flags"}

    def configuration_kind(before, after):
        for mode in ("quiet", "eco", "turbo"):
            if before == mode + " + FLimit" and after == mode + " / OFF":
                return "flimit_removed"
        if isinstance(before, str) and isinstance(after, str) and before.split()[0:1] != after.split()[0:1]:
            return "preset_change"
        return "other"

    result = []
    for ident, group in groups.items():
        baselines = group.get("before", [])
        prior_issues = set()
        for stage, due in (("+5min", 300), ("+15min", 900)):
            checkpoints = group.get(stage, [])
            if not checkpoints:
                continue
            b, c = (baselines[0] if len(baselines) == 1 else {}), checkpoints[0]
            issues = flags(b) | flags(c)
            if len(baselines) != 1 or len(checkpoints) != 1:
                issues.add("ambiguous_or_missing_sample")
            if any(not isinstance(c.get(k), str) or not c[k] or c[k] != b.get(k) for k in ("before", "after")):
                issues.add("configuration_mismatch")
            elapsed = number(c, "elapsed_s")
            if elapsed is None or not due <= elapsed <= due + 60:
                issues.add("outside_checkpoint_window")
            target_change = delta(b, c, "target_c")
            if target_change is None or abs(target_change) > .25:
                issues.add("target_changed_or_missing")
            fact, fset = delta(b, c, "fact_hz"), delta(b, c, "fset_hz")
            g0, g1 = gap(b), gap(c)
            gap_change = None if g0 is None or g1 is None else round(g1 - g0, 3)
            if fact is None or fset is None or gap_change is None or any(
                number(row, key) is None or number(row, key) <= 0
                for row in (b, c) for key in ("fact_hz", "fset_hz")
            ):
                issues.add("invalid_or_missing_readings")
            # A prior contaminated checkpoint also invalidates the longer window.
            if stage == "+15min":
                earlier = group.get("+5min", [])
                if len(earlier) != 1:
                    issues.add("missing_or_ambiguous_5min")
                else:
                    issues.update(prior_issues)
            if stage == "+5min":
                prior_issues = set(issues)
            response = water = "inconclusive"
            if not issues:
                if fact >= 5:
                    response = "fact_increased"
                elif fset >= 5:
                    response = "requested_increase_without_fact_rise"
                elif fact <= -5:
                    response = "fact_decreased"
                else:
                    response = "no_fact_rise_at_checkpoint"
                if g0 >= -.25:
                    water = "new_deficit" if g1 < -.25 else "no_initial_deficit"
                elif g1 >= -.25:
                    water = "within_target_tolerance"
                elif gap_change >= .3:
                    water = "deficit_reduced"
                elif gap_change <= -.3:
                    water = "deficit_worsened"
                else:
                    water = "deficit_persists"
            result.append({"id": ident, "stage": stage, "at": number(c, "at"),
                           "before": c.get("before"), "after": c.get("after"),
                           "change_kind": configuration_kind(c.get("before"), c.get("after")),
                           "flags": sorted(issues), "response": response, "water": water,
                           "delta_fact_hz": fact, "delta_fset_hz": fset,
                           "delta_power_kw": delta(b, c, "power_kw"),
                           "gap_before_k": g0, "gap_after_k": g1, "delta_gap_k": gap_change})
    return result


class Runtime:
    OWNER_NAMES={"auto":"Auto","legacy":"standardowa automatyka HaierPi","manual":"sterowanie ręczne",
                 "shadow":"obserwacja","experiment":"test aktywny"}
    RISK_NAMES={"paused":"Oczekiwanie","balanced":"Stabilizacja lub obserwacja","shortfall":"Ryzyko niedogrzania wody",
                "surplus":"Nadwyżka ciepła","efficiency_probe":"Próba pracy na niższej mocy",
                "cycling_risk":"Ryzyko zatrzymania sprężarki","cycling_risk_at_minimum":"Ryzyko zatrzymania przy najniższym ustawieniu",
                "surplus_at_minimum":"Nadwyżka ciepła przy najniższym ustawieniu"}
    CAPACITY_NAMES={"unavailable":"Brak danych do oceny ogrzewania","idle":"Postój sprężarki",
                    "transition":"Rozruch lub zmiana obrotów","unknown_limit":"Nieznana częstotliwość odniesienia",
                    "modulating_sufficient":"Sprężarka moduluje · odchylenie poniżej progu niedoboru",
                    "modulating_shortfall":"Sprężarka moduluje · zasilanie za chłodne",
                    "limited_sufficient":"Przy częstotliwości odniesienia · odchylenie poniżej progu niedoboru",
                    "limited_shortfall":"Przy częstotliwości odniesienia · zasilanie za chłodne"}
    MAX_AGE=60
    PERIOD=30
    EXPERIMENT_LEVELS=(("eco",False),("quiet",False),("quiet",True),("eco",True),("turbo",True),("turbo",False))
    EXPERIMENT_CYCLES=3
    # Up to 36 retained windows, including sensor IDs, and six summaries.
    EXPERIMENT_MAX_BYTES=128*1024
    SIZES={"R101":6,"R141":16,"R201":1,"R241":22}
    def __init__(self,g,learning_path=None):
        self.g=g
        _install_indoor_event(self)
        self.lock=threading.RLock()
        self.serial_lock=threading.RLock()
        self.frames_lock=threading.Lock()
        self.frames={}
        self.control="legacy"
        self.resume_path=Path(learning_path).with_name(".adaptive-owner-v1") if learning_path else None
        self._band6_after=time.monotonic()+210
        self._band6_finished=False
        self.resume_requested=False
        self.resume_mode=None
        self.resume_error=None
        self.load_owner()
        self.reg=Regulator()
        self.learning=Learning(learning_path,g.get("logging"))
        self.capacity_response=CapacityResponse()
        self.heater_reductions=HeaterReductionWatch()
        self.reason_published={}
        self.capacity_learning=CapacityLearning(Path(learning_path).with_name(".adaptive-capacity-v1.json") if learning_path else None)
        self.learning_before=None
        observer_path=Path(learning_path).with_name(".adaptive-hysteresis-v1.json") if learning_path else None
        self.observer=HysteresisObserver(observer_path,g.get("logging"))
        self.report=AdaptiveReport(Path(learning_path).with_name(".adaptive-report-v1.json") if learning_path else None)
        self.operation=OperationMonitor(Path(learning_path).with_name(".adaptive-operation-v1.json") if learning_path else None)
        self.learning.on_record=self.report.learned
        self.thresholds=NativeThresholds(Path(learning_path).with_name(".adaptive-thresholds-v1.json") if learning_path else None)
        self.register_watch=RegisterWatch(Path(learning_path).with_name(".adaptive-register-watch-v1.json") if learning_path else None)
        self.defrost_trace=DefrostTrace(Path(learning_path).with_name(".adaptive-defrost-trace-v1.json") if learning_path else None)
        self.heater_counter=HeaterCounter(Path(learning_path).with_name(".adaptive-heater-counter-v1.json") if learning_path else None)
        # Prior experimental ON marker is diagnostic only after retirement.
        self.heater_marker=Path(learning_path).with_name(".adaptive-heater-owned-v1") if learning_path else None
        self.insights=PassiveInsights()
        self.energy=EnergyMonitor(g,Path(learning_path).with_name('.adaptive-energy-config-v1.json') if learning_path else None)
        self.observer_frames=None
        self.experiment_counts_saved=[0]*len(self.EXPERIMENT_LEVELS)
        self.experiment_metrics=[[] for _ in self.EXPERIMENT_LEVELS]
        self.experiment_watermark=0
        self.experiment_since=None
        self.experiment_idle=None
        self.experiment_initial=None
        self.experiment_path=Path(learning_path).with_name(".adaptive-experiment-v1.json") if learning_path else None
        self.experiment_saved=False
        self.experiment_error=None
        self.experiment_guard_path=Path(learning_path).with_name('.adaptive-experiment-guard-v1.json') if learning_path else None
        self.experiment_guard_error=None
        self.experiment_guard=ExperimentGuard()
        self.experiment_deferred=[None]*len(self.EXPERIMENT_LEVELS)
        self.experiment_recovering=False
        self.continuous_trial=ContinuousTrial(duration=1800)
        self.experiment_continuous=[None]*len(self.EXPERIMENT_LEVELS)
        self.experiment_windows=[[] for _ in self.EXPERIMENT_LEVELS]
        self.load_experiment_guard()
        self.load_experiment()
        if self.resume_mode=="experiment" and (not self.experiment_saved or self.experiment_error):
            self.resume_requested=False
            self.resume_mode=None
        self.partial_saved=self.continuous_trial.checkpoint()
        self.partial_saved_at=None
        self.last_tick=0
        self.pending=None
        self.status={"reason":"Waiting for valid boot telemetry" if self.resume_requested else "Legacy/Manual; no adaptive writes",
                     "reason_pl":"Po uruchomieniu czekam na świeże pomiary pompy" if self.resume_requested else "Adaptive nie steruje teraz pompą","risk":"paused"}
        self.fault=None
        self.invalid_since=None
        self.ready_log_frames=None
        self.ready_log_count=0
        self.idle_frame=None

    def load_experiment(self):
        # Checkpoint is not an actuator owner. Boot always follows load_owner.
        if self.experiment_path is None:
            return
        try:
            if self.experiment_path.is_symlink() or self.experiment_path.stat().st_size>self.EXPERIMENT_MAX_BYTES:
                raise ValueError("invalid experiment checkpoint")
            data=json.loads(self.experiment_path.read_text(encoding="utf-8"))
            if not isinstance(data,dict) or data.get("schema")!=1 or "session" not in data:
                raise ValueError("invalid experiment schema")
            session=data["session"]
            if session is None:
                return
            since,initial=session["since"],session["initial"]
            if (type(since) not in (int,float) or not math.isfinite(since) or not 0<since<=time.time()+60
                    or not isinstance(initial,list) or len(initial)!=2 or initial[0] not in ("eco","quiet","turbo")
                    or type(initial[1]) is not bool):
                raise ValueError("invalid experiment session")
            counts=session.get("counts",[0]*len(self.EXPERIMENT_LEVELS))
            watermark=session.get("watermark",0)
            if (not isinstance(counts,list) or len(counts)!=len(self.EXPERIMENT_LEVELS)
                    or any(type(n) is not int or not 0<=n<=self.EXPERIMENT_CYCLES for n in counts)
                    or type(watermark) not in (int,float) or not math.isfinite(watermark) or watermark<0):
                raise ValueError("invalid experiment progress")
            metrics=session.get("metrics",[[] for _ in self.EXPERIMENT_LEVELS])
            if not isinstance(metrics,list) or len(metrics)!=len(self.EXPERIMENT_LEVELS) or any(not isinstance(g,list) or len(g)>self.EXPERIMENT_CYCLES or any(not isinstance(x,list) or len(x)!=5 or any(v is not None and (type(v) not in (int,float) or not math.isfinite(v)) for v in x) or x[0] is None for x in g) for g in metrics):
                raise ValueError("invalid experiment metrics")
            self.load_experiment_guard_state(session)
            self.experiment_metrics=metrics
            self.experiment_counts_saved=counts
            self.experiment_watermark=watermark
            self.experiment_since=since
            self.experiment_initial=tuple(initial)
            self.experiment_saved=not session.get("finished",False)
            if self.experiment_saved and getattr(self,"resume_mode",None)=="experiment":
                self.continuous_trial.restore(session.get("partial_window"))
                record=self.continuous_trial.resume_record
                if record is not None:
                    group=self.experiment_windows[self.EXPERIMENT_LEVELS.index(tuple(record["context"]))]
                    if record["start"]<since or record["last"]>time.time()+60 or (group and group[-1]["stop"]>record["start"]):
                        self.continuous_trial.reset("invalid_restart_checkpoint")
        except FileNotFoundError:
            pass
        except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError):
            self.experiment_error="Nie można odczytać zapisu eksperymentu"

    def persist_experiment(self,session):
        if session is not None and session.get('since')==self.experiment_since:
            session=dict(session,guard_reference=getattr(getattr(self,'experiment_guard',None),'reference',None),
                         deferred=getattr(self,'experiment_deferred',[None]*len(self.EXPERIMENT_LEVELS)),
                         recovering=bool(getattr(self,'experiment_recovering',False)),
                         continuous=getattr(self,"experiment_continuous",[None]*len(self.EXPERIMENT_LEVELS)),
                         windows=getattr(self,"experiment_windows",[[] for _ in self.EXPERIMENT_LEVELS]),
                         partial_window=self.continuous_trial.checkpoint() if getattr(self,"control",None)=="experiment" or getattr(self,"resume_requested",False) and getattr(self,"resume_mode",None)=="experiment" else None)
        temp=None
        try:
            if self.experiment_path is not None:
                if self.experiment_path.is_symlink():
                    raise ValueError("invalid experiment path")
                fd,temp=tempfile.mkstemp(prefix=".experiment-",dir=self.experiment_path.parent)
                with os.fdopen(fd,"w",encoding="utf-8") as stream:
                    json.dump({"schema":1,"session":session},stream,allow_nan=False)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp,self.experiment_path)
                temp=None
                fd=os.open(str(self.experiment_path.parent),os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            self.experiment_saved=session is not None
            self.experiment_error=None
            self.partial_saved=session.get("partial_window") if session else None
            self.partial_saved_at=time.monotonic()
        except (OSError,ValueError,TypeError):
            self.experiment_error="Nie można zapisać stanu eksperymentu"
            raise SelectionBlocked(self.experiment_error) from None
        finally:
            if temp is not None:
                try:
                    os.unlink(temp)
                except OSError:
                    pass


    def load_experiment_guard(self):
        if self.experiment_guard_path is None:
            return
        try:
            p=self.experiment_guard_path
            if p.is_symlink() or p.stat().st_size>2048:
                raise ValueError("Invalid guard settings file")
            self.experiment_guard=ExperimentGuard(json.loads(p.read_text(encoding="utf-8")))
        except FileNotFoundError:
            pass
        except (OSError,ValueError,TypeError):
            self.experiment_guard_error="Błąd ustawień ochrony; użyto bezpiecznych wartości domyślnych"

    def guard_settings(self):
        return dict(self.experiment_guard.cfg)

    def save_experiment_guard(self,value,expected):
        value=ExperimentGuard.validate(value)
        expected=ExperimentGuard.validate(expected)
        with self.lock:
            if self.pending is not None or self.control=="experiment" or self.guard_settings()!=expected:
                raise SelectionBlocked("Zatrzymaj test, odśwież ustawienia i spróbuj ponownie")
            if value==expected:
                return
            temp=None
            try:
                p=self.experiment_guard_path
                if p is not None:
                    if p.is_symlink():
                        raise ValueError("Invalid guard settings path")
                    fd,temp=tempfile.mkstemp(prefix=".experiment-guard-",dir=p.parent)
                    with os.fdopen(fd,"w",encoding="utf-8") as f:
                        json.dump(value,f,allow_nan=False)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(temp,p)
                    temp=None
                self.experiment_guard.cfg=value
                self.experiment_guard.reset()
                self.experiment_guard_error=None
            except (OSError,ValueError):
                self.experiment_guard_error="Nie można zapisać ustawień ochrony"
                raise SelectionBlocked(self.experiment_guard_error) from None
            finally:
                if temp is not None:
                    try: os.unlink(temp)
                    except OSError: pass

    def load_experiment_guard_state(self,session):
        # Older checkpoints contain no guard metadata.
        ref=session.get("guard_reference")
        deferred=session.get("deferred",[None]*len(self.EXPERIMENT_LEVELS))
        recovering=session.get("recovering",False)
        if ref is not None and not ExperimentGuard.valid_room(ref):
            raise ValueError("Invalid room reference")
        if type(recovering) is not bool or not isinstance(deferred,list) or len(deferred)!=len(self.EXPERIMENT_LEVELS):
            raise ValueError("Invalid guard state")
        for record in deferred:
            if record is None:
                continue
            if not isinstance(record,dict) or set(record)!={"at","outdoor","room","target","two","reason"} or record["reason"] not in ("room_shortfall","water_shortfall"):
                raise ValueError("Invalid deferral")
            for key,lo,hi in (("at",session["since"],time.time()+60),("outdoor",-60,60),("room",5,40),("target",10,65),("two",-10,85)):
                v=record[key]
                if v is None and key in ("outdoor","room"):
                    continue
                if type(v) not in (int,float) or not math.isfinite(v) or not lo<=v<=hi:
                    raise ValueError("Invalid deferral value")
        continuous=session.get("continuous",[None]*len(self.EXPERIMENT_LEVELS))
        if not isinstance(continuous,list) or len(continuous)!=len(self.EXPERIMENT_LEVELS):
            raise ValueError("Invalid continuous trials")
        windows=session.get("windows",[[] for _ in self.EXPERIMENT_LEVELS])
        if (not isinstance(windows,list) or len(windows)!=len(self.EXPERIMENT_LEVELS)
                or any(not isinstance(group,list) or len(group)>6 for group in windows)):
            raise ValueError("Invalid trial windows")
        records=[(record,False) for record in continuous if record is not None]
        records.extend((record,True) for group in windows for record in group)
        for record,partial in records:
            keys={"start","stop","seconds","outdoor_min","outdoor_max","target_min","target_max","room_min","room_max"}
            stats={"run_seconds","idle_seconds","defrost_seconds","transition_seconds","starts","short_cycles","defrosts"}
            if not isinstance(record,dict) or (set(record)-{"capacity","interrupted"}) not in (keys,keys|{"energy"},keys|stats,keys|stats|{"energy"},keys|stats|{"energy","blocks"}) or any(type(record[k]) not in (int,float) or not math.isfinite(record[k]) for k in keys):
                raise ValueError("Invalid continuous trial")
            interrupted=record.get("interrupted",False)
            if type(interrupted) is not bool or interrupted and record.get("energy") is not None:
                raise ValueError("Invalid interrupted window")
            blocks=record.get("blocks",1)
            if type(blocks) is not int or blocks not in (1,6) or partial and blocks!=1:
                raise ValueError("Invalid trial block count")
            if partial and not stats<=set(record):
                raise ValueError("Missing trial statistics")
            if stats<=set(record):
                if any(type(record[k]) not in (int,float) or not math.isfinite(record[k]) or not 0<=record[k]<=record["seconds"] for k in stats):
                    raise ValueError("Invalid trial statistics")
                if any(type(record[k]) is not int for k in ("starts","short_cycles","defrosts")) or record["short_cycles"]>record["starts"]:
                    raise ValueError("Invalid trial counts")
                if abs(sum(record[k] for k in ("run_seconds","idle_seconds","defrost_seconds","transition_seconds"))-record["seconds"])>1:
                    raise ValueError("Invalid trial phase coverage")
            capacity=record.get("capacity")
            if capacity is not None:
                ckeys={"observed_seconds","limited_seconds","limited_deficit_seconds","deficit_k_seconds","fact_hz_seconds","fset_hz_seconds"}
                if not stats<=set(record) or not isinstance(capacity,dict) or set(capacity)!=ckeys or any(type(v) not in (int,float) or not math.isfinite(v) or v<0 for v in capacity.values()):
                    raise ValueError("Invalid capacity statistics")
                if not capacity["limited_deficit_seconds"]<=capacity["limited_seconds"]<=capacity["observed_seconds"]<=record["run_seconds"]+1:
                    raise ValueError("Invalid capacity coverage")
            energy=record.get("energy")
            if energy is not None:
                ekeys={"seconds","kwh","paired_seconds","paired_kwh","net_heat_kwh","defrost_kwh","defrost_heat_kwh",
                       "defrost_seconds","defrost_paired_seconds","paired_fraction","time_fraction","cop_net",
                       "flow_estimated","electricity_estimated"}
                if not isinstance(energy,dict) or set(energy)-{"measurement_source"}!=ekeys or any(type(energy[k]) is not bool for k in ("flow_estimated","electricity_estimated")):
                    raise ValueError("Invalid continuous energy")
                if "measurement_source" in energy and not EnergyMonitor.valid_measurement_source(energy["measurement_source"]):
                    raise ValueError("Invalid COP measurement source")
                for k,v in energy.items():
                    if k in ("flow_estimated","electricity_estimated","measurement_source") or v is None and k in ("cop_net","time_fraction"):
                        continue
                    if type(v) not in (int,float) or not math.isfinite(v):
                        raise ValueError("Invalid continuous energy value")
                if not 0<=energy["paired_seconds"]<=energy["seconds"]<=record["seconds"]+20:
                    raise ValueError("Invalid continuous energy coverage")
            if not (session["since"]<=record["start"]<record["stop"]<=time.time()+60 and
                    (1800<=record["seconds"]<=1865 if partial else 10800<=record["seconds"]<=10800+65*blocks) and
                    (record["seconds"]-20<=record["stop"]-record["start"]<=ContinuousTrial.MAX_WALL_SPAN if interrupted else
                     abs(record["stop"]-record["start"]-record["seconds"])<=20 if blocks==1 else
                     record["stop"]-record["start"]>=record["seconds"]-120) and
                    -60<=record["outdoor_min"]<=record["outdoor_max"]<=60 and
                    (blocks==6 or record["outdoor_max"]-record["outdoor_min"]<=2+1e-6) and
                    10<=record["target_min"]<=record["target_max"]<=65 and
                    (blocks==6 or record["target_max"]-record["target_min"]<=1.0+1e-6) and
                    5<=record["room_min"]<=record["room_max"]<=40 and
                    (blocks==6 or record["room_max"]-record["room_min"]<=.5+1e-6)):
                raise ValueError("Invalid continuous trial range")
        for group in windows:
            if any(a["stop"]>b["start"] for a,b in zip(group,group[1:])):
                raise ValueError("Overlapping trial windows")
        self.experiment_windows=windows
        self.experiment_continuous=continuous
        if not hasattr(self,"continuous_trial"):
            self.continuous_trial=ContinuousTrial(duration=1800)
        self.experiment_deferred=deferred
        self.experiment_recovering=recovering
        if not hasattr(self,"experiment_guard"):
            self.experiment_guard=ExperimentGuard()
        self.experiment_guard.reference=ref

    def save_guard_checkpoint(self):
        counts,watermark=self.experiment_progress()
        metrics=self.experiment_samples()
        self.persist_experiment({"since":self.experiment_since,"initial":list(self.experiment_initial),
                                 "counts":counts,"watermark":watermark,"metrics":metrics})
        self.experiment_counts_saved=counts
        self.experiment_watermark=watermark
        self.experiment_metrics=metrics

    def guard_view(self):
        guard=getattr(self,"experiment_guard",None)
        if guard is None:
            guard=ExperimentGuard()
        return dict(guard.view(),deferred=getattr(self,"experiment_deferred",[None]*len(self.EXPERIMENT_LEVELS)),
                    recovering=getattr(self,"experiment_recovering",False),settings_error=getattr(self,"experiment_guard_error",None))

    def guard_recover(self,s,zone,curve):
        # Safety recovery is a capacity increase only: release FLimit first,
        # then select the native Turbo preset. No demand/target/START/STOP writes.
        if (s.mode,s.relay)==("turbo",False):
            return
        with self.serial_lock:
            current,z,target,_=self.snapshot()
            if (self.activation_reason(current,z,target) is not None or not self.gpio("heatdemandpin")
                    or not self.flag(self.raw("pch")) or (current.mode,current.relay)!=(s.mode,s.relay)
                    or abs(current.target-s.target)>.25 or self.g.get("newframe")):
                return
            running=current.heating and current.hz>0 and current.requested_hz>0
            if not running and not self.idle_snapshot_valid(current,z,target):
                return
            if running and current.supply_temp>=current.target+self.thresholds.model(current)["stop"]["offset"]-self.reg.cfg.stop_margin:
                return
            mode,relay=(current.mode,False) if current.relay else ("turbo",False)
            issued=time.monotonic()
            self.pending=(mode,relay,issued+90,issued)
            self.observer.interrupt("context_changed",time.time())
            self.experiment_idle=None
            self.report_event("issued","Ochrona komfortu: "+mode+" / FLimit OFF")
            if current.relay:
                _,ok=self.g["flimitchange"]("0")
                if ok!="success" or self.gpio("freqlimitpin"):
                    self.fail("experiment recovery FLimit readback mismatch")
            else:
                _,ok=self.g["new_presetchange"](mode)
                if ok is not True:
                    self.fail("experiment recovery preset write not acknowledged")

    def load_owner(self):
        if self.resume_path is None:
            return
        try:
            if self.resume_path.is_symlink() or self.resume_path.stat().st_size>16:
                raise ValueError("invalid owner file")
            saved=self.resume_path.read_text(encoding="ascii").strip()
            if saved not in ("auto","experiment","manual","legacy"):
                raise ValueError("invalid owner")
            self.resume_requested=saved in ("auto","experiment")
            self.resume_mode=saved if self.resume_requested else None
            self.control="manual" if saved in ("auto","experiment","manual") else "legacy"
        except FileNotFoundError:
            pass
        except (OSError,ValueError):
            self.control="manual"
            self.resume_error="Nie można odczytać zapamiętanego trybu; sterowanie ręczne"

    def persist_owner(self,mode):
        if self.resume_path is None:
            self.resume_requested=False
            return
        value=mode if mode in ("auto","experiment","manual") else "legacy"
        temp=None
        try:
            if self.resume_path.is_symlink():
                raise ValueError("invalid owner path")
            fd,temp=tempfile.mkstemp(prefix=".adaptive-owner-",dir=self.resume_path.parent)
            with os.fdopen(fd,"w",encoding="ascii") as stream:
                stream.write(value+"\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp,self.resume_path)
            temp=None
            fd=os.open(str(self.resume_path.parent),os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            self.resume_requested=False
            self.resume_error=None
        except (OSError,ValueError) as e:
            self.resume_requested=False
            self.resume_error="Nie można zapisać trybu na dysku; sprawdź pamięć przed restartem"
            self.g["logging"].error("Adaptive owner persistence failed: %s",type(e).__name__)
            raise SelectionBlocked(self.resume_error) from None
        finally:
            if temp is not None:
                try:
                    os.unlink(temp)
                except OSError:
                    pass

    def resume_auto(self):
        if not self.resume_requested:
            return
        mode=getattr(self,"resume_mode",None) or "auto"
        self.status={"reason":mode+" resume pending","reason_pl":("Eksperyment" if mode=="experiment" else "Auto")+" po restarcie – oczekiwanie na świeże pomiary i normalne CO","risk":"paused"}
        if self.ready_log_count<2:
            return
        try:
            s,zone,curve,_=self.snapshot()
            if self.activation_reason(s,zone,curve) or not self.flag(self.raw("pch")) or not self.gpio("heatdemandpin"):
                return
            with self.frames_lock:
                power=int(self.frames["R101"][1][0])&255
            if not (power&1 and power&4 and not power&2):
                return
        except Exception:
            return
        if mode=="experiment":
            if not self.experiment_saved or self.experiment_error:
                self.persist_owner("manual")
                return
            wall=time.time()
            room=self.fresh_room_sensor("intemp",wall)
            outdoor=self.fresh_room_sensor("outtemp",wall)
            if not ExperimentGuard.valid_room(room) or outdoor is None or not -60<=outdoor<=60:
                return
            # Existing comfort recovery remains in charge if reference is breached.
            saved=self.continuous_trial.checkpoint()
            self.choose("experiment","manual",resume_record=saved)
        else:
            try:
                self.choose("auto","manual")
            except InactiveCircuit:
                # CO can switch off between the boot check and choose's fresh read.
                return
        self.g["logging"].info("Adaptive %s restored after restart; fresh telemetry verified",mode)

    def note(self,key,regs):
        # Separate lock: never hold controller lock in the serial reader.
        with self.frames_lock:
            if len(regs)==self.SIZES[key]:
                now=time.monotonic()
                self.frames[key]=(now,tuple(regs))
                if key in DefrostTrace.BANKS:
                    try:
                        self.defrost_trace.observe(self.frames,now,time.time())
                    except Exception:
                        # Diagnostics must not disrupt ingestion or control.
                        pass
            else:
                self.frames.pop(key,None)
        try:
            _nfw_offer(self)
        except Exception:
            pass

    def raw(self,key):
        return self.g.get("statusdict",{}).get(key,{}).get("value")

    @staticmethod
    def flag(v):
        if v in (True,1,"1","on","ON"):
            return True
        if v in (False,0,"0","off","OFF"):
            return False
        raise ValueError("unknown boolean state")

    @staticmethod
    def number(v):
        if isinstance(v,bool):
            raise ValueError("invalid numeric data")
        n=float(v)
        if not math.isfinite(n):
            raise ValueError("nonfinite data")
        return n

    def gpio(self,pin):
        value=self.g["GPIO"].input(self.g[pin])
        if type(value) is not str or value not in ("0","1"):
            raise ValueError("GPIO readback unavailable: "+pin)
        return value=="1"

    def snapshot(self,frames=None):
        if frames is None:
            with self.frames_lock:
                f=dict(self.frames)
        else:
            f=frames
        now=time.monotonic()
        if set(f)!=set(self.SIZES) or any(not 0<=now-t<=self.MAX_AGE for t,_ in f.values()):
            raise ValueError("waiting for four recent complete frames")
        a,b,c,d=(list(f[k][1]) for k in ("R101","R141","R201","R241"))
        p=self.g["PyHaier"]
        target=self.number(p.GetCHTemp(a))
        water=p.GetTwiTwo(b)
        ci=p.GetCompInfo(d)
        mode=str(p.GetMode(c)).lower()
        if mode not in ("quiet","eco","turbo"):
            raise ValueError("unknown preset readback")
        relay=self.gpio("freqlimitpin")
        power=int(a[0])&255
        heating=bool(power&1 and power&4 and not power&2) and self.gpio("heatdemandpin")
        valve=str(p.Get3way(b)).upper()
        defrost=str(p.GetDefrost(b)).upper()
        frost=str(p.GetAntifreeze(b)).upper()
        # Existing decoders return textual flags; unknown values fail closed.
        if defrost not in ("DEFROST","NORMAL","OFF","ON","0","1","NO DEFROST","NODEFROST","NOT DEFROST"):
            # Cross-check decoded status rather than accepting an unknown token.
            defrost_on=self.flag(self.raw("defrost"))
            if defrost_on!=(defrost=="DEFROST"):
                raise ValueError("defrost disagreement")
        else:
            defrost_on=defrost in ("DEFROST","ON","1")
        frost_on=frost=="ANTIFREEZE" or self.flag(self.raw("antifreeze"))
        override=any(self.flag(self.raw(k)) for k in
                     ("service_set_pump","service_set_heater","antifreeze_custom",
                      "anti_legionella_active","ch_cooling"))
        override=override or frost_on or bool(self.g.get("_dhwwl_active")) or bool(self.g.get("_tz_forcing_flimit"))
        # Guard native CH enable and operating state independently.
        heating=heating and self.flag(self.raw("ch_heating"))
        error=self.number(p.GetError(b))
        if error!=int(error):
            raise ValueError("invalid error")
        s=Sample(now,target,self.number(water[0]),self.number(water[1]),
                 self.number(ci[1]),self.number(ci[0]),mode,relay,heating,
                 defrost_on,True,int(error),valve=="DHW",override)
        zone=self.g["get_temp_zone"](self.number(self.raw("outtemp")))
        if zone not in ("normal","frost","warm"):
            raise ValueError("invalid zone")
        curve=self.number(self.raw("hcurve"))
        if valve not in ("CH","DHW"):
            # Get3way returns '' when both R141 circuit bits are clear.
            # Require independent OFF readbacks before treating that as a normal stop.
            if (valve=="" and not (b[0]&0x0600) and not (power&1)
                    and not self.flag(self.raw("pch")) and not self.flag(self.raw("ch_heating"))
                    and s.hz==s.requested_hz==0 and self.activation_reason(s,zone,curve) is None):
                raise InactiveCircuit("CO wyłączone. Adaptive czeka na ponowne włączenie ogrzewania")
            raise ValueError("unknown valve")
        return s,zone,curve,f["R201"][0]

    def priority(self):
        try:
            s,zone,_,_=self.snapshot()
            return s.dhw or s.defrost or s.override or s.error!=0 or zone!="normal"
        except Exception:
            return True

    def legacy(self,kind,value,zone=None):
        with self.lock:
            # Explicit outdoor-zone presets remain authoritative.
            if self.control in ("legacy","shadow") or zone in ("frost","warm"):
                if zone in ("frost","warm") and self.control=="experiment":
                    self.fail("experiment interrupted by priority zone")
                if zone in ("frost","warm") and self.control=="auto":
                    self.idle_frame=None
                    self.pending=None
                    self.learning.cancel()
                    self.learning_before=None
                    self.reg.reset()
                return self.g["new_presetchange" if kind=="preset" else "flimitchange"](value)
            return ("Adaptive owns output",False if kind=="preset" else "error")

    def priority_write(self,kind,value):
        with self.lock:
            if self.control=="experiment":
                self.fail("experiment interrupted by priority write")
            if self.control=="auto":
                self.idle_frame=None
                self.pending=None
                self.learning.cancel()
                self.learning_before=None
                self.reg.reset()
            return self.g["new_presetchange" if kind=="preset" else "flimitchange"](value)

    def legacy_tick(self,name,*args):
        with self.lock:
            if self.control in ("legacy","shadow"):
                return self.g[name](*args)

    def manual(self,kind,value):
        with self.lock:
            if self.control in ("manual","auto","experiment"):
                if self.priority() or self.pending is not None:
                    return ("Priority operation or pending readback",False if kind=="preset" else "error")
                try:
                    self.persist_owner("manual")
                except SelectionBlocked:
                    self.control="manual"
                    return ("Cannot persist Manual hold",False if kind=="preset" else "error")
                self.control="manual"
                self.idle_frame=None
                self.learning.cancel()
                self.learning_before=None
                self.reg=Regulator()
            return self.g["new_presetchange" if kind=="preset" else "flimitchange"](value)

    @staticmethod
    def activation_reason(s,zone,curve):
        if s.error:
            return "Aktywny błąd pompy"
        if s.dhw:
            return "Trwa grzanie CWU"
        if s.defrost:
            return "Trwa odszranianie"
        if s.override:
            return "Aktywna funkcja ochronna lub serwisowa"
        if zone!="normal":
            return "Wymuszona strefa temperatury zewnętrznej"
        if abs(curve-s.target)>1:
            return "Nastawa pompy różni się od krzywej o ponad 1 K"
        if not (10<=s.target<=65 and -10<=s.supply_temp<=85 and -10<=s.return_temp<=85):
            return "Temperatury poza zakresem regulatora"
        return None

    def choose(self,mode,expected,resume_record=None):
        with self.lock:
            restart_experiment=mode=="experiment_new"
            if restart_experiment:
                mode="experiment"
            if mode not in ("legacy","manual","shadow","auto","experiment") or expected!=self.control:
                raise SelectionBlocked("Stan sterowania zmienił się; odśwież panel")
            if self.pending is not None:
                # Disarm immediately, but do not send competing commands.
                if mode in ("manual","shadow"):
                    self.control="manual"
                    self.heater_reductions.reset()
                    self.resume_requested=False
                    self.persist_owner("manual")
                    return
                raise SelectionBlocked("Oczekiwanie na potwierdzenie poprzedniego polecenia")
            if mode in ("auto","experiment"):
                try:
                    s,zone,curve,_=self.snapshot()
                except InactiveCircuit:
                    raise
                except Exception:
                    raise SelectionBlocked("Brak pełnego, świeżego odczytu pompy lub GPIO") from None
                reason=self.activation_reason(s,zone,curve)
                if reason:
                    raise SelectionBlocked(reason)
                # The Adaptive owner gates legacy CO writers. Stored legacy
                # preset/FLimit policies remain untouched for a return to Legacy.
            # Manual hold must take effect in RAM even if disk is read-only.
            # Do not keep actuating just because the user cannot persist a stop.
            if mode!="auto":
                self.control="manual"
                self.resume_requested=False
                self.learning.cancel()
                self.learning_before=None
                self.reg.reset()
            self.persist_owner("manual" if mode=="experiment" else mode)
            if mode=="experiment" and (restart_experiment or not self.experiment_saved):
                since=time.time()
                initial=(s.mode,s.relay)
                # Persist before allowing any experiment writes.
                self.persist_experiment({"since":since,"initial":list(initial)})
                self.experiment_counts_saved=[0]*len(self.EXPERIMENT_LEVELS)
                self.experiment_metrics=[[] for _ in self.EXPERIMENT_LEVELS]
                self.experiment_watermark=0
                self.experiment_since=since
                self.experiment_initial=initial
                self.experiment_deferred=[None]*len(self.EXPERIMENT_LEVELS)
                self.experiment_recovering=False
                self.experiment_continuous=[None]*len(self.EXPERIMENT_LEVELS)
                self.experiment_windows=[[] for _ in self.EXPERIMENT_LEVELS]
                self.experiment_guard.reference=self.fresh_room_sensor('intemp',time.time())
                self.save_guard_checkpoint()
            self.experiment_guard.reset()
            self.continuous_trial.reset()
            self.control=mode
            if mode=="experiment":
                try:
                    if resume_record is not None and not restart_experiment:
                        self.continuous_trial.restore(resume_record)
                    self.save_guard_checkpoint()
                    self.persist_owner("experiment")
                except SelectionBlocked:
                    self.control="manual"
                    self.continuous_trial.reset()
                    raise
            self.report_event("owner","selected "+mode)
            self.report.interrupt()
            self.capacity_learning.interrupt()
            self.thresholds.interrupt()
            self.observer.interrupt("context_changed",time.time())
            self.experiment_idle=None
            self.learning.cancel()
            self.learning_before=None
            self.fault=None
            self.invalid_since=None
            self.reg=Regulator()
            self.heater_reductions.reset()
            self.idle_frame=None
            self.status={"reason":"control selected: "+mode,"reason_pl":"Wybrany sposób sterowania: "+self.OWNER_NAMES[mode],"risk":"paused"}

    def fail(self,reason):
        self.report_event("fault",reason)
        self.report.interrupt()
        self.thresholds.interrupt()
        self.learning.cancel()
        self.learning_before=None
        self.control="manual"
        try:
            self.persist_owner("manual")
        except SelectionBlocked:
            reason+="; "+str(self.resume_error)
        self.reg=Regulator()
        self.fault=reason
        self.status={"reason":reason,"reason_pl":self.display_reason(None,reason),"risk":"paused"}
        self.g["logging"].warning("Adaptive modulation disarmed: %s",reason)

    @staticmethod
    def display_reason(s,reason):
        # Presentation only: never change the decision, thresholds or timing.
        labels={
            "hold: settling, balanced or recovering":"Adaptive utrzymuje poziom mocy i obserwuje temperatury",
            "external control owns outputs":"Ustawieniami pompy steruje inny tryb",
            "unknown preset or relay":"Nie udało się odczytać trybu pompy lub stanu ogranicznika",
            "experiment interrupted by priority zone":"Test przerwany przez priorytetową strefę temperatury zewnętrznej",
            "experiment interrupted by priority write":"Test przerwany przez polecenie o wyższym priorytecie",
            "command readback unavailable":"Brak odczytu potwierdzającego polecenie",
            "command readback did not match":"Pompa odczytała inne ustawienie niż wysłane",
            "telemetry lost; manual hold":"Brak aktualnych pomiarów. Adaptive przeszedł na sterowanie ręczne",
            "controller exception":"Błąd regulatora. Adaptive przeszedł na sterowanie ręczne",
            "waiting for four recent complete frames":"Oczekiwanie na komplet świeżych danych z pompy",
            "unknown boolean state":"Nieznany stan sygnału pompy",
            "unknown valve":"Nie udało się ustalić położenia zaworu CO/CWU",
            "defrost disagreement":"Odczyty stanu odszraniania są niespójne",
            "unknown preset readback":"Nie udało się odczytać trybu pompy",
            "invalid numeric data":"Nieprawidłowa wartość w pomiarach pompy",
            "nonfinite data":"Brak poprawnej wartości liczbowej w pomiarach pompy",
            "invalid error":"Nie udało się odczytać kodu błędu pompy",
            "hold: inverter ramping down":"Falownik już obniża częstotliwość zadaną i rzeczywistą",
            "hold: stabilizing after start or change":"Trwa stabilizacja po starcie lub zmianie poziomu",
            "hold: learned lower capacity shortfall":"Pominięto próbę redukcji – niższy poziom wcześniej nie pokrywał zapotrzebowania",
            "hold: supply recovering":"Temperatura zasilania zbliża się do nastawy",
            "hold: supply sufficient":"Temperatura zasilania wystarcza przy tej nastawie",
            "hold: shortfall criteria not met":"Zasilanie poniżej nastawy – kryteria zwiększenia mocy jeszcze niespełnione",
            "hold: previous reduction failed":"Trwa blokada ponownej redukcji po nieudanej próbie",
            "confirming shortfall":"Potwierdzanie utrzymującego się niedoboru",
            "confirming cycling_risk":"Potwierdzanie ryzyka zatrzymania sprężarki",
            "confirming surplus":"Potwierdzanie nadwyżki ciepła",
            "confirming efficiency_probe":"Potwierdzanie warunków do próby niższego poziomu",
            "reduce before overshoot":"Zmniejszenie dostępnej mocy przed przekroczeniem progu",
            "probe lower capacity":"Próba niższego poziomu mocy",
            "capacity boundary or restriction":"Osiągnięto granicę dostępnych poziomów mocy",
            "minimum available envelope; native modulation or stop":"Najniższy poziom – dalszą modulacją steruje pompa",
            "increase available capacity":"Potwierdzony niedobór – zwiększenie dostępnej mocy",
            "restore previous capacity; reduction failed":"Powrót do poprzedniej mocy po nieskutecznej redukcji",
        }
        message, separator, extra=reason.partition("; ")
        if reason in labels or message in labels:
            return labels.get(reason) or labels[message]+separator+extra
        if "FLimit" in message and "readback mismatch" in message:
            return "Odczyt ogranicznika częstotliwości (FLimit) różni się od wysłanego ustawienia"+separator+extra
        if "preset write not acknowledged" in message:
            return "Pompa nie potwierdziła zmiany trybu pracy"+(separator+extra if extra and extra!="waiting for readback" else "")
        if reason=="collecting samples":
            return "Zbieranie pomiarów – oczekiwanie na stabilny odczyt"
        if reason!="paused: operating state or data invalid":
            return reason
        if s is None:
            return "Regulacja wstrzymana. Warunki pracy lub pomiary nie pozwalają na decyzję"
        values=(s.now,s.target,s.return_temp,s.supply_temp,s.hz,s.requested_hz)
        if not s.fresh or not all(type(v) in (int,float) and math.isfinite(v) for v in values):
            return "Brak aktualnych lub poprawnych pomiarów"
        if not (10<=s.target<=65 and -10<=s.return_temp<=85 and -10<=s.supply_temp<=85) or min(s.hz,s.requested_hz)<0:
            return "Pomiary poza zakresem regulatora"
        if s.error:
            return "Aktywny błąd pompy"
        if s.defrost:
            return "Odszranianie – regulacja wstrzymana"
        if s.dhw:
            return "Grzanie CWU – regulacja CO wstrzymana"
        if s.override:
            return "Aktywna funkcja ochronna lub serwisowa"
        if s.hz==0:
            return "Postój sprężarki – oczekiwanie na wznowienie ogrzewania"
        if s.requested_hz==0:
            return "Pompa kończy pracę – oczekiwanie na wznowienie ogrzewania"
        if not s.heating:
            return "Brak aktywnego ogrzewania CO"
        return "Oczekiwanie na poprawny stan pracy pompy"

    def idle_snapshot_valid(self,s,zone,curve):
        # A stopped compressor is not necessarily a stopped heating system.
        # Require CH enabled (R101 + pch), not ch_heating (active operation)
        # or heat demand GPIO. Real idle telemetry reports ch_heating=off.
        # Never change mode in cooling, off, DHW, protection or priority zones.
        with self.frames_lock:
            stamp,frame=self.frames["R101"]
            idle_stamp=self.frames["R241"][0]
        power=int(frame[0])&255
        return (self.activation_reason(s,zone,curve) is None and s.fresh
                and s.hz==0 and s.requested_hz==0
                and bool(power&1 and power&4 and not power&2)
                and self.flag(self.raw("pch"))
                and 0<=time.monotonic()-stamp<=self.MAX_AGE
                and 0<=time.monotonic()-idle_stamp<=self.MAX_AGE)

    # Private installation is selected by an opaque digest of two completed
    # local CH journals. No new remote action, credentials or profile data.
    _BAND6_SITE = "653ccfa47c9e3829038baa0200d026e072cfc3a3e709de0d6df37dd697fe4c58"
    _BAND6_MARK = ".adaptive-curve-band6-v1.json"
    _BAND6_START = 1798210800  # 2026-12-25 15:00 UTC
    _BAND6_END = 1798308000    # 2026-12-26 18:00 UTC, no late migration

    def _band6_site_matches(self):
        import hashlib
        if not hasattr(self, "_ch_minus_lease") or not hasattr(self, "_ch_lease"):
            return False
        rows = (self._ch_minus_lease.report(), self._ch_lease.plus_report())
        if any(r.get("state") != "done" or r.get("result") != "base_confirmed"
               for r in rows):
            return False
        events = [[r.get(k) for k in ("started", "confirmed", "return_ack")] for r in rows]
        if not all(_ac03_num(x) for row in events for x in row):
            return False
        data = json.dumps(events, separators=(",", ":")).encode("ascii")
        return hashlib.sha256(data).hexdigest() == self._BAND6_SITE

    def _band6_claim(self, wall):
        # Durable exclusive claim before the transaction. An interrupted or
        # failed attempt must never retry over an operator's later change.
        marker = self.resume_path.with_name(self._BAND6_MARK)
        try:
            fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w") as out:
            json.dump({"claimed_at": wall, "band": 10, "from": 29, "to": 28}, out)
            out.flush()
            os.fsync(out.fileno())
        directory = os.open(marker.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return True

    def _band6_once(self, goal):
        # Called under the runtime lock after two distinct idle observations.
        # Let the normal startup check and Auto resume complete first.
        if self._band6_finished or time.monotonic() < self._band6_after:
            return
        try:
            wall = time.time()
            if wall >= self._BAND6_END:
                self._band6_finished = True
                return
            if (wall < self._BAND6_START or self.resume_path is None
                    or self.control != "auto" or self.resume_requested or self.resume_error
                    or self.fault is not None or self.pending is not None
                    or self.ready_log_count < 3 or not self._band6_site_matches()):
                return
            with self.serial_lock:
                try:
                    current, zone, curve, _ = self.snapshot()
                except (ValueError, InactiveCircuit):
                    return
                if (not self.idle_snapshot_valid(current, zone, curve)
                        or (current.mode, current.relay) != goal or self.g.get("newframe")
                        or self.flag(self.raw("pdhw")) or current.target != curve
                        or self.heater_view().get("state") is not False):
                    return
                expected = self.curve_settings()
                outside = self.fresh_room_sensor("outtemp", wall)
                if outside is None:
                    return
                band = _ac03_raw_band(outside)
                matches = (expected and expected["mode"] == self.g.get("heatingcurve") == "manual"
                           and _AC03_BOUNDS[9:11] == (6, 8)
                           and _ac03_points(expected["points"]) == tuple(map(float, self.g["hcman"]))
                           and expected["points"][9] >= 29 and expected["points"][10] == 29
                           and expected["points"][11] <= 28)
                if matches and expected["points"][band] != curve:
                    return
                if not self._BAND6_START <= time.time() < self._BAND6_END:
                    return
                self._band6_finished = True
                if not self._band6_claim(wall):
                    return
                if not matches:
                    self.g["logging"].warning("CH_BAND6 skipped: changed curve")
                    return
                # The durable claim can block on slow storage. Recheck idle
                # before changing the file. A lost window consumes the claim.
                fresh, z, actual, _ = self.snapshot()
                if (not self._BAND6_START <= time.time() < self._BAND6_END
                        or not self.idle_snapshot_valid(fresh, z, actual)
                        or (fresh.mode, fresh.relay) != goal or self.g.get("newframe")
                        or self.flag(self.raw("pdhw")) or fresh.target != actual or actual != curve
                        or self.heater_view().get("state") is not False):
                    self.g["logging"].warning("CH_BAND6 skipped: changed idle condition")
                    return
                value = dict(expected, points=expected["points"][:])
                value["points"][10] = 28.0
                self.save_curve(value, expected, band6_once=True)
        except Exception:
            self._band6_finished = True
            self.g["logging"].exception("CH_BAND6 stopped; check configuration before any retry")

    @staticmethod
    def _band6_edit(original, before, expected, value):
        # Keep the original text, other keys, comments and other 13 tokens.
        import re
        points = expected["points"][:]
        if expected["mode"] != "manual" or points[10] != 29:
            raise SelectionBlocked("CH_BAND6 precondition failed")
        points[10] = 28.0
        if value != dict(expected, points=points):
            raise SelectionBlocked("CH_BAND6 unexpected change")
        raw = before["hcman"]
        if "\n" in raw or "\r" in raw:
            raise SelectionBlocked("CH_BAND6 multiline value")
        fields = raw.split(",")
        if len(fields) != 14 or list(map(float, fields)) != expected["points"]:
            raise SelectionBlocked("CH_BAND6 ambiguous curve")
        fields[10] = fields[10].replace(fields[10].strip(), "28.0", 1)
        new = ",".join(fields)
        expr = r"(?im)^([ \t]*hcman[ \t]*[=:][ \t]*)" + re.escape(raw) + r"(?=[ \t]*\r?$)"
        text, count = re.subn(expr, lambda match: match[1] + new, original.decode("utf-8"))
        if count != 1:
            raise SelectionBlocked("CH_BAND6 missing or duplicated key")
        return text.encode("utf-8"), {"hcman": new}

    def prepare_idle(self,s,zone,curve):
        # Only called in Auto/Shadow, before the normal running policy.
        # Two distinct consecutive stopped samples; one output per command.
        # Native compressor start/stop, setpoint and demand remain untouched.
        if not self.idle_snapshot_valid(s,zone,curve):
            self.idle_frame=None
            return False
        with self.frames_lock:
            frame=self.frames["R241"][0]
        previous=self.idle_frame
        self.idle_frame=frame
        self.learning.cancel()
        self.learning_before=None
        self.reg.reset()
        (mode,relay),basis=self.capacity_learning.startup_choice(s,self.fresh_room_sensor("outtemp",time.time()))
        goal=(mode,relay)
        actual=s.mode+("+FLimit" if s.relay else "")
        proposed=mode+("+FLimit" if relay else " / OFF")
        label=mode.capitalize()+(" + FLimit" if relay else " / FLimit OFF")
        reason="Postój sprężarki – przygotowanie "+label
        if (s.mode,s.relay)==goal:
            if self.control=="auto" and previous is not None and 0<frame-previous<=self.MAX_AGE:
                self._band6_once(goal)
            reason="Postój sprężarki – "+label+" gotowe do startu"
        elif previous is None or not 0<frame-previous<=self.MAX_AGE:
            reason="Postój sprężarki – potwierdzanie postoju przed przygotowaniem"
        reason+=" · "+{"default":"ustawienie domyślne","no_valid_alternative":"brak potwierdzonej alternatywy","learned":"dobór z historii"}[basis]
        model=self.thresholds.model(s)
        if model["start_margin"] is not None and (model["start_margin"]<=0.5 or model["start_eta_min"] is not None and model["start_eta_min"]<=5):
            reason+=" · zbliża się prognozowany START"
        self.status={"reason":"idle startup preparation","reason_pl":reason,
                     "risk":"paused","actual":actual,"proposed":proposed,"startup_basis":basis,
                     "target":s.target,"return_temp":s.return_temp,"stop_target":model["stop_target"],
                     "supply_temp":s.supply_temp,"stop_sensor":"two","stop_margin":model["stop_target"]-s.supply_temp,"down_confirm":self.reg.cfg.down_confirm,
                     "surplus_band":self.reg.cfg.surplus_band}
        if self.control!="auto" or (s.mode,s.relay)==(mode,relay) or previous is None or not 0<frame-previous<=self.MAX_AGE:
            return True
        # Preserve a near-complete STOP observation for at most one tick
        # if both water sensors are still well above the predicted START.
        # Native restart remains independent; skip this hold near START.
        edge=self.thresholds.pending
        if edge is not None and not edge[5] and edge[6] and 30<=s.now-edge[1]<60 and min(s.return_temp,s.supply_temp)>=model["start_target"]+2 and (model["start_eta_min"] is None or model["start_eta_min"]>5):
            self.status["reason_pl"]="Postój – potwierdzanie progu STOP przed przygotowaniem"
            return True
        with self.serial_lock:
            try:
                current,z,actual_target,_=self.snapshot()
            except InactiveCircuit:
                return True
            if (not self.idle_snapshot_valid(current,z,actual_target)
                    or (current.mode,current.relay)!=(s.mode,s.relay)
                    or abs(current.target-s.target)>0.25 or self.g.get("newframe")):
                return True
            # Recheck the learned goal with fresh telemetry before any write.
            fresh_goal,_=self.capacity_learning.startup_choice(current,self.fresh_room_sensor("outtemp",time.time()))
            if fresh_goal!=goal:
                return True
            # One output at a time: enable limit before changing preset,
            # disable it only after the requested preset is confirmed.
            # Do not train the running policy on changes made at zero Hz.
            if goal[1] and not current.relay:
                mode,relay=current.mode,True
            elif current.mode!=goal[0]:
                mode,relay=goal[0],current.relay
            else:
                mode,relay=current.mode,goal[1]
            issued=time.monotonic()
            self.pending=(mode,relay,issued+90,issued)
            self.report_event("issued","idle: "+mode+" / FLimit "+str(relay))
            if relay!=current.relay:
                _,ok=self.g["flimitchange"](str(int(relay)))
                if ok!="success" or self.gpio("freqlimitpin")!=relay:
                    self.fail("idle FLimit GPIO readback mismatch")
            else:
                _,ok=self.g["new_presetchange"](mode)
                if ok is not True:
                    self.fail("idle preset write not acknowledged")
            self.g["logging"].info("Adaptive idle preparation issued: %s / FLimit %s",mode,relay)
        return True

    def report_event(self,kind,detail):
        try:
            self.report.event(kind,self.control,detail)
        except Exception:
            pass

    def report_view(self):
        with self.lock:
            data=self.report.snapshot()
            data["capacity_learning"]=self.capacity_learning.summary()
            # Do not present an old sampled run as a currently running compressor.
            if self.report.last is None or not 0<=time.monotonic()-self.report.last[0]<=65:
                data["current_streak"]=None
            rows=[]
            for key,value in self.learning.rows.items():
                a,b,c,d=map(int,key.split(":"))
                score=value["score"]
                learned=value["n"]>=3
                rows.append(dict(value,context=key,outdoor_band=a*5,target_band=b*3,
                    transition=data["levels"][c]+" → "+data["levels"][d],tuned=learned,
                    down_confirm=90-30*score if learned else 90,
                    surplus_band=1.5-.5*score if learned else 1.5,
                    early_surplus=2.5-.5*score if learned else 2.5,
                    forecast_min=3+.5*score if learned else 3))
            data["learning"]={"contexts":len(rows),"capacity":self.learning.MAX_CONTEXTS,
                "observations":sum(v["n"] for v in rows),"unsaved":self.learning.dirty,
                "storage_error":self.learning.storage_error,"rows":sorted(rows,key=lambda x:x["last"],reverse=True)}
            try:
                data["learning"]["saved_at"]=self.learning.path.stat().st_mtime if self.learning.path and self.learning.path.exists() else None
            except OSError:
                data["learning"]["saved_at"]=None
            data["experiment_comparison"]=self.experiment_comparison()
            data["diagnostics"]=self.diagnostic_summary()
            data["energy"]=self.energy.summary()
            data["curve_advice"]=self.energy.curve_advice(self.curve_settings(), self.control)
            data["curve_comparison"]=self.energy.curve_comparison()
            data["curve_shadow_report"]=_ac04_report(self)
            data["diagnostic_advisors"]=_da_report(self)
            data["operation_24h"]=self.operation.summary(time.time())
            data["thresholds"]=self.thresholds.summary()
            data["register_watch"]=self.register_watch.summary(time.monotonic())
            data["defrost_trace"]=self.defrost_trace.summary()
            watch=_nfw_summary(self)
            watch["defrost_research"]=getattr(getattr(self,"_defrost_research",None),"view",None)
            data["defrost_trace"]["native_frame_watch"]=watch
            data["heater_counter"]=self.heater_view()
            data["capacity_responses"]=[]
            for event in data["events"]:
                detail=event["detail"]
                if event["kind"]=="owner" and detail.startswith("selected "):
                    event["detail_pl"]="Wybrany sposób sterowania: "+self.OWNER_NAMES.get(detail[9:],detail[9:])
                elif event["kind"]=="fault":
                    event["detail_pl"]=self.display_reason(None,detail)
                elif event["kind"] in ("issued","confirmed"):
                    fields=detail.split(" | ")
                    if len(fields)==3 and fields[2].startswith("Two "):
                        fields[1]=self.display_reason(None,fields[1])
                        fields[2]=fields[2].replace("Two ","zasilanie ").replace(" / target ","°C, zadana ")+"°C"
                    event["detail_pl"]=" · ".join(fields).replace("idle: ","Podczas postoju: ").replace("FLimit False","limit wyłączony").replace("FLimit True","limit włączony").replace("actual/requested","częstotliwość rzeczywista/zadana")
                elif event["kind"]=="learning" and " score=" in detail:
                    context,score=detail.rsplit(" score=",1)
                    result={"-1":"po redukcji zabrakło ciepła","0":"bez wyraźnej przewagi","1":"po redukcji pozostała nadwyżka lub ryzyko zatrzymania"}
                    if score in result:
                        event["detail_pl"]="Wynik próby: "+result[score]+". Grupa pomiarów: "+context
                if event["kind"]=="capacity_response":
                    try:
                        record=json.loads(event["detail"])
                        if isinstance(record,dict):
                            data["capacity_responses"].append(dict(record,at=event["at"]))
                            stage={"before":"przed zmianą","+5min":"5 min po zmianie","+15min":"15 min po zmianie"}.get(record.get("stage"))
                            if stage:
                                event["detail_pl"]="Pomiar "+stage+". Wyniki w tabeli reakcji po zwiększeniu mocy."
                    except ValueError:
                        pass
            data["capacity_effects"]=summarize_capacity_effects(data["capacity_responses"])
            try:
                _unified_history = getattr(self, "_diagnostic_advisors", None)
                _unified_rows = tuple(_unified_history.rows) if _unified_history is not None else ()
                data["unified_shadow"] = _unified_build(data, _unified_rows, time.monotonic())
            except Exception:
                data["unified_shadow"] = {"schema": 1, "diagnostic_only": True,
                    "write_authorized": False, "power": {"status": "hold", "reason": "projection_unavailable"}}
            data["unified_shadow_history"] = _uh_report(self, time.monotonic())
            return data

    def register_view(self):
        # Independent of the selected regulator mode; only cached Modbus frames.
        with self.lock:
            now=time.monotonic()
            with self.frames_lock:
                f=dict(self.frames)
            fresh=set(f)==set(self.SIZES) and all(0<=now-t<=self.MAX_AGE for t,_ in f.values())
            decoded=RegisterWatch.decode_registers({k:list(v) for k,(_,v) in f.items()}) if fresh else {"rows":[],"signals":[]}
            data=self.register_watch.summary(now)
            return dict(decoded, fresh=fresh and bool(decoded["rows"]), events=data["events"],
                        saved_at=data["saved_at"], unsaved=data["unsaved"], storage_error=data["storage_error"],
                        limit=data["limit"])

    def heater_view(self):
        data=self.heater_counter.summary(time.monotonic())
        # Do not silently write OFF or delete a prior ownership marker.
        # It is evidence of a possible historical manual request, not proof.
        connection="unknown"
        if self.heater_marker is not None:
            try:
                path=self.heater_marker.with_name(".adaptive-heater-connection")
                if path.is_file() and not path.is_symlink() and path.stat().st_size<=32:
                    value=path.read_text(encoding="ascii").strip()
                    if value in ("connected","disconnected"):
                        connection=value
            except (OSError,ValueError):
                pass
        data["connection"]=connection
        data["power_kw"]=0 if connection=="disconnected" else None
        data["previous_request_marker"]=bool(self.heater_marker and
            (self.heater_marker.exists() or self.heater_marker.is_symlink()))
        return data

    def publish_reason(self,now):
        base=self.g.get("mqtt_topic")
        if not base:
            return
        reason=self.status.get("reason_pl") or self.status.get("reason")
        if not reason:
            return
        clients=list(self.g.get("services",[]))
        self.reason_published={c:v for c,v in self.reason_published.items() if c in clients}
        for client in clients:
            try:
                if not client.is_connected():
                    self.reason_published.pop(client,None)
                    continue
                prev=self.reason_published.get(client)
                if prev and prev[0]==reason and now-prev[1]<60:
                    continue
                result=client.publish(base.rstrip("/")+"/diagnostics/adaptive/reason",reason[:255],qos=1,retain=False)
                if result.rc==0:
                    self.reason_published[client]=(reason,now)
            except Exception:
                pass

    def observe_heater(self,now):
        # Count only fresh, distinct R141 samples; no additional RS485 traffic.
        try:
            with self.frames_lock:
                stamp,frame=self.frames.get("R141",(None,None))
            self.heater_counter.observe(frame,stamp,time.monotonic(),time.time())
            self.heater_counter.save_if_due(now)
            d=self.heater_counter.summary(time.monotonic())
            if d["state"] is None or d["storage_error"]:
                return
            base=str(self.g.get("mqtt_topic","")).rstrip("/")
            if not base:
                return
            for client in list(self.g.get("services",[])):
                try:
                    if client.is_connected():
                        for key,value in (("starts",d["starts"]),("seconds",d["seconds"])):
                            client.publish(base+"/diagnostics/heater/"+key,str(value),qos=0,retain=False)
                except Exception:
                    pass
        except Exception:
            pass

    def observe_registers(self,now):
        # Independent from CO eligibility and owner. No extra bus transactions.
        try:
            with self.frames_lock:
                f=dict(self.frames)
            if set(f)!=set(self.SIZES):
                self.register_watch.interrupt()
                return
            stamps=tuple(f[k][0] for k in self.SIZES)
            frames={k:f[k][1] for k in self.SIZES}
            context={k:self.raw(k) for k in RegisterWatch.CONTEXT}
            self.register_watch.observe(frames,stamps,context,time.monotonic(),time.time())
        except Exception:
            self.register_watch.interrupt()
        finally:
            try:
                self.register_watch.save_if_due(now)
            except Exception:
                pass

    def observe_hysteresis(self):
        # Separate from regulation; failures must never influence commands.
        try:
            with self.frames_lock:
                frames=dict(self.frames)
            s,zone,curve,_=self.snapshot(frames)
            stamps=tuple(frames[k][0] for k in ("R101","R141","R201","R241"))
            power=int(frames["R101"][1][0])&255
            if self.observer_frames is not None and not all(a>b for a,b in zip(stamps,self.observer_frames)):
                if max(stamps)-min(stamps)>self.MAX_AGE:
                    self.insights.interrupt()
                    self.operation.interrupt()
                    self.observer.interrupt("frame_gap",time.time())
                    self.thresholds.interrupt()
                    self.report.interrupt()
                return
            self.observer_frames=stamps
            try:
                self.observe_building(s,time.monotonic())
            except Exception:
                self.building_previous=None
            co_enabled=bool(power&1 and power&4 and not power&2) and self.flag(self.raw("pch"))
            demand=self.gpio("heatdemandpin")
            eligible=self.activation_reason(s,zone,curve) is None and co_enabled and demand
            reason=("fault" if s.error else "dhw" if s.dhw else "defrost" if s.defrost else
                    "protection" if s.override else "priority_zone" if zone!="normal" else
                    "target_mismatch" if abs(curve-s.target)>1 else "co_disabled" if not co_enabled else
                    "no_demand" if not demand else "pending_write" if self.pending is not None else "invalid_sample")
            try:
                outdoor=self.number(self.raw("outtemp"))
            except (TypeError,ValueError):
                outdoor=None
            wall=time.time()
            try:
                self.capacity_learning.observe(s,self.fresh_room_sensor("outtemp",wall),eligible and self.pending is None,wall)
            except Exception:
                self.capacity_learning.interrupt()
            try:
                # A4A is an observed controller flag, not a current measurement.
                hstamp,hframe=frames["R141"]
                heater=bool(hframe[3]&0x0100) if 0<=time.monotonic()-hstamp<=self.MAX_AGE else None
                self.insights.observe(s,co_enabled,self.fresh_room_sensor("intemp",wall),self.fresh_room_sensor("outtemp",wall),heater=heater)
            except Exception:
                self.insights.interrupt()
            try:
                self.operation.observe(s,wall,co_enabled)
            except Exception:
                self.operation.interrupt()
            # Do not discard ordinary Auto modulation or pending writes from
            # performance cycles. Strict hysteresis keeps its old rules.
            try:
                self.report.observe(s,self.control,eligible,wall,outdoor)
            except Exception:
                self.report.interrupt()
            self.observer.observe(s,"manual" if self.control=="experiment" and self.experiment_recovering else self.control,eligible and self.pending is None,wall,outdoor=outdoor,reason=reason)
            try:
                self.thresholds.observe(s,eligible and self.pending is None,wall,self.control)
            except Exception:
                self.thresholds.interrupt()
        except Exception:
            self.building_previous=None
            self.insights.interrupt()
            self.operation.interrupt()
            self.observer.interrupt("telemetry_unavailable",time.time())
            self.capacity_learning.interrupt()
            self.report.interrupt()
            self.thresholds.interrupt()
        finally:
            try:
                self.checkpoint_experiment_progress()
            except SelectionBlocked:
                pass
            self.observer.save_if_due(time.monotonic())
            try:
                self.report.save_if_due(time.monotonic())
                self.thresholds.save_if_due(time.monotonic())
                self.operation.save_if_due(time.monotonic())
            except Exception:
                pass

    def experiment_progress(self):
        counts=list(self.experiment_counts_saved)
        watermark=self.experiment_watermark
        if self.experiment_since is not None:
            for row in self.observer.rows:
                c=row["context"]
                at=row["start"]["at"]
                if c[0]=="experiment" and at>=self.experiment_since and at>self.experiment_watermark:
                    pair=tuple(c[1:3])
                    if pair in self.EXPERIMENT_LEVELS:
                        i=self.EXPERIMENT_LEVELS.index(pair)
                        counts[i]=min(self.EXPERIMENT_CYCLES,counts[i]+1)
                        watermark=max(watermark,at)
        return counts,watermark

    def experiment_samples(self):
        samples=[list(group) for group in self.experiment_metrics]
        for r in self.observer.rows:
            if self.experiment_since is None or r["context"][0]!="experiment" or r["start"]["at"]<self.experiment_since:
                continue
            pair=tuple(r["context"][1:3])
            if pair not in self.EXPERIMENT_LEVELS:
                continue
            group=samples[self.EXPERIMENT_LEVELS.index(pair)]
            at=r["start"]["at"]
            existing=next((x for x in group if x[0]==at),None)
            if existing is not None:
                outdoor=r.get("stop",{}).get("outdoor")
                if existing[4] is None and isinstance(outdoor,list) and outdoor and outdoor[0] is not None:
                    group[group.index(existing)]=existing[:4]+[outdoor[0]]
                continue
            if len(group)>=self.EXPERIMENT_CYCLES:
                continue
            stop=r.get("stop",{})
            if "two" not in stop or "twi" not in stop:
                continue
            group.append([at,r.get("run_seconds"),stop.get("fact",[None])[0],
                          stop["two"][0]-stop["twi"][0],stop.get("outdoor",[None])[0] if isinstance(stop.get("outdoor"),list) else stop.get("outdoor")])
        return samples

    @staticmethod
    def combine_trial_windows(group):
        # Sum measured windows, never count gaps as operating time.
        result={"start":group[0]["start"],"stop":group[-1]["stop"],"blocks":len(group)}
        for k in ("seconds","run_seconds","idle_seconds","defrost_seconds","transition_seconds","starts","short_cycles","defrosts"):
            result[k]=sum(w[k] for w in group)
        for k in ("outdoor","room","target"):
            result[k+"_min"]=min(w[k+"_min"] for w in group)
            result[k+"_max"]=max(w[k+"_max"] for w in group)
        capacity=[w["capacity"] for w in group if w.get("capacity") is not None]
        if capacity:
            result["capacity"]={k:sum(c[k] for c in capacity) for k in capacity[0]}
        energy=[w["energy"] for w in group if w.get("energy") is not None]
        result["energy"]=None
        if energy:
            keys=("seconds","kwh","paired_seconds","paired_kwh","net_heat_kwh","defrost_kwh","defrost_heat_kwh",
                  "defrost_seconds","defrost_paired_seconds")
            totals={k:sum(e[k] for e in energy) for k in keys}
            e=EnergyMonitor.net_result(totals,result["seconds"])
            e["flow_estimated"]=any(x["flow_estimated"] for x in energy)
            e["electricity_estimated"]=any(x["electricity_estimated"] for x in energy)
            # Missing/changed source provenance or mixed weather means descriptive
            # energy only, not a comparable COP.
            source=energy[0].get("measurement_source")
            if source is not None and all(x.get("measurement_source")==source for x in energy):
                e["measurement_source"]=source
            if (len(energy)!=len(group) or "measurement_source" not in e
                    or any(x["cop_net"] is None for x in energy)
                    or result["outdoor_max"]-result["outdoor_min"]>2
                    or result["target_max"]-result["target_min"]>1):
                e["cop_net"]=None
            result["energy"]=e
        return result

    def experiment_comparison(self):
        from statistics import median
        counts=self.experiment_counts()
        result=[]
        for i,(pair,rows) in enumerate(zip(self.EXPERIMENT_LEVELS,self.experiment_samples())):
            def med(index):
                values=[r[index] for r in rows if r[index] is not None]
                return median(values) if values else None
            result.append({"mode":pair[0],"flimit":pair[1],"completed":counts[i],
                "retained":len(rows),"run_seconds":med(1),"stop_fact":med(2),
                "stop_delta":med(3),"outdoor":med(4),
                "short_cycles":sum(1 for r in rows if r[1] is not None and 0<r[1]<600),
                "duration_samples":sum(1 for r in rows if r[1] is not None),
                "deferred":getattr(self,"experiment_deferred",[None]*len(self.EXPERIMENT_LEVELS))[i],
                "continuous":getattr(self,"experiment_continuous",[None]*len(self.EXPERIMENT_LEVELS))[i],
                "windows":getattr(self,"experiment_windows",[[] for _ in self.EXPERIMENT_LEVELS])[i],
                "quality":"complete" if len(rows)>=self.EXPERIMENT_CYCLES else "continuous" if getattr(self,"experiment_continuous",[None]*len(self.EXPERIMENT_LEVELS))[i] is not None else "partial"})
        groups=self.experiment_samples()
        outdoor=[sample[4] for rows in groups for sample in rows if sample[4] is not None]
        spread=max(outdoor)-min(outdoor) if len(outdoor)>=2 else None
        complete=all(r["quality"]=="complete" and r["completed"]>=self.EXPERIMENT_CYCLES and r["duration_samples"]==self.EXPERIMENT_CYCLES for r in result)
        comparable=complete and len(outdoor)==len(result)*self.EXPERIMENT_CYCLES and spread is not None and spread<=2
        observations=[]
        if comparable:
            longest=max(r["run_seconds"] for r in result)
            # Describe a measured property, never infer efficiency or change control.
            labels=[r["mode"]+(" + FLimit" if r["flimit"] else " / FLimit OFF") for r in result if r["run_seconds"]==longest]
            observations.append("Najdłuższa mediana cyklu: "+", ".join(labels)+" ("+str(round(longest/60,1))+" min).")
            observations.append("Nie kontrolowano zysków cieplnych, energii ani nastawy w całej sesji; to nie ranking sprawności.")
        else:
            observations.append("Nie wyznaczono zwycięzcy: potrzeba pełnych czasów pracy i pomiarów pogody dla wszystkich cykli.")
        # A single measured window is not a seasonal winner.
        measured=[r for r in result if r["continuous"] and
                  r["continuous"].get("energy") and r["continuous"]["energy"].get("cop_net") is not None
                  and "run_seconds" in r["continuous"]]
        for r in measured:
            c=r["continuous"]; e=c["energy"]
            label=r["mode"]+(" + FLimit" if r["flimit"] else " / FLimit OFF")
            observations.append(label+": COP netto próbek "+str(round(e["cop_net"],2))+
                ", prąd "+str(round(e["kwh"],2))+" kWh, starty zaobserwowane "+str(c["starts"])+
                ", defrosty "+str(c["defrosts"])+".")
        if len(measured)>=2:
            windows=[r["continuous"] for r in measured]
            if (max(c["outdoor_max"] for c in windows)-min(c["outdoor_min"] for c in windows)<=2
                    and max(c["target_max"] for c in windows)-min(c["target_min"] for c in windows)<=1
                    and max(c["room_max"] for c in windows)-min(c["room_min"] for c in windows)<=.5
                    and windows[0]["energy"].get("measurement_source") is not None
                    and all(c["energy"].get("measurement_source")==windows[0]["energy"]["measurement_source"] for c in windows)):
                best=max(c["energy"]["cop_net"] for c in windows)
                labels=[r["mode"]+(" + FLimit" if r["flimit"] else " / FLimit OFF") for r in measured
                        if best-r["continuous"]["energy"]["cop_net"]<.05]
                observations.append("Najwyższy zaobserwowany COP netto w porównywalnych oknach: "+", ".join(labels)+
                    ". Wynik wstępny, nie wybór automatyczny.")
            else:
                observations.append("Brak rankingu COP przy różnicy warunków lub niepotwierdzonej zgodności źródeł pomiaru.")
        for r in result:
            records=([r["continuous"]] if r["continuous"] else r["windows"])
            cap=[w["capacity"] for w in records if w.get("capacity")]
            if cap:
                c={k:sum(w[k] for w in cap) for k in cap[0]}
                t=c["observed_seconds"]
                if t>0:
                    label=r["mode"]+(" + FLimit" if r["flimit"] else " / FLimit OFF")
                    observations.append(label+": pomiar Hz "+str(round(t/60,1))+" min, średnio Fact/Fset "+
                        str(round(c["fact_hz_seconds"]/t,1))+"/"+str(round(c["fset_hz_seconds"]/t,1))+
                        " Hz, na limicie "+str(round(100*c["limited_seconds"]/t,1))+
                        "%, limit z niedoborem Two >= 2 K "+str(round(c["limited_deficit_seconds"]/60,1))+
                        " min, średni dodatni niedobór "+str(round(c["deficit_k_seconds"]/t,2))+" K (tylko nowe pomiary).")
            if r["duration_samples"]>=3 and r["short_cycles"]>=2:
                observations.append(r["mode"]+(" + FLimit" if r["flimit"] else " / FLimit OFF")+": co najmniej 2 z 3 cykli poniżej 10 min; sprawdź taktowanie i zapotrzebowanie.")
        return {"since":self.experiment_since,"per_level":self.EXPERIMENT_CYCLES,"rows":result,
                "outdoor_spread":spread,"comparable":comparable,"observations":observations,"guard":self.guard_view(),
                "assessment":"Porównanie opisowe: podobna pogoda, brak pomiaru energii" if comparable else
                    "Za mało cykli lub zbyt różne / nieznane warunki pogodowe"}

    def experiment_counts(self):
        return self.experiment_progress()[0]

    def checkpoint_experiment_progress(self):
        if not self.experiment_saved or self.experiment_since is None:
            return
        counts,watermark=self.experiment_progress()
        metrics=self.experiment_samples()
        if watermark==self.experiment_watermark and metrics==self.experiment_metrics:
            return
        self.persist_experiment({"since":self.experiment_since,"initial":list(self.experiment_initial),
                                 "counts":counts,"watermark":watermark,"metrics":metrics})
        self.experiment_metrics=metrics
        self.experiment_counts_saved=counts
        self.experiment_watermark=watermark

    def experiment_tick(self,s,zone,curve,compressor_stamp=None):
        if compressor_stamp is None:
            with self.frames_lock:
                compressor_stamp=self.frames["R241"][0]
        counts=self.experiment_counts()
        actual=(s.mode,s.relay)
        wall=time.time()
        room=self.fresh_room_sensor("intemp",wall)
        if not ExperimentGuard.valid_room(room):
            room=None
        outdoor=self.fresh_room_sensor("outtemp",wall)
        if outdoor is not None and not -60<=outdoor<=60:
            outdoor=None
        blocker=self.activation_reason(s,zone,curve)
        eligible=blocker is None and self.gpio("heatdemandpin") and self.flag(self.raw("pch"))
        before_ref=self.experiment_guard.reference
        decision=self.experiment_guard.observe(s,room,eligible,self.experiment_recovering,compressor_stamp)
        heating_state=self.experiment_guard.heating_state
        self.status={"reason":"experiment observation","reason_pl":"Eksperyment – obserwacja CO",
                     "risk":"paused","actual":s.mode+(" + FLimit" if s.relay else " / FLimit OFF"),
                     "target":s.target,"return_temp":s.return_temp,"supply_temp":s.supply_temp,
                     "hz":s.hz,"requested_hz":s.requested_hz,"heating_state":heating_state}
        # Defrost is observational only: never issue a command during it.
        normal_defrost=(s.defrost and s.fresh and not (s.error or s.dhw or s.override)
                        and zone=="normal" and abs(curve-s.target)<=1
                        and 10<=s.target<=65 and -10<=s.supply_temp<=85
                        and -10<=s.return_temp<=85 and self.gpio("heatdemandpin")
                        and self.flag(self.raw("pch")))
        if not eligible and not normal_defrost:
            self.continuous_trial.reset("priority_or_no_demand")
            self.experiment_idle=None
            self.status["reason_pl"]="Eksperyment wstrzymany – "+(blocker or "brak zapotrzebowania lub wyłączone CO")
            return
        if decision in ("room_shortfall","water_shortfall") and not self.experiment_recovering:
            i=self.EXPERIMENT_LEVELS.index(actual)
            self.experiment_deferred[i]={"at":wall,"outdoor":outdoor,"room":room,"target":s.target,
                                         "two":s.supply_temp,"reason":decision}
            self.experiment_recovering=True
            self.experiment_guard.reset()
            self.observer.interrupt("context_changed",wall)
            self.experiment_idle=None
            why={"room_shortfall":"spadek temperatury w domu",
                 "water_shortfall":"utrzymujący się niedobór temperatury zasilania"}[decision]
            if heating_state=="capacity_shortfall":
                why="niedobór mocy przy ustalonej częstotliwości"
            self.report_event("fault","Odłożona próba "+self.status["actual"]+" – "+why)
            try:
                self.save_guard_checkpoint()
            except SelectionBlocked:
                # Restore capacity even if disk persistence failed. Never
                # automatically resume weaker testing until checkpoint succeeds.
                pass
        elif before_ref is None and self.experiment_guard.reference is not None:
            try: self.save_guard_checkpoint()
            except SelectionBlocked: pass
        current_index=self.EXPERIMENT_LEVELS.index(actual)
        can_observe=(not self.experiment_recovering and decision is None and
                     counts[current_index]<self.EXPERIMENT_CYCLES and
                     self.experiment_continuous[current_index] is None and
                     self.experiment_guard.can_retry(self.experiment_deferred[current_index],outdoor))
        trial=self.continuous_trial.observe(s,room,outdoor,self.experiment_guard.reference,
                    self.experiment_guard.cfg["minimum_room"],can_observe,wall)
        if trial is not None:
            mode=actual[0]+(" + FLimit" if actual[1] else " / FLimit OFF")
            trial["energy"]=None if trial.get("interrupted") else self.energy.window_summary(trial["start"],trial["stop"],mode,self.experiment_since)
            group=self.experiment_windows[current_index]
            old=list(group)
            if not group or group[-1]["stop"]<=trial["start"]:
                group.append(trial)
            if len(group)>=6:
                self.experiment_continuous[current_index]=self.combine_trial_windows(group)
            try:
                self.save_guard_checkpoint()
                self.report_event("confirmed","Okno eksploatacji 30 min: "+self.status["actual"]+
                    " ("+str(len(group))+"/6)")
            except SelectionBlocked:
                self.experiment_windows[current_index]=old
                self.experiment_continuous[current_index]=None
        if normal_defrost:
            self.experiment_idle=None
            self.status["reason_pl"]="Odszranianie – wliczane do próby, bez zmian sterowania"
            return
        idle=self.idle_snapshot_valid(s,zone,curve)
        running=self.experiment_guard.running_stable(s)
        remaining=[i for i,n in enumerate(counts) if n<self.EXPERIMENT_CYCLES and self.experiment_continuous[i] is None]
        candidates=[i for i in remaining if self.experiment_guard.can_retry(self.experiment_deferred[i],outdoor)]
        done=not remaining
        if self.experiment_recovering:
            why=self.experiment_deferred[current_index]
            reason="Ochrona komfortu – przywracanie mocy: Turbo / FLimit OFF"
            if why is not None and why["reason"]=="water_shortfall":
                reason="Niedobór mocy CO – przywracanie mocy: Turbo / FLimit OFF"
            self.status.update(reason_pl=reason,
                               proposed="turbo / FLimit OFF",risk="shortfall")
            self.experiment_idle=None
            if actual!=("turbo",False):
                self.guard_recover(s,zone,curve)
                return
            if self.experiment_error:
                try: self.save_guard_checkpoint()
                except SelectionBlocked: return
            if decision!="recovered":
                self.status["reason_pl"]="Ochrona komfortu – Turbo bez limitu; oczekiwanie na stabilizację"
                return
            if not done and not candidates:
                self.status["reason_pl"]="Komfort odzyskany – oczekiwanie na cieplejsze warunki do pozostałych prób"
                return
            if not (idle or running):
                self.status["reason_pl"]="Komfort odzyskany – oczekiwanie na stabilną pracę lub postój"
                return
            self.experiment_recovering=False
            try:
                self.save_guard_checkpoint()
            except SelectionBlocked:
                self.experiment_recovering=True
                return
            self.experiment_guard.reset()
            self.observer.interrupt("context_changed",wall)
            return
        if not done and not candidates:
            # E.g. after manually resuming a saved session in cold weather.
            # Do not keep a deferred restricted configuration running.
            self.experiment_recovering=True
            self.experiment_guard.reset()
            try: self.save_guard_checkpoint()
            except SelectionBlocked: pass
            self.status["reason_pl"]="Pozostałe próby odłożone – ochrona komfortu"
            self.guard_recover(s,zone,curve)
            return
        goal=self.experiment_initial if done else self.EXPERIMENT_LEVELS[candidates[0]]
        self.status["proposed"]=goal[0]+(" + FLimit" if goal[1] else " / FLimit OFF")
        if not idle:
            self.experiment_idle=None
        elif actual!=goal:
            first,previous=self.experiment_idle or (compressor_stamp,compressor_stamp)
            if compressor_stamp-previous>self.MAX_AGE:
                first=compressor_stamp
            fresh_idle=compressor_stamp>previous and compressor_stamp-first>=60
            self.experiment_idle=(first,compressor_stamp)
            if not fresh_idle or self.observer.stop is not None:
                self.status["reason_pl"]="Zmiana konfiguracji – potwierdzanie 60 s naturalnego postoju"
                return
        if actual==goal:
            if done:
                self.control="manual"
                try:
                    self.persist_owner("manual")
                    self.persist_experiment({"since":self.experiment_since,"initial":list(self.experiment_initial),
                        "counts":self.experiment_counts(),"watermark":self.experiment_watermark,
                        "metrics":self.experiment_samples(),"finished":True})
                    self.experiment_saved=False
                    self.status["reason_pl"]="Eksperyment zakończony – przywrócono konfigurację początkową"
                except SelectionBlocked:
                    self.status["reason_pl"]="Eksperyment zakończony – konfiguracja przywrócona, błąd zapisu stanu"
                    self.fault=self.experiment_error
            elif idle:
                self.status["reason_pl"]="Eksperyment – postój w badanej konfiguracji"
            elif self.continuous_trial.reason=="settling":
                # Report only confirmed observation time, never a browser timer.
                elapsed=min(self.continuous_trial.SETTLE,max(0,int(s.now-self.continuous_trial.since)))
                required=self.continuous_trial.SETTLE
                remaining=required-elapsed
                self.status.update(
                    reason_pl=f"Eksperyment – stabilizacja {elapsed//60:02d}:{elapsed%60:02d} / {required//60:02d}:{required%60:02d} (pozostało {remaining//60:02d}:{remaining%60:02d})",
                    stabilization_elapsed_seconds=elapsed,
                    stabilization_remaining_seconds=remaining,
                    stabilization_required_seconds=required)
            elif heating_state=="modulating":
                self.status.update(reason_pl="Eksperyment – stabilna modulacja CO, zasilanie w granicach progu niedoboru",risk="balanced")
            elif heating_state=="water_below_target":
                self.status["reason_pl"]="Eksperyment – zasilanie poniżej nastawy, obserwacja trendu i komfortu"
            return
        if not idle:
            if not running:
                required=self.experiment_guard.SETTLE
                elapsed=min(required,max(0,int(self.experiment_guard.running_seconds)))
                remaining=required-elapsed
                self.status.update(
                    reason_pl=(f"Zmiana konfiguracji – praca CO {elapsed//60:02d}:{elapsed%60:02d} / {required//60:02d}:{required%60:02d} (pozostało {remaining//60:02d}:{remaining%60:02d})"
                               if remaining else "Zmiana konfiguracji – 15 min pracy CO osiągnięte; oczekiwanie na stabilne śledzenie żądanych Hz"),
                    running_stabilization_elapsed_seconds=elapsed,
                    running_stabilization_remaining_seconds=remaining,
                    running_stabilization_required_seconds=required)
                return
            reason=self.experiment_running_blocker(s,room)
            if reason is not None:
                self.status["reason_pl"]=reason
                return
        with self.serial_lock:
            current,z,target,_=self.snapshot()
            if (self.activation_reason(current,z,target) is not None or not self.gpio("heatdemandpin")
                    or not self.flag(self.raw("pch"))
                    or (current.mode,current.relay)!=actual or abs(current.target-s.target)>0.25
                    or self.g.get("newframe")):
                return
            if idle:
                if not self.idle_snapshot_valid(current,z,target):
                    return
            elif self.experiment_running_blocker(current,self.fresh_room_sensor("intemp",time.time())) is not None:
                return
            # One output at a time; enable limit first if needed, then preset,
            # then remove limit if needed. No writes in Shadow.
            mode,relay=actual
            if goal[1] and not relay:
                relay=True
            elif mode!=goal[0]:
                mode=goal[0]
            else:
                relay=goal[1]
            issued=time.monotonic()
            self.pending=(mode,relay,issued+90,issued)
            self.observer.interrupt("context_changed",wall)
            self.experiment_idle=None
            self.continuous_trial.reset("settling")
            self.experiment_guard.reset()
            detail=f"{mode} / FLimit {'ON' if relay else 'OFF'}"
            phase="postój" if idle else f"CO {current.hz:g}/{current.requested_hz:g} Hz (actual/requested)"
            self.report_event("issued",f"Zmiana eksperymentu – {detail}, {phase}")
            self.status["reason_pl"]=f"Wysłano zmianę na {detail} – oczekiwanie na odczyt zwrotny"
            if mode!=actual[0]:
                _,ok=self.g["new_presetchange"](mode)
                if ok is not True:
                    self.fail("experiment preset write not acknowledged")
            else:
                _,ok=self.g["flimitchange"]("1" if relay else "0")
                if ok!="success" or self.gpio("freqlimitpin")!=relay:
                    self.fail("experiment FLimit readback mismatch")
            self.g["logging"].info("Adaptive experiment issued: %s, %s",detail,phase)

    def experiment_running_blocker(self,s,room):
        if not s.heating or min(s.hz,s.requested_hz)<=0 or not self.experiment_guard.running_stable(s):
            return "Zmiana konfiguracji – sprężarka w rozruchu, zatrzymaniu lub zmianie obrotów"
        if self.experiment_guard.room_low(room) or s.target-s.supply_temp>=self.experiment_guard.cfg["water_gap"]:
            return "Zmiana konfiguracji wstrzymana – obserwacja niedoboru temperatury"
        model=self.thresholds.model(s)
        if model["stop_margin"]<=self.reg.cfg.stop_margin or (model["stop_eta_min"] is not None and model["stop_eta_min"]<=3):
            return "Zmiana konfiguracji wstrzymana – zasilanie blisko przewidywanego STOP"
        return None

    def tick(self):
        now=time.monotonic()
        if now-self.last_tick<self.PERIOD:
            return
        if not self.lock.acquire(blocking=False):
            return
        sample_for_response=None
        response_frame_at=None
        decision=None
        try:
            self.last_tick=now
            _install_indoor_event(self)
            _local_ch_start(self)
            _local_ch_minus_start(self)
            _h9_start(self)
            _h10_start(self)
            try:
                _nfw_start(self)
            except Exception:
                pass
            try:
                _defrost_start(self)
            except Exception:
                pass
            _ac03_observe(self,now)
            _ac04_record(self,now)
            _da_record(self,now)
            _uh_record(self,now)
            try:
                if self.insights.resource_due(now):
                    self.insights.resource(now,self.storage_diagnostics())
            except Exception:
                pass
            self.learning.save_if_due(now)
            self.capacity_learning.save_if_due(now)
            if self.control not in ("auto","shadow"):
                self.idle_frame=None
            if self.control!="auto":
                self.learning.cancel()
                self.learning_before=None
            if self.ready_log_count<3:
                with self.frames_lock:
                    stamps={k:t for k,(t,_) in self.frames.items()}
                good=set(stamps)==set(self.SIZES) and all(0<=now-t<=self.MAX_AGE for t in stamps.values())
                if good and (self.ready_log_frames is None or
                             all(t>self.ready_log_frames[k] for k,t in stamps.items())):
                    self.g["logging"].info("Adaptive integration: four complete recent frames")
                    self.ready_log_frames=stamps
                    self.ready_log_count+=1
            self.observe_heater(now)
            self.observe_registers(now)
            try:
                self.defrost_trace.save_if_due(now)
            except Exception:
                pass
            self.observe_hysteresis()
            state=None
            daily=None
            try:
                if self.energy.settings()["enabled"]:
                    wall = time.time()
                    settings = self.curve_settings()
                    indoor = self.fresh_room_sensor("intemp", wall)
                    outdoor = self.fresh_room_sensor("outtemp", wall)
                    def source(name, entity):
                        kind = str(self.g.get(name, ""))
                        return kind + (":" + str(self.g.get(entity, "")) if kind.lower() == "ha" else "")
                    context = [self.control, source("insidetemp", "insidesensor"),
                               source("outsidetemp", "outsidesensor")]
                    daily = (settings, context, indoor, outdoor)
                    with self.frames_lock:
                        frames=dict(self.frames)
                    sample,zone,curve,_=self.snapshot(frames)
                    power=int(frames["R101"][1][0])&255
                    co=bool(power&1 and power&4 and not power&2) and self.flag(self.raw("pch"))
                    group=('fault' if sample.error else 'dhw' if sample.dhw else 'protection' if sample.override else 'defrost' if co and sample.defrost else 'co_run' if co and sample.hz>0 and not sample.defrost else 'co_idle' if co and not sample.defrost else 'other')
                    mode=sample.mode+(' + FLimit' if sample.relay else ' / FLimit OFF')
                    session=self.experiment_since if self.control=='experiment' and self.experiment_saved and not self.experiment_recovering else None
                    circulation=str(self.g["PyHaier"].GetPump(list(frames["R141"][1]))).strip().upper()
                    circulation=True if circulation=="ON" else False if circulation=="OFF" else None
                    state=(group,mode,sample.supply_temp-sample.return_temp,session,outdoor,sample.target,circulation)
                    if abs(curve - sample.target) <= .01:
                        limit_hz = ExperimentGuard.FREQUENCY_LIMITS.get((sample.mode, sample.relay))
                        advice = self.energy.advisor.context(settings, outdoor, indoor, sample, self.control, limit_hz)
                        state += (advice,)
            except Exception:
                pass
            try:
                cycle_rows=[]
                if self.energy.settings()["enabled"] and self.experiment_since is not None:
                    for row in self.observer.rows:
                        context=row["context"]
                        if context[0]=="experiment" and row["start"]["at"]>=self.experiment_since:
                            mode=context[1]+(" + FLimit" if context[2] else " / FLimit OFF")
                            cycle_rows.append((row["start"]["at"],row["stop"]["at"],mode))
                self.energy.poll(now,state,cycle_rows,self.experiment_since,daily=daily)
            except Exception:
                pass
            if self.resume_requested:
                self.resume_auto()
                return
            if self.control=="legacy" and self.pending is None:
                return
            try:
                with self.frames_lock:
                    frames=dict(self.frames)
                s,zone,curve,stamp=self.snapshot(frames)
                sample_for_response=s
                response_frame_at=min(frames[k][0] for k in ("R101","R141","R241"))
            except Exception as e:
                self.idle_frame=None
                self.learning.cancel()
                self.learning_before=None
                self.reg.reset()
                self.experiment_idle=None
                self.experiment_guard.reset()
                self.continuous_trial.reset("comfort_or_telemetry")
                if isinstance(e,InactiveCircuit) and self.control=="auto" and self.pending is None:
                    self.invalid_since=None
                    self.status={"reason":"CH switched off","reason_pl":str(e),"risk":"paused"}
                    return
                if self.invalid_since is None:
                    self.invalid_since=now
                if self.pending and now>self.pending[2]:
                    self.pending=None
                    self.fail("command readback unavailable")
                elif self.control in ("auto","experiment") and now-self.invalid_since>=180:
                    self.fail("telemetry lost; manual hold")
                else:
                    detail=self.display_reason(None,str(e))
                    self.status={"reason":str(e),"reason_pl":detail if detail!=str(e) else "Oczekiwanie na poprawny odczyt pompy","risk":"paused"}
                return
            self.invalid_since=None
            if self.pending:
                mode,relay,deadline,issued=self.pending
                experiment=self.control=="experiment"
                fresh_readback=stamp>issued and (not experiment or frames["R241"][0]>issued)
                if (s.mode,s.relay)==(mode,relay) and fresh_readback:
                    self.pending=None
                    detail=mode+" / FLimit "+str(relay)
                    if experiment:
                        detail+=f", actual/requested {s.hz:g}/{s.requested_hz:g} Hz"
                        self.g["logging"].info("Adaptive experiment confirmed: %s",detail)
                    self.report_event("confirmed",detail)
                    if self.control=="auto":
                        try:
                            self.capacity_response.confirm(self.report,issued,now,s)
                        except Exception:
                            self.g["logging"].exception("Adaptive response confirmation unavailable")
                    before=self.learning_before
                    self.learning_before=None
                    if before is not None and self.control=="auto":
                        original,outdoor=before
                        current_outdoor=self.number(self.raw("outtemp"))
                        if abs(current_outdoor-outdoor)<=1.5:
                            self.learning.start(original,s,outdoor)
                elif now>deadline:
                    self.pending=None
                    self.fail("command readback did not match")
                    return
                else:
                    self.status={"reason":"waiting for confirmed preset and relay","risk":"paused",
                                 "reason_pl":f"Oczekiwanie na odczyt zwrotny {mode} / FLimit {'ON' if relay else 'OFF'}"}
                    return
            if self.control=="experiment":
                self.experiment_tick(s,zone,curve,frames["R241"][0])
                return
            if self.control=="manual":
                if self.fault is None:
                    self.status={"reason":"manual control; no adaptive writes","reason_pl":"Sterowanie ręczne. Adaptive obserwuje pracę pompy","risk":"paused"}
                return
            if zone!="normal" or s.dhw or s.defrost or s.override or s.error or abs(curve-s.target)>1:
                self.idle_frame=None
                self.learning.cancel()
                self.learning_before=None
                self.reg.reset()
                if s.error or s.dhw or s.override or s.defrost:
                    detail=self.display_reason(s,"paused: operating state or data invalid")
                elif zone!="normal":
                    detail="Sterowanie przejęła strefa temperatury zewnętrznej: "+zone
                else:
                    detail="Oczekiwanie na zgodność nastawy pompy z krzywą grzewczą"
                self.status={"reason":"priority zone, protection, DHW or setpoint mismatch",
                             "reason_pl":detail,"risk":"paused"}
                return
            if self.prepare_idle(s,zone,curve):
                return
            model=self.thresholds.model(s)
            stop_offset=model["stop"]["offset"]
            if self.control=="auto":
                outdoor=self.number(self.raw("outtemp"))
                self.learning.observe(s,outdoor,stop_offset)
                self.reg.cfg=self.learning.settings(s,outdoor)
            d=self.reg.step(s,control=self.control,stop_offset=stop_offset,
                            capacity_model=self.capacity_learning,outdoor=self.fresh_room_sensor("outtemp",time.time()))
            decision=d
            label=lambda i: None if i is None else LEVELS[i][0]+("+FLimit" if LEVELS[i][1] else "")
            self.status={"reason":d.reason,"reason_pl":self.display_reason(s,d.reason),"risk":d.risk,"actual":label(d.current),
                         "proposed":label(d.proposed),"target":s.target,
                         "supply_error":d.supply_error,"forecast":d.predicted_surplus,
                         "return_temp":s.return_temp,"return_trend":None if d.trend is None else -d.trend,
                         "supply_temp":s.supply_temp,"supply_forecast":d.supply_forecast,
                         "supply_trend":None if d.supply_trend is None else -d.supply_trend,
                         "stop_sensor":"two","stop_target":model["stop_target"],"stop_margin":model["stop_target"]-s.supply_temp,
                         "deficit_integral":d.deficit_integral,
                         "down_confirm":self.reg.cfg.down_confirm,
                         "surplus_band":self.reg.cfg.surplus_band}
            if self.control!="auto" or d.proposed==d.current or d.proposed is None:
                return
            # Re-read immediately, and serialize against legacy set_newframe callers.
            with self.serial_lock:
                try:
                    with self.frames_lock:
                        _uur_frames=dict(self.frames)
                    current,z,actual_target,_=self.snapshot(_uur_frames)
                except InactiveCircuit:
                    return
                if z!="normal" or current.override or current.defrost or current.dhw or current.error or not current.heating or current.hz<=0 or current.requested_hz<=0 or (current.mode,current.relay)!=(s.mode,s.relay) or abs(current.target-s.target)>0.25 or abs(actual_target-current.target)>1 or self.g.get("newframe"):
                    return
                mode,relay=LEVELS[d.proposed]
                if d.reason in ("increase available capacity","restore previous capacity; reduction failed") and current.supply_temp-current.target>=self.thresholds.model(current)["stop"]["offset"]-self.reg.cfg.stop_margin:
                    return
                d=_uur_apply(self,s,d,current,actual_target,_uur_frames)
                decision=d
                if d.proposed==d.current:
                    return
                issued=time.monotonic()
                self.learning.cancel()
                self.learning_before=(s,outdoor)
                try:
                    increase=d.reason in ("increase available capacity","restore previous capacity; reduction failed")
                    self.capacity_response.issue(issued,current,(mode,relay),self.energy.recent_power_kw(issued),increase)
                except Exception:
                    self.g["logging"].exception("Adaptive response baseline unavailable")
                self.pending=(mode,relay,issued+90,issued)
                self.report_event("issued",str(self.status["actual"])+" → "+str(self.status["proposed"])+" | "+d.reason+" | Two "+str(s.supply_temp)+" / target "+str(s.target))
                if mode!=s.mode:
                    _,ok=self.g["new_presetchange"](mode)
                    if ok is not True:
                        self.fail("preset write not acknowledged; waiting for readback")
                elif relay!=s.relay:
                    _,ok=self.g["flimitchange"]("1" if relay else "0")
                    if ok!="success" or self.gpio("freqlimitpin")!=relay:
                        self.fail("FLimit GPIO readback mismatch")
                else:
                    self.pending=None
            self.g["logging"].info("Adaptive proposal issued: %s",self.status)
        except Exception:
            self.g["logging"].exception("Adaptive modulation tick failed")
            self.fail("controller exception")
        finally:
            try:
                self.checkpoint_partial_window(now)
            except SelectionBlocked:
                pass
            finally:
                try:
                    self.maintenance_observation()
                except Exception:
                    # Missing evidence must block maintenance, never control CO.
                    pass
                try:
                    self.capacity_response.observe(self.report,now,sample_for_response,
                        self.energy.recent_power_kw(now),self.control,response_frame_at)
                    self.publish_reason(now)
                except Exception:
                    self.g["logging"].exception("Adaptive diagnostic sample unavailable")
                try:
                    if (sample_for_response is not None and self.control=="auto"
                            and self.activation_reason(s,zone,curve) is None and self.flag(self.raw("pch"))
                            and s.heating and min(s.hz,s.requested_hz)>0 and frames["R141"][1][3]&0x0100):
                        guard=self.experiment_guard.cfg
                        self.heater_reductions.observe(self.report,s,frames["R141"][0],decision,
                            guard["water_gap"],guard["water_minutes"],self.reg.cfg.trend_band)
                    else:
                        self.heater_reductions.reset()
                except Exception:
                    self.heater_reductions.reset()
                    self.g["logging"].exception("Adaptive heater observation unavailable")
                self.lock.release()

    def maintenance_observation(self):
        """Read-only maintenance evidence from actual fresh RS485 frames."""
        now=time.monotonic()
        result={"time":now,"frame":None,"idle":False}
        try:
            with self.frames_lock:
                frames=dict(self.frames)
            if set(frames)!=set(self.SIZES) or any(not 0<=now-t<=35 for t,_ in frames.values()):
                raise ValueError("maintenance telemetry stale")
            s,zone,curve,_=self.snapshot(frames)
            result.update(frame=frames["R241"][0],fact=s.hz,fset=s.requested_hz,
                idle=(s.hz==0 and s.requested_hz==0 and not
                    (s.defrost or s.dhw or s.override or s.error or self.pending or
                     self.g.get("newframe") or self.resume_requested) and zone=="normal"))
        except InactiveCircuit:
            # snapshot() raises this only after four complete recent frames,
            # independent CO OFF readbacks, zero actual/requested frequency,
            # clear circuit bits and successful priority/activation checks.
            # Do not reinterpret any other decoder or telemetry failure.
            if (self.control in ("auto","legacy","manual","shadow")
                    and self.fault is None and not self.pending
                    and not self.g.get("newframe") and not self.resume_requested):
                result.update(frame=frames["R241"][0],fact=0.0,fset=0.0,
                              idle=True,co_off=True)
        except Exception:
            pass
        self.g["logging"].info("Adaptive maintenance: %s",json.dumps(result,separators=(",",":")))

    def checkpoint_partial_window(self,now):
        if not self.experiment_saved or self.experiment_since is None or self.experiment_path is None:
            return
        if self.resume_requested and getattr(self,"resume_mode",None)=="experiment":
            return
        record=self.continuous_trial.checkpoint() if self.control=="experiment" and self.pending is None else None
        old=getattr(self,"partial_saved",None)
        if record==old:
            return
        # Clear an invalidated window immediately; otherwise checkpoint every 2 min.
        last=getattr(self,"partial_saved_at",None)
        if record is None or old is None or last is None or now-last>=120:
            self.save_guard_checkpoint()

    @staticmethod
    def validate_curve(value):
        if not isinstance(value,dict) or set(value)!={"mode","slope","shift","gain","points"}:
            raise ValueError("invalid curve fields")
        if value["mode"] not in ("manual","static","auto","directly"):
            raise ValueError("invalid curve mode")
        def number(v,lo,hi):
            if type(v) not in (int,float) or not math.isfinite(v) or not lo<=v<=hi:
                raise ValueError("invalid curve number")
            return float(v)
        points=value["points"]
        if not isinstance(points,list) or len(points)!=14:
            raise ValueError("14 curve points required")
        return {"mode":value["mode"],"slope":number(value["slope"],0,5),
                "shift":number(value["shift"],-30,30),"gain":number(value["gain"],0,20),
                "points":[number(v,0,65) for v in points]}

    def curve_settings(self):
        try:
            c=self.g["config"]["SETTINGS"]
            return self.validate_curve({"mode":c["heatingcurve"].strip().lower(),
                "slope":float(c["hcslope"]),"shift":float(c["hcpshift"]),"gain":float(c["hcamp"]),
                "points":[float(v) for v in c["hcman"].split(",")]})
        except (KeyError,ValueError,TypeError,AttributeError,OverflowError):
            return None

    def save_curve(self,value,expected,path="/opt/config.ini",*,band6_once=False):
        # Same config keys and reload path as Stable. Atomic replacement, not a
        # series of partially applied writes. No change to unrelated settings.
        import configparser
        with self.lock:
            value=self.validate_curve(value)
            expected=self.validate_curve(expected)
            if value["mode"]=="directly" or expected["mode"]=="directly":
                raise SelectionBlocked("Edycja krzywej wymaga trybu ogrzewania krzywą")
            if self.pending is not None or self.curve_settings()!=expected:
                raise SelectionBlocked("Ustawienia zmieniły się lub trwa polecenie; odśwież")
            if value==expected:
                return
            target=Path(path).resolve(strict=True)
            original=target.read_bytes()
            stat=target.stat()
            disk=configparser.ConfigParser(interpolation=None)
            disk.read_string(original.decode("utf-8"))
            live=self.g["config"]["SETTINGS"]
            keys=("heatingcurve","heatingcurve_last","hcslope","hcpshift","hcamp","hcman")
            if any(disk["SETTINGS"].get(k)!=live.get(k) for k in keys):
                raise SelectionBlocked("Konfiguracja na dysku zmieniła się; odśwież")
            changes={"heatingcurve":value["mode"],"heatingcurve_last":value["mode"],
                     "hcslope":str(value["slope"]),"hcpshift":str(value["shift"]),
                     "hcamp":str(value["gain"]),"hcman":",".join(str(v) for v in value["points"])}
            before={k:live.get(k) for k in keys}
            def replace_config(data,previous):
                fd,tmp=tempfile.mkstemp(prefix=".curve-",dir=target.parent)
                try:
                    with os.fdopen(fd,"wb") as stream:
                        stream.write(data)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.chmod(tmp,stat.st_mode & 0o777)
                    os.chown(tmp,stat.st_uid,stat.st_gid)
                    if target.read_bytes()!=previous:
                        raise SelectionBlocked("Plik konfiguracji zmienił się; odśwież")
                    os.replace(tmp,target)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
            import io
            if band6_once:
                updated,changes=self._band6_edit(original,before,expected,value)
                audit=configparser.ConfigParser(interpolation=None)
                audit.read_string(updated.decode("utf-8"))
                if audit["SETTINGS"].get("hcman")!=changes["hcman"]:
                    raise SelectionBlocked("CH_BAND6 disk check failed")
            else:
                disk["SETTINGS"].update(changes)
                buffer=io.StringIO()
                disk.write(buffer)
                updated=buffer.getvalue().encode("utf-8")
            replace_config(updated,original)
            try:
                live.update(changes)
                self.g["loadconfig"]()
                if band6_once and (target.read_bytes()!=updated or self.g.get("heatingcurve")!="manual"
                                   or list(map(float,self.g["hcman"]))!=value["points"]):
                    raise RuntimeError("CH_BAND6 runtime readback mismatch")
                if self.curve_settings()!=value:
                    raise RuntimeError("curve configuration readback mismatch")
            except Exception:
                for k,v in before.items():
                    if v is None:
                        live.pop(k,None)
                    else:
                        live[k]=v
                replace_config(original,updated)
                self.g["loadconfig"]()
                raise
            self.learning.cancel()
            self.learning_before=None
            self.reg.reset()
            # Core scheduled calculation applies new settings with native guards.
            # Do not force a write during defrost/DHW or an unconfirmed transition.
            self.energy.note_curve(value, time.time())
            self.g["logging"].info("CH_BAND6 saved: [6,8) C 29 -> 28" if band6_once else
                                   "Heating curve settings saved from WWW v2")

    def fresh_room_sensor(self,key,wall):
        # Primary timestamp comes from the actual successful sensor read, not UI status age.
        try:
            row=self.g.get("_temp_primary",{}).get(key,{})
            max_age=180
            if row.get("src")=="ha" and "_hpi_ha_temp_max_age" in self.g:
                max_age=self.g["_hpi_ha_temp_max_age"]()
                if key=="intemp" and hasattr(self,"_indoor_event"):
                    if not self._indoor_event.valid(row,wall,max_age):
                        return None
                    max_age=self._indoor_event.MAX_HOLD
            if self.raw(key+"_status")!="ok" or not 0<=wall-self.number(row.get("ts"))<=max_age:
                return None
            value=self.number(row.get("value"))
            return value if abs(value-self.number(self.raw(key)))<=0.11 else None
        except (ValueError,TypeError,AttributeError):
            return None

    def observe_building(self,s,now):
        # RAM only; use fresh room sensor and ordinary CO samples.
        if not hasattr(self,"building_rates"):
            self.building_rates=[]
            self.building_previous=None
        if s.dhw or s.defrost or s.override or s.error or not s.fresh:
            self.building_previous=None
            return
        wall=time.time()
        indoor=self.fresh_room_sensor("intemp",wall)
        outdoor=self.fresh_room_sensor("outtemp",wall)
        if indoor is None or outdoor is None or not -10<indoor<45 or not -50<outdoor<50:
            self.building_previous=None
            return
        previous=self.building_previous
        self.building_previous=(now,indoor,outdoor)
        if previous is None:
            return
        elapsed=now-previous[0]
        if not 0<elapsed<=self.MAX_AGE or abs(indoor-previous[1])>1:
            return
        self.building_rates.append((elapsed,indoor-previous[1],indoor-outdoor))
        self.building_rates=self.building_rates[-120:]

    def building_summary(self):
        rows=getattr(self,"building_rates",[])
        seconds=sum(x[0] for x in rows)
        return {"samples":len(rows),"coverage_seconds":seconds,
                "room_trend_k_h":3600*sum(x[1] for x in rows)/seconds if seconds>=900 else None,
                "indoor_outdoor_delta":sum(x[0]*x[2] for x in rows)/seconds if seconds else None}

    def diagnostic_summary(self):
        sd=self.storage_diagnostics()
        warnings=[]
        if sd.get("disk_error"):
            warnings.append("Brak odczytu dysku")
        if sd.get("disk_total_bytes") and sd.get("disk_free_bytes",0)/sd["disk_total_bytes"]<0.1:
            warnings.append("Mniej niż 10% wolnego miejsca")
        if self.experiment_error:
            warnings.append(self.experiment_error)
        if self.fault:
            warnings.append(self.display_reason(None,self.fault))
        with self.frames_lock:
            stamps={k:v[0] for k,v in self.frames.items()}
        now=time.monotonic()
        stale=[k for k in self.SIZES if k not in stamps or not 0<=now-stamps[k]<=self.MAX_AGE]
        if stale:
            warnings.append("Nieświeże ramki: "+", ".join(stale))
        if self.pending and now>self.pending[2]:
            warnings.append("Przekroczony czas potwierdzenia zapisu")
        return {"warnings":warnings,"building":self.building_summary(),"insights":self.insights.summary(now)}

    def storage_diagnostics(self):
        """Read-only process and filesystem diagnostics; no history writes."""
        result = {}
        try:
            import shutil
            root = self.experiment_path.parent if self.experiment_path else Path(".")
            usage = shutil.disk_usage(root)
            result.update(disk_total_bytes=usage.total, disk_free_bytes=usage.free)
            result["state_files"] = {p.name: p.stat().st_size for p in root.glob(".adaptive-*") if p.is_file() and not p.is_symlink()}
        except OSError:
            result["disk_error"] = True
        for path, keys, multiplier in (("/proc/self/status", ("VmRSS", "VmHWM"), 1024),
                                        ("/proc/self/io", ("write_bytes", "wchar"), 1)):
            try:
                for line in Path(path).read_text().splitlines():
                    key, _, value = line.partition(":")
                    if key in keys:
                        result[key + "_bytes"] = int(value.split()[0]) * multiplier
            except (OSError, ValueError, IndexError):
                pass
        try:
            # Linux /proc starttime is clock ticks since boot, not wall time.
            fields=Path("/proc/self/stat").read_text().rsplit(")",1)[1].split()
            uptime=time.monotonic()-int(fields[19])/os.sysconf("SC_CLK_TCK")
            if uptime>0:
                result["uptime_seconds"]=round(uptime)
                if uptime>=3600 and "write_bytes_bytes" in result:
                    result["write_bytes_per_day"]=round(result["write_bytes_bytes"]*86400/uptime)
            result["open_fds"]=max(0,len(os.listdir("/proc/self/fd"))-1)
            result["threads"]=int(next(line.split()[1] for line in Path("/proc/self/status").read_text().splitlines() if line.startswith("Threads:")))
        except (OSError,ValueError,IndexError,StopIteration):
            pass
        result["serial"]=dict(getattr(self,"g",{}).get("_hpi_serial_stats",{}))
        return result

    def view(self):
        with self.lock:
            capacity_live=None
            try:
                s,zone,curve,_=self.snapshot()
                actual=s.mode
                relay="1" if s.relay else "0"
                blocker=self.activation_reason(s,zone,curve)
                model=self.thresholds.model(s)
                limit=ExperimentGuard.FREQUENCY_LIMITS.get((s.mode,s.relay))
                guard=self.experiment_guard
                valid=(blocker is None and self.pending is None and self.flag(self.raw("pch"))
                       and self.gpio("heatdemandpin") and s.fresh and not (s.error or s.override or s.defrost or s.dhw))
                state="unavailable"
                seconds=None
                if valid:
                    if s.hz==s.requested_hz==0:
                        state="idle"
                    elif not s.heating or min(s.hz,s.requested_hz)<=0 or abs(s.hz-s.requested_hz)>guard.FREQUENCY_TOLERANCE:
                        state="transition"
                    elif limit is None:
                        state="unknown_limit"
                    else:
                        saturated=min(s.hz,s.requested_hz)>=limit-guard.LIMIT_TOLERANCE
                        deficit=s.target-s.supply_temp>=guard.cfg["water_gap"]
                        state=("limited" if saturated else "modulating")+("_shortfall" if deficit else "_sufficient")
                    if (self.control=="experiment" and guard.previous is not None
                            and guard.previous[1:3]==(s.mode,s.relay)
                            and abs(guard.previous[3]-s.target)<=.25
                            and guard.capacity_state==state
                            and 0<=s.now-guard.previous[0]<=guard.MAX_GAP):
                        seconds=guard.capacity_seconds
                capacity_live={"fact":s.hz,"fset":s.requested_hz,"limit_hz":limit,
                               "utilization_pct":100*s.hz/limit if limit and valid else None,
                               "deficit_k":s.target-s.supply_temp if valid else None,
                               "state":state,"state_pl":self.CAPACITY_NAMES[state],"state_seconds":seconds}
                if blocker is not None or self.pending is not None or not self.flag(self.raw("pch")) or not self.gpio("heatdemandpin"):
                    model["start_eta_min"]=model["stop_eta_min"]=None
            except InactiveCircuit as e:
                actual=relay=zone=curve=model=None
                blocker=str(e)
            except Exception:
                actual=relay=zone=curve=model=None
                blocker="Brak pełnego, świeżego odczytu pompy lub GPIO"
            if self.pending is not None:
                blocker="Oczekiwanie na potwierdzenie poprzedniego polecenia"
            return dict(self.status,defrost_research=getattr(getattr(self,"_defrost_research",None),"view",None),adaptive_v9=_h9_report(self),indoor_event=self._indoor_event.report() if hasattr(self,"_indoor_event") else None,
                        local_ch_lease=self._ch_lease.plus_report() if hasattr(self,"_ch_lease") else None,
                        local_ch_minus_lease=self._ch_minus_lease.report() if hasattr(self,"_ch_minus_lease") else None,capacity_live=capacity_live,curve_shadow=_ac03_view(self),frame_gate_audit=_da_frame_audit_view(self),capacity_learning=self.capacity_learning.summary(include_rows=False),storage_diagnostics=self.storage_diagnostics(),control=self.control,mode=actual,relay=relay,
                        risk_pl=self.RISK_NAMES.get(self.status.get("risk")),control_pl=self.OWNER_NAMES.get(self.control),
                        ready=blocker is None,activation_blocker=blocker,curve=curve,zone=zone,pending=self.pending is not None,fault=self.fault,
                        fault_pl=self.display_reason(None,self.fault) if self.fault else None,
                        auto_resume_pending=self.resume_requested and getattr(self,"resume_mode",None)!="experiment",
                        experiment_resume_pending=self.resume_requested and getattr(self,"resume_mode",None)=="experiment",owner_storage_error=self.resume_error,threshold_model=model,
                        heater=self.heater_view(),curve_settings=self.curve_settings(),learning=self.learning.summary(),hysteresis=self.observer.summary(),
                        experiment={"counts":self.experiment_counts(),"levels":[m+("+FLimit" if l else " / OFF") for m,l in self.EXPERIMENT_LEVELS],
                                    "per_level":self.EXPERIMENT_CYCLES,"since":self.experiment_since,
                                    "resume_available":self.experiment_saved and self.control!="experiment",
                                    "initial":self.experiment_initial,"storage_error":self.experiment_error,"guard":self.guard_view(),
                                    "continuous":self.experiment_continuous,"continuous_seconds":self.continuous_trial.seconds,
                                    "continuous_reason":self.continuous_trial.reason,
                                    "checkpoint_seconds":(getattr(self,"partial_saved",None) or {}).get("seconds",0),
                                    "restoring_window":self.continuous_trial.resume_record is not None,
                                    "windows":self.experiment_windows,
                                    "continuous_stats":self.continuous_trial.stats})

# ADAPTIVE CURVE 0.4 SHADOW ONLY
"""Adaptive Curve 0.4 — read-only research, no actuator or persistence access.

Can be embedded in the reference Runtime by patch_runtime_shadow.py. Never
changes the native hcurve, confirmed R101, configuration or demand.
"""
import bisect as _ac03_bisect
import math as _ac03_math
import time as _ac03_time

_AC03_BOUNDS = (-15, -10, -8, -6, -4, -2, 0, 2, 4, 6, 8, 10, 15)


def _ac03_num(x):
    return type(x) in (float, int) and _ac03_math.isfinite(x)


def _ac03_points(points):
    if not isinstance(points, (tuple, list)) or len(points) != 14:
        raise ValueError('14 manual bands required')
    if any(not _ac03_num(x) or not 0 <= x <= 65 for x in points):
        raise ValueError('invalid manual band')
    return tuple(float(x) for x in points)


def _ac03_raw_band(outside):
    if not _ac03_num(outside) or not -50 <= outside <= 50:
        raise ValueError('invalid outdoor temperature')
    return _ac03_bisect.bisect_right(_AC03_BOUNDS, outside)


class CurveBandShadow:
    """Virtual band selection only. Native target is never altered or acknowledged."""
    def __init__(self, margin=.1, up=120, down=180, max_gap=65, raw_cap=None):
        if not all(_ac03_num(v) for v in (margin, up, down, max_gap)) or not (
                0 <= margin < 1 and up > 0 and down > 0 and max_gap > 0):
            raise ValueError('invalid shadow policy')
        if raw_cap is not None and (not _ac03_num(raw_cap) or raw_cap < max(up, down)):
            raise ValueError('invalid raw persistence cap')
        self.margin, self.up, self.down, self.max_gap = margin, up, down, max_gap
        self.raw_cap = raw_cap
        self.reset()

    def reset(self):
        self.context = self.band = self.last = self.pending = self.since = None
        self.source_since = self.last_source = None
        self.virtual = None
        self.clear_raw_candidate()

    def clear_raw_candidate(self):
        self.raw_pending = self.raw_since = self.raw_source_since = None

    def clear_candidate(self):
        self.pending = self.since = self.source_since = None

    def block(self, reason, *, reseed=False):
        if reseed:
            self.reset()
        else:
            self.clear_candidate()
            self.clear_raw_candidate()
        return {'reason': reason, 'shadow_target': self.virtual, 'candidate': None,
                'write_authorized': False}

    def step(self, now, outside, points, *, source_stamp, context, eligible):
        if not _ac03_num(now) or (self.last is not None and now <= self.last):
            return self.block('invalid_or_duplicate_clock')
        gap = self.last is not None and now-self.last > self.max_gap
        self.last = now
        if eligible is not True:
            return self.block('blocked')
        try:
            points = _ac03_points(points)
            raw_idx = _ac03_raw_band(outside)
        except (ValueError, TypeError):
            return self.block('invalid_curve', reseed=True)
        if not _ac03_num(source_stamp):
            return self.block('invalid_source', reseed=True)
        # Use the validated configured manual table; this is virtual only.
        ctx = (context, points)
        if self.context != ctx or gap or self.band is None:
            self.context, self.band, self.virtual = ctx, raw_idx, points[raw_idx]
            self.last_source = source_stamp
            self.clear_candidate()
            self.clear_raw_candidate()
            return self._result('reseed_after_gap' if gap else 'seed', raw_idx, raw_idx)
        if self.last_source is not None and source_stamp < self.last_source:
            return self.block('source_clock_reversed', reseed=True)
        self.last_source = source_stamp
        # Escape a persistent mismatch even inside the Schmitt deadband.
        # Cap counts only uninterrupted eligible observations of the SAME raw
        # band and requires a newer original outdoor sample (not a cache read).
        if points[raw_idx] == self.virtual:
            self.clear_raw_candidate()
        elif self.raw_pending != raw_idx:
            self.raw_pending, self.raw_since = raw_idx, now
            self.raw_source_since = source_stamp
        dest = self.band
        while dest > 0 and outside < _AC03_BOUNDS[dest-1]-self.margin:
            dest -= 1
        while dest < len(_AC03_BOUNDS) and outside >= _AC03_BOUNDS[dest]+self.margin:
            dest += 1
        want = points[dest]
        changed = False
        if want == self.virtual:
            self.band = dest
            self.clear_candidate()
            reason = 'hold_band'
        else:
            if dest != self.pending:
                self.pending, self.since, self.source_since = dest, now, source_stamp
            hold = self.up if want > self.virtual else self.down
            # Distinct primary outdoor observation required; elapsed time alone
            # cannot authorize a virtual transition.
            changed = now-self.since >= hold and source_stamp > self.source_since
            reason = 'shadow_band_changed' if changed else 'waiting_for_persistence'
        if (not changed and self.raw_cap is not None and self.raw_pending is not None
                and now-self.raw_since >= self.raw_cap
                and source_stamp > self.raw_source_since):
            dest, want = raw_idx, points[raw_idx]
            changed, reason = True, 'raw_persistence_cap'
        if changed:
            self.band, self.virtual = dest, want
            self.clear_candidate()
            self.clear_raw_candidate()
        return self._result(reason, raw_idx, dest, candidate=want if changed else None)

    def _result(self, reason, raw_idx, dest, candidate=None):
        return {'reason': reason, 'raw_band': raw_idx, 'candidate_band': dest,
                'shadow_band': self.band, 'shadow_target': self.virtual,
                'candidate': candidate, 'write_authorized': False}


def _ac03_observe(runtime, now):
    """Called under Runtime.lock by tick. Does not use any existing writers."""
    try:
        if not hasattr(runtime, '_ac03_shadow'):
            runtime._ac03_shadow = CurveBandShadow(raw_cap=300)
            runtime._ac03_comparators = {
                'time_only': CurveBandShadow(margin=0),
                'hysteresis_unbounded': CurveBandShadow(),
            }
            runtime._ac03_frames = None
        shadow = runtime._ac03_shadow
        comparators = runtime._ac03_comparators
        def publish(result, **meta):
            runtime._ac03_status = dict(result, **meta, observed_at=now,
                                        diagnostic_only=True)
        def stop(reason, reseed=False, **meta):
            variants = {k:v.block(reason, reseed=reseed) for k,v in comparators.items()}
            publish(shadow.block(reason, reseed=reseed), variants=variants, **meta)
        with runtime.frames_lock:
            frames = dict(runtime.frames)
        sample, zone, native, _ = runtime.snapshot(frames)
        stamps = tuple(frames[k][0] for k in ('R101', 'R141', 'R201', 'R241'))
        if runtime._ac03_frames is not None and not all(
                a > b for a,b in zip(stamps, runtime._ac03_frames)):
            stop('no_new_complete_frame_set')
            return
        runtime._ac03_frames = stamps
        if runtime.control != 'auto' or zone != 'normal':
            stop('wrong_owner_or_zone', True)
            return
        cfg = runtime.curve_settings()
        if not isinstance(cfg, dict) or cfg.get('mode') != 'manual' or runtime.g.get('heatingcurve') != 'manual':
            stop('not_manual_curve', True)
            return
        points = _ac03_points(cfg['points'])
        # The native manual calculator indexes hcman, not the editor object.
        # Refuse disagreement with the actual in-memory curve table.
        actual_points = _ac03_points([float(x) for x in runtime.g['hcman']])
        if points != actual_points:
            stop('curve_config_mismatch', True)
            return
        # Copy the primary row before validating it, so a change of source or
        # timestamp with the same temperature cannot mix generations.
        row = dict(runtime.g['_temp_primary']['outtemp'])
        outdoor = runtime.fresh_room_sensor('outtemp', _ac03_time.time())
        if outdoor is None:
            stop('outdoor_stale', True)
            return
        raw = points[_ac03_raw_band(outdoor)]
        meta = {'raw_base': raw, 'native_curve': native, 'confirmed_r101': sample.target,
                'outside': outdoor, 'two': sample.supply_temp, 'twi': sample.return_temp,
                'fact': sample.hz, 'fset': sample.requested_hz}
        if (sample.fresh is not True or sample.heating is not True or
                not runtime.flag(runtime.raw('pch')) or not runtime.gpio('heatdemandpin') or
                any(flag is not False for flag in (sample.defrost, sample.dhw, sample.override)) or
                type(sample.error) is not int or sample.error != 0 or
                runtime.pending is not None):
            stop('protected_or_pending', **meta)
            return
        if not all(_ac03_num(x) for x in (sample.hz, sample.requested_hz, native, sample.target)):
            stop('invalid_readback', **meta)
            return
        if min(sample.hz, sample.requested_hz) <= 0:
            stop('not_running', **meta)
            return
        if abs(raw-native) > .11 or abs(native-sample.target) > .11:
            stop('native_target_not_confirmed', **meta)
            return
        # fresh_room_sensor validates original timestamp/status; recheck source
        # and value after snapshot to avoid mixing sensor generations.
        if row.get('src') not in ('ds18b', 'ha', 'tao') or abs(float(row['value'])-outdoor) > .11:
            stop('source_changed_or_unknown', True, **meta)
            return
        stamp = float(row['ts'])
        if (runtime.fresh_room_sensor('outtemp', _ac03_time.time()) != outdoor
                or dict(runtime.g['_temp_primary']['outtemp']) != row):
            stop('source_changed_or_unknown', True, **meta)
            return
        context = (runtime.control, zone, cfg['mode'], row['src'],
                   str(runtime.g.get('outsidetemp', '')), str(runtime.g.get('outsidesensor', '')),
                   cfg['slope'],cfg['shift'],cfg['gain'])
        result = shadow.step(now, outdoor, points, source_stamp=stamp,
                             context=context, eligible=True)
        variants = {k:v.step(now, outdoor, points, source_stamp=stamp,
                            context=context, eligible=True) for k,v in comparators.items()}
        publish(result, variants=variants, policy='hysteresis_0.1K_cap_300s', **meta)
    except Exception:
        # This observer must never stop the existing regulator or serial path.
        try:
            runtime._ac03_shadow.reset()
            for v in getattr(runtime, '_ac03_comparators', {}).values():
                v.reset()
            runtime._ac03_status = {'reason':'observer_unavailable', 'observed_at':now,
                                    'write_authorized':False, 'diagnostic_only':True}
        except Exception:
            pass


def _ac03_view(runtime):
    try:
        value = dict(runtime._ac03_status)
        age = _ac03_time.monotonic()-value['observed_at']
        if not 0 <= age <= 65:
            raise ValueError('stale')
        value['age_s'] = round(age, 1)
        return value
    except Exception:
        return {'reason':'no_recent_observation', 'write_authorized':False,
                'diagnostic_only':True}

# ADAPTIVE CURVE SHADOW REPORT — RAM only; never used as control input.
from collections import deque as _ac04_deque
_AC04_VALID = frozenset(('seed','reseed_after_gap','hold_band',
                        'waiting_for_persistence','shadow_band_changed','raw_persistence_cap'))
_AC04_RESEED = frozenset(('seed','reseed_after_gap'))
_AC04_FIELDS = ('raw_base','native_curve','confirmed_r101','outside','two','twi','fact','fset')
_AC04_SERIES = ('native_curve','shadow','time_only','hysteresis_unbounded')
_AC04_MAX = 2880
_AC04_SECONDS = 86400
_AC04_GAP = 65


def _ac04_value(v):
    return float(v) if _ac03_num(v) else None


class CurveShadowReport:
    """Compare the same eligible adjacent samples; no inferred avoided writes."""
    def __init__(self):
        self.rows = _ac04_deque(maxlen=_AC04_MAX)

    def add(self, now, wall, status):
        if not (_ac03_num(now) and _ac03_num(wall)):
            return
        if self.rows and now <= self.rows[-1]['mono']:
            return
        while self.rows and now-self.rows[0]['mono'] > _AC04_SECONDS:
            self.rows.popleft()
        s = status if isinstance(status, dict) and status.get('observed_at') == now else {}
        reason = s.get('reason') if isinstance(s.get('reason'), str) else 'no_recent_observation'
        row = dict(mono=now, at=wall, reason=reason)
        row.update({k:_ac04_value(s.get(k)) for k in _AC04_FIELDS})
        vs = s.get('variants')
        vs = vs if isinstance(vs,dict) else {}
        results = {'shadow':s}
        results.update({k:vs.get(k) for k in ('time_only','hysteresis_unbounded')})
        valid = all(row[k] is not None for k in ('raw_base','native_curve','confirmed_r101','outside'))
        valid = valid and abs(row['raw_base']-row['native_curve'])<=.11 and abs(row['native_curve']-row['confirmed_r101'])<=.11
        reseed = False
        for key, val in results.items():
            val = val if isinstance(val,dict) else {}
            r = val.get('reason')
            v = _ac04_value(val.get('shadow_target'))
            ok = isinstance(r,str) and r in _AC04_VALID and v is not None and val.get('write_authorized') is False
            row[key] = v if ok else None
            row[key+'_candidate'] = _ac04_value(val.get('candidate')) if ok else None
            row[key+'_reason'] = r if isinstance(r,str) else 'no_recent_observation'
            valid = valid and ok
            reseed = reseed or (isinstance(r,str) and r in _AC04_RESEED)
        row['eligible'] = bool(valid)
        row['reseed'] = bool(reseed)
        if not valid:
            for k in ('shadow','time_only','hysteresis_unbounded'):
                row[k] = row[k+'_candidate'] = None
        self.rows.append(row)

    def summary(self, now):
        rows = [r for r in self.rows if 0 <= now-r['mono'] <= _AC04_SECONDS]
        changes = {k:0 for k in _AC04_SERIES}
        paired = covered = 0.0
        blocked = {}
        events = []
        prev = None
        bins = {}
        for r in rows:
            if prev is not None:
                dt = r['mono']-prev['mono']
                if 0 < dt <= _AC04_GAP:
                    covered += dt
                    if prev['eligible'] and r['eligible'] and not r['reseed']:
                        paired += dt
                        for k in _AC04_SERIES:
                            if r[k] != prev[k]:
                                changes[k] += 1
                    elif not prev['eligible'] and not r['eligible'] and prev['reason']==r['reason']:
                        blocked[r['reason']] = blocked.get(r['reason'],0)+dt
            changed = prev is None or r['reason']!=prev['reason'] or r['eligible']!=prev['eligible']
            changed = changed or any(r[k+'_candidate'] is not None for k in ('shadow','time_only','hysteresis_unbounded'))
            if changed:
                events.append({k:v for k,v in r.items() if k!='mono'})
            # Last sampled value in a well-covered, eligible 5-minute bin.
            slot = int(r['mono']//300)
            if slot not in bins:
                bins[slot] = [r, r, r['eligible']]
            else:
                z = bins[slot]
                z[2] = z[2] and r['eligible'] and not r['reseed'] and 0 < r['mono']-z[1]['mono'] <= _AC04_GAP
                z[1] = r
            prev = r
        chart = []
        for slot,(first,last,ok) in sorted(bins.items()):
            # Partial trailing and leading windows are not complete.
            ok = ok and last['mono']-first['mono'] >= 230 and (slot+1)*300 <= now
            chart.append(dict(slot=slot,at=last['at'],
                              age_min=round((now-last['mono'])/60,2),
                              **{k:last[k] if ok else None for k in
                                 ('raw_base','native_curve','confirmed_r101','shadow','time_only','hysteresis_unbounded')}))
        span = rows[-1]['mono']-rows[0]['mono'] if rows else 0
        return dict(available=bool(rows), retention='ram_only', retention_hours=24,
                    sample_limit=_AC04_MAX, samples=len(rows),
                    eligible_samples=sum(r['eligible'] for r in rows),
                    since=rows[0]['at'] if rows else None,
                    last_at=rows[-1]['at'] if rows else None,
                    current_age_s=round(now-rows[-1]['mono'],1) if rows else None,
                    paired_seconds=round(paired,1), covered_seconds=round(covered,1),
                    gap_seconds=round(max(0,span-covered),1),
                    excluded_covered_seconds=round(max(0,covered-paired),1),
                    changes=changes, blocked_seconds={k:round(v,1) for k,v in blocked.items()},
                    events=events[-60:], chart=chart[-289:],
                    diagnostic_only=True,write_authorized=False)


def _ac04_record(runtime, now):
    try:
        if not hasattr(runtime,'_ac04_history'):
            runtime._ac04_history = CurveShadowReport()
        runtime._ac04_history.add(now,_ac03_time.time(),getattr(runtime,'_ac03_status',None))
    except Exception:
        pass


def _ac04_report(runtime):
    try:
        h = getattr(runtime,'_ac04_history',None)
        return (h if h is not None else CurveShadowReport()).summary(_ac03_time.monotonic())
    except Exception:
        return {'available':False,'reason':'report_unavailable','retention':'ram_only',
                'diagnostic_only':True,'write_authorized':False}


# NFW diagnostic-only trial; v0.3 candidate
def _nfw_build():
    def _legacy():
        """Opt-in passive research recorder. No serial, network, GPIO or controller I/O.

        Call offer() from a SINGLE producer after copying existing cached native banks.
        The producer never performs disk I/O or waits for the worker. All field
        interpretations marked candidate remain hypotheses; raw words are authoritative.
        """
        from collections import deque
        import fcntl
        import json
        import math
        import os
        from pathlib import Path
        import queue
        import stat
        import threading
        import time
        import uuid

        BANKS = {"R101": 6, "R141": 16, "R201": 1, "R241": 22}
        CONTEXT = frozenset(("flimit_gpio", "heat_demand", "cool_demand", "preset",
                             "outside_c", "inside_c", "meter_w", "meter_age_s",
                             "target_c", "owner", "heater_connected"))
        PRE_S, POST_S = 300, 1200
        MIN_PERIOD_S, MAX_AGE_S, MAX_SKEW_S = 1.0, 5.0, 3.0
        QUEUE_MAX, RING_MAX = 64, 302
        HEARTBEAT_S, FLUSH_S, BATCH_MAX = 30, 60, 256
        SESSION_BYTES, TOTAL_BYTES, MAX_FILES = 16*1024*1024, 64*1024*1024, 8


        def finite(x):
            try:
                return type(x) in (int, float) and math.isfinite(x)
            except OverflowError:
                return False


        def signed12(x):
            return (x - 4096 if x & 0x800 else x) / 10


        def decode(b):
            a, h, m, o = (b[k] for k in BANKS)
            return {
                "defrost": bool(h[0] & 0x2000),
                "heater_reported": bool(h[3] & 0x0100),
                "pump_reported": bool(h[3] & 0x0200),
                "water_valve_bits": h[0] & 0x0600,
                "r101_mode_bits": a[0] & 0x0087,
                "preset_raw": m[0],
                "freq_a_r243_low": o[2] & 255,
                "freq_b_r244_high": o[3] >> 8,
                "fan1_raw": o[3] & 255,
                "fan2_raw": o[4] >> 8,
                "eev_high_candidate": o[4] & 255,
                "eev_legacy": o[5] >> 8,
                "eev_word_candidate": ((o[4] & 255) << 8) | (o[5] >> 8),
                "a57_hours_candidate": ((h[8] & 255) << 8) | (h[9] >> 8),
                "a58_hours_candidate": ((h[9] & 255) << 8) | (h[10] >> 8),
                "r144_high": h[3] >> 8, "a50_raw_candidate": h[3] & 255,
                "a51_raw_candidate": ((h[4] >> 8 & 15) << 8) | (h[4] & 255),
                "a52_c_candidate": signed12(((h[4] >> 12) << 8) | (h[5] >> 8)),
                "r155": h[14], "r156": h[15], "r241": o[0],
                "r242": o[1], "r243_high": o[2] >> 8,
                "active_error_raw": h[0] & 255, "outdoor_error_raw": o[0] & 255,
                "outdoor_archive_candidate": [o[19] >> 8, o[19] & 255, o[20] >> 8],
                "twi_c": (((h[5] & 15) << 8) | (h[6] >> 8)) / 10,
                "two_c": (((h[5] >> 4 & 15) << 8) | (h[6] & 255)) / 10,
                "tao_c": signed12(o[12] & 4095),
                "tdef_c": signed12(((o[12] >> 12) << 8) | (o[13] >> 8)),
                "toil_c_candidate": signed12(((o[13] & 15) << 8) | (o[14] >> 8)),
                "compressor_current_a": (o[15] >> 8) * 0.2,
                "compressor_voltage_v": (o[15] & 255) * 4,
                "pd_target_gauge_bar_candidate": (o[5] & 255) * 0.2,
                "ps_target_gauge_bar_candidate": (o[8] >> 8) * 0.2,
                "flimit_native_candidate": bool(h[14] & 0x10),
                "pd_gauge_bar_candidate": (o[6] >> 8) * 0.2,
                "ps_gauge_bar_candidate": (o[8] & 255) * 0.2,
            }


        def triggers(old, new):
            a, b = old["decoded"], new["decoded"]
            out = []
            for k in ("defrost", "heater_reported", "pump_reported",
                      "water_valve_bits", "r101_mode_bits", "preset_raw",
                      "flimit_native_candidate", "a57_hours_candidate",
                      "a58_hours_candidate", "eev_high_candidate"):
                if a[k] != b[k]:
                    out.append(k)
            for k, mask in (("r144_high", 0xff), ("r155", 0xffff),
                            ("r156", 0xffff), ("r241", 0xffff),
                            ("r242", 0xffff), ("r243_high", 0xff),
                            ("active_error_raw", 0xff), ("a50_raw_candidate", 0xff)):
                if (a[k] ^ b[k]) & mask:
                    out.append(k + "_mask")
            for k in ("freq_a_r243_low", "freq_b_r244_high"):
                if (a[k] == 0) != (b[k] == 0):
                    out.append(k + "_zero_edge")
            if not a["defrost"] and not b["defrost"]:
                prior, current = a["freq_a_r243_low"], b["freq_a_r243_low"]
                if current == 30 and prior >= 34:
                    out.append("predefrost_35" if prior >= 35 else "predefrost_34_exploratory")
                elif current == 30 and 30 < prior < 34:
                    out.append("ordinary_30hz_control")
            for k in ("flimit_gpio", "heat_demand", "cool_demand", "preset"):
                x, y = old["context"].get(k), new["context"].get(k)
                if x is not None and y is not None and x != y:
                    out.append("context_" + k)
            return out


        class Core:
            """Single worker; deterministic capture logic with injectable journal."""
            def __init__(self, emit, pre_s=PRE_S, post_s=POST_S):
                self.emit = emit
                self.pre_s, self.post_s = pre_s, post_s
                self.ring = deque(maxlen=RING_MAX)
                self.persisted_recent = set()
                self.previous = None
                self.last_seq = None
                self.last_written = -1
                self.last_heartbeat = None
                self.active_until = None
                self.invalid = self.duplicates = self.accepted = self.events = self.gaps = 0

            def gap(self, row, reason):
                self.gaps += 1
                self.emit({"kind": "gap", "seq": row["seq"], "wall": row["wall"],
                           "mono": row["mono"], "reason": reason})
                self.previous = None
                self.active_until = None
                self.ring.clear()
                self.persisted_recent.clear()
                self.last_heartbeat = None

            def write(self, row):
                if row["seq"] > self.last_written:
                    self.emit(row)
                    self.last_written = row["seq"]
                    self.persisted_recent.add(row["seq"])

            def feed(self, row):
                seq, now = row["seq"], row["mono"]
                if self.last_seq is not None and seq != self.last_seq + 1:
                    self.gap(row, "producer_queue_drop")
                self.last_seq = seq
                if not row.get("valid", False):
                    self.invalid += 1
                    if self.previous is not None or not self.gaps:
                        self.gap(row, "invalid_or_stale_source")
                    return
                prev = self.previous
                if prev is not None:
                    if now <= prev["mono"] or now-prev["mono"] > MAX_AGE_S:
                        self.gap(row, "sample_gap")
                        prev = None
                    elif any(row["stamps"][k] < prev["stamps"][k] for k in BANKS):
                        self.gap(row, "bank_timestamp_regression")
                        prev = None
                    elif any(row["stamps"][k] == prev["stamps"][k] and
                             row["banks"][k] != prev["banks"][k] for k in BANKS):
                        self.invalid += 1
                        self.gap(row, "bank_content_changed_without_timestamp")
                        return
                    elif row["stamps"] == prev["stamps"]:
                        self.duplicates += 1
                        return
                row["kind"] = "frame"
                row["decoded"] = decode(row["banks"])
                row["changed_banks"] = [k for k in BANKS
                                        if prev is None or row["stamps"][k] > prev["stamps"][k]]
                reasons = triggers(prev, row) if prev is not None else []
                row["events"] = reasons
                self.accepted += 1
                self.previous = row
                while self.ring and now-self.ring[0]["mono"] > self.pre_s:
                    self.ring.popleft()
                self.ring.append(row)

                if reasons:
                    self.events += 1
                    duration = min(90, self.post_s) if reasons == ["ordinary_30hz_control"] else self.post_s
                    self.active_until = max(self.active_until or now, now+duration)
                    # Earlier low-rate heartbeats may already be on disk. A separate
                    # sequence-indexed backfill record avoids losing the RAM prehistory.
                    # Backfill contains ONLY previously unwritten rows.
                    for x in self.ring:
                        if x["seq"] > self.last_written:
                            self.write(x)
                        elif x["seq"] not in self.persisted_recent:
                            self.emit(dict(x, kind="backfill"))
                            self.persisted_recent.add(x["seq"])
                elif self.active_until is not None and now <= self.active_until:
                    self.write(row)
                else:
                    if self.active_until is not None:
                        self.emit({"kind": "window_end", "seq": seq, "wall": row["wall"],
                                   "mono": now})
                        self.active_until = None
                    if self.last_heartbeat is None or now-self.last_heartbeat >= HEARTBEAT_S:
                        self.write(row)
                        self.last_heartbeat = now

                # Bounded by ring size; forget sequence identifiers older than RAM.
                self.persisted_recent.intersection_update(x["seq"] for x in self.ring)


        class CaptureUnavailable(Exception):
            """Expected observer-only lifecycle stop, not an I/O failure."""
            def __init__(self,reason,prior=None,complete=False):
                super().__init__(reason)
                self.reason=reason
                self.prior=prior
                self.complete=complete

        def claimed_session(directory, claim):
            """Inspect a previous explicit trial under the existing exclusive lock.
            Never modify its marker or capture; a missing terminal is not completion.
            """
            def checked_fd(path, limit):
                fd=os.open(path,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                try:
                    st=os.fstat(fd)
                    if (not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid()
                        or st.st_nlink!=1 or st.st_mode & 0o077 or st.st_size>limit):
                        raise OSError("unsafe previous research file")
                    return fd,st.st_size
                except BaseException:
                    os.close(fd)
                    raise
            fd,size=checked_fd(claim,64)
            try:
                raw=os.pread(fd,size,0)
            finally:
                os.close(fd)
            if (len(raw)!=33 or raw[-1:]!=b"\n"
                or any(c not in b"0123456789abcdef" for c in raw[:-1])):
                raise OSError("invalid previous research claim")
            session=raw[:-1].decode("ascii")
            prior={"session":session,"state":"incomplete"}
            try:
                fd,size=checked_fd(directory/("capture-"+session+".jsonl"),SESSION_BYTES)
            except FileNotFoundError:
                return prior
            try:
                lead=os.pread(fd,min(size,8192),0)
                tail=os.pread(fd,min(size,8192),max(0,size-8192))
            finally:
                os.close(fd)
            # Header and terminal must both be intact, and belong to this session.
            try:
                header=json.loads(lead.split(b"\n",1)[0])
                end=json.loads(tail.rstrip(b"\n").rsplit(b"\n",1)[-1]) if tail.endswith(b"\n") else None
                if (isinstance(header,dict) and header.get("kind")=="header"
                    and header.get("session")==session and isinstance(end,dict)
                    and end.get("kind")=="end"
                    and ((header.get("schema")==3 and end.get("state") in ("complete","quota_complete"))
                         or (header.get("schema")==1 and "stats" in end))):
                    prior["state"]="complete"
                    reason=end.get("reason",end.get("stop_reason"))
                    if isinstance(reason,str) and len(reason)<=80:
                        prior["stop_reason"]=reason
            except (ValueError,TypeError):
                pass
            return prior

        class Journal:
            """Append-only session, hard quotas, no deletion of previous captures."""
            def __init__(self, directory, session, trial_id=None):
                self.path = Path(directory)
                self.path.mkdir(mode=0o700, parents=False, exist_ok=True)
                s = self.path.lstat()
                if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.geteuid() or s.st_mode & 0o077:
                    raise OSError("unsafe research directory")
                self.lock = os.open(self.path/"capture.lock",
                                    os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
                self.fd = None
                self.pending = []
                self.pending_bytes = self.written = self.flushes = 0
                self.last_flush = time.monotonic()
                try:
                    st = os.fstat(self.lock)
                    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_nlink != 1:
                        raise OSError("unsafe research lock")
                    try:
                        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError as exc:
                        raise CaptureUnavailable("capture_busy") from exc
                    files = list(self.path.glob("capture-*.jsonl"))
                    sizes = []
                    for p in files:
                        st = p.lstat()
                        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
                            raise OSError("unsafe existing capture")
                        sizes.append(st.st_size)
                    if len(files) >= MAX_FILES or TOTAL_BYTES-sum(sizes)<4096:
                        raise CaptureUnavailable("capture_quota")
                    self.budget = min(SESSION_BYTES, TOTAL_BYTES-sum(sizes))
                    if trial_id is not None:
                        if not isinstance(trial_id, str) or not 1 <= len(trial_id) <= 64 or not all(c.isascii() and (c.isalnum() or c in "-_") for c in trial_id):
                            raise OSError("invalid trial id")
                        claim_path=self.path/("trial-"+trial_id+".used")
                        try:
                            claim = os.open(claim_path,
                                            os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                        except FileExistsError as exc:
                            prior=claimed_session(self.path,claim_path)
                            raise CaptureUnavailable("trial_already_claimed_or_file_exists",
                                prior,prior["state"]=="complete") from exc
                        try:
                            os.write(claim, (session+"\n").encode("ascii"))
                            os.fsync(claim)
                        finally:
                            os.close(claim)
                    self.file = self.path/("capture-"+session+".jsonl")
                    self.fd = os.open(self.file, os.O_CREAT | os.O_EXCL | os.O_WRONLY |
                                      os.O_NOFOLLOW, 0o600)
                except BaseException:
                    os.close(self.lock)
                    raise

            def add(self, row):
                line = (json.dumps(row, separators=(",", ":"), allow_nan=False)+"\n").encode()
                if len(line) > 8192 or self.written+self.pending_bytes+len(line) > self.budget:
                    self.flush(force=True)
                    raise OSError("research capture quota reached")
                self.pending.append(line)
                self.pending_bytes += len(line)
                if len(self.pending) >= BATCH_MAX:
                    self.flush()

            def flush(self, force=False):
                if not self.pending or (not force and len(self.pending) < BATCH_MAX and
                                        time.monotonic()-self.last_flush < FLUSH_S):
                    return
                data = memoryview(b"".join(self.pending))
                while data:
                    n = os.write(self.fd, data)
                    if n <= 0:
                        raise OSError("short capture write")
                    self.written += n
                    data = data[n:]
                os.fsync(self.fd)
                self.pending.clear()
                self.pending_bytes = 0
                self.flushes += 1
                self.last_flush = time.monotonic()

            def close(self, flush=True):
                if self.fd is None:
                    return
                try:
                    if flush:
                        self.flush(force=True)
                finally:
                    fd, self.fd = self.fd, None
                    try:
                        os.close(fd)
                    finally:
                        os.close(self.lock)


        class FrameWatch:
            """Explicitly started, single-producer, fail-closed diagnostic worker."""
            def __init__(self, directory, *, trial_id=None, max_duration_s=21600):
                if not finite(max_duration_s) or not 1 <= max_duration_s <= 21600:
                    raise ValueError("invalid trial duration")
                self.directory = directory
                self.trial_id = trial_id
                self.max_duration_s = max_duration_s
                self.stop_reason = None
                self.session = uuid.uuid4().hex
                self.q = queue.Queue(maxsize=QUEUE_MAX)
                self.stop = threading.Event()
                self.ready = threading.Event()
                self.thread = None
                self.state = "new"
                self.error = None
                self.seq = self.dropped = self.throttled = 0
                self.last_offer = None
                self.queue_high_water = 0
                self.adapter_errors = self.adapter_skipped = 0
                self.stats = {}

            def start(self):
                if self.thread is not None:
                    raise RuntimeError("single-use recorder")
                self.thread = threading.Thread(target=self._run, daemon=True,
                                               name="native-frame-research")
                self.thread.start()

            def offer(self, banks, stamps, context=None, *, mono=None, wall=None):
                """Nonblocking, bounded copying only; stamps use the same monotonic clock."""
                if self.state != "running" or self.stop.is_set():
                    return False
                now = time.monotonic() if mono is None else mono
                wall = time.time() if wall is None else wall
                if not finite(now) or not finite(wall):
                    return False
                if self.last_offer is not None and 0 <= now-self.last_offer < MIN_PERIOD_S:
                    self.throttled += 1
                    return False
                self.last_offer = now
                self.seq += 1
                row = {"seq": self.seq, "mono": now, "wall": wall, "valid": False}
                try:
                    if not isinstance(banks, dict) or not isinstance(stamps, dict):
                        raise ValueError("missing banks")
                    if set(banks) != set(BANKS) or set(stamps) != set(BANKS):
                        raise ValueError("bank set")
                    copied = {}
                    for k, n in BANKS.items():
                        values = banks[k]
                        if not isinstance(values, (tuple, list)) or len(values) != n:
                            raise ValueError("bank length")
                        copied[k] = tuple(values)
                        if not all(type(v) is int and 0 <= v <= 65535 for v in copied[k]):
                            raise ValueError("word range")
                    stamps = {k: stamps[k] for k in BANKS}
                    if not all(finite(v) and 0 <= now-v <= MAX_AGE_S for v in stamps.values()):
                        raise ValueError("stale bank")
                    if max(stamps.values())-min(stamps.values()) > MAX_SKEW_S:
                        raise ValueError("bank skew")
                    c = {}
                    if isinstance(context, dict):
                        for k in CONTEXT:
                            v = context.get(k)
                            if type(v) is bool or finite(v) or type(v) is str and len(v) <= 40:
                                c[k] = v
                    row.update(valid=True, banks=copied, stamps=stamps, context=c)
                except (ValueError, TypeError, KeyError):
                    pass
                try:
                    self.q.put_nowait(row)
                    self.queue_high_water = max(self.queue_high_water, self.q.qsize())
                    return True
                except queue.Full:
                    self.dropped += 1
                    return False

            def _run(self):
                j = None
                worker_cpu_start = time.thread_time()
                started = last_good = budget_at = time.monotonic()
                budget_cpu = worker_cpu_start
                try:
                    j = Journal(self.directory, self.session, self.trial_id)
                    core = Core(j.add)
                    j.add({"kind": "header", "schema": 1, "session": self.session,
                           "wall": time.time(), "banks": BANKS, "diagnostic_only": True,
                           "write_authorized": False, "pre_s": PRE_S, "post_s": POST_S,
                           "max_duration_s": self.max_duration_s, "trial_id": self.trial_id})
                    self.state = "running"
                    self.ready.set()
                    while not self.stop.is_set() or not self.q.empty():
                        try:
                            row = self.q.get(timeout=0.5)
                        except queue.Empty:
                            row = None
                        if row is not None:
                            accepted_before = core.accepted
                            core.feed(row)
                            if core.accepted > accepted_before:
                                last_good = time.monotonic()
                        j.flush()
                        now = time.monotonic()
                        reason = None
                        if now-started >= self.max_duration_s:
                            reason = "trial_duration"
                        elif now-last_good > 90:
                            reason = "source_stale"
                        elif self.dropped >= 16 or self.adapter_errors >= 16:
                            reason = "producer_overload"
                        if now-budget_at >= 60:
                            cpu = time.thread_time()
                            if (cpu-budget_cpu)/(now-budget_at) > 0.03:
                                reason = "worker_cpu_budget"
                            budget_at, budget_cpu = now, cpu
                        if reason is not None and not self.stop.is_set():
                            self.stop_reason = reason
                            self.stop.set()
                        self.stats = {"accepted": core.accepted, "invalid": core.invalid,
                                      "duplicates": core.duplicates, "events": core.events,
                                      "gaps": core.gaps, "ring_rows": len(core.ring),
                                      "written_bytes": j.written, "flushes": j.flushes,
                                      "last_frame_wall": core.previous["wall"] if core.previous else None,
                                      "last_frame_mono": core.previous["mono"] if core.previous else None,
                                      "active_window": core.active_until is not None,
                                      "worker_cpu_s": round(time.thread_time()-worker_cpu_start, 6)}
                    j.add({"kind": "end", "wall": time.time(),
                           "window_incomplete": core.active_until is not None,
                           "stop_reason": self.stop_reason or "requested",
                           "stats": self.summary()})
                    j.close()
                    j = None
                    self.state = "complete"
                except CaptureUnavailable as exc:
                    self.error = None
                    self.stop_reason = exc.reason
                    self.state = "complete" if exc.complete else "not_started"
                    if exc.prior is not None:
                        self.stats["previous_session"] = exc.prior
                except Exception as exc:
                    self.error = type(exc).__name__ + ": " + str(exc)[:160]
                    self.state = "failed"
                finally:
                    self.stop.set()
                    self.ready.set()
                    if j is not None:
                        try:
                            j.close(flush=False)
                        except OSError:
                            pass

            def summary(self):
                last = self.stats.get("last_frame_mono")
                age = time.monotonic()-last if last is not None else None
                return dict(self.stats, state=self.state, error=self.error,
                            session=self.session, dropped=self.dropped,
                            stop_reason=self.stop_reason, adapter_errors=self.adapter_errors,
                            adapter_skipped=self.adapter_skipped,
                            throttled=self.throttled, queue_rows=self.q.qsize(),
                            queue_high_water=self.queue_high_water, last_frame_age_s=age,
                            source_fresh=self.state == "running" and age is not None
                            and 0 <= age <= MAX_AGE_S)

            def close(self, timeout=5):
                """Only call from lifecycle/shutdown path, never a serial callback."""
                self.stop.set()
                if self.thread is not None:
                    self.thread.join(timeout)
                return self.state
        return FrameWatch, Journal, MAX_AGE_S, CaptureUnavailable

    FrameWatch, Journal, MAX_AGE_S, CaptureUnavailable = _legacy()
    """Lossless compact native words and timestamps; optional cached context."""
    BANKS = {"R101":6,"R141":16,"R201":1,"R241":22}
    def flatten(banks):
        if set(banks)!=set(BANKS):
            raise ValueError("banks")
        out=[]
        for k,n in BANKS.items():
            v=banks[k]
            if len(v)!=n or any(type(x) is not int or not 0<=x<=65535 for x in v):
                raise ValueError("words")
            out.extend(v)
        return out
    def encode(row, previous=None):
        words=flatten(row["banks"])
        base=None if previous is None else flatten(previous["banks"])
        full=base is None or row["seq"]%60==0 or row["seq"]!=previous["seq"]+1
        delta=[] if full else [[i,v] for i,v in enumerate(words) if v!=base[i]]
        if len(delta)>22:
            full=True
        payload=words if full else delta
        result=[row["seq"],row["mono"],row["wall"],[row["stamps"][k] for k in BANKS],int(full),payload]
        if "context" in row:
            result.append(dict(row["context"]))
        return result
    def decode(record, previous=None):
        if len(record) not in (6,7):
            raise ValueError("record shape")
        seq,mono,wall,stamps,full,payload=record[:6]
        if full==1:
            words=list(payload)
        elif full==0 and previous is not None and seq==previous["seq"]+1:
            words=flatten(previous["banks"])
            seen=set()
            for i,v in payload:
                if type(i) is not int or not 0<=i<45 or i in seen:
                    raise ValueError("delta index")
                seen.add(i)
                words[i]=v
        else:
            raise ValueError("missing checkpoint")
        if len(words)!=45 or len(stamps)!=4:
            raise ValueError("length")
        banks={}; i=0
        for k,n in BANKS.items():
            banks[k]=words[i:i+n];i+=n
        flatten(banks)
        result=dict(seq=seq,mono=mono,wall=wall,stamps=dict(zip(BANKS,stamps)),banks=banks)
        if len(record)==7:
            if not isinstance(record[6],dict):
                raise ValueError("context")
            result["context"]=dict(record[6])
        return result
    def masks(rows):
        out=[0]*45
        for a,b in zip(rows,rows[1:]):
            if b["seq"]!=a["seq"]+1 or not 0<b["mono"]-a["mono"]<=2.5:
                continue
            for i,(x,y) in enumerate(zip(flatten(a["banks"]),flatten(b["banks"]))):
                out[i]|=x^y
        return out

    """Offline event engine; worker-side only. No HA or device writes."""
    from collections import deque
    import json
    class Events:
        def __init__(self, budget=16*1024*1024):
            self.ring=deque(maxlen=302)
            self.active=None
            self.previous=None
            self.reports=deque(maxlen=8)
            self.budget=budget
            self.used=0
            self.state="running"
            self.completed=0
            self.incomplete=0
            self.gaps=0
            self.duplicates=0

        def feed(self,row):
            if self.state!="running":
                return None
            if not row.get("valid",True):
                self.discontinuity()
                return None
            flatten(row["banks"])
            old=self.previous
            if old:
                bad=(row["seq"]!=old["seq"]+1 or
                     not 0<row["mono"]-old["mono"]<=2.5 or
                     any(row["stamps"][k]<old["stamps"][k] or
                         row["stamps"][k]-old["stamps"][k]>2.5 or
                         (row["stamps"][k]==old["stamps"][k] and
                          row["banks"][k]!=old["banks"][k]) for k in BANKS))
                if bad:
                    self.discontinuity()
                    old=None
                elif row["stamps"]==old["stamps"]:
                    # Preserve producer sequence continuity but do not claim a new native sample.
                    self.duplicates+=1
                    self.previous=row
                    return None
            self.previous=row
            while self.ring and row["mono"]-self.ring[0]["mono"]>300:
                self.ring.popleft()
            self.ring.append(row)
            on=bool(row["banks"]["R141"][0]&8192)
            was=bool(old and old["banks"]["R141"][0]&8192)
            if old and on and not was and self.active is None:
                self.active={"rows":list(self.ring),"on":row["stamps"]["R141"],
                             "on_wall":row["wall"]-(row["mono"]-row["stamps"]["R141"]),
                             "off":None}
                return None
            a=self.active
            if a is None:
                return None
            a["rows"].append(row)
            if on and not was and a["off"] is not None:
                # Do not silently merge two distinct defrost cycles.
                self.incomplete+=1
                self.active={"rows":list(self.ring),"on":row["stamps"]["R141"],
                             "on_wall":row["wall"]-(row["mono"]-row["stamps"]["R141"]),
                             "off":None}
                return None
            if was and not on and a["off"] is None:
                a["off"]=row["stamps"]["R141"]
            if row["mono"]-a["on"]>1800 or len(a["rows"])>2200:
                self.active=None
                self.incomplete+=1
                return None
            if a["off"] is None or row["mono"]<a["off"]+90:
                return None
            self.active=None
            records=[]; prev=None
            for x in a["rows"]:
                records.append(encode(x,prev));prev=x
            report=summarize(a)
            payload=json.dumps({"records":records,"report":report},separators=(",",":"),allow_nan=False).encode()+b"\n"
            if self.used+len(payload)>self.budget:
                self.state="quota_complete"
                return None
            self.used+=len(payload)
            self.completed+=1
            self.reports.append(report)
            return payload

        def discontinuity(self):
            if self.active is not None:
                self.incomplete+=1
            self.active=None
            self.previous=None
            self.ring.clear()
            self.gaps+=1

        def summary(self):
            return {"schema":3,"diagnostic_only":True,"state":self.state,
                    "completed":self.completed,"bytes":self.used,
                    "incomplete":self.incomplete,"gaps":self.gaps,"duplicates":self.duplicates,
                    "latest":self.reports[-1] if self.reports else None}
    def summarize(a):
        rows=a["rows"]; on=a["on"]; off=a["off"]
        masks={p:[0]*45 for p in ("pre","onset","active","end","post")}
        gaps=0
        for x,y in zip(rows,rows[1:]):
            offset=0
            for k,n in BANKS.items():
                t=y["stamps"][k];dt=t-x["stamps"][k]
                if dt==0 and x["banks"][k]==y["banks"][k]:
                    offset+=n;continue
                if not 0<dt<=2.5:
                    gaps+=1;offset+=n;continue
                p="pre" if t<on-1.5 else "onset" if t<=on+1.5 else "active" if t<off-1.5 else "end" if t<=off+1.5 else "post"
                if t>=on-120:
                    for i,(u,v) in enumerate(zip(x["banks"][k],y["banks"][k])):
                        masks[p][offset+i]|=u^v
                offset+=n
        # Exact first-bank coverage is assessed separately from producer clock.
        pre_covered=all(rows[0]["stamps"][k]<=on-120 for k in BANKS)
        return {"bits":720,"duration_s":round(off-on,3),"bank_gaps":gaps,
                "on_wall":a.get("on_wall"),"pre_covered":pre_covered,
                "samples":len(rows),"masks":{k:"".join("%04x"%v for v in m) for k,m in masks.items()},
                "pre_changed":sum(bin(v).count("1") for v in masks["pre"])}

    """Offline report contract; no live HA registration or file writes."""
    import json
    import time
    def report(engine):
        s=engine.summary()
        latest=s["latest"]
        return {"schema":3,"diagnostic_only":True,"write_authorized":False,
                "state":s["state"],"completed":s["completed"],"bytes":s.get("written_bytes",s.get("bytes",0)),
                "latest":None if latest is None else {
                    k:latest[k] for k in ("bits","duration_s","bank_gaps","samples","pre_changed","on_wall","pre_covered")
                }}
    def bit_report(engine):
        # Explicit separate read-only report, not a larger general HA report.
        s=engine.summary()
        return dict(s,write_authorized=False)

    """Worker-side persistence with original journal safety gates."""
    import json
    class Worker:
        """Call only from the existing diagnostic worker, never serial ingress."""
        def __init__(self,directory,session,trial_id):
            self.journal=Journal(directory,session,trial_id)
            self.engine=Events(budget=self.journal.budget)
            self.state="running"
            self.latest=None
            self.committed=0
            self.closed=False
            try:
                self.journal.add({"kind":"header","schema":3,"session":session,
                                  "banks":BANKS,"diagnostic_only":True,"write_authorized":False})
            except BaseException:
                self.journal.close(flush=False)
                raise
        def feed(self,row):
            if self.state!="running":
                return
            payload=self.engine.feed(row)
            if payload is not None:
                event=json.loads(payload)
                # Store individually bounded lines, not one huge JSON event.
                records=[{"kind":"event_begin","schema":3}]
                records.extend({"kind":"delta","data":x} for x in event["records"])
                records.append({"kind":"event_end","report":event["report"]})
                sizes=[len((json.dumps(x,separators=(",",":"),allow_nan=False)+"\n").encode()) for x in records]
                j=self.journal
                if max(sizes)>8192:
                    raise ValueError("record size")
                # Leave room for an explicit normal terminal record.
                if j.written+j.pending_bytes+sum(sizes)+2048>j.budget:
                    self.state="quota_complete"
                    return
                for x in records:
                    j.add(x)
                j.flush(force=True)
                self.latest=event["report"]
                self.committed+=1
            elif self.engine.state=="quota_complete":
                self.state="quota_complete"
        def summary(self):
            return {"schema":3,"state":self.state,"diagnostic_only":True,
                    "write_authorized":False,"written_bytes":self.journal.written,
                    "completed":self.committed,"incomplete":self.engine.incomplete,
                    "gaps":self.engine.gaps,"duplicates":self.engine.duplicates,
                    "latest":self.latest}
        def close(self,reason="requested"):
            if self.closed:
                return
            self.closed=True
            if self.engine.active is not None:
                self.engine.incomplete+=1
                self.engine.active=None
            if self.state=="running":
                self.state="complete"
            try:
                j=self.journal
                terminal={"kind":"end","state":self.state,"reason":reason,
                          "completed":self.committed,"incomplete":self.engine.incomplete}
                size=len((json.dumps(terminal,separators=(",",":"),allow_nan=False)+"\n").encode())
                if j.written+j.pending_bytes+size<=j.budget:
                    j.add(terminal)
                j.close()
            finally:
                if self.journal.fd is not None:
                    self.journal.close(flush=False)

    """Diagnostic worker only. Inherit the tested v0.2 producer/lifecycle API."""
    import queue
    import time
    class FrameWatchV03(FrameWatch):
        def _run(self):
            store=None
            started=last_good=budget_at=time.monotonic()
            cpu_start=budget_cpu=time.thread_time()
            accepted=invalid=0
            last_wall=last_mono=None
            def publish():
                s=store.summary()
                compact=report(store)
                detailed=bit_report(store)
                self.stats=dict(compact,accepted=accepted,invalid=invalid,
                    gaps=s["gaps"],duplicates=s["duplicates"],incomplete=s["incomplete"],
                    events=s["completed"],written_bytes=s["written_bytes"],
                    ring_rows=len(store.engine.ring),active_window=store.engine.active is not None,
                    last_frame_wall=last_wall,last_frame_mono=last_mono,
                    worker_cpu_s=round(time.thread_time()-cpu_start,6),
                    latest=detailed["latest"])
                # FrameWatch.summary owns the external lifecycle state.
                self.stats.pop("state",None)
            try:
                store=Worker(self.directory,self.session,self.trial_id)
                publish()
                self.state="running"
                self.ready.set()
                while not self.stop.is_set():
                    try:
                        row=self.q.get(timeout=0.5)
                    except queue.Empty:
                        row=None
                    if row is not None:
                        # An item may have become stale while waiting in the bounded queue.
                        now=time.monotonic()
                        if (not row.get("valid",False) or
                            not 0<=now-row["mono"]<=MAX_AGE_S):
                            invalid+=1
                            store.engine.discontinuity()
                        else:
                            old_duplicates=store.engine.duplicates
                            store.feed(row)
                            if (store.engine.previous is row and
                                store.engine.duplicates==old_duplicates):
                                accepted+=1
                                last_good=time.monotonic()
                                last_wall,last_mono=row["wall"],row["mono"]
                    store.journal.flush()
                    now=time.monotonic()
                    reason=None
                    if store.state=="quota_complete":
                        reason="capture_quota"
                    elif now-started>=self.max_duration_s:
                        reason="trial_duration"
                    elif now-last_good>90:
                        reason="source_stale"
                    elif self.dropped>=16 or self.adapter_errors>=16:
                        reason="producer_overload"
                    if now-budget_at>=60:
                        cpu=time.thread_time()
                        if (cpu-budget_cpu)/(now-budget_at)>0.03 and reason is None:
                            reason="worker_cpu_budget"
                        budget_at,budget_cpu=now,cpu
                    publish()
                    if reason:
                        self.stop_reason=reason
                        self.stop.set()
                self.stop_reason=self.stop_reason or "requested"
                # Do not keep accepting frames or write a partial cycle after stop.
                store.close(self.stop_reason)
                publish()
                self.state="complete"
            except CaptureUnavailable as exc:
                self.error=None
                self.stop_reason=exc.reason
                self.state="complete" if exc.complete else "not_started"
                self.stats.update(schema=3,completed=0,session_recorded=False)
                if exc.prior is not None:
                    self.stats["previous_session"]=exc.prior
            except Exception as exc:
                self.error=type(exc).__name__+": "+str(exc)[:160]
                self.state="failed"
            finally:
                self.stop.set()
                self.ready.set()
                if store is not None and not store.closed:
                    try:
                        store.journal.close(flush=False)
                    except OSError:
                        pass

    return FrameWatchV03

_NFW_FrameWatch = _nfw_build()

# No controller or GPIO writes. All new activity is confined to the observer.
# The historical explicit v03 trial marker is preserved. New captures use an
# exclusive UUID journal per process start, bounded by the existing disk and
# runtime quotas. No automatic rearm when a session completes in this process.
_NFW_TRIAL_ID = None
_NFW_DIR = "/var/lib/haierpi-native-research"



# Passive defrost research. Never connected to the regulator's decision inputs.
class _DefrostResearch:
    def __init__(self, path):
        self.path = path
        self.last = self.candidate = self.pending = self.exit = None
        self.counts = dict(alerts=0, matched=0, missed=0, false=0, censored=0, starts=0)
        self.view = dict(state="waiting")
        self.saved = self.rows = 0
        self.last_interval_s = None
        self.missing_sat = self.empty = 0
        self.error = self.event = None

    @staticmethod
    def sample(rt, now):
        with rt.frames_lock:
            f = rt.frames.copy()
        ages = {k:round(now-f[k][0], 3) for k in ("R101","R141","R241")}
        if min(ages.values()) < 0 or max(ages.values()) > 6:
            raise ValueError("stale")
        a,h,o = (f[k][1] for k in ("R101","R141","R241"))
        p = rt.g["PyHaier"]
        request,actual = p.GetCompInfo(list(o))[:2]
        twi,two = p.GetTwiTwo(list(h))[:2]
        def temp(x):
            return (x-4096 if x & 2048 else x)/10
        sat = None
        for key in ("tsatpsact","satpsact","satps","tsat_ps_act"):
            try:
                value = float(rt.raw(key))
                if math.isfinite(value) and -80 <= value <= 100:
                    sat = value
                    break
            except (TypeError, ValueError):
                continue
        if sat is None:
            # Native HaierPi pair [set, actual]. No synthetic substitute.
            try:
                pair = rt.raw("tsatps")
                if isinstance(pair, (list, tuple)) and len(pair) == 2 and not isinstance(pair[1], bool):
                    value = float(pair[1])
                    if math.isfinite(value) and -80 <= value <= 100:
                        sat = value
            except (TypeError, ValueError, OverflowError):
                pass
        defrost = bool(h[0]&0x2000)
        heat = (a[0]&7)==5 and str(p.Get3way(list(h))).upper()=="CH" and str(
            rt.raw("ch_heating")).lower() in ("on","true","1") and not (h[0]&255)
        return dict(fact=rt.number(actual), fset=rt.number(request), heat=heat,
            defrost=defrost, fan=o[3]&255, tao=temp(o[12]&4095),
            tdef=temp(((o[12]>>12)<<8)|(o[13]>>8)), tsatpsact=sat,
            twi=rt.number(twi), two=rt.number(two), ps_raw=o[8]&255,
            ages=ages, frame=f["R241"][0])

    def step(self,t,r,wall):
        old = self.last
        if not r or not old or not 0 < t-old[0] <= 4:
            if self.pending is not None:
                self.counts["censored"] += 1
            old = self.candidate = self.pending = self.exit = None
        self.last = (t,r) if r else None
        if not r:
            return "gap"
        if r["defrost"]:
            if old and not old[1]["defrost"]:
                self.counts["starts"] += 1
                lead = None if self.pending is None else round(t-self.pending,2)
                if lead is not None and lead <= 45:
                    self.counts["matched"] += 1
                else:
                    self.counts["missed"] += 1
                    if lead is not None:
                        self.counts["false"] += 1
                self.event = dict(start=wall,lead_s=lead,prior=old[1])
            self.pending = self.candidate = self.exit = None
            return "active"
        if old and old[1]["defrost"]:
            self.exit = t
            self.event = dict(self.event or {},end=wall,final=old[1])
        if self.exit is not None and t-self.exit < 90:
            return "recovery"
        if self.pending is not None:
            if t-self.pending <= 45 and r["heat"] and r["fact"]>0:
                return "pending"
            self.counts["false"] += 1
            self.pending = self.candidate = None
        if not r["heat"] or r["fact"] != 30:
            self.candidate = None
        elif old and old[1]["heat"] and old[1]["fact"]>0 and abs(old[1]["fact"]-30)>=4:
            self.candidate = r["frame"]
        if self.candidate is not None and r["frame"]-self.candidate >= 5:
            self.pending, self.candidate = t,None
            self.counts["alerts"] += 1
            return "pending"
        return "observing"

    def append(self,row):
        if self.path.is_symlink():
            raise ValueError("unsafe path")
        fs = os.statvfs(self.path.parent)
        if fs.f_bavail*fs.f_frsize < 256*1024**2:
            raise OSError("low space")
        if self.path.exists() and self.path.stat().st_size >= 16*1024**2:
            for i in range(7,0,-1):
                prev = Path(str(self.path)+"."+str(i-1)) if i>1 else self.path
                if prev.exists():
                    os.replace(prev,str(self.path)+"."+str(i))
        line = json.dumps(row,separators=(",",":"),allow_nan=False)+"\n"
        fd = os.open(self.path,os.O_APPEND|os.O_CREAT|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"a") as out:
            out.write(line)

    def poll(self,rt):
        t,wall = time.monotonic(),time.time()
        try:
            r = self.sample(rt,t)
        except Exception:
            r = None
        state = self.step(t,r,wall)
        row = dict(at=wall,mono=t,state=state,sample=r)
        if state != self.view["state"] or t-self.saved >= 5:
            try:
                self.append(row)
                self.last_interval_s = round(t-self.saved,3) if self.rows else None
                if r is None:
                    self.empty += 1
                elif r.get('tsatpsact') is None:
                    self.missing_sat += 1
                self.saved = t
                self.rows += 1
                self.error = None
            except Exception as exc:
                self.error = type(exc).__name__
        self.view = dict(row,counts=self.counts.copy(),last_event=self.event,
                         stored=self.rows,error=self.error,diagnostic_only=True,
                         last_interval_s=self.last_interval_s,empty=self.empty,missing_sat=self.missing_sat,
                         write_authorized=False)

    def run(self,rt):
        while True:
            try:
                self.poll(rt)
            except Exception as exc:
                self.view = dict(state="gap",error=type(exc).__name__)
            time.sleep(1)

def _defrost_start(rt):
    if getattr(rt,"_defrost_research",None) is None and rt.resume_path:
        observer = _DefrostResearch(rt.resume_path.with_name(".adaptive-defrost-v2.jsonl"))
        threading.Thread(target=observer.run,args=(rt,),daemon=True,name="defrost-research").start()
        rt._defrost_research = observer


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

# Local CH lease. No edit of config, GPIO, MQTT, bus polling or curve table.
class _LocalCHLease:
    STOP = 1798099200  # 24 Dec 09:00 CET, after minus campaign
    START = 1797526800
    def __init__(self, rt, directory):
        self.rt = rt
        self.path = Path(directory) / '.adaptive-ch-one-shot-01.json'
        previous = self.path
        repeat = previous.with_name('.adaptive-ch-one-shot-02.json')
        if repeat.exists() or repeat.is_symlink():
            self.path = repeat
        elif previous.is_file() and not previous.is_symlink():
            old = json.loads(previous.read_text())
            if (old.get('version') == 1 and old.get('done') is True
                    and old.get('result') == 'base_confirmed'
                    and _ac03_num(old.get('start')) and type(old.get('base')) is int
                    and 28 <= old['base'] <= 34 and old.get('confirmed') is None):
                self.path = repeat
        self.since = self.context = self.prev = None
        self.born = time.monotonic()
        self.until = self.sent = self.next_try = 0
        self.previous_stamp = -1
        self.retries = 0
        self.state = 'armed'
        self.reason = 'initial'
        self.row = {}
        self.last_log = -1e9
        self.last_probe = -1e9
        self.airwell = None
        if self.path.is_symlink():
            raise ValueError('invalid lease file')
        if self.path.exists():
            row = json.loads(self.path.read_text())
            if (row.get('version') != 1 or type(row.get('base')) is not int
                    or not 28 <= row['base'] <= 34 or type(row.get('done')) is not bool):
                raise ValueError('invalid lease')
            self.row = row
            self.state = 'done' if row['done'] else 'return'
            self.reason = 'recovered'

    def save(self, row):
        parent = self.path.parent
        fd, tmp = tempfile.mkstemp(dir=str(parent), prefix='.ch-tmp-')
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(row, stream, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
            fd = os.open(str(parent), os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        self.row = row

    def change(self, state, reason):
        self.state, self.reason = state, reason

    def finish(self, why):
        self.save(dict(self.row, done=True, result=why, ended=int(time.time())))
        self.change('done', why)

    def report(self):
        return dict(state=self.state, reason=self.reason, base=self.row.get('base'),
                    started=self.row.get('start'), remaining=max(0,int(self.until-time.monotonic()))
                    if self.state in ('confirm','active') else 0)

    def plus_finish(self, why):
        self.save(dict(self.row,last_confirmed=getattr(self,'last_confirmed',self.row.get('last_confirmed'))))
        self.finish(why)

    def plus_report(self):
        return dict(self.report(), correction_k=1, attempt=self.path.stem[-2:],
                    last_confirmed=getattr(self,'last_confirmed',self.row.get('last_confirmed')),
                    **{k:self.row.get(k) for k in ('issued','command_ack','confirmed',
                       'confirmed_target','return_triggered','return_reason',
                       'return_requested','return_ack','restored','restored_target','result','ended')})

    def plus_returning(self, why, wall):
        if not self.row.get('return_reason'):
            self.save(dict(self.row, return_reason=why, return_triggered=wall,
                           last_confirmed=getattr(self,'last_confirmed',self.row.get('last_confirmed'))))
        self.change('return',why)

    def notify(self):
        now = time.monotonic()
        key = (self.state,self.reason)
        if key != getattr(self,'last_key',None) or now-self.last_log >= 300:
            self.rt.g['logging'].info('CH_LEASE_01 %s',json.dumps(self.plus_report(),sort_keys=True))
            self.last_key,self.last_log = key,now

    def safe_sample(self, now):
        r = self.rt
        with r.frames_lock:
            frames = dict(r.frames)
        s, zone, base, _ = r.snapshot(frames)
        stamp,frame = frames['R101']
        if (any(not 0 <= time.monotonic()-t <= 10 for t,_ in frames.values())
                or tuple(r.g['R101']) != tuple(frame) or r.g.get('newframe')
                or r.pending is not None or not s.fresh or s.error or s.override
                or s.defrost or s.dhw or zone != 'normal'
                or (int(frame[0])&7)!=5 or not r.flag(r.raw('pch')) or r.g.get('heatingcurve') != 'manual'
                or not 25 <= base <= 45 or not float(base).is_integer()
                or r.g['PyHaier'].Get3way(list(frames['R141'][1])) != 'CH'):
            raise ValueError('guard')
        return s, int(base), stamp

    def positive_room(self, wall):
        r=self.rt
        room=r.fresh_room_sensor('intemp',wall)
        row=r.g.get('_temp_primary',{}).get('intemp',{})
        indoor=getattr(r,'_indoor_event',None)
        if room is None and indoor is not None and row.get('src')=='ha':
            try:
                if (indoor.valid(row,wall,r.g['_hpi_ha_temp_max_age'](),observation=True)
                        and r.raw('intemp_status')=='ok'
                        and 0<=wall-float(row['ts'])<=7200
                        and abs(float(row['value'])-float(r.raw('intemp')))<=0.11):
                    room=float(row['value'])
            except (ValueError,TypeError,KeyError,AttributeError):
                room=None
        return room

    def eligible(self, s, base, wall):
        r = self.rt
        cfg = r.curve_settings()
        if not cfg or cfg['mode']!='manual' or not 28 <= base <= 34:
            return 'curve'
        outside = r.fresh_room_sensor('outtemp',wall)
        room = self.positive_room(wall)
        if room is None or outside is None or not 15 <= room < 21.5:
            return 'comfort_or_sensor'
        if self.row.get('room') is not None and room >= self.row['room']+.299:
            return 'room_rise'
        if not _LocalCHMinus.heater_off(self) or not _LocalCHMinus.airwell_clear(self,time.monotonic()):
            return 'heater_or_airwell'
        points = _ac03_points(cfg['points'])
        if (points != tuple(map(float,r.g['hcman'])) or
                points[_ac03_raw_band(outside)] != base):
            return 'base_mismatch'
        if (r.control!='auto' or r.fault is not None or r.resume_requested
                or not s.heating or s.mode!='quiet' or not s.relay
                or not 15 <= min(s.hz,s.requested_hz) or max(s.hz,s.requested_hz)>45
                or abs(s.hz-s.requested_hz)>3 or not 15<=s.return_temp<=base+2
                or not s.return_temp <= s.supply_temp < base+4):
            return 'operating_guard'
        return None

    def write(self, target, now):
        r=self.rt
        self.sent=now
        if self.state=='return':
            self.retries+=1
            self.next_try=now+min(600,35*2**min(5,self.retries-1))
        else:
            self.next_try=now
        r.learning.cancel()
        r.learning_before=None
        r.reg.reset()
        _, ok=r.g['new_tempchange']('heat',target,'1')
        if ok is True:
            key = 'return_ack' if self.state=='return' else 'command_ack'
            self.save(dict(self.row, **{key:time.time()}))
        else:
            self.plus_returning('no_ack',time.time())

    def minus_clear(self):
        minus=getattr(self.rt,'_ch_minus_lease',None)
        if minus is None:
            return False
        return (minus.state=='expired' and not minus.row or
                minus.state=='done' and minus.row.get('done') is True and
                (minus.row.get('result')=='base_confirmed' and
                 minus.row.get('confirmed') and minus.row.get('return_ack') and minus.row.get('restored') or
                 minus.row.get('result') in ('preflight_changed','journal_check_failed')
                 and not minus.row.get('confirmed')))

    def step(self, now, wall):
        if self.state in ('done','expired'):
            return
        if self.state=='armed' and wall>=self.STOP-1800:
            self.change('expired','campaign_end')
            return
        if self.state in ('active','confirm'):
            if now>=self.until or wall>=self.row['start']+1800 or wall<self.row['start']-2:
                self.plus_returning('timeout',wall)
        try:
            s,base,stamp=self.safe_sample(now)
        except Exception:
            self.since=None
            if self.state=='armed':
                self.change('armed','guard_or_telemetry')
            else:
                self.plus_returning('guard_or_telemetry',wall)
            return
        if self.state=='armed':
            if not self.minus_clear():
                self.since=None
                self.reason='minus_not_terminal'
                return
            if not self.path.parent.is_dir() or not callable(self.rt.g.get('new_tempchange')):
                self.since=None
                self.reason='missing_interface'
                return
            reason=self.eligible(s,base,wall)
            if reason or s.target!=base or now-self.born<600 or wall<self.START:
                self.since=None
                self.reason=reason or 'warmup_or_target'
                return
            if (self.since is None or self.context!=base or now-self.prev>15):
                self.since,self.context=now,base
            self.prev=now
            self.reason='qualifying'
            if now-self.since<300:
                return
            # Journal the intent before a command can reach the serial queue.
            room=self.positive_room(wall)
            if room is None or not 15 <= room < 21.5:
                self.since=None
                return
            self.save(dict(version=1,base=base,start=wall,done=False,room=room))
            self.change('return','prepared')
            self.until=now+1800
            s2,b2,_=self.safe_sample(time.monotonic())
            if (b2!=base or s2.target!=base or self.eligible(s2,b2,time.time())
                    or time.monotonic()-now>2):
                self.plus_finish('preflight_changed')
                return
            if not self.path.is_file() or json.loads(self.path.read_text())!=self.row:
                self.plus_finish('journal_check_failed')
                return
            self.save(dict(self.row, issued=time.time()))
            self.change('confirm','issued')
            self.write(base+1,now)
            return
        owned=self.row['base']+1
        if stamp<=self.sent or stamp==self.previous_stamp:
            return
        self.previous_stamp=stamp
        if self.state=='confirm' and s.target!=owned and now-self.sent<30:
            return
        if s.target!=owned:
            # Never overwrite a distinct operator or native setpoint.
            if now-self.sent>=12:
                if not self.row.get('return_reason'):
                    self.plus_returning('native_target_changed' if self.row.get('confirmed') else 'correction_not_confirmed',wall)
                if s.target==base:
                    self.save(dict(self.row,restored=wall,restored_target=s.target))
                    if not self.row.get('confirmed'):
                        self.plus_finish('correction_not_confirmed')
                    elif self.row.get('return_ack') and self.row.get('return_requested'):
                        self.plus_finish('base_confirmed')
                    else:
                        self.plus_finish('native_base_without_return_ack')
                else:
                    self.plus_finish('external_target')
            return
        # Only evidence from a fresh post-write readback can establish ownership.
        # A first readback following restart or a safety return is not a valid
        # active-window start. Leave confirmation absent in that case.
        if (self.state in ('confirm','active') and base==self.row['base']
                and self.row.get('command_ack') is not None
                and not self.row.get('confirmed')):
            self.save(dict(self.row, confirmed=wall, confirmed_target=s.target))
        if base!=self.row['base']:
            if base==owned:
                self.plus_returning('curve_matches_owned',wall)
                self.plus_finish('native_base_now_matches')
            else:
                self.plus_returning('curve_changed',wall)
        elif self.state in ('confirm','active'):
            reason=self.eligible(s,base,wall)
            if not reason:
                self.last_confirmed=wall
                self.change('active','r101_confirmed')
                return
            self.plus_returning(reason,wall)
        if self.state=='return' and now>=self.next_try:
            if not self.row.get('return_reason'):
                self.plus_returning('recovery',wall)
            # Only restore the current native target, never an old curve point.
            if (not _LocalCHMinus.current_base(self,base,wall)
                    or self.rt.control!='auto' or not _LocalCHMinus.heater_off(self)):
                self.reason='restore_wait_safe_base'
                return
            self.save(dict(self.row,return_requested=wall))
            self.change('return','await_base_readback')
            self.write(base,now)

    def run(self):
        while True:
            try:
                _LocalCHMinus.poll_airwell(self,time.monotonic())
                with self.rt.lock, self.rt.serial_lock:
                    self.step(time.monotonic(),time.time())
            except Exception as exc:
                self.since=None
                if self.row and not self.row['done']:
                    try:
                        self.plus_returning(type(exc).__name__,time.time())
                    except Exception:
                        self.change('return','journal_error')
                elif self.row and self.row['done']:
                    self.change('done',self.row.get('result','recovered'))
                else:
                    self.change('armed',type(exc).__name__)
            try:
                self.notify()
            except Exception:
                pass
            if self.state in ('done','expired'):
                return
            time.sleep(3)

def _local_ch_start(rt):
    if hasattr(rt,'_ch_lease_attempt'):
        return
    rt._ch_lease_attempt=True
    try:
        job=_LocalCHLease(rt,rt.resume_path.parent)
        rt._ch_lease=job
        threading.Thread(target=job.run,name='CH-Lease-01',daemon=True).start()
    except Exception:
        rt.g['logging'].exception('CH_LEASE_01 startup failed')

# Distinct local one-shot, no changes to the earlier positive lease.
class _LocalCHMinus(_LocalCHLease):
    START = 1797566400
    STOP = 1798099200  # 24 Dec 2026 09:00 CET, no later start
    DURATION = 7200
    def __init__(self, rt, directory):
        self.rt = rt
        self.path = Path(directory) / '.adaptive-ch-minus-one-shot-01.json'
        # One explicitly deployed repeat after a proven safety return from
        # loss of the heater/Airwell guard; retain original audit journal.
        previous = self.path
        repeat = Path(directory) / '.adaptive-ch-minus-one-shot-02.json'
        if repeat.exists() or repeat.is_symlink():
            # A journal for the repeat takes recovery precedence even when
            # the previous audit file is unavailable.
            self.path = repeat
        elif previous.is_file() and not previous.is_symlink():
            record = json.loads(previous.read_text())
            if (record.get('version') == 1 and record.get('done') is True
                    and _ac03_num(record.get('start'))
                    and type(record.get('base')) is int and 28 <= record['base'] <= 34
                    and record.get('result') == 'base_confirmed'
                    and record.get('return_reason') == 'heater_or_airwell'
                    and all(_ac03_num(record.get(k)) for k in
                            ('confirmed', 'return_requested', 'return_ack', 'restored', 'ended', 'room'))
                    and 20.0 <= record['room'] <= 30
                    and record['start'] <= record['confirmed'] <= record['return_requested']
                    <= record['return_ack'] <= record['restored']
                    and record['return_ack'] <= record['ended'] <= record['restored']):
                self.path = repeat
        # Explicit third campaign: retain both prior journals. Recover the
        # newest journal even when earlier audit files become unavailable.
        third = Path(directory) / '.adaptive-ch-minus-one-shot-03.json'
        if third.exists() or third.is_symlink():
            self.path = third
        elif self.path == repeat and repeat.is_file() and not repeat.is_symlink():
            record = json.loads(repeat.read_text())
            if (record.get('version') == 1 and record.get('done') is True
                    and type(record.get('base')) is int and 28 <= record['base'] <= 34
                    and record.get('result') == 'base_confirmed'
                    and record.get('return_reason') == 'cycle_ended_or_frequency'
                    and all(_ac03_num(record.get(k)) for k in
                            ('start', 'confirmed', 'return_requested', 'return_ack',
                             'restored', 'ended', 'room'))
                    and 20.0 <= record['room'] <= 30
                    and record['start'] <= record['confirmed'] <= record['return_requested']
                    <= record['return_ack'] <= record['restored']
                    and record['return_ack'] <= record['ended'] <= record['restored']
                    and 0 <= record['return_requested']-record['confirmed'] < self.DURATION):
                self.path = third
        # A native base that becomes the owned target removes the offset.
        # The fourth campaign is explicitly authorized; at most one further
        # early, independently verified native match may rearm a fifth trial.
        fourth = third.with_name('.adaptive-ch-minus-one-shot-04.json')
        fifth = third.with_name('.adaptive-ch-minus-one-shot-05.json')
        if fifth.exists() or fifth.is_symlink():
            self.path = fifth
        elif fourth.exists() or fourth.is_symlink():
            self.path = fourth
            if fourth.is_symlink():
                raise ValueError('invalid minus lease file')
            record = json.loads(fourth.read_text())
            if self.retry_match(record) and record.get('retry_eligible') is True:
                self.path = fifth
        elif self.path == third and third.is_file() and not third.is_symlink():
            if self.retry_match(json.loads(third.read_text())):
                self.path = fourth
        # Explicit sixth trial after an early comfort-stop with a proven
        # return; preserve every historical record and do not weaken the
        # live room-drop guard. Require a real observation newer than the
        # prior trial's confirmation before assigning a new reference.
        sixth = third.with_name('.adaptive-ch-minus-one-shot-06.json')
        self.room_reference_after = None
        if sixth.exists() or sixth.is_symlink():
            self.path = sixth
        elif self.path == fourth and fourth.is_file() and not fourth.is_symlink():
            record = json.loads(fourth.read_text())
            if self.retry_room_stop(record):
                self.path = sixth
                self.room_reference_after = record['confirmed']
        self.since = self.context = self.prev = None
        self.born = time.monotonic()
        self.until = self.sent = self.next_try = 0
        self.previous_stamp = -1
        self.retries = 0
        self.state, self.reason = 'armed','initial'
        self.row = {}
        self.last_log = -1e9
        self.last_idle = self.cycle_start = None
        self.was_running = False
        self.room_reports = []
        self.room_stable_since = self.room_seen = self.room_previous = None
        self.airwell = None
        self.last_probe = -1e9
        if self.path.is_symlink():
            raise ValueError('invalid minus lease file')
        if self.path.exists():
            row = json.loads(self.path.read_text())
            if (row.get('version') != 1 or type(row.get('base')) is not int
                    or not 28 <= row['base'] <= 34 or type(row.get('done')) is not bool
                    or not _ac03_num(row.get('start')) or not _ac03_num(row.get('room'))
                    or not 20.0 <= row['room'] <= 30):
                raise ValueError('invalid minus lease')
            self.row = row
            self.state = 'done' if row['done'] else 'return'
            self.reason = 'recovered'

    @staticmethod
    def retry_match(row):
        return (row.get('version') == 1 and row.get('done') is True
                and type(row.get('base')) is int and 28 <= row['base'] <= 34
                and row.get('result') == 'native_base_now_matches'
                and row.get('return_reason') in (None, 'base_unconfirmed')
                and all(row.get(k) is None for k in ('return_requested','return_ack','restored'))
                and all(_ac03_num(row.get(k)) for k in ('start','confirmed','ended','room'))
                and 20 <= row['room'] <= 30
                and row['start'] <= row['confirmed'] <= row['ended']
                and 0 <= row['ended']-row['start'] < 300)

    @staticmethod
    def retry_room_stop(row):
        return (row.get('version') == 1 and row.get('done') is True
                and type(row.get('base')) is int and 28 <= row['base'] <= 34
                and row.get('result') == 'base_confirmed'
                and row.get('return_reason') == 'room_drop'
                and all(_ac03_num(row.get(k)) for k in
                        ('start','confirmed','return_requested','return_ack',
                         'restored','ended','room'))
                and 20 <= row['room'] <= 30
                and row['start'] <= row['confirmed'] <= row['return_requested']
                <= row['return_ack'] <= row['restored']
                and row['return_ack'] <= row['ended'] <= row['restored']
                and 0 <= row['return_requested']-row['confirmed'] < 180)

    def rearm_after_match(self, now):
        fifth=self.path.with_name('.adaptive-ch-minus-one-shot-05.json')
        if fifth.exists() or fifth.is_symlink():
            return
        self.path=fifth
        self.row={}
        self.since=self.context=self.prev=None
        self.last_idle=self.cycle_start=None
        self.was_running=False
        self.sent=self.until=self.next_try=0
        self.previous_stamp=-1
        self.retries=0
        self.change('armed','native_match_wait_new_cycle')

    def report(self):
        return dict(super().report(), correction_k=-1, attempt=self.path.stem[-2:],
                    confirmed=self.row.get('confirmed'), restored=self.row.get('restored'),
                    return_requested=self.row.get('return_requested'), return_ack=self.row.get('return_ack'),
                    return_reason=self.row.get('return_reason'), result=self.row.get('result'),
                    ended=self.row.get('ended'), room_start=self.row.get('room'),
                    room_reference_after=self.room_reference_after,
                    room_reference_at=self.row.get('room_reference_at'))

    def notify(self):
        now=time.monotonic()
        key=(self.state,self.reason)
        if key!=getattr(self,'last_key',None) or now-self.last_log>=300:
            self.rt.g['logging'].info('CH_LEASE_MINUS_01 %s',json.dumps(self.report(),sort_keys=True))
            self.last_key,self.last_log=key,now

    def poll_airwell(self, now):
        if now-self.last_probe<30:
            return
        self.last_probe=now
        try:
            root, headers = self.rt._indoor_event._minus_ha_probe
            values=[]
            for entity in ('climate.typ_split_ac','sensor.zamel_lew_01_electricity_meter_power_active_phase_1'):
                with self.rt.g['requests'].get(root+'/api/states/'+entity, headers=headers, timeout=2) as res:
                    res.raise_for_status()
                    payload=res.json()
                    if res.status_code!=200 or payload.get('entity_id')!=entity:
                        raise ValueError('Airwell state')
                    if entity.startswith('sensor.'):
                        from datetime import datetime
                        stamp = datetime.fromisoformat((payload.get('last_reported') or payload['last_updated']).replace('Z','+00:00'))
                        if stamp.utcoffset() is None or not 0 <= time.time()-stamp.timestamp() <= 180:
                            raise ValueError('Airwell power stale')
                    values.append(payload['state'])
            watts=float(values[1])
            self.airwell=(time.monotonic(),values[0]=='off' and math.isfinite(watts) and 0<=watts<60)
        except Exception:
            self.airwell=None

    def plus_clear(self):
        p=getattr(self.rt,'_ch_lease',None)
        if p is None:
            return False
        # Plus is intentionally waiting behind minus. If upgrading from
        # a previous active positive lease, its recovery still has priority.
        return (p.state in ('armed','expired') and not p.row or
                p.state=='done' and p.row.get('done') is True and
                p.row.get('result') in ('base_confirmed','preflight_changed','journal_check_failed'))

    def observed_room(self,wall):
        r=self.rt
        room=r.fresh_room_sensor('intemp',wall)
        row=r.g.get('_temp_primary',{}).get('intemp',{})
        stamp=row.get('ts')
        hold=7200
        # Distinguish an unchanged HA state from a lost poll. This exception
        # is local to the minus lease; the global Adaptive gate is unchanged.
        indoor=getattr(r,'_indoor_event',None)
        if room is None and indoor is not None and row.get('src')=='ha':
            try:
                if (indoor.valid(row,wall,r.g['_hpi_ha_temp_max_age'](),observation=True)
                        and r.raw('intemp_status')=='ok'
                        and abs(float(row['value'])-float(r.raw('intemp')))<=0.11):
                    room=float(row['value'])
                    hold=indoor.STATE_HOLD
            except (ValueError,TypeError,KeyError,AttributeError):
                room=None
        now=time.monotonic()
        if room is None or not _ac03_num(stamp) or not 0<=wall-stamp<=hold:
            self.room_reports=[]
            self.room_stable_since=self.room_seen=self.room_previous=None
            return None
        self.room_reports=[x for x in self.room_reports if 0<=wall-x[0]<=7200]
        if (self.room_seen is None or not 0<=now-self.room_seen<=20
                or self.room_previous is None or stamp<self.room_previous[0]
                or room<self.room_previous[1]-.01
                or (stamp==self.room_previous[0] and room!=self.room_previous[1])):
            self.room_stable_since=now
        self.room_seen=now
        self.room_previous=(stamp,room)
        if not self.room_reports or stamp>self.room_reports[-1][0]:
            self.room_reports.append((stamp,room))
        elif stamp<self.room_reports[-1][0]:
            self.room_reports=[(stamp,room)]
        self.room_reports=self.room_reports[-16:]
        return room

    def room_qualified(self,room):
        # The test requires an actual valid room observation, but no longer
        # waits for a stable trend or two events. Keep the 20 C hard floor.
        # observed_room() checks sensor validity, report age and timestamps.
        return _ac03_num(room) and room >= 20.0

    def record_cycle(self,s,now):
        if s.hz==s.requested_hz==0:
            self.last_idle=now
            self.was_running=False
            self.cycle_start=None
        elif min(s.hz,s.requested_hz)>0:
            if not self.was_running:
                self.cycle_start=now if self.last_idle is not None and 0<=now-self.last_idle<=45 else None
            self.was_running=True

    def current_base(self,base,wall):
        r=self.rt
        cfg=r.curve_settings()
        outside=r.fresh_room_sensor('outtemp',wall)
        if not cfg or cfg['mode']!='manual' or outside is None or not 28<=base<=34:
            return False
        points=_ac03_points(cfg['points'])
        return points==tuple(map(float,r.g['hcman'])) and points[_ac03_raw_band(outside)]==base

    def heater_off(self):
        r=self.rt
        with r.frames_lock:
            stamp,frame=r.frames['R141']
        return 0<=time.monotonic()-stamp<=10 and not bool(frame[3]&0x0100)

    def airwell_clear(self,now):
        return bool(self.airwell and self.airwell[1] and 0<=now-self.airwell[0]<=65)

    def guard(self,s,base,now,wall,room,starting):
        r=self.rt
        if not self.plus_clear():
            return 'plus_active_or_unresolved'
        if not self.current_base(base,wall):
            return 'base_unconfirmed'
        if r.control!='auto' or r.fault is not None or r.resume_requested or not s.heating or s.mode!='quiet' or not s.relay:
            return 'operating_guard'
        if not self.heater_off() or not self.airwell_clear(now):
            return 'heater_or_airwell'
        if room is None:
            return 'comfort_or_sensor'
        if starting:
            if not self.room_qualified(room):
                return 'room_trend_or_margin'
            if self.room_reference_after is not None and (
                    self.room_previous is None
                    or self.room_previous[0] <= self.room_reference_after):
                return 'await_updated_room_reference'
            if self.cycle_start is None or not 0<=now-self.cycle_start<=900:
                return 'wait_natural_start'
        elif room<20 or room<=self.row['room']-.299:
            return 'room_drop'
        if min(s.hz,s.requested_hz)<15 or max(s.hz,s.requested_hz)>45 or abs(s.hz-s.requested_hz)>3:
            return 'cycle_ended_or_frequency'
        if not 15<=s.return_temp<=base+2 or not s.return_temp<=s.supply_temp<base+4:
            return 'water_guard'
        if s.supply_temp<(base-.5 if starting else base-1.5):
            return 'water_shortfall'
        return None

    def write(self,target,now):
        r=self.rt
        self.sent=now
        returning=self.state=='return'
        if returning:
            self.retries+=1
            self.next_try=now+min(600,35*2**min(5,self.retries-1))
        else:
            self.next_try=now
        r.learning.cancel()
        r.learning_before=None
        r.reg.reset()
        _,ok=r.g['new_tempchange']('heat',target,'1')
        if returning and ok is True:
            self.save(dict(self.row,return_ack=time.time()))
        if ok is not True:
            self.change('return','no_ack')

    def returning(self,why):
        if self.state!='return' or not self.row.get('return_reason'):
            self.save(dict(self.row,return_reason=why))
        self.change('return',why)

    def step(self,now,wall):
        if self.state in ('done','expired'):
            return
        if self.state=='armed' and wall>=self.STOP-self.DURATION:
            self.change('expired','campaign_end')
            return
        if self.state in ('active','confirm') and (now>=self.until or wall>=self.row['start']+self.DURATION or wall<self.row['start']-2):
            self.returning('timeout')
        room=self.observed_room(wall)
        try:
            s,base,stamp=self.safe_sample(now)
        except Exception:
            self.since=None
            self.last_idle=self.cycle_start=None
            self.was_running=False
            if self.state!='armed':
                self.returning('guard_or_telemetry')
            else:
                self.reason='guard_or_telemetry'
            return
        self.record_cycle(s,now)
        if self.state=='armed':
            reason=self.guard(s,base,now,wall,room,True)
            if reason or s.target!=base or now-self.born<600 or wall<self.START or not callable(self.rt.g.get('new_tempchange')):
                self.since=None
                self.reason=reason or 'warmup_or_target'
                return
            if self.since is None or self.context!=base or now-self.prev>15:
                self.since,self.context=now,base
            self.prev=now
            self.reason='qualifying'
            if now-self.since<180:
                return
            row=dict(version=1,base=base,start=wall,room=room,done=False)
            if self.room_reference_after is not None:
                row['room_reference_at']=self.room_previous[0]
            self.save(row)
            self.change('return','prepared')
            self.until=now+self.DURATION
            s2,b2,_=self.safe_sample(time.monotonic())
            now2=time.monotonic()
            room2=self.observed_room(time.time())
            reference_changed=(self.room_reference_after is not None and
                               (room2!=room or self.room_previous is None
                                or self.room_previous[0]!=row['room_reference_at']))
            if b2!=base or s2.target!=base or self.guard(s2,b2,now2,time.time(),room2,True) or reference_changed or now2-now>2:
                self.finish('preflight_changed')
                return
            if not self.path.is_file() or json.loads(self.path.read_text())!=self.row:
                self.finish('journal_check_failed')
                return
            self.change('confirm','issued')
            self.write(base-1,now)
            if self.state=='return':
                self.returning('no_ack')
            return
        owned=self.row['base']-1
        if stamp<=self.sent or stamp==self.previous_stamp:
            return
        self.previous_stamp=stamp
        if self.state=='confirm' and s.target!=owned and now-self.sent<30:
            return
        if s.target!=owned:
            if now-self.sent>=12:
                # Confirmation requires a recorded return command and subsequent
                # native target readback, not merely a matching curve.
                if s.target==base and self.row.get('return_ack') and self.row.get('confirmed'):
                    self.save(dict(self.row,restored=wall))
                    self.finish('base_confirmed')
                else:
                    self.finish('native_base_or_external_target' if self.row.get('confirmed') else 'correction_not_confirmed')
            return
        if not self.row.get('confirmed'):
            self.save(dict(self.row,confirmed=wall))
        if base!=self.row['base']:
            if base==owned:
                # The native target agrees, so never write the obsolete base.
                # A repeat is allowed only after a short verified collision,
                # not after any protection/ownership/comfort return.
                if base >= 28 and not self.current_base(base,wall):
                    self.returning('base_unconfirmed')
                    return
                early=(self.path.stem.endswith('-04')
                       and self.row.get('return_reason') in (None,'base_unconfirmed')
                       and not any(self.row.get(k) is not None for k in
                                   ('return_requested','return_ack','restored'))
                       and 0 <= wall-self.row['start'] < 300
                       and self.guard(s,base,now,wall,room,False) is None)
                if early:
                    self.save(dict(self.row,retry_eligible=True))
                self.finish('native_base_now_matches')
                if early and self.retry_match(self.row):
                    self.rearm_after_match(now)
                return
            self.returning('curve_changed')
        elif self.state in ('confirm','active'):
            reason=self.guard(s,base,now,wall,room,False)
            if not reason:
                self.change('active','r101_confirmed')
                return
            self.returning(reason)
        if self.state=='return' and now>=self.next_try:
            # Never write across native priorities, unknown curve, other
            # controller ownership or a different operator target.
            if not self.current_base(base,wall) or self.rt.control!='auto' or not self.heater_off():
                self.reason='restore_wait_safe_base'
                return
            self.save(dict(self.row,return_requested=wall))
            self.change('return','await_base_readback')
            self.write(base,now)

    def run(self):
        while True:
            try:
                # HTTP outside runtime and serial locks.
                self.poll_airwell(time.monotonic())
                with self.rt.lock,self.rt.serial_lock:
                    self.step(time.monotonic(),time.time())
            except Exception as exc:
                self.since=None
                if self.row and not self.row.get('done'):
                    self.change('return',type(exc).__name__)
                else:
                    self.change('armed',type(exc).__name__)
            try:
                self.notify()
            except Exception:
                pass
            if self.state in ('done','expired'):
                return
            time.sleep(3)


def _local_ch_minus_start(rt):
    if hasattr(rt,'_ch_minus_attempt'):
        return
    rt._ch_minus_attempt=True
    try:
        job=_LocalCHMinus(rt,rt.resume_path.parent)
        rt._ch_minus_lease=job
        threading.Thread(target=job.run,name='CH-Lease-Minus-01',daemon=True).start()
    except Exception:
        rt.g['logging'].exception('CH_LEASE_MINUS_01 startup failed')


def _h9_library(room_id):
    from datetime import datetime, timezone, timedelta
    from statistics import mean
    from types import SimpleNamespace
    try:
        from zoneinfo import ZoneInfo
        ZONE=ZoneInfo('Europe/Warsaw')
    except ImportError:
        ZONE=timezone(timedelta(hours=1))  # Winter campaign only.
    UTC=timezone.utc
    HOUR=timedelta(hours=1)
    SENSORS = {
        'outside': 'sensor.haierpi_outside_temperature',
        'room': room_id,
        'heat': 'sensor.haier_bilans_cieplo_netto_suma',
        'gross': 'sensor.haier_bilans_cieplo_brutto_suma',
        'loss': 'sensor.haier_bilans_cieplo_odebrane_suma',
        'electric': 'sensor.zamel_liw_01_electricity_meter_value',
        'airwell': 'sensor.zamel_lew_01_electricity_meter_total_forward_active_energy',
        'compressor': 'sensor.haierpi_compressor_fact'
    }

    def utc(value):
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value/1000 if value > 10**11 else value, UTC)
        if isinstance(value, str):
            value = datetime.fromisoformat(value.replace('Z','+00:00'))
        if value.tzinfo is None:
            raise ValueError('Potrzebna data ze strefą czasową')
        return value.astimezone(UTC)

    def num(x):
        return isinstance(x, (int,float)) and not isinstance(x,bool) and math.isfinite(x)

    def from_recorder(payload, end, minutes=60):
        """Przetwarza odpowiedź get_statistics lub WS, bez zapytań i bez zapisów.
        Użyj także godziny poprzedzającej początek danych dla zmian liczników.
        """
        if minutes not in (60,5):
            raise ValueError('Krok czasowy')
        end = utc(end)
        step = timedelta(minutes=minutes)
        if end.minute or end.second or end.microsecond:
            raise ValueError('Koniec musi wypaść o pełnej godzinie')
        payload = payload.get('response',payload)
        data = payload.get('statistics',payload)
        series = {}
        for key, sensor in SENSORS.items():
            tab = {}
            for record in data.get(sensor, []):
                t = utc(record['start'])
                if t >= end or t < end-6*HOUR-step:
                    continue
                if t in tab or utc(record['end']) != t+step:
                    raise ValueError('Duplikat albo niepełny przedział '+key)
                tab[t] = record
            series[key] = tab
        slots = []
        for i in range(360//minutes):
            t = end-6*HOUR+i*step
            r = {'start':t.isoformat()}
            for key in ('outside','room','compressor'):
                v = series[key].get(t,{}).get('mean')
                if not num(v):
                    raise ValueError('Brak średniej '+key)
                r[key] = v
                if key=='room' and series[key][t].get('room_source')=='recorder_state_interval':
                    r['room_source']='recorder_state_interval'
            for key in ('heat','gross','loss','electric','airwell'):
                a = series[key].get(t-step,{}).get('state')
                b = series[key].get(t,{}).get('state')
                change = series[key].get(t,{}).get('change')
                if not all(num(v) for v in (a,b,change)) or abs(b-a-change) > .005001:
                    raise ValueError('Granice liczników '+key)
                if key != 'heat' and change < -1e-6:
                    raise ValueError('Cofnięcie licznika '+key)
                r[key] = change
            if abs(r['heat']-r['gross']+r['loss']) > .005001:
                raise ValueError('Bilans netto')
            if minutes == 60 and (r['electric'] <= 0 or r['airwell'] >= .04):
                raise ValueError('Zerowy pobór pompy lub możliwe dogrzewanie')
            slots.append(r)
        return slots

    def verify_recent(hourly, five):
        if len(hourly) != 6 or len(five) != 72:
            raise ValueError('Niepełny zakres')
        for i,r in enumerate(hourly):
            part = five[12*i:12*(i+1)]
            for j,s in enumerate(part):
                if utc(s['start']) != utc(r['start'])+timedelta(minutes=5*j):
                    raise ValueError('Niezgodne godziny')
            for k in ('heat','electric','gross','loss'):
                if abs(r[k]-sum(s[k] for s in part)) > .005001:
                    raise ValueError('Niespójność danych 5 min i 1 h dla '+k)

    WATER='sensor.haier_history_twi'
    CURVE='sensor.haierpi_heating_curve_value'
    IDS=list(SENSORS.values())+[WATER,CURVE]
    OLD=(30,30,29,28,27,24)
    CURRENT=(30,29,28,27,26,25)
    EDGES=(2,4,6,8,10,15)
    def clip(v,low=0.,high=1.):
        return min(high,max(low,v))

    def smooth(x):
        weights=[math.exp(i/3.) for i in range(len(x))]
        return sum(a*b for a,b in zip(x,weights))/sum(weights)

    def linear(f,x):
        return f['bias']+sum(x[k]*v for k,v in f['weights'].items())

    def inputs(t,rows):
        if len(rows)!=6 or any(utc(row['start'])!=t-(6-i)*HOUR for i,row in enumerate(rows)):
            raise ValueError('Potrzeba 6 ciągłych godzin')
        o,r,q,tw,cv,lo,hz,hi=[[v[k] for v in rows] for k in ('outside','room','heat','twi','curve','low','compressor','high')]
        if not all(num(x) for seq in (o,r,q,tw,cv,lo,hz,hi) for x in seq):
            raise ValueError('Brak wartości liczbowej')
        if not all(0<=l<=f+1e-8 and f<=h+1e-8 for l,f,h in zip(lo,hz,hi)):
            raise ValueError('Niespójne FACT')
        off=[1. if h==0 else 0. if l>0 else clip(1-f/max(1,.9*h)) for l,f,h in zip(lo,hz,hi)]
        gap=[u-v for u,v in zip(tw,cv)]
        hour=t.astimezone(ZONE).hour
        angle=hour*math.pi/12
        return dict(outside_3h=mean(o[-3:]),room_C=r[-1],room_change=r[-1]-r[0],sin=math.sin(angle),
                    cos=math.cos(angle),sin2=math.sin(2*angle),cos2=math.cos(2*angle),
                    morning=float(hour==8),room_lag=r[-1]-smooth(r),gap=gap[-1],fast=smooth(gap),
                    balance6=mean(q)-.17*(mean(r)-mean(o)),off6=mean(off),off1=off[-1],
                    tout6=mean(o),indoor6=mean(r),net6=mean(q),last=o[-1],rise=o[-1]-o[-3],
                    rise6=o[-1]-o[0])

    def weather(t,x,fit,snapshot):
        if snapshot is None:
            return [x['last']+clip(linear(fit,x),-3,3)]*6
        age=t-utc(snapshot['available_by'])
        late_ok=False
        if snapshot.get('issued_at') is not None:
            issued=utc(snapshot['issued_at'])
            late_ok=t<=utc(snapshot['available_by'])<=issued<=t+timedelta(minutes=20)
        if (age<0*HOUR and not late_ok) or age>6*HOUR or snapshot['unit']!='°C':
            raise ValueError('Niewłaściwa data lub jednostka prognozy')
        d={}
        for v in snapshot['forecast']:
            j=utc(v['datetime'])
            if j in d or not num(v['temperature']):raise ValueError('Błąd prognozy')
            d[j]=v['temperature']
        return [mean([d[t+i*HOUR],d[t+(i+1)*HOUR]]) for i in range(6)]

    def curve_change(weather,room,table,offset,local):
        if len(table)!=6 or not all(num(k) for k in (*table,offset)):
            raise ValueError('Potrzeba sześciu punktów i liczbowego przesunięcia')
        effect=0.; terms=[]; plan=[]
        for o in weather:
            bins=[sum(z>=k for k in EDGES)-1 for z in ([o+j/4 for j in range(-4,5)] if local else [o])]
            refs=[OLD[b] if b>=0 else None for b in bins]
            # Unknown colder bands have zero assumed change and no invented target.
            step=mean([table[b]-OLD[b]+offset if b>=0 else 0. for b in bins])
            plan.append(None if None in refs else mean(refs)+step)
            mean_step=step+(effect-step)*3*(1-math.exp(-1/3))
            effect=step+(effect-step)*math.exp(-1/3)
            terms.append(mean_step/max(4,(mean(v for v in refs if v is not None) if any(refs) else 30)-room))
        return clip(mean(terms),-.25,.25),plan

    def predict7(t,rows,last5,weights,table=CURRENT,offset=0.,snapshot=None):
        if t<utc(weights['trained_through']):raise ValueError('Użyto modelu wytrenowanego później')
        x=inputs(t,rows)
        wx=weather(t,x,weights['weather'],snapshot)
        x['forecast_C']=mean(wx)
        q=linear(weights['energy'],x)
        end_room=x['room_C']+linear(weights['room'],x)
        if q<=0:raise ValueError('Prognoza poza zakresem')
        factor,plan=curve_change(wx,x['room_C'],table,offset,snapshot is None)
        phase=0.
        if last5 is not None:
            tw,cv,hz=last5
            if not all(num(k) for k in last5) or hz<0:raise ValueError('Błędna próbka 5 min')
            direction=1 if hz>=10 else -1
            phase=direction*clip(direction*(tw-cv+.25)/1.75)*clip(direction*x['rise'])*clip(direction*(mean(wx)-x['outside_3h']))
        q7=q*(1+factor)-3*phase
        if q7<=0 or not math.isfinite(q7):raise ValueError('Błędny bilans')
        flags=[k for k,(lo,hi) in weights['limits'].items() if not lo<=x[k]<=hi]
        # Dimensionless distance beyond the observed ranges. Not a probability.
        gaps={}
        for k in flags:
            lo,hi=weights['limits'][k]
            delta=max(lo-x[k],x[k]-hi)
            gaps[k]=dict(value=x[k],low=lo,high=hi,excess=delta,
                         relative=delta/max(hi-lo,0.1))
        return dict(extrapolation=gaps,start=t.astimezone(ZONE).isoformat(),end=(t+6*HOUR).astimezone(ZONE).isoformat(),
                    status='out_of_domain' if flags else 'shadow',out_of_range=flags,
                    heat_kwh=None if flags else q7,raw_kwh=q7,mean_kw=None if flags else q7/6,
                    room_final_hour_C=None if flags else end_room,raw_room_C=end_room,
                    last_room_C=x['room_C'],outdoor_forecast_C=mean(wx),weather_source='snapshot' if snapshot else 'local',
                    net_minus_reference_6h_kwh=6*x['balance6'],curve_effect_kwh=q*factor,
                    plan_C=plan,phase_effect_kwh=-3*phase,phase_available=last5 is not None,
                    write_authorized=False)

    def table_of(payload):
        data=payload.get('response',payload)
        return data.get('statistics',data)

    def one(data,name,t,step):
        v=[r for r in data[name] if utc(r['start'])==t]
        if len(v)!=1 or utc(v[0]['end'])!=t+step or not num(v[0].get('mean')):
            raise ValueError('Luka lub duplikat '+name)
        return v[0]

    def loss_ticks(fine, hourly):
        """Remove only a closed one-tick excursion on an otherwise flat hour."""
        key=SENSORS['loss']
        step=HOUR/12
        source=fine.get(key,[])
        tab={}
        for rec in source:
            t=utc(rec['start'])
            if t in tab:
                raise ValueError('Duplicate loss sample')
            tab[t]=rec
        fixed={}
        eps=1e-9
        for row in hourly:
            t=utc(row['start'])
            if abs(row['loss'])>eps:continue
            part=[tab.get(t+j*step) for j in range(-1,12)]
            if not all(r and num(r.get('state')) and num(r.get('change')) for r in part):continue
            changes=[r['change'] for r in part[1:] if abs(r['change'])>eps]
            if len(changes)!=2 or abs(changes[0]-.0001)>eps or abs(changes[1]+.0001)>eps:continue
            if any(abs(b['state']-a['state']-b['change'])>eps for a,b in zip(part,part[1:])):continue
            level=part[0]['state']
            if abs(part[-1]['state']-level)>eps:continue
            if abs(row['loss_boundary']-level)>eps:continue
            for r in part[1:]:
                fixed[utc(r['start'])]=dict(r,state=level,change=0.)
            row['loss_tick_removed']=True
        return dict(fine,**{key:[fixed.get(utc(r['start']),r) for r in source]}) if fixed else fine

    def parse(payload,t):
        hourly=table_of(payload['hour']);fine=table_of(payload['5minute'])
        rows=from_recorder(hourly,t)
        loss_key=SENSORS['loss']
        levels={utc(r['start']):r['state'] for r in hourly[loss_key] if 'state' in r}
        for row in rows:
            start=utc(row['start'])
            row['loss_boundary']=levels[start] if abs(levels[start]-levels[start-HOUR])<=1e-9 else math.inf
        fine=loss_ticks(fine,rows)
        for row in rows:
            del row['loss_boundary']
        five=from_recorder(fine,t,5)
        verify_recent(rows,five)
        for i,row in enumerate(rows):
            j=utc(row['start'])
            fact=one(hourly,SENSORS['compressor'],j,HOUR)
            row.update(low=fact['min'],high=fact['max'],curve=one(hourly,CURVE,j,HOUR)['mean'],
                       twi=one(hourly,WATER,j,HOUR)['mean'])
            if abs(row['airwell']-sum(v['airwell'] for v in five[12*i:12*i+12]))>.005001:
                raise ValueError('Rozbieżność LEW')
        step=HOUR/12
        last5=[one(fine,key,t-step,step)['mean'] for key in (WATER,CURVE,SENSORS['compressor'])]
        return rows,last5

    v7=SimpleNamespace(predict=predict7,clip=clip,inputs=inputs,weather=weather,linear=linear,utc=utc,ZONE=ZONE,HOUR=HOUR,CURRENT=CURRENT)


    # Effective capacities (kWh/K), conductances (kW/K), and noise standard deviations (K).
    DEFAULT=dict(ca=3.,cm=15.,ha=.17,hm=.8,qa=.16,qm=.04,obs=.12,ref=20.5,feedback=.22)

    def matrix(p):
        # Backward Euler for a one hour step. The two coupling terms cancel in the energy sum.
        ca,cm,ha,hm=[p[k] for k in ('ca','cm','ha','hm')]
        if min(ca,cm,ha,hm,p['obs'])<=0 or min(p['qa'],p['qm'])<0:
            raise ValueError('Parametry RC poza zakresem')
        d=(ca+ha+hm)*(cm+hm)-hm*hm
        return ((cm+hm)*ca/d,hm*cm/d,hm*ca/d,(ca+ha+hm)*cm/d,(cm+hm)/d,hm/d)

    def step(state,wx,heat,F,p):
        a,b,c,d,e,f=F
        air,mass=state
        u=p['ha']*wx+heat
        return (a*air+b*mass+e*u, c*air+d*mass+f*u)

    def update(state,P,sensed,F,p):
        a,b,c,d=F[:4]
        x,y,z=P
        # P prior = F P F' + Q. Store only the upper triangle.
        A=a*a*x+2*a*b*y+b*b*z+p['qa']**2
        B=a*c*x+(a*d+b*c)*y+b*d*z
        D=c*c*x+2*c*d*y+d*d*z+p['qm']**2
        R=p['obs']**2
        S=A+R
        innovation=sensed-state[0]
        return (state[0]+A/S*innovation,state[1]+B/S*innovation),(R*A/S,R*B/S,D-B*B/S),innovation,S

    def identify(rows,p,filtered=True):
        # Each call starts at the centre of the first observed hour. No carried state across gaps.
        F=matrix(p)
        state=(rows[0]['room'],)*2
        P=(p['obs']**2,0.,.75**2)
        innovations=[]
        for prev,row in zip(rows,rows[1:]):
            w=.5*(prev['outside']+row['outside'])
            q=.5*(prev['heat']+row['heat'])
            state=step(state,w,q,F,p)
            if filtered:
                state,P,error,S=update(state,P,row['room'],F,p)
            else:
                error=row['room']-state[0]
            innovations.append(error)
        return state,P,innovations

    def simulate(rows,wx,p,filtered=True):
        start,P,errors=identify(rows,p,filtered)
        F=matrix(p)
        ref=p['ref']
        state=start
        prev_w,prev_q=rows[-1]['outside'],rows[-1]['heat']
        powers=[]
        for w in wx:
            # Model of heating *delivered*, not a command or thermostat setpoint.
            q=max(0.,p['ha']*(ref-w)+p['feedback']*(ref-.5*sum(state)))
            powers.append(q)
            state=step(state,.5*(w+prev_w),.5*(q+prev_q),F,p)
            prev_w,prev_q=w,q
        return dict(air=start[0],mass=start[1],air_mass=start[0]-start[1],
                    innovation=errors[-1],error_mean=mean(errors),rc_kwh=sum(powers),
                    rc_delta=state[0]-rows[-1]['room'],mass_change=state[1]-start[1])

    rc=SimpleNamespace(simulate=simulate)
    VERSION='8.0'
    ENERGY='room_C sin cos morning outside_3h gap fast balance6 off6 off1 tout6 mass innovation air_mass rc_delta'.split()
    ROOM='room_C sin cos morning outside_3h sin2 cos2 indoor6 tout6 net6 mass innovation mass_change'.split()

    def predict8(t,rows,last5,weights,table=v7.CURRENT,offset=0.,snapshot=None):
        if weights.get('version')!=VERSION:
            raise ValueError('Niezgodna wersja parametrów')
        if t<v7.utc(weights['trained_through']):
            raise ValueError('Dane treningowe późniejsze niż prognoza')
        x=v7.inputs(t,rows)
        wx=v7.weather(t,x,weights['weather'],snapshot)
        x['forecast_C']=sum(wx)/6.
        phys=rc.simulate(rows,wx,weights['rc'],weights['kalman'])
        x.update(phys)
        # Learned calibration of the RC state and its six-hour trajectory.
        energy=v7.linear(weights['energy'],x)
        change=v7.linear(weights['room'],x)
        # Reuse v7 corrections, range filter and response schema exactly.
        head=dict(weights,energy=dict(bias=energy,weights={}),room=dict(bias=change,weights={}))
        result=v7.predict(t,rows,last5,head,table,offset,snapshot)
        if not all(math.isfinite(z) for z in [energy,change,*phys.values()]):
            raise ValueError('Nieprawidłowa prognoza')
        result.update(model='v8',rc_state=phys,heat_before_controls_kwh=energy,
                      calibrated_minus_rc_kwh=energy-phys['rc_kwh'],
                      calibrated_minus_rc_C=change-phys['rc_delta'],
                      kalman=weights['kalman'],history_hours=6)
        return result

    v8=SimpleNamespace(predict=predict8)
    def predict(t,rows,last5,weights,table=v7.CURRENT,offset=0.,snapshot=None):
        base = v8.predict(t,rows,last5,weights,table,offset,snapshot)
        x = v7.inputs(t,rows)
        p = weights['rc']
        ambient = [r['outside'] for r in rows]
        wx = base['outdoor_forecast_C']
        air = base['rc_state']['air']
        # Rapid one-hour reversal after a contrary two-hour trend makes the
        # last compressor sample a weak indicator for the next six hours.
        jump = ambient[-1]-ambient[-2]
        prior = ambient[-2]-ambient[-4]
        reversal = clip((abs(jump)-1)/1.5) if jump*prior<0 else 0.
        phase = base['phase_effect_kwh']
        restored = -phase*reversal
        # Duty estimate from FACT is just a scaling proxy. It is not a transition log.
        power = clip(x['net6']/max(.25,1-x['off6']),2.,4.)
        cycling = clip(x['off6']/.2)
        mild = clip((wx-1)/2)
        # Winter daytime overlap. No future PV or room measurements.
        light = sum(9 <= (t+j*v7.HOUR).astimezone(v7.ZONE).hour < 14 for j in range(6))/5
        daytime = power*light*mild*cycling*clip((air-20.25)/.75)
        # High return water during a sustained warm-up can precede a stop,
        # including when the compressor has just stopped.
        gap = last5[0]-last5[1] if last5 is not None else x['gap']
        water = power*clip(x['rise'])*clip(gap)*mild*(1-reversal)*clip((x['room_C']-20)/.8)
        # When weather is stable and the house is not cooling, shrink excessive
        # forecasts towards envelope losses. Leave planned curve changes intact.
        spread = max(ambient)-min(ambient)
        stable = (clip(1-spread/2)*cycling*clip((x['last']-4)/2)
                  *clip(1+2*x['room_change'])*clip(1+x['rise6']/2))
        env = x['last'] if snapshot is None else wx
        loss = 6*p['ha']*(p['ref']-env)
        plateau = stable*clip(base['raw_kwh']-base['curve_effect_kwh']-loss,0,4)
        if snapshot is not None:
            # External cooling weakens the assumption of sustained warmth.
            confidence = clip(1+(wx-x['last'])/3)
            water *= confidence
            plateau *= confidence
        # Use only the dominant signal so the same heat is never subtracted twice.
        terms = dict(daytime=daytime,water=water,plateau=plateau)
        amount = min(max(terms.values()),.30*(base['raw_kwh']+restored))
        q = base['raw_kwh']+restored-amount
        if not math.isfinite(q) or q<=0:
            raise ValueError('Błędny bilans v9')
        ok = base['status']=='shadow'
        return dict(base,model='v9',raw_kwh=q,heat_kwh=q if ok else None,mean_kw=q/6 if ok else None,
                    v8_raw_kwh=base['raw_kwh'],v8_phase_kwh=phase,phase_effect_kwh=phase+restored,
                    phase_recovery_kwh=restored,dominant=max(terms,key=terms.get) if amount else 'none',
                    candidates_kwh=terms,load_reduction_kwh=amount,
                    adjustment_kwh=q-base['raw_kwh'],duty_power_proxy_kw=power)

    return SimpleNamespace(**locals())

# V9: no hardcoded meter values or household regression coefficients.
def _h9_domain(pred,start,issued):
    if pred.get('status')!='out_of_domain':return None
    gaps=pred['extrapolation']
    if not gaps or not all(_ac03_num(pred.get(k)) for k in ('raw_kwh','raw_room_C')):return None
    return dict(start=start,issued=issued,quality='extrapolated',write_authorized=False,
                net_kwh=pred['raw_kwh'],mean_kw=pred['raw_kwh']/6,final_room=pred['raw_room_C'],
                support=1/(1+sum(g['relative'] for g in gaps.values())),gaps=gaps)

def _h9_score_domain(r):
    d=r.get('domain_preview')
    if not d or r.get('status')!='out_of_domain' or d.get('start')!=r['start']:return None
    if not all(_ac03_num(v) for v in (r.get('actual_kwh'),r.get('actual_liw'),d.get('net_kwh'))) or r['actual_liw']<=0:return None
    return dict(start=r['start'],issued=d['issued'],predicted_kwh=d['net_kwh'],
                actual_kwh=r['actual_kwh'],error_kwh=d['net_kwh']-r['actual_kwh'],
                quality='extrapolated',write_authorized=False)

def _h9_fit(rows, features, label, alpha, half=None):
    """Standardised ridge regression, positive regularisation, only completed rows."""
    n=len(rows)
    if n<48:
        raise ValueError('few_samples')
    w=[2**(-r['age']/half) if half else 1. for r in rows]
    sw=sum(w)
    w=[u/sw for u in w]
    def avg(k):
        return sum(t*r[k] for r,t in zip(rows,w))
    mu=[avg(k) for k in features]
    y=avg(label)
    sd=[math.sqrt(sum(t*(r[k]-m)**2 for r,t in zip(rows,w))) for k,m in zip(features,mu)]
    sd=[d if d>=1e-4 else 1. for d in sd]
    cols=[[(r[k]-m)/d for r in rows] for k,m,d in zip(features,mu,sd)]
    inputs=cols+[[r[label]-y for r in rows]]
    a=[[sum(x*z*t for x,z,t in zip(v,u,w))+(alpha/n if i==j else 0.)
        for j,u in enumerate(inputs)] for i,v in enumerate(cols)]
    for i,line in enumerate(a):
        if line[i]<=1e-9:
            raise ValueError('ill_conditioned')
        a[i]=[x/line[i] for x in line]
        for j,row in enumerate(a):
            if i!=j:
                a[j]=[x-row[i]*z for x,z in zip(row,a[i])]
    beta=[v[-1]/d for v,d in zip(a,sd)]
    return dict(bias=y-sum(m*b for m,b in zip(mu,beta)),weights=dict(zip(features,beta)))

def _h9_train(lib,hours,end,audit_recovered=False):
    """Fit locally on a rolling window. Future labels are excluded for each weather feature."""
    wx_keys=['last','rise','rise6','sin','cos']
    rc=dict(lib.DEFAULT,ca=8.,cm=40.,qa=.2,obs=.08)
    examples=[]
    weather=[]
    for t in sorted(hours):
        if t+6*lib.HOUR>end:
            break
        seq=[hours.get(t+j*lib.HOUR) for j in range(-6,6)]
        if not all(seq):
            continue
        x=lib.inputs(t,seq[:6])
        x.update(origin=t,age=(end-t)/lib.HOUR,delta=lib.mean(r['outside'] for r in seq[6:])-x['last'],
                 net=sum(r['heat'] for r in seq[6:]),change=seq[-1]['room']-x['room_C'])
        eligible=[r for r in weather if r['origin']+6*lib.HOUR<=t]
        weather.append(x)
        if len(eligible)<48:
            continue
        # The physical trajectory depends on weather. Refresh this historical
        # weather fit once per day from labels that had already closed.
        if len(eligible)==48 or not examples or t-examples[-1]['fit_at']>=24*lib.HOUR:
            model=_h9_fit(eligible,wx_keys,'delta',50)
            fit_at=t
        x['fit_at']=fit_at
        x['forecast_C']=x['last']+lib.clip(lib.linear(model,x),-3,3)
        x.update(lib.simulate(seq[:6],[x['forecast_C']]*6,rc,True))
        examples.append(x)
    if len(examples)<96:
        raise ValueError('short_history')
    limits={k:[min(v[k] for v in examples),max(v[k] for v in examples)]
            for k in ('room_C','room_change','outside_3h','forecast_C')}
    result=dict(recent_origins=[int(v['origin'].timestamp()) for v in examples[-24:]],version='8.0',trained_through=end.isoformat(),kalman=True,rc=rc,samples=len(examples),
                limits=limits,weather=_h9_fit(weather,wx_keys,'delta',50),
                energy=_h9_fit(examples,lib.ENERGY,'net',40,168),
                room=_h9_fit(examples,lib.ROOM,'change',40,672))
    if audit_recovered:
        membership={int(t.timestamp()):[int(x['origin'].timestamp()) for x in examples if x['origin']-6*lib.HOUR<=t<x['origin']+6*lib.HOUR] for t,r in sorted(hours.items()) if r.get('counter_repair')}
        result['recovered_audit']=dict(hours=membership,origins=sorted({o for vs in membership.values() for o in vs}),omitted_hours=[h for h,vs in membership.items() if not vs])
    return result

def _h9_regime_features(lib,t,rows,wx,curve):
    x=lib.inputs(t,rows)
    def duty(r):
        if r['high']==0:return 0.
        if r['low']>0:return 1.
        return lib.clip(r['compressor']/max(1.,.9*r['high']))
    def mean(k):return lib.mean(r[k] for r in rows)
    # Forecast-time weather and planned curve, not actual future sensor values.
    x.update(wx=lib.mean(wx),wx_delta=lib.mean(wx)-x['last'],wx_trend=wx[-1]-wx[0],
             curve_delta=lib.mean(curve)-mean('curve'),curve_future=lib.mean(curve),
             duty6=lib.mean(duty(r) for r in rows),duty3=lib.mean(duty(r) for r in rows[-3:]),
             hz6=mean('compressor'),hz3=lib.mean(r['compressor'] for r in rows[-3:]),
             cold_load=x['room_C']-lib.mean(wx),heat3=lib.mean(r['heat'] for r in rows[-3:]))
    return x

def _h9_regime_curve(lib,wx,table):
    return [table[max(0,sum(o>=b for b in lib.EDGES)-1)] for o in wx]

def _h9_regime_train(lib,hours,end):
    features='wx wx_delta wx_trend curve_delta curve_future duty6 duty3 hz6 hz3 cold_load heat3 net6 room_change gap sin cos'.split()
    samples=[]
    for t in sorted(hours):
        if t+6*lib.HOUR>end:break
        seq=[hours.get(t+j*lib.HOUR) for j in range(-6,6)]
        if not all(seq):continue
        try:
            if any(r['electric']<=0 or not 0<=r['airwell']<.04 for r in seq):continue
            # Actual weather/past controls are physical training features. In
            # validation and production future weather/curve are forecasts.
            fut=seq[6:]
            x=_h9_regime_features(lib,t,seq[:6],[r['outside'] for r in fut],[r['curve'] for r in fut])
            d=lib.mean(0. if r['high']==0 else 1. if r['low']>0 else lib.clip(r['compressor']/max(1.,.9*r['high'])) for r in fut)
            x.update(age=(end-t)/lib.HOUR,net=sum(r['heat'] for r in fut),duty=d,
                     continuous=sum(r['low']>0 for r in fut)/6.)
            samples.append(x)
        except (ValueError,KeyError,TypeError):continue
    return dict(n=len(samples),energy=_h9_fit(samples,features,'net',70,168),
                duty=_h9_fit(samples,features,'duty',70,168),
                continuous=_h9_fit(samples,features,'continuous',70,168))

def _h9_regime_predict(lib,t,rows,wx,table,model):
    x=_h9_regime_features(lib,t,rows,wx,_h9_regime_curve(lib,wx,table))
    q=lib.clip(lib.linear(model['energy'],x),0,36)
    return dict(net_kwh=q,off_proxy_minutes=360*(1-lib.clip(lib.linear(model['duty'],x))),
                continuous_hour_fraction=lib.clip(lib.linear(model['continuous'],x)),n=model['n'])


def _h9_hourly_duty_train(lib,p,history,tr,cut):
    """Learn true stop duration and count from output trace, with only hourly
    inputs. A bounded repaired FACT label can train duration but not count.
    The input minute trace is deliberately not required.
    """
    clean={round(t.timestamp()*1000):r for t,r in history.items()
           if r['electric']>0 and 0<=r['airwell']<.04 and round(t.timestamp()*1000)+p.H<=cut}
    keys='wx wx_delta curve_delta curve_future duty6 duty3 hz6 hz3 cold_load heat3 gap sin cos'.split()
    samples=[]
    for t in range(cut-9*24*p.H+8*p.H,cut-5*p.H,p.H):
        if not all(u in clean for u in range(t-8*p.H,t+6*p.H,p.H)):continue
        try:
            a=[clean[u] for u in range(t-6*p.H,t,p.H)]
            b=[clean[u] for u in range(t,t+6*p.H,p.H)]
            target,repairs=p.training_copy(tr,t,t+6*p.H,True)
            if not all(target.flags[i].const(t,t+6*p.H,k) for i,k in ((0,'off'),(1,'off'),(4,'0'))):continue
            off,count=target.duty(t,t+6*p.H)
            missing=sum(v-u for i,u,v,x in repairs if i==0)/p.M
            off-=sum(v-u for i,u,v,x in repairs if i==0 and x==0)/p.M
            x=_h9_regime_features(lib,lib.utc(t/1000),a,[r['outside'] for r in b],[r['curve'] for r in b])
            x.update(age=(cut-t)/p.H,off=off+missing/2,count=None if missing else count)
            samples.append(x)
        except (ValueError,KeyError,ArithmeticError):continue
    counts=[r for r in samples if r['count'] is not None]
    return dict(cutoff=cut,off=_h9_fit(samples,keys,'off',35,168),
                count=_h9_fit(counts,keys,'count',35,168),duration_n=len(samples),count_n=len(counts))

def _h9_hourly_duty_predict(lib,end,rows,wx,table,model):
    if not isinstance(model,dict) or not 0<=end.timestamp()*1000-model['cutoff']<=48*3600000:
        return None
    x=_h9_regime_features(lib,end,rows,wx,_h9_regime_curve(lib,wx,table))
    return dict(off_minutes=lib.clip(lib.linear(model['off'],x),0,360),
                expected_stops=lib.clip(lib.linear(model['count'],x),0,24),quality='hourly_model',
                duration_n=model['duration_n'],count_n=model['count_n'],write_authorized=False)

def _h9_weather_snapshot(rt,lib,end,anchor=None):
    """Read the actual HA hourly forecast. Do not invent a historical issue time."""
    root,headers=rt._indoor_event._minus_ha_probe
    req=rt.g['requests']
    entity='weather.forecast_dom'
    with req.get(root+'/api/states/'+entity,headers=headers,timeout=(3,8),allow_redirects=False) as res:
        res.raise_for_status()
        state=res.json()
    if state.get('state') in ('unknown','unavailable') or state.get('attributes',{}).get('temperature_unit')!='°C':
        raise ValueError('weather unavailable or units')
    with req.post(root+'/api/services/weather/get_forecasts?return_response',headers=headers,
                  json=dict(entity_id=entity,type='hourly'),timeout=(3,10),allow_redirects=False) as res:
        res.raise_for_status()
        raw=res.json()['service_response'][entity]['forecast']
    now=time.time()
    needed={end+i*lib.HOUR for i in range(7)}
    rows=[dict(datetime=lib.utc(z['datetime']).isoformat(),temperature=z['temperature']) for z in raw
          if lib.utc(z['datetime']) in needed]
    # HA normally returns t+1 ... t+6, not the already-started hour t.
    # Only repair that specific boundary from the preceding fully observed
    # local hour. It is an estimate of the boundary, not a provider forecast.
    anchor_info=None
    stamps=[lib.utc(z['datetime']) for z in rows]
    if (len(stamps)==6 and set(stamps)==needed-{end}
            and isinstance(anchor,dict) and lib.utc(anchor['start'])==end-lib.HOUR
            and _ac03_num(anchor.get('outside')) and -40<=anchor['outside']<=45):
        rows.append(dict(datetime=end.isoformat(),temperature=anchor['outside']))
        anchor_info=dict(source='previous_completed_local_hour_mean',
                         start=anchor['start'],temperature=anchor['outside'])
    snap=dict(available_by=lib.utc(now).isoformat(),issued_at=lib.utc(now).isoformat(),
              forecast=sorted(rows,key=lambda z:z['datetime']),unit='°C',entity=entity,
              origin_anchor=anchor_info)
    # Reject incomplete and duplicate boundaries, and genuinely late issues.
    lib.weather(end,{},None,snap)
    return snap

def _h9_regime_bias(audit,epoch,source):
    """Only learn from non-overlapping completed, same-source forecasts.
    Require evidence that a causal correction would have helped before applying.
    Never change a historical issue or a controller command.
    """
    import statistics
    rows=[]
    for r in sorted(audit,key=lambda z:z['start']):
        m=r.get('regime_forecast')
        if (r.get('counter_repairs') or not m or m.get('weather_source')!=source or r['start']+21600>epoch
                or not _ac03_num(r.get('actual_kwh')) or not _ac03_num(m.get('uncalibrated_kwh'))):continue
        if rows and r['start']-rows[-1][0]<21600:continue
        rows.append((r['start'],r['actual_kwh']-m['uncalibrated_kwh']))
    errs=[e for _,e in rows[-32:]]
    def correction(es):return max(-1.5,min(1.5,.5*statistics.median(es[-8:])))
    errors=[(abs(errs[i]),abs(errs[i]-correction(errs[:i]))) for i in range(8,len(errs))]
    allowed=len(errors)>=8 and sum(b for a,b in errors)<.9*sum(a for a,b in errors)
    return dict(samples=len(errs),validation=len(errors),enabled=allowed,
                proposed_kwh=correction(errs) if errs else 0.,
                applied_kwh=correction(errs) if allowed else 0.)

def _h9_load_reference(lib,rows,wx):
    """Causal observational reference: recent measured net heat times degree-load ratio.
    No future measured temperatures, no assumed compressor duty or control authority.
    """
    if len(rows)!=6 or len(wx)!=6 or any(not _ac03_num(r.get(k)) for r in rows
            for k in ('heat','room','outside','electric','airwell')):return None
    if any(r['electric']<=0 or not 0<=r['airwell']<.04 for r in rows):return None
    if any(not _ac03_num(w) for w in wx):return None
    persistence=sum(r['heat'] for r in rows)
    recent=2*sum(r['heat'] for r in rows[-3:])
    room=lib.mean(r['room'] for r in rows)
    old=lib.mean(max(3.,room-r['outside']) for r in rows)
    future=lib.mean(max(3.,room-w) for w in wx)
    ratio=lib.clip(future/old,.7,1.4)
    if not 0<persistence<=36:return None
    return dict(persistence_kwh=persistence,recent3_kwh=recent,
                degree_ratio=ratio,degree_load_kwh=lib.clip(persistence*ratio,.01,36.),
                prior_outside_C=lib.mean(r['outside'] for r in rows),
                forecast_outside_C=lib.mean(wx),write_authorized=False)

def _h9_load_validation(audit,epoch,source):
    """Prospective comparison only, nonoverlapping completed same-source issues.
    Do not train or score with an outcome that was unavailable at issue time.
    """
    eligible=[]
    for r in sorted(audit,key=lambda z:z['start']):
        m=r.get('regime_forecast') or {}
        ref=m.get('load_reference') or {}
        if (r.get('counter_repairs') or m.get('weather_source')!=source or r['start']+21600>epoch
                or not all(_ac03_num(v) for v in (r.get('actual_kwh'),r.get('actual_liw'),
                    m.get('uncalibrated_kwh'),ref.get('degree_load_kwh'),ref.get('persistence_kwh')))
                or r['actual_liw']<=0):continue
        if eligible and r['start']-eligible[-1][0]<21600:continue
        eligible.append((r['start'],abs(r['actual_kwh']-m['uncalibrated_kwh']),
            abs(r['actual_kwh']-ref['degree_load_kwh']),abs(r['actual_kwh']-ref['persistence_kwh'])))
    eligible=eligible[-24:]
    n=len(eligible)
    mae=[sum(r[i] for r in eligible)/n if n else None for i in (1,2,3)]
    # Only the weather-anchored observational view may choose this reference.
    # Require improvement versus both the thermal and persistence baselines.
    enabled=source=='ha_hourly' and n>=12 and mae[1]<.9*min(mae[0],mae[2])
    return dict(samples=n,thermal_mae=mae[0],degree_load_mae=mae[1],
                persistence_mae=mae[2],enabled=enabled,write_authorized=False)

def _h9_weather_regime(rt,lib,end,rows,last,weights,table,regime,audit,base):
    try:
        snap=_h9_weather_snapshot(rt,lib,end,rows[-1])
        reason=None
    except Exception as exc:
        snap=None
        reason=type(exc).__name__
    x=lib.inputs(end,rows)
    wx=lib.weather(end,x,weights['weather'],snap)
    try:
        pred=lib.predict(end,rows,last,weights,table=table,snapshot=snap)
    except (ValueError,ArithmeticError,KeyError):
        pred=base;snap=None;reason='weather_model_range'
        wx=lib.weather(end,x,weights['weather'],None)
    q=pred['raw_kwh']
    if not _ac03_num(q) or not 0<q<=36:return None
    source='ha_hourly' if snap else 'local'
    bias=_h9_regime_bias(audit,int(end.timestamp()),source)
    q_cal=max(.01,min(36.,q+bias['applied_kwh']))
    alt=None
    if regime is not None:
        try:alt=_h9_regime_predict(lib,end,rows,wx,table,regime)
        except (ValueError,KeyError,ArithmeticError):pass
    try:
        duty=_h9_hourly_duty_predict(lib,end,rows,wx,table,getattr(rt._h9_pilot,'_hourly_duty_weights',None))
    except (AttributeError,ValueError,KeyError,ArithmeticError):
        duty=None
    reference=_h9_load_reference(lib,rows,wx)
    validation=_h9_load_validation(audit,int(end.timestamp()),source)
    use_reference=bool(reference and validation['enabled'])
    selected=reference['degree_load_kwh'] if use_reference else q_cal
    return dict(model='v11-weather-hourly',status='hourly_estimate',quality='hourly_validated',
                load_reference=reference,load_validation=validation,
                selected_model='degree_load' if use_reference else 'thermal',
                thermal_weather_kwh=q_cal,
                start=int(end.timestamp()),issued=time.time(),uncalibrated_kwh=q,net_kwh=selected,
                mean_kw=selected/6,final_room=pred['raw_room_C'],weather_source=source,
                weather_reason=reason,weather_snapshot=snap,outside_hourly=wx,
                curve_hourly=_h9_regime_curve(lib,wx,table),bias=bias,domain=pred['status'],
                regime_candidate=alt,duty_model=duty,off_minutes=duty['off_minutes'] if duty else None,
                expected_stops=duty['expected_stops'] if duty else None,
                # The hourly compressor statistics yield a duty proxy, not exact stops.
                off_proxy_minutes=alt['off_proxy_minutes'] if alt else None,
                write_authorized=False)

def _h11_hourly(base):
    """Numeric fallback for missing minute-granularity data, never a write input."""
    if not isinstance(base,dict):return None
    f=base.get('regime_forecast')
    if not isinstance(f,dict) or f.get('start')!=base.get('start') or f.get('write_authorized') is not False:return None
    if not _ac03_num(f.get('net_kwh')) or not 0<f['net_kwh']<=36:return None
    return dict(f,components=dict(thermal_kwh=base.get('q'),weather_kwh=f['uncalibrated_kwh'],
                                  calibration_kwh=f['bias']['applied_kwh'],
                                  selected_model=f.get('selected_model','thermal')))

def _h9_room_history_fill(lib, rows, lo, hi, period, spans):
    """Fill absent room means only from complete, known historical HA states.
    No extrapolation across unknown/unavailable or missing intervals.
    Existing numeric Recorder means and all other series remain untouched.
    """
    from datetime import timedelta
    step=lib.HOUR if period=='hour' else timedelta(minutes=5)
    tab={}
    for row in rows:
        t=lib.utc(row['start'])
        if t in tab or lib.utc(row['end'])!=t+step:
            raise ValueError('invalid room statistics')
        tab[t]=row
    history=[]
    for row in spans:
        a,b=lib.utc(row['start']),lib.utc(row['end'])
        if not lo<=a<=b<=hi or (history and a<history[-1][1]):
            raise ValueError('invalid room history')
        if a==b:
            continue
        try:
            v=float(row['state'])
        except (ValueError,TypeError):
            v=None
        if not lib.num(v) or not -40<=v<=80:
            v=None
        history.append((a,b,v))
    t=lo
    while t+step<=hi:
        if not lib.num(tab.get(t,{}).get('mean')):
            cursor=t
            area=0.
            for a,b,v in history:
                if b<=cursor:
                    continue
                if a>cursor or v is None:
                    break
                stop=min(t+step,b)
                area+=v*(stop-cursor).total_seconds()
                cursor=stop
                if cursor==t+step:
                    tab[t]=dict(start=t.isoformat(),end=cursor.isoformat(),
                                mean=area/step.total_seconds(),
                                room_source='recorder_state_interval')
                    break
        t+=step
    return [tab[t] for t in sorted(tab)]


def _h9_stats(rt,lib,lo,hi,period,*,historical=False):
    root,headers=rt._indoor_event._minus_ha_probe
    body=dict(start_time=lo.isoformat(),end_time=hi.isoformat(),statistic_ids=lib.IDS,
              period=period,types=['mean','min','max','state','change'])
    with rt.g['requests'].post(root+'/api/services/recorder/get_statistics?return_response',
            headers=headers,json=body,timeout=(3,12),allow_redirects=False) as res:
        res.raise_for_status()
        stats=res.json()['service_response']['statistics']
    # Recorder can omit a whole series when a sensor has no history in a block.
    # An empty series makes the existing validators reject only affected windows.
    if not isinstance(stats,dict) or not any(k in stats for k in lib.IDS):
        raise ValueError('no_statistics')
    stats={k:[item for item in stats.get(k,[]) if lo<=lib.utc(item['start'])<hi] for k in lib.IDS}
    room_id=lib.SENSORS['room']
    expected=int((hi-lo).total_seconds()/(3600 if period=='hour' else 300))
    room_rows=stats[room_id]
    if len(room_rows)!=expected or any(not lib.num(r.get('mean')) for r in room_rows):
        # Read only one sensor and only the requested historical range. The
        # service includes the state at the left boundary if it is known.
        try:
            body=dict(entity_id=[room_id],start_time=lo.isoformat(),end_time=hi.isoformat(),
                      allow_truncation=False)
            with rt.g['requests'].post(root+'/api/services/recorder/get_history?return_response',
                    headers=headers,json=body,timeout=(3,12),allow_redirects=False) as res:
                res.raise_for_status()
                raw=res.json()['service_response']
            if raw.get('truncated'):
                raise ValueError('truncated room history')
            stats[room_id]=_h9_room_history_fill(lib,room_rows,lo,hi,period,raw['history'][room_id])
        except (ValueError,KeyError,TypeError,OSError):
            # Leave gaps untouched; existing validators reject those windows.
            pass
    if not historical and any(not stats.get(k) for k in lib.IDS):
        raise ValueError('incomplete_live_statistics')
    return stats

def _h9_counter_candidate(lib,payload,end):
    """Locate a single bounded gross rollback in complete 5-minute history."""
    five=payload['5minute']
    step=lib.HOUR/12
    start=end-6*lib.HOUR
    def rows(key):
        tab={}
        for r in five[lib.SENSORS[key]]:
            t=lib.utc(r['start'])
            if start-step<=t<end:
                if t in tab or lib.utc(r['end'])!=t+step:
                    raise ValueError('counter duplicate or gap')
                tab[t]=r
        if set(tab)!={start+i*step for i in range(-1,72)}:
            raise ValueError('counter missing boundary')
        return tab
    g,n=rows('gross'),rows('heat')
    neg=[t for t,r in g.items() if t>=start and lib.num(r.get('change')) and r['change']< -1e-6]
    if not neg:return None
    if len(neg)!=1:raise ValueError('multiple counter rollbacks')
    t=neg[0]
    if (t+step>=end or not lib.num(n[t].get('change')) or
            not -1.5<=g[t]['change']<-.01 or not -1.5<=n[t]['change']<-.01 or
            abs(g[t]['change']-n[t]['change'])>.15):
        raise ValueError('unpaired gross/net rollback')
    # Need a subsequent bucket to reconcile asynchronous net/gross reporting.
    if t.minute==55:raise ValueError('counter repair crosses hour boundary')
    return t


def _h9_gap_energy(lib,raw,gt,nt,bucket):
    """Trapezoid only between corroborated meter and power edges, never an owner input."""
    values=raw.get('sensor.haier_bilans_moc_grzania',[])
    if not values:return 0.,0.,0.
    try:
        # A long unchanged power interval alone is insufficient. The meter must
        # stop advancing at its left edge and both counters must then roll back.
        meter=raw[lib.SENSORS['gross']]
        prior=next(lib.utc(x['start']) for x in meter if lib.utc(x['end'])==gt)
        for i,(left,right) in enumerate(zip(values,values[1:])):
            a,b=lib.utc(left['start']),lib.utc(right['start'])
            if abs((b-nt).total_seconds())>2:continue
            duration=(b-a).total_seconds()
            if (i==0 or lib.utc(left['end'])!=b or not 30<=duration<=480
                    or abs((prior-a).total_seconds())>2 or not a<gt<=b
                    or not bucket-lib.HOUR/12<=a<bucket<=b<bucket+lib.HOUR/12):
                continue
            p,q=float(left['state']),float(right['state'])
            if not (0<p<=12 and 0<q<=12 and abs(p-q)<=.25*max(p,q)):continue
            dt=(bucket-a).total_seconds()
            return duration*(p+q)/7200,(p*dt+(q-p)*dt**2/(2*duration))/3600,duration
    except (TypeError,KeyError,ValueError,StopIteration,OverflowError):
        pass
    return 0.,0.,0.


def _h9_recover_counters(lib,payload,end,raw,bucket):
    """Repair only a bounded, independently corroborated common counter offset.

    All changes are in copies used by the forecast. This is estimated_history,
    never a validated meter measurement or an authority for a write. No change
    to HA statistics, and no small-negative blanket clamp (net can be negative
    for legitimate extracted heat).
    """
    import copy
    step=lib.HOUR/12
    start=end-6*lib.HOUR
    if _h9_counter_candidate(lib,payload,end)!=bucket:raise ValueError('counter candidate changed')
    if not isinstance(raw,dict):raise ValueError('missing raw counter history')
    jumps={}
    for key in ('gross','heat','loss'):
        spans=raw.get(lib.SENSORS[key],[])
        if not spans:raise ValueError('missing raw counter series')
        prev=None; neg=[]
        for r in spans:
            a,b=lib.utc(r['start']),lib.utc(r['end'])
            v=float(r['state'])
            if not math.isfinite(v) or v<0 or a>=b or (prev and a!=prev[1]):
                raise ValueError('invalid raw history')
            if prev and v<prev[2]-1e-6:neg.append((a,prev[2]-v))
            prev=(a,b,v)
        if lib.utc(spans[0]['start'])>bucket or prev[1]<bucket+step:
            raise ValueError('incomplete raw history')
        if key=='loss':
            # No defrost/loss adjustment at the suspected common offset.
            if neg or abs(float(spans[-1]['state'])-float(spans[0]['state']))>1e-6:
                raise ValueError('loss not flat at rollback')
        else:
            if len(neg)!=1 or not bucket<=neg[0][0]<bucket+step or not .01<neg[0][1]<=1.5:
                raise ValueError('not an isolated bounded raw rollback')
            jumps[key]=neg[0]
        if lib.utc(spans[0]['start'])!=bucket-step or prev[1]!=bucket+2*step:
            raise ValueError('raw counter coverage mismatch')
        fine=payload['5minute'][lib.SENSORS[key]]
        for edge,value in ((bucket-2*step,float(spans[0]['state'])),(bucket+step,prev[2])):
            states=[x.get('state') for x in fine if lib.utc(x['start'])==edge]
            if len(states)!=1 or not lib.num(states[0]) or abs(states[0]-value)>.005001:
                raise ValueError('raw counter boundary mismatch')
    gt,g=jumps['gross']; nt,n=jumps['heat']
    if abs((gt-nt).total_seconds())>60 or abs(g-n)>.01:
        raise ValueError('raw counter rollback mismatch')

    # Independently validate original boundaries and hourly totals, including
    # every counter; only the sign/balance of the affected fine bucket can fail.
    bad_hour=bucket.replace(minute=0,second=0,microsecond=0)
    keys=('gross','heat','loss','electric','airwell')
    tables={}
    for period,delta,count in (('hour',lib.HOUR,6),('5minute',step,72)):
        tables[period]={}
        for key in keys:
            rows=payload[period][lib.SENSORS[key]]
            tab={}
            for r in rows:
                t=lib.utc(r['start'])
                if start-delta<=t<end:
                    if t in tab or lib.utc(r['end'])!=t+delta:raise ValueError('counter duplicate')
                    tab[t]=r
            if set(tab)!={start+i*delta for i in range(-1,count)}:
                raise ValueError('counter missing boundary')
            for i in range(count):
                t=start+i*delta
                a,b,c=tab[t-delta].get('state'),tab[t].get('state'),tab[t].get('change')
                if not all(lib.num(x) for x in (a,b,c)) or abs(b-a-c)>.005001:
                    raise ValueError('counter state/change mismatch')
                if key!='heat' and c< -1e-6 and not (key=='gross' and t==(bucket if period=='5minute' else bad_hour)):
                    raise ValueError('unrelated counter rollback')
            tables[period][key]=tab
    for i in range(6):
        t=start+i*lib.HOUR
        for key in keys:
            a=tables['hour'][key][t]['change']
            b=sum(tables['5minute'][key][t+j*step]['change'] for j in range(12))
            if abs(a-b)>.005001:raise ValueError('counter hourly/fine mismatch')
    for period,delta,count in (('hour',lib.HOUR,6),('5minute',step,72)):
        tab=tables[period]
        for i in range(count):
            t=start+i*delta
            err=tab['heat'][t]['change']-tab['gross'][t]['change']+tab['loss'][t]['change']
            if abs(err)>.005001 and not (period=='5minute' and t in (bucket,bucket+step)):
                raise ValueError('unrelated energy balance error')
        if period=='5minute':
            err=sum(tab['heat'][t]['change']-tab['gross'][t]['change']+tab['loss'][t]['change']
                    for t in (bucket,bucket+step))
            if abs(err)>.005001:raise ValueError('asynchronous balance not closed')
    gap,partial,span=_h9_gap_energy(lib,raw,gt,nt,bucket)
    if gap and bucket.minute==0:gap=partial=span=0.  # never change an earlier hour
    # Bound total estimated energy, including any independently supported gap.
    raw_heat=sum(tables['hour']['heat'][start+i*lib.HOUR]['change'] for i in range(6))
    if not 0<raw_heat+n+gap<=36 or n+gap>.10*(raw_heat+n+gap):
        raise ValueError('counter offset exceeds window budget')

    fixed=copy.deepcopy(payload)
    for period,delta,count,at in (('hour',lib.HOUR,6,bad_hour),('5minute',step,72,bucket)):
        tab={key:{lib.utc(r['start']):r for r in fixed[period][lib.SENSORS[key]]} for key in keys}
        for key,amount in (('gross',g+gap),('heat',n+gap)):
            for i in range(count):
                t=start+i*delta
                if t>=at:tab[key][t]['state']+=amount
        if period=='5minute':
            if partial:
                for key in ('gross','heat'):tab[key][bucket-step]['state']+=partial
            # Align just the affected net boundary to the independent
            # gross-minus-loss boundary. The following boundary is unchanged;
            # redistribution across two fine slots preserves the hourly sum.
            rec=tab['heat'][bucket]
            q=tab['gross'][bucket]['state']-tab['loss'][bucket]['state']
            if abs(q-rec['state'])>.15:raise ValueError('counter asynchronous boundary too large')
            rec['state']=q
        for key in ('gross','heat'):
            for i in range(count):
                t=start+i*delta
                if t>=at or (period=='5minute' and partial and t==bucket-step):
                    tab[key][t]['change']=tab[key][t]['state']-tab[key][t-delta]['state']
    rows,last=lib.parse(fixed,end)
    repair=dict(hour=int(bad_hour.timestamp()),bucket=bucket.isoformat(),
                gross_at=gt.isoformat(),net_at=nt.isoformat(),
                gross_offset_kwh=round(g,6),net_offset_kwh=round(n,6),
                raw_net_kwh=round(raw_heat,6),estimated_net_kwh=round(raw_heat+n+gap,6),
                gap_estimate_kwh=round(gap,6),gap_s=round(span,3),
                quality='estimated_counter_history',write_authorized=False,
                method='paired_offset_power_interpolation' if gap else 'paired_raw_offset_no_missing_energy_imputation')
    for r in rows:
        if lib.utc(r['start'])==bad_hour:r['counter_repair']=repair
    return rows,last


def _h9_counter_scan(rt,lib,end):
    """Quarantine recent gross rollbacks even if the first repaired release
    starts after the six-hour input window has moved beyond the incident."""
    root,headers=rt._indoor_event._minus_ha_probe
    key=lib.SENSORS['gross']
    found=set()
    # Two bounded daily reads, one statistic, no repeated full raw history.
    for days in (1,0):
        hi=end-days*24*lib.HOUR
        lo=hi-24*lib.HOUR
        body=dict(start_time=lo.isoformat(),end_time=hi.isoformat(),
                  statistic_ids=[key],period='5minute',types=['state','change'])
        with rt.g['requests'].post(root+'/api/services/recorder/get_statistics?return_response',
                headers=headers,json=body,timeout=(3,12),allow_redirects=False) as res:
            res.raise_for_status()
            rows=res.json()['service_response']['statistics'].get(key,[])
        for r in rows:
            t=lib.utc(r['start'])
            if lo<=t<hi and lib.num(r.get('change')) and r['change']< -1e-6:
                found.add(int(t.replace(minute=0,second=0,microsecond=0).timestamp()))
    return found


def _h9_counter_raw(rt,lib,bucket):
    root,headers=rt._indoor_event._minus_ha_probe
    body=dict(entity_id=[lib.SENSORS[key] for key in ('gross','heat','loss')]+['sensor.haier_bilans_moc_grzania'],
              start_time=(bucket-lib.HOUR/12).isoformat(),
              end_time=(bucket+lib.HOUR/6).isoformat(),allow_truncation=False)
    with rt.g['requests'].post(root+'/api/services/recorder/get_history?return_response',
            headers=headers,json=body,timeout=(3,12),allow_redirects=False) as res:
        res.raise_for_status()
        raw=res.json()['service_response']
    if raw.get('truncated'):raise ValueError('truncated counter history')
    return raw['history']


def _h9_live(rt,lib,end):
    payload={}
    for period in ('hour','5minute'):
        tab=payload[period]={k:[] for k in lib.IDS}
        for j in range(7,0,-1):
            lo=end-j*lib.HOUR
            block=_h9_stats(rt,lib,lo,lo+lib.HOUR,period)
            for k in lib.IDS:
                tab[k].extend(block[k])
    # Candidate check is independent of the exception order; even a net
    # balance failure before a gross sign failure can be paired recovery.
    try:
        return lib.parse(payload,end)
    except ValueError as exc:
        bucket=_h9_counter_candidate(lib,payload,end)
        if bucket is None:raise
        return _h9_recover_counters(lib,payload,end,_h9_counter_raw(rt,lib,bucket),bucket)

def _h9_history(rt,lib,end,excluded_hours=()):
    # Independent daily reads with a pre-roll. Do not mix meter states across requests.
    valid={}
    for day in range(30):
        hi=end-day*24*lib.HOUR
        lo=hi-30*lib.HOUR
        tab=_h9_stats(rt,lib,lo,hi,'hour',historical=True)
        for j in range(24):
            close=hi-j*lib.HOUR
            try:
                # A continuous valid 6 h block is needed for either side of a training pair.
                block=lib.from_recorder(tab,close)
                for r in block:
                    t=lib.utc(r['start'])
                    fact=lib.one(tab,lib.SENSORS['compressor'],t,lib.HOUR)
                    r.update(low=fact['min'],high=fact['max'],curve=lib.one(tab,lib.CURVE,t,lib.HOUR)['mean'],
                             twi=lib.one(tab,lib.WATER,t,lib.HOUR)['mean'])
                if any(int(lib.utc(r['start']).timestamp()) in excluded_hours for r in block):
                    continue
                lib.inputs(close,block)
            except (KeyError,ValueError,TypeError):
                continue
            for r in block:
                valid[lib.utc(r['start'])]=r
        time.sleep(.25)
    return valid

# Shared local history for the two estimators. Only background workers access it.
# The owner journal and the original rolling forecast file retain their old formats.
def _h9_ledger(rt,items=(),lookup=None,origins_kind=None):
    import sqlite3, zlib, hashlib, os
    path=rt.resume_path.with_name('.adaptive-joined-1.sqlite3')
    if any(Path(str(path)+suffix).is_symlink() for suffix in ('','-journal','-wal','-shm')):
        raise ValueError('unsafe history path')
    if not path.exists():
        try:os.close(os.open(str(path),os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600))
        except FileExistsError:pass
    if not path.is_file():raise ValueError('bad history path')
    db=sqlite3.connect(str(path),timeout=4)
    try:
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS events('
                       'id INTEGER PRIMARY KEY,kind TEXT NOT NULL,origin INTEGER NOT NULL,'
                       'digest TEXT NOT NULL,body BLOB NOT NULL,UNIQUE(kind,origin,digest))')
            for kind,origin,obj in items:
                b=json.dumps(obj,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
                digest=hashlib.sha256(b).hexdigest()
                db.execute('INSERT OR IGNORE INTO events(kind,origin,digest,body) VALUES(?,?,?,?)',
                           (kind,int(origin),digest,zlib.compress(b,3)))
            if origins_kind is not None:
                return {r[0] for r in db.execute('SELECT DISTINCT origin FROM events WHERE kind=?',(origins_kind,))}
            if lookup:
                row=db.execute('SELECT digest,body FROM events WHERE kind=? AND origin=? ORDER BY id LIMIT 1',lookup).fetchone()
                if row:
                    b=zlib.decompress(row[1])
                    if hashlib.sha256(b).hexdigest()!=row[0]:raise ValueError('corrupt event')
                    return json.loads(b)
    finally:
        db.close()

def _h9_import(rt,path):
    """Preserve the complete pre-merge bytes before allowing any rolling updates."""
    import base64
    items=[]
    rows=[]
    for src,kind in ((path,'legacy_forecasts'),(path.with_name('.adaptive-v9-pilot-1.json'),'legacy_pilot')):
        if src.is_symlink():raise ValueError('symlink')
        if not src.exists():continue
        if not src.is_file() or src.stat().st_size>1048576:raise ValueError('invalid legacy file')
        data=src.read_bytes()
        value=json.loads(data)
        items.append((kind,0,base64.b64encode(data).decode('ascii')))
        if src==path:
            if not isinstance(value,list) or not all(isinstance(z,dict) and _ac03_num(z.get('start')) for z in value):
                raise ValueError('invalid history')
            rows=value
            items.extend(('v9',z['start'],z) for z in rows)
    _h9_ledger(rt,items)
    return rows

def _h9_join(f,extra):
    if not f or f.get('status')!='shadow' or not _ac03_num(f.get('q')):return None
    joined=dict(start=f['start'],issued=f['issued'],net_kwh=f['q'],mean_kw=round(f['q']/6,5),
                final_room=f['final'],source='v9')
    if (extra and extra.get('start')==f['start'] and extra.get('base_issued')==f['issued']
            and abs(extra['v9_kwh']-f['q'])<=.000051):
        joined.update(source='v9+v10',off_minutes=extra['off_minutes'],expected_stops=extra['expected_stops'],
                      experimental_kwh=extra['experimental_kwh'],observer_issued=extra['issued'])
    return joined

def _h11_forecast(base,extra):
    """One calibrated thermal + modulation prediction; reject incomplete evidence.

    The modulation residual was trained on V9 errors (not a second independent
    estimate). Therefore add the full bounded residual once, rather than
    average the two estimates. Keep a thermal-only forecast for protection.
    """
    if not isinstance(base,dict) or base.get('status')!='shadow':
        return None
    q=base.get('q')
    if not all(_ac03_num(base.get(k)) for k in ('q','final','start','issued')) or not 0<q<=36:
        return None
    result=dict(model='v11-unified',status='thermal_only',start=base['start'],
                issued=base['issued'],net_kwh=q,mean_kw=q/6,final_room=base['final'],
                off_minutes=None,expected_stops=None,
                components=dict(thermal_kwh=q,modulation_residual_kwh=None))
    if not isinstance(extra,dict) or extra.get('start')!=base['start'] or extra.get('base_issued')!=base['issued']:
        return result
    keys=('experimental_kwh','v9_kwh','issued','off_minutes','expected_stops')
    if not all(_ac03_num(extra.get(k)) for k in keys):
        return result
    fused=extra['experimental_kwh']
    delta=fused-q
    if (not 0<fused<=36 or abs(extra['v9_kwh']-q)>.000051 or abs(delta)>1.500051
            or not base['issued']-1<=extra['issued'] or not 0<=extra['off_minutes']<=360
            or extra['expected_stops']<0):
        return result
    result.update(status='complete',net_kwh=fused,mean_kw=fused/6,
                  modulation_issued=extra['issued'],off_minutes=extra['off_minutes'],
                  expected_stops=extra['expected_stops'],
                  components=dict(thermal_kwh=q,modulation_residual_kwh=delta))
    return result

def _h11_estimated(base,preview):
    """Display a complete numerical forecast with explicit estimated input quality.

    Never place this result in v10_forecast or the strict v11_forecast ledger.
    Native V9 remains the independent protection/control authority.
    """
    if not isinstance(preview,dict) or not isinstance(base,dict):return None
    if (preview.get('quality') not in ('estimated_history','estimated_idle')
            or preview.get('write_authorized') is not False
            or preview.get('origin')!=base.get('start')
            or preview.get('base_issued')!=base.get('issued')):
        return None
    extra=dict(start=preview['origin'],base_issued=preview['base_issued'],
               issued=preview.get('issued'),experimental_kwh=preview.get('heat_kwh'),
               expected_stops=preview.get('expected_stops'),off_minutes=preview.get('off_minutes'),
               v9_kwh=base.get('q'))
    counter=base.get('status')=='estimated_counter_history'
    if counter and (base.get('write_authorized') is not False
                    or not base.get('counter_repairs')
                    or preview.get('quality')!='estimated_history'
                    or preview.get('training_quality')!='recovered_history'):
        return None
    # Reuse the numerical contract without promoting the source in place.
    result=_h11_forecast(dict(base,status='shadow') if counter else base,extra)
    if not result or result['status']!='complete':return None
    result.update(status='estimated_history',
                  quality='estimated_counter_history' if counter else preview['quality'],
                  write_authorized=False,repairs=preview.get('repairs'),
                  missing_fact_s=preview.get('missing_fact_s'))
    if preview.get('training_quality'):result['training_quality']=preview['training_quality']
    if counter:result['counter_repairs']=base['counter_repairs']
    return result

def _h9_hourly_outcome(r):
    hourly=r.get('regime_forecast')
    if not hourly or not all(_ac03_num(x) for x in (hourly.get('net_kwh'),r.get('actual_kwh'),r.get('actual_liw'))) or r['actual_liw']<=0:
        return None
    result=dict(start=r['start'],predicted_kwh=hourly['net_kwh'],actual_kwh=r['actual_kwh'],
         error_kwh=round(hourly['net_kwh']-r['actual_kwh'],5),issued=hourly['issued'],
         weather_source=hourly['weather_source'],quality='hourly_validated',write_authorized=False)
    ref=hourly.get('load_reference') or {}
    for key in ('degree_load_kwh','persistence_kwh'):
        if _ac03_num(ref.get(key)):
            result[key]=ref[key]
            result[key.replace('_kwh','_error_kwh')]=round(ref[key]-r['actual_kwh'],5)
    result['selected_model']=hourly.get('selected_model','thermal')
    return result

def _h9_counter_learning(rt,lib,end,history,excluded,current):
    """Independent refit and observed windows. No overwrite of control weights or forecast."""
    import copy
    epoch=int(end.timestamp())
    recent=[h for h in excluded if 0<epoch-h<=48*3600]
    if not recent:
        independent=_h9_estimated_history(rt,lib,history,excluded,end)
        return _h9_recovered_refit(rt,lib,end,independent,[],None,[]),independent
    h=max(recent)
    # Share at most 12 h of HA statistics across six windows, not six full scans.
    first=lib.utc(h)-6*lib.HOUR
    last=min(end,lib.utc(h)+6*lib.HOUR)
    payload={}
    for period in ('hour','5minute'):
        table=payload[period]={key:[] for key in lib.IDS}
        lo=first
        while lo<last:
            hi=min(last,lo+3*lib.HOUR)
            block=_h9_stats(rt,lib,lo,hi,period)
            for key,series in block.items():table[key].extend(series)
            lo=hi
    known={}
    independent=_h9_estimated_history(rt,lib,history,excluded,end)
    summaries=[]
    items=[]
    for i in range(1,7):
        close=lib.utc(h)+i*lib.HOUR
        if close>last:break
        try:
            if close==end and any(r.get('counter_repair') for r in current):
                rows=current
            else:
                section={p:{k:[v for v in vv if close-7*lib.HOUR<=lib.utc(v['start'])<close]
                         for k,vv in tab.items()} for p,tab in payload.items()}
                b=_h9_counter_candidate(lib,section,close)
                if b is None:continue
                if b not in known:known[b]=_h9_counter_raw(rt,lib,b)
                rows,_=_h9_recover_counters(lib,section,close,known[b],b)
            rep=next(r['counter_repair'] for r in rows if r.get('counter_repair'))
            if rep['hour']!=h:continue
            if rep.get('gap_estimate_kwh',0)>0:
                for row in rows:
                    when=lib.utc(row['start'])
                    if int(when.timestamp()) not in excluded or int(when.timestamp())==h:
                        independent[when]=dict(row)
                        if int(when.timestamp())==h and row.get('counter_repair'):
                            items.append(('counter_shadow_hour',h,dict(row)))
            entry=dict(end=int(close.timestamp()),net_kwh=round(sum(z['heat'] for z in rows),5),
                       quality=rep['quality'],write_authorized=False,repair=rep)
            items.append(('counter_shadow_window',entry['end'],entry))
            summaries.append(dict(end=entry['end'],kwh=entry['net_kwh']))
        except (ValueError,KeyError,TypeError,StopIteration):
            continue
    return _h9_recovered_refit(rt,lib,end,independent,summaries,h,items),independent


def _h9_recovered_refit(rt,lib,end,independent,summaries,h,items):
    epoch=int(end.timestamp())
    report=dict(hour=h,windows=summaries,write_authorized=False,fit='no_supported_gap')
    if any(row.get('counter_repair') for row in independent.values()):
        try:
            weights=_h9_train(lib,independent,end,audit_recovered=True)
            proof=weights['recovered_audit']
            items.append(('counter_shadow_weights',epoch,dict(weights=weights,write_authorized=False,
                         quality='estimated_counter_history',hour=h)))
            items.append(('v11_recovered_training_audit',epoch,proof))
            report.update(fit='ready',pairs=weights['samples'],recovered_audit=proof,_weights=weights)
        except (ValueError,KeyError,ArithmeticError) as exc:
            report.update(fit='insufficient',error=type(exc).__name__)
    if items:_h9_ledger(rt,items)
    return report


def _h11_recovered_thermal(lib,end,rows,last,table,weights,snapshot=None):
    """Diagnostic V11 forecast from expanded fit; strict V9 is untouched."""
    proof=weights.get('recovered_audit') or {}
    if not proof.get('origins'):return None
    pred=lib.predict(end,rows,last,weights,table=table,snapshot=snapshot)
    q=pred.get('raw_kwh'); final=pred.get('raw_room_C')
    if not all(_ac03_num(x) for x in (q,final)) or not 0<q<=36:return None
    return dict(model='v11-recovered-thermal',start=int(end.timestamp()),issued=time.time(),
                net_kwh=q,mean_kw=q/6,final_room=final,domain=pred['status'],
                quality='estimated_recovered_training',training_pairs=weights['samples'],
                recovered_origins=proof['origins'],write_authorized=False)


def _h9_estimated_history(rt,lib,history,excluded,end):
    # Archived independently validated repairs remain available across restarts
    # and beyond the 48 h raw repair lookback. Never modify strict history.
    import copy
    out=copy.deepcopy(history)
    for h in sorted(excluded):
        when=lib.utc(h)
        if not end-30*24*lib.HOUR<=when<end:continue
        row=_h9_ledger(rt,lookup=('counter_shadow_hour',h))
        if not isinstance(row,dict):continue
        repair=row.get('counter_repair') or {}
        try:row_start=lib.utc(row.get('start'))
        except (ValueError,TypeError,AttributeError):continue
        if (repair.get('hour')!=h or repair.get('quality')!='estimated_counter_history'
                or repair.get('write_authorized') is not False
                or not _ac03_num(repair.get('gap_estimate_kwh')) or repair['gap_estimate_kwh']<=0
                or row_start!=when):
            continue
        out[when]=copy.deepcopy(row)
    return out


def _h9_counter_outcome(rt,r,rows):
    repairs=[z['counter_repair'] for z in rows if z.get('counter_repair')]
    if not repairs and not r.get('counter_repairs'):return None
    actual=sum(z['heat'] for z in rows)
    liw=sum(z['electric'] for z in rows)
    result=dict(start=r['start'],issued=r['issued'],actual_estimate_kwh=round(actual,6),
                raw_net_kwh=round(actual-sum(z['net_offset_kwh']+z.get('gap_estimate_kwh',0.) for z in repairs),6),
                gross_estimate_kwh=round(sum(z['gross'] for z in rows),6),
                loss_kwh=round(sum(z['loss'] for z in rows),6),
                liw_kwh=round(liw,6),actual_room=rows[-1]['room'],
                counter_repairs=repairs,input_repairs=r.get('counter_repairs',[]),
                quality='estimated_counter_history',write_authorized=False,variants={})
    if liw>0:result['cop_estimate']=round(actual/liw,4)
    variants={'v9':r.get('q'),'hourly':(r.get('regime_forecast') or {}).get('net_kwh')}
    for kind in ('v11_forecast','v11_estimated_forecast'):
        old=_h9_ledger(rt,lookup=(kind,r['start']))
        if old and old.get('issued')==r.get('issued'):variants[kind]=old.get('net_kwh')
    for k,q in variants.items():
        if _ac03_num(q):result['variants'][k]=dict(predicted_kwh=q,estimated_error_kwh=round(q-actual,6))
    return result


def _h9_outcome(rt,r):
    base={k:r[k] for k in ('start','actual_kwh','actual_room','actual_liw','error_kwh')}
    if r['actual_liw']>0:base['cop']=round(r['actual_kwh']/r['actual_liw'],4)
    combined=_h9_ledger(rt,lookup=('joined',r['start']))
    if combined and combined['issued']==r.get('issued'):
        base['experimental_error_kwh']=round(combined['experimental_kwh']-r['actual_kwh'],5)
    # The first complete canonical forecast is immutable, separate from the
    # historical v9/v10 audit; never revise an old forecast using its outcome.
    unified=_h9_ledger(rt,lookup=('v11_forecast',r['start']))
    if unified and unified.get('status')=='complete' and unified.get('start')==r.get('start'):
        base['v11_predicted_kwh']=unified['net_kwh']
        base['v11_issued']=unified['issued']
        base['v11_error_kwh']=round(unified['net_kwh']-r['actual_kwh'],5)
    estimated=_h9_ledger(rt,lookup=('v11_estimated_forecast',r['start']))
    if (estimated and estimated.get('status')=='estimated_history'
            and estimated.get('start')==r.get('start')
            and _ac03_num(estimated.get('net_kwh'))):
        base['estimated_v11']=dict(predicted_kwh=estimated['net_kwh'],
             issued=estimated['issued'],modulation_issued=estimated['modulation_issued'],
             error_kwh=round(estimated['net_kwh']-r['actual_kwh'],5),
             quality=estimated['quality'],write_authorized=False)
    hourly=_h9_hourly_outcome(r)
    if hourly:base['hourly_weather_outcome']=hourly
    return base

def _h9_v10_decision(snapshot,f,sign,wall,cycle_origin):
    """Bounded decision support. V9 remains the only actuator and safety owner.

    V10 can authorize or veto a downward candidate on independent predictive
    evidence. Missing/stale evidence cannot create a lower target. A comfort
    recovery candidate already authorized by V9 is never blocked by the
    experimental model. No V10 event alone can create a write.
    """
    decision=dict(mode='joint',at=wall,baseline_sign=sign,selected_sign=sign,
                  status='v9_comfort' if sign>0 else 'waiting_v10')
    if sign!= -1:return sign,decision
    selected=0
    decision['selected_sign']=0
    if not isinstance(snapshot,dict):return selected,decision
    now=snapshot.get('v10_cutoff')
    if (snapshot.get('v10_mode')!='decision_support' or snapshot.get('v10_fit')!='ready'
            or snapshot.get('v10_archive')!='ready' or snapshot.get('v10_detector')!='ready'
            or not _ac03_num(now) or not 0<=wall-now<48*3600):
        return selected,decision
    # Short-risk estimates provide a conservative veto only. They are
    # independent estimates of related events and must never be summed.
    m=snapshot.get('v10_modulation') or {}
    if not isinstance(m,dict):return selected,decision
    if m.get('fit')!='ready':return selected,decision
    for name,event,horizon,threshold,key in (
            ('entry20',m.get('entry20'),480,.30,'risk'),
            ('down35',m.get('down35'),600,.20,'risk'),
            ('boost40',snapshot.get('v10_pulse'),300,.50,'p_stop_5m')):
        if not isinstance(event,dict) or event.get('delayed') is not False:continue
        origin,issued,risk=(event.get(k) for k in ('at','issued',key))
        if (not all(_ac03_num(v) for v in (origin,issued,risk,cycle_origin))
                or not max(now,cycle_origin)<=origin<=issued<=wall
                or not 0<=issued-origin<65 or not 0<=wall-origin<horizon
                or not 0<=risk<=1):continue
        if risk>=threshold:
            decision.update(status='stop_risk_veto',risk_source=name,risk=risk,event_at=origin)
            return selected,decision
    # Only the forecast issued from exactly the same V9 base is eligible.
    extra=snapshot.get('v10_forecast')
    if not isinstance(extra,dict) or snapshot.get('v10_status')!='shadow':return selected,decision
    q=extra.get('experimental_kwh')
    off=extra.get('off_minutes')
    stops=extra.get('expected_stops')
    v9q=extra.get('v9_kwh')
    issued=extra.get('issued')
    if (extra.get('start')!=f.get('start') or extra.get('base_issued')!=f.get('issued')
            or not all(_ac03_num(v) for v in (q,off,stops,v9q,issued))
            or not f['issued']-1<=issued<=wall or wall-issued>3900
            or not 0<q<=36 or not 0<=off<=360 or not 0<=stops
            or abs(v9q-f['q'])>.000051):
        return selected,decision
    if max(q,f['q'])/6>2.9:
        decision['status']='heat_disagreement'
        return selected,decision
    canonical=_h11_forecast(f,extra)
    if not canonical or canonical['status']!='complete':
        return selected,decision
    decision.update(model='v11-unified',forecast=canonical,v10_kwh=q,off_minutes=off,
                    expected_stops=stops,forecast_at=issued)
    # The existing V9 maximum demand for a downward trial applies to both
    # estimators; disagreement is a hold, never an extra or permanent change.
    decision.update(status='joint_candidate',selected_sign=-1)
    return -1,decision

def _h9_g12w_holiday(day):
    """Polish statutory holidays, Gregorian calendar (Christmas Eve since 2025)."""
    from datetime import date, timedelta
    y=day.year
    fixed={(1,1),(1,6),(5,1),(5,3),(8,15),(11,1),(11,11),(12,25),(12,26)}
    if y>=2025:fixed.add((12,24))
    if (day.month,day.day) in fixed:return True
    a=y%19;b=y//100;c=y%100;d=b//4;e=b%4;f=(b+8)//25;g=(b-f+1)//3
    h=(19*a+b-d-g+15)%30;i=c//4;k=c%4;l=(32+2*e+2*i-h-k)%7
    m=(a+11*h+22*l)//451
    easter=date(y,(h+l-7*m+114)//31,(h+l-7*m+114)%31+1)
    return (day-easter).days in (0,1,49,60)


def _h9_g12w_free_day(wall):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    try:
        d=datetime.fromtimestamp(wall,ZoneInfo('Europe/Warsaw')).date()
        return d.weekday()>=5 or _h9_g12w_holiday(d)
    except (ValueError,TypeError,OverflowError,OSError,KeyError):
        return True


def _h9_g12w_cheap_until(wall):
    """End of working-day G12w boost interval, Warsaw civil time.
    No guessed local timezone. Unavailable zone or invalid clock fails closed.
    """
    from datetime import datetime, time as dt_time, timedelta
    from zoneinfo import ZoneInfo
    if not _ac03_num(wall):return None
    try:
        tz=ZoneInfo('Europe/Warsaw')
        x=datetime.fromtimestamp(wall,tz)
        day=x.date()
        holiday=lambda d:d.weekday()>=5 or _h9_g12w_holiday(d)
        if holiday(day):return None
        if 13<=x.hour<15:return datetime.combine(day,dt_time(15),tz).timestamp()
        if x.hour<6:return datetime.combine(day,dt_time(6),tz).timestamp()
        if x.hour<22:return None
        tomorrow=day+timedelta(days=1)
        return datetime.combine(tomorrow,dt_time(0 if holiday(tomorrow) else 6),tz).timestamp()
    except (ValueError,TypeError,OverflowError,OSError,KeyError):
        return None
    return None


def _h9_g12w_peak_until(wall):
    """End of a valid expensive period; invalid clock is not peak."""
    from datetime import datetime, time as dt_time
    from zoneinfo import ZoneInfo
    if not _ac03_num(wall):return None
    try:
        tz=ZoneInfo('Europe/Warsaw')
        x=datetime.fromtimestamp(wall,tz)
        if x.weekday()>=5 or _h9_g12w_holiday(x.date()):return None
        hour=13 if 6<=x.hour<13 else 22 if 15<=x.hour<22 else None
        return datetime.combine(x.date(),dt_time(hour),tz).timestamp() if hour else None
    except (ValueError,TypeError,OverflowError,OSError,KeyError):
        return None


class _H9Pilot(_LocalCHLease):
    """Single writer of temporary CH adjustments, alongside the existing Auto owner."""
    DURATION=1800
    FLOOR=19.8
    PLUS_CEILING=21.5
    def __init__(self,rt):
        self.rt=rt
        self.path=rt.resume_path.with_name('.adaptive-v9-pilot-1.json')
        self.born=time.monotonic()
        self.last_probe=-1e9
        self.airwell=None
        self.until=self.sent=self.next_try=self.retries=0
        self.since=self.prev=self.context=None
        self.forecast=None
        self.fit_state='warmup'
        self.pairs=0
        self.archive='pending'
        self.imported=None
        self.last_idle=self.start_cycle=None
        self.last_log=None
        self.last_stamp=-1
        self.reason='startup'
        self.blocked=False
        if self.path.is_symlink():
            raise ValueError('journal')
        self.row=dict(version=1,done=True,trials=[],since=time.time())
        if self.path.exists():
            if self.path.stat().st_size>128*1024:
                raise ValueError('journal_size')
            self.row=json.loads(self.path.read_text())
        r=self.row
        if (r.get('version')!=1 or type(r.get('done'))!=bool or not isinstance(r.get('trials'),list)
                or not _ac03_num(r.get('since')) or (not r['done'] and
                ((not _ac03_num(r.get('sign')) or not 0<abs(r['sign'])<=20 or r['sign']*2!=int(r['sign']*2) if r.get('kind')=='g12w' and r.get('manual_ch') is True else type(r.get('sign'))!=int or r.get('sign') not in ((-3,-2,-1,1,2,3) if r.get('kind')=='g12w' else (-1,1))) or type(r.get('base'))!=int
                 or (not 25<=r['base']<=45 if r.get('kind')=='g12w' else not 27<=r['base']<=30)
                 or not _ac03_num(r.get('start'))
                 or (r.get('kind')!='g12w' and not _ac03_num(r.get('room')))
                 or (r.get('kind')=='g12w' and (not 25<=r['base']+r['sign']<=45 or not _ac03_num(r.get('deadline'))
                     or not r['start']<r['deadline']<=r['start']+10*86400))))):
            raise ValueError('journal_data')
        self.state='observe' if r['done'] else 'return'
        self.last_return=None
        if not r['done']:
            self.reason='startup_recovery'
        self.disabled=bool(r.get('disabled'))
        self.outcome=None
        self.decision=None
        self.tariff_reason='startup'

    def ch_curve_mode(self):
        return self.rt.g.get('heatingcurve')=='manual' and self.rt._band6_site_matches()

    def ch_actual(self):
        # Read only the hardware echo, including while the compressor is idle.
        try:
            with self.rt.frames_lock:
                stamp,frame=self.rt.frames['R101']
                if not 0<=time.monotonic()-stamp<=10:return None
                value=float(self.rt.g['PyHaier'].GetCHTemp(list(frame)))
            return value if 6<=value<=55 else None
        except Exception:
            return None

    def ch_boundary(self,wall):
        from datetime import datetime,time as dt_time,timedelta
        from zoneinfo import ZoneInfo
        peak=_h9_g12w_peak_until(wall)
        if peak:return peak
        tz=ZoneInfo('Europe/Warsaw')
        x=datetime.fromtimestamp(wall,tz)
        d=x.date()
        for i in range(11):
            if d.weekday()<5 and not _h9_g12w_holiday(d):
                for h in (6,15):
                    ts=datetime.combine(d,dt_time(h),tz).timestamp()
                    if ts>wall:return ts
            d+=timedelta(days=1)
        raise ValueError('tariff clock')

    def ch_receive(self,client,userdata,msg):
        try:
            if not self.ch_curve_mode():
                return client.on_message(client,userdata,msg)
            self.ch_sent=None
            if msg.retain:return
            v=float(msg.payload.decode('ascii').strip().replace(',','.'))
            if not 25<=v<=45:return
            now=time.monotonic()
            wall=time.time()
            stamp,base,target=getattr(self,'g12_sample',(0,None,None))
            if base is None or target is None or not 0<=now-stamp<=10:return
            if self.rt.control!='auto' or self.rt.fault is not None:return
            selected=int(2*v+0.5)/2
            # The existing discovery card can emit +/-0.1 for a single tap.
            if selected==target and 0.09<=abs(v-target)<=0.11:
                selected=target+(0.5 if v>target else -0.5)
            if 25<=selected<=45:
                self.ch_pending=(now,base,selected,wall,self.ch_boundary(wall))
        except Exception:
            return

    def ch_link(self):
        g=self.rt.g
        if not hasattr(self,'ch_pub'):
            pub=g.get('queue_pub')
            if not callable(pub):return
            self.ch_pub=pub
            def actual_pub(dtopic,value):
                if dtopic=='settemp' and self.ch_curve_mode():
                    value=self.ch_actual()
                    if value is None:return
                return pub(dtopic,value)
            g['queue_pub']=actual_pub
        clients=list(g.get('services',[]))
        for cl in clients:
            if getattr(cl,'_hpi_ch_owner',None) is self:continue
            topic=cl._client_id.decode()+'/ch/target_temp/set'
            cl.message_callback_add(topic,self.ch_receive)
            cl._hpi_ch_owner=self
        if not self.ch_curve_mode():
            self.ch_hold=self.ch_pending=self.ch_sent=None
            return
        v=self.ch_actual()
        last=getattr(self,'ch_sent',None)
        if v is not None and (not last or last[0]!=v or time.monotonic()-last[1]>=30):
            self.ch_pub('settemp',v)
            self.ch_sent=(v,time.monotonic())

    def ch_process(self,base,wall,now):
        pending=getattr(self,'ch_pending',None)
        if pending and now-pending[0]>=0.65:
            if self.ch_pending is pending:self.ch_pending=None
            t,b,v,start,end=pending
            if (0<=now-t<10 and b==base and start<=wall<end and self.ch_curve_mode()
                    and self.tariff_base_ok(base) and self.rt.control=='auto'
                    and not self.rt.fault and not self.blocked):
                # Selecting the current scheduled target cancels a previous hold.
                # Otherwise retain the absolute target through this tariff period.
                self.ch_hold=None
                if v!=base+self.g12_schedule(wall)[2]:
                    self.ch_hold=(b,v,start,end)
        hold=getattr(self,'ch_hold',None)
        if hold and (hold[0]!=base or not hold[2]<=wall<hold[3] or not self.ch_curve_mode()):
            self.ch_hold=None

    def g12_read(self,now):
        if now<getattr(self,'g12_next',0):return
        self.g12_next=now+12
        try:
            root,headers=self.rt._indoor_event._minus_ha_probe
            entity='sensor.haierpi_g12w_config_v1'
            with self.rt.g['requests'].get(root+'/api/states/'+entity,headers=headers,
                    timeout=(1,2),allow_redirects=False) as res:
                if res.status_code!=200:return
                data=res.json()
            if data.get('entity_id')!=entity:return
            v,a,b,p,m=data['state'].split(':')
            if (v!='v1' or a not in ('on','off') or b not in ('on','off')
                    or p not in ('0','1','2','3') or m not in ('0','-1','-2','-3')):return
            self.g12_config=(a=='on',b=='on',int(p),int(m),now+120)
        except Exception:
            pass

    def g12_schedule(self,wall):
        if not getattr(self.rt,'_band6_site_matches',lambda:False)():return None,None,0
        hold=getattr(self,'ch_hold',None)
        if hold and hold[2]<=wall<hold[3] and self.ch_curve_mode():
            delta=hold[1]-hold[0]
            return (hold[3],None,delta) if delta>=0 else (None,hold[3],delta)
        a,b,p,m,expiry=getattr(self,'g12_config',(True,False,1,-1,float('inf')))
        end=_h9_g12w_cheap_until(wall)
        peak=_h9_g12w_peak_until(wall)
        if _h9_g12w_free_day(wall) and b:
            from datetime import datetime,time as dt_time,timedelta
            from zoneinfo import ZoneInfo
            tz=ZoneInfo('Europe/Warsaw')
            end=datetime.combine(datetime.fromtimestamp(wall,tz).date()+timedelta(days=1),dt_time(0),tz).timestamp()
        return end,peak,(p if end else m if peak else 0) if a and time.monotonic()<expiry else 0

    def g12_publish(self):
        try:
            now=time.monotonic()
            if now<getattr(self,'g12_pub_at',0):return
            self.g12_pub_at=now+12
            status=self.tariff_status()
            stamp,base,target=getattr(self,'g12_sample',(0,None,None))
            if not 0<=now-stamp<=10:base=target=None
            offset=None
            if target is not None:
                if target==base:offset=0
                elif status['active'] and target==status['confirmed_target'] and base==status['base']:
                    offset=target-base
            msg=json.dumps(dict(at=int(time.time()),base=base,target=target,offset=offset,
                requested=status['requested_offset'],config_ok=now<self.g12_config[-1]),allow_nan=False)
            for client in list(self.rt.g.get('services',[])):
                if client.is_connected():
                    client.publish('haierpi/g12w/v1/status',msg,qos=0,retain=False)
        except Exception:
            pass

    def tariff_status(self):
        row=self.row
        end,peak,requested=self.g12_schedule(time.time())
        owned=row.get('kind')=='g12w' and not row['done']
        history=row.get('tariff_trials',[])
        return dict(policy='G12w',owner='v9',manual_ch=bool(getattr(self,'ch_hold',None)),
                    cheap=_h9_g12w_cheap_until(time.time()) is not None or _h9_g12w_free_day(time.time()),cheap_until=_h9_g12w_cheap_until(time.time()),
                    peak_until=peak,requested_offset=requested,active=owned and self.state=='active',
                    active_offset=row['sign'] if owned and self.state=='active' else 0,
                    command_ack=row.get('command_ack') if owned else None,
                    confirmed=row.get('confirmed') if owned else None,
                    return_ack=row.get('return_ack') if owned else None,
                    state=self.state if owned else 'observe',reason=self.reason if owned else getattr(self,'tariff_reason','startup'),
                    base=row.get('base') if owned else None,confirmed_target=row['base']+row['sign'] if owned and self.state=='active' else None,
                    deadline=row.get('deadline') if owned else None,last=history[-1] if history else None,
                    trials=len(history),forecast_schedule_aware=False)

    def status(self):
        f=self.forecast or {}
        row=self.row
        snapshot=getattr(self.rt,'_h10_snapshot',{})
        extra=snapshot.get('v10_forecast') if snapshot.get('v10_status')=='shadow' and snapshot.get('v10_fit')=='ready' and snapshot.get('v10_archive')=='ready' else None
        canonical=_h11_forecast(f,extra) if self.fit_state=='shadow' else None
        authoritative=canonical['net_kwh'] if canonical else None
        if canonical and canonical['status']=='thermal_only':
            estimate=_h11_estimated(f,snapshot.get('v10_preview'))
            hourly=_h11_hourly(f)
            if hourly and hourly.get('weather_source')=='ha_hourly':
                canonical=hourly
                if estimate:canonical=dict(canonical,minute_estimate=estimate)
            elif estimate:canonical=estimate
            elif hourly:canonical=hourly
        elif canonical and canonical['status']=='complete':
            estimate=_h11_estimated(f,snapshot.get('v10_preview'))
            if estimate:canonical=dict(canonical,minute_estimate=estimate)
        elif self.fit_state=='out_of_domain':
            canonical=_h11_hourly(f)
        elif self.fit_state=='estimated_counter_history':
            estimate=_h11_estimated(f,snapshot.get('v10_preview'))
            canonical=_h11_hourly(f)
            if canonical and estimate:canonical=dict(canonical,minute_estimate=estimate)
            elif estimate:canonical=estimate
            if canonical is None and _ac03_num(f.get('q')) and 0<f['q']<=36:
                canonical=dict(model='v11-unified',start=f['start'],issued=f['issued'],
                    net_kwh=f['q'],mean_kw=f['q']/6,final_room=f['final'],
                    off_minutes=None,expected_stops=None,
                    components=dict(thermal_kwh=f['q'],modulation_residual_kwh=None))
            if canonical:
                canonical.update(status='estimated_history',quality='estimated_counter_history',
                                 counter_repairs=f['counter_repairs'],write_authorized=False)
        if canonical and f.get('recovered_thermal'):
            canonical=dict(canonical,recovered_thermal=f['recovered_thermal'])
        return dict(state=self.state,reason=self.reason,fit=self.fit_state,model='v11-unified',
                    unified_forecast=canonical,authoritative_heat_kwh=authoritative,
                    room_floor=self.FLOOR,outcome=self.outcome,forecast_start=f.get('start'),
                    weather_regime_forecast=f.get('regime_forecast'),
                    hourly_weather_outcome=getattr(self,'hourly_weather_outcome',None),
                    heat_kwh=canonical['net_kwh'] if canonical else None,thermal_heat_kwh=f.get('q'),
                    room_input=getattr(self,'room_snapshot',None),fit_detail=getattr(self,'fit_detail',None) or
                        dict(domain_preview=f.get('domain_preview'),domain_outcome=getattr(self,'domain_result',None),
                             recent_origins=getattr(self,'recent_origins',[]),v10_preview=snapshot.get('v10_preview'),
                             counter_repairs=f.get('counter_repairs'),
                             counter_recovered_outcomes=getattr(self,'counter_recovered_outcomes',[]),
                             counter_learning=getattr(self,'counter_learning',None)),
                    decision=dict(mode='joint',algorithm='v11-unified',owner='v9',v10_authorizes_down=True,last=self.decision),
                    merged_archive=self.archive,merged_imported=self.imported,
                    merged_forecast=_h9_join(f,getattr(self.rt,'_h10_snapshot',{}).get('v10_forecast')) if self.fit_state=='shadow' else None,
                    final_room=f.get('final'),pairs=self.pairs,trials=len(row['trials']),tariff=self.tariff_status(),
                    sign=row.get('sign'),base=row.get('base'),confirmed=row.get('confirmed'),
                    return_ack=row.get('return_ack'),restored=row.get('restored'),
                    last=row['trials'][-1] if row['trials'] else None,
                    remaining=max(0,int(self.until-time.monotonic())) if self.state in ('confirm','active') else 0)

    def forecasts(self):
        # Never contend with the serial lock during database queries or learning.
        weights=None
        regime=None
        previous=None
        audit=[]
        path=self.path.with_name('.adaptive-v9-forecasts-1.json')
        imported=False
        archived_trials=None
        archived_tariff=None
        while True:
            try:
                if not imported:
                    audit=_h9_import(self.rt,path)
                    self.imported=len(audit)
                    imported=True
                    self.archive='ready'
                # Preserve actual control responses, outside the serial lock.
                # Idempotent event ledger; the journal keeps its original format.
                trials=self.row.get('trials',[])
                if trials!=archived_trials:
                    _h9_ledger(self.rt,[('control_trial',int(r['start']*1000),r)
                                         for r in trials if _ac03_num(r.get('start'))])
                    archived_trials=list(trials)
                tariff=self.row.get('tariff_trials',[])
                if tariff!=archived_tariff:
                    _h9_ledger(self.rt,[('tariff_trial',int(r['start']*1000),r)
                                         for r in tariff if _ac03_num(r.get('start'))])
                    archived_tariff=list(tariff)
                now=time.time()
                epoch=int(now//3600)*3600
                if epoch==previous or now-epoch<360 or not hasattr(self.rt._indoor_event,'_minus_ha_probe'):
                    time.sleep(20)
                    continue
                lib=_h9_library(self.rt.g['config']['HOMEASSISTANT']['insidesensor'])
                end=lib.utc(epoch)
                self.fit_state='loading'
                self.fit_detail=None
                self.fit_state='verifying'
                live_error=None
                try:
                    rows,last=_h9_live(self.rt,lib,end)
                except Exception as exc:
                    live_error=exc
                    rows=[]
                repairs=[z['counter_repair'] for z in rows if z.get('counter_repair')]
                if repairs:
                    _h9_ledger(self.rt,[('counter_repair',z['hour'],z) for z in repairs])
                excluded_hours=_h9_ledger(self.rt,origins_kind='counter_repair')|_h9_ledger(
                    self.rt,origins_kind='counter_bad_hour')
                if weights is None or end-lib.utc(weights['trained_through'])>=6*lib.HOUR:
                    # Refitting cannot silently ingest a positive hourly total
                    # that masks an intra-hour rollback. Preserve known events
                    # across reboots; the scan also finds recent older events.
                    found=_h9_counter_scan(self.rt,lib,end)
                    if found-excluded_hours:
                        _h9_ledger(self.rt,[('counter_bad_hour',h,dict(hour=h,source='gross_5minute'))
                                              for h in found-excluded_hours])
                    excluded_hours|=found
                    self.fit_state='refitting'
                    history=_h9_history(self.rt,lib,end,excluded_hours)
                    candidate=_h9_train(lib,history,end)
                    _h9_ledger(self.rt,[('v9_weights',epoch,candidate)]+
                        [('hour',int(t.timestamp()),r) for t,r in history.items()])
                    weights=candidate
                    try:
                        regime=_h9_regime_train(lib,history,end)
                        _h9_ledger(self.rt,[('hourly_regime_weights',epoch,regime)])
                    except (ValueError,KeyError,ArithmeticError):
                        regime=None
                    self.archive='ready'
                    self._h10_history=(epoch,history)
                    self.pairs=weights['samples']
                    self.recent_origins=weights.get('recent_origins',[])
                if live_error is not None:
                    if isinstance(live_error,ValueError) and str(live_error)=='Zerowy pobór pompy lub możliwe dogrzewanie':
                        self.fit_state='excluded_lew_or_zero_liw'
                        _h9_ledger(self.rt,[('excluded',epoch,self.fit_state)])
                        self.forecast=None
                        previous=epoch
                        continue
                    raise live_error
                cfg=self.rt.curve_settings()
                if not cfg or cfg['mode']!='manual':
                    raise ValueError('mode')
                table=_ac03_points(cfg['points'])
                pred=lib.predict(end,rows,last,weights,table=table[-6:])
                f=dict(start=epoch,issued=time.time(),q=pred['heat_kwh'],final=pred['room_final_hour_C'],
                       n=weights['samples'],mean_out=pred['outdoor_forecast_C'],table=list(table),
                       room=rows[-1]['room'],status=pred['status'],prev_heat=sum(z['heat'] for z in rows))
                preview=_h9_domain(pred,epoch,f['issued'])
                hourly=_h9_weather_regime(self.rt,lib,end,rows,last,weights,table[-6:],regime,audit,pred)
                if repairs:
                    if preview:
                        preview.update(quality='estimated_counter_history',domain_quality='extrapolated',
                                       counter_repairs=repairs,write_authorized=False)
                    f.update(status='estimated_counter_history',counter_repairs=repairs,
                             q=pred['raw_kwh'],final=pred['raw_room_C'],write_authorized=False)
                    if hourly:
                        hourly.update(quality='estimated_counter_history',counter_repairs=repairs,
                                      write_authorized=False)
                if hourly:
                    f['regime_forecast']=hourly
                # Old issue time stays the control baseline provenance. New issue
                # retains its own actual weather retrieval and computation time.
                if preview:f['domain_preview']=preview
                ticks=[z['start'] for z in rows if z.get('loss_tick_removed')]
                if ticks:f['loss_tick_hours']=ticks
                previous_rows=[r for r in audit if r['start']==epoch-21600]
                estimated_items=[]
                for r in previous_rows:
                    score=_h9_counter_outcome(self.rt,r,rows)
                    if score:
                        estimated_items.append(('counter_recovered_outcome',r['start'],score))
                        continue
                    r.update(actual_kwh=sum(z['heat'] for z in rows),actual_room=rows[-1]['room'],
                             actual_liw=sum(z['electric'] for z in rows))
                    if _ac03_num(r.get('q')):
                        r['error_kwh']=r['q']-r['actual_kwh']
                        self.outcome=_h9_outcome(self.rt,r)
                # Retain revisions, including an earlier issue for the same hour.
                items=[('v9',z['start'],z) for z in previous_rows]+[('v9',epoch,f)]
                if preview:items.append(('domain_preview',epoch,preview))
                if hourly:items.append(('hourly_weather_forecast',epoch,hourly))
                for r in previous_rows:
                    if r.get('counter_repairs') or repairs:continue
                    hourly_score=_h9_hourly_outcome(r)
                    if hourly_score:
                        items.append(('hourly_weather_outcome',r['start'],hourly_score))
                        self.hourly_weather_outcome=hourly_score
                    score=_h9_score_domain(r)
                    if score:
                        items.append(('domain_outcome',r['start'],score))
                        self.domain_result=score
                if self.outcome and self.outcome['start']==epoch-21600:
                    items.append(('outcome',epoch-21600,self.outcome))
                _h9_ledger(self.rt,items+estimated_items)
                self.archive='ready'
                audit=[z for z in audit if z['start']!=epoch][-167:]+[f]
                if path.is_symlink():
                    raise ValueError('path')
                fd,tmp=tempfile.mkstemp(dir=str(path.parent),prefix='.v9-audit-')
                try:
                    with os.fdopen(fd,'w') as stream:
                        json.dump(audit,stream,allow_nan=False)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(tmp,path)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                self.forecast=f
                self.fit_state=f['status']
                previous=epoch
                try:
                    self.counter_learning,estimated_history=_h9_counter_learning(self.rt,lib,end,history,excluded_hours,rows)
                    self._h10_estimated_history=(epoch,estimated_history)
                    extended=self.counter_learning.pop('_weights',None) if self.counter_learning else None
                    if extended:
                        self.rt.g['logging'].info('ADAPTIVE_RC9_V11_TRAINING %s',json.dumps(self.counter_learning['recovered_audit'],sort_keys=True))
                        try:
                            estimate=_h11_recovered_thermal(lib,end,rows,last,table[-6:],extended,(hourly or {}).get('weather_snapshot'))
                            if estimate:
                                f['recovered_thermal']=estimate
                                _h9_ledger(self.rt,[('v11_recovered_thermal_forecast',epoch,estimate)])
                        except (ValueError,KeyError,ArithmeticError,TypeError) as exc:
                            self.counter_learning['forecast_error']=type(exc).__name__
                except Exception as diagnostic_error:
                    self.counter_learning=dict(fit='unavailable',error=type(diagnostic_error).__name__,write_authorized=False)
                # Backfill already issued closed forecasts whose outcome was
                # blocked by this repair. Never issue a retroactive forecast.
                # Bounded by six aligned overlapping windows per incident.
                recovered=[obj for _,_,obj in estimated_items]
                for r in audit:
                    if not epoch-48*3600<=r['start']<epoch-21600 or not any(
                            r['start']<=h<r['start']+21600 for h in excluded_hours):continue
                    old=_h9_ledger(self.rt,lookup=('counter_recovered_outcome',r['start']))
                    if old:
                        recovered.append(old);continue
                    try:
                        past,_=_h9_live(self.rt,lib,lib.utc(r['start']+21600))
                        if not any(z.get('counter_repair') for z in past):continue
                        score=_h9_counter_outcome(self.rt,r,past)
                        if score:
                            _h9_ledger(self.rt,[('counter_recovered_outcome',r['start'],score)])
                            recovered.append(score)
                    except (ValueError,KeyError,TypeError,OSError):
                        continue
                if recovered:
                    self.counter_recovered_outcomes=sorted(recovered,key=lambda r:r['start'])[-6:]
            except Exception as exc:
                self.forecast=None
                if not imported or isinstance(exc,OSError) or type(exc).__module__=='sqlite3':
                    self.archive='error_'+type(exc).__name__
                self.fit_state='unavailable_'+type(exc).__name__
                self.fit_detail=next((k for k in ('Brak średniej','Granice liczników','Cofnięcie licznika','Bilans netto','Niespójność danych','Niepełny zakres','Luka lub duplikat','incomplete_live_statistics','short_history','Błędny bilans','Prognoza poza zakresem') if str(exc).startswith(k)),type(exc).__name__)
                if type(exc) is ValueError and str(exc).startswith(('counter ','raw counter ','unpaired gross/','multiple counter ','unrelated counter ','Cofnięcie licznika ','Bilans netto','invalid raw history','asynchronous balance','loss not flat','unrelated energy','not an isolated')):
                    self.fit_detail=str(exc)[:108]
                time.sleep(300)

    def base_ok(self,base,wall):
        rt=self.rt
        cfg=rt.curve_settings()
        outside=rt.fresh_room_sensor('outtemp',wall)
        if not cfg or cfg['mode']!='manual' or outside is None:
            return False
        pts=_ac03_points(cfg['points'])
        return pts==tuple(map(float,rt.g['hcman'])) and pts[_ac03_raw_band(outside)]==base

    def choose(self,s,base,room,wall):
        f=self.forecast
        if self.fit_state!='shadow' or not f or f['status']!='shadow' or not 0<=wall-f['start']<=4500 or not 0<=wall-f['issued']<=3900:
            return 0,'forecast_unavailable'
        if (tuple(f['table'])!=tuple(map(float,self.rt.g['hcman'])) or not 27<=base<=30
                or not 0<f['q']<=36 or not 16<=f['final']<=25 or abs(room-f['room'])>1):
            return 0,'unsupported_conditions'
        if min(s.hz,s.requested_hz)<32:
            return 0,'protect_modulation'
        # Match only similar starts. A bad comfort response vetoes repeats.
        sign=0
        if room>=self.FLOOR+.8 and f['final']>=self.FLOOR+.5 and f['q']/6<=2.9 and s.supply_temp>=base+.5:
            sign=-1
        elif room<self.FLOOR+.4 and f['final']<self.FLOOR+.4 and f['q']/6>=2 and s.supply_temp<=base+1:
            sign=1
        if not sign:
            return 0,'hold'
        recent=[r for r in self.row['trials'] if r['sign']==sign and abs(r['base']-base)<=1 and 0<=wall-r['start']<86400]
        if any(r['reason']=='comfort' or r['duration']<300 for r in recent):
            return 0,'prior_adverse_response'
        cycle_origin=wall-(time.monotonic()-self.start_cycle) if self.start_cycle is not None else None
        sign,self.decision=_h9_v10_decision(getattr(self.rt,'_h10_snapshot',{}),f,sign,wall,cycle_origin)
        return sign,('candidate' if sign else self.decision['status'])

    def room_input(self,wall):
        r=self.rt
        row=r.g.get('_temp_primary',{}).get('intemp',{})
        stamp=row.get('ts')
        room=r.fresh_room_sensor('intemp',wall)
        indoor=getattr(r,'_indoor_event',None)
        limit=1800 if self.row['done'] else 3600
        source='fresh'
        if row.get('src')=='ha' and indoor is not None:
            # HA event sensors only transmit state changes. A recent successful
            # poll validates the held state, never its original report time.
            try:
                if (indoor.valid(row,wall,r.g['_hpi_ha_temp_max_age'](),observation=True)
                        and r.raw('intemp_status')=='ok'
                        and abs(float(row['value'])-float(r.raw('intemp')))<=0.11):
                    room=float(row['value'])
                    limit=indoor.STATE_HOLD
                    source='ha_held' if wall-stamp>r.g['_hpi_ha_temp_max_age']() else 'ha_reported'
                else:
                    room=None
            except (ValueError,TypeError,KeyError,AttributeError):
                room=None
        if (not _ac03_num(room) or not 15<=room<=26 or not _ac03_num(stamp)
                or not 0<=wall-stamp<=limit):
            return None,'missing',stamp
        return room,source,stamp

    def guard(self,s,base,room,wall,now):
        r=self.rt
        if (r.control!='auto' or r.fault is not None or r.resume_requested or r.resume_error
                or not r._band6_site_matches() or not s.heating or s.mode!='quiet' or not s.relay):
            return 'owner_or_operation'
        if not self.base_ok(base,wall) or not _LocalCHMinus.heater_off(self) or not _LocalCHMinus.airwell_clear(self,now):
            return 'base_heater_airwell'
        checked,_,_=self.room_input(wall)
        if room is None or checked!=room:
            return 'room_missing'
        if not 15<=min(s.hz,s.requested_hz) or max(s.hz,s.requested_hz)>45 or abs(s.hz-s.requested_hz)>3:
            return 'cycle_or_frequency'
        if not 15<=s.return_temp<=base+2 or not s.return_temp<=s.supply_temp<base+4:
            return 'water'
        if not self.row['done']:
            sign=self.row['sign']
            if sign<0 and (room<=self.FLOOR+.4 or room<=self.row['room']-.299):
                return 'comfort'
            if sign>0 and (room>=self.PLUS_CEILING or room>=self.row['room']+.299):
                return 'comfort'
            if sign<0 and s.supply_temp<base-1.5:
                return 'supply_shortfall'
        return None

    def tariff_base_ok(self,base):
        # Trust the native curve readback, not a second independently timed
        # outdoor sensor or experimental model. Never invent a base.
        r=self.rt
        cfg=r.curve_settings()
        if not cfg or cfg['mode']!='manual' or not 25<=base<=45:return False
        pts=_ac03_points(cfg['points'])
        return pts==tuple(map(float,r.g['hcman'])) and base in pts

    def tariff_guard(self,s,base,room,wall,now,starting=False,sign=1):
        # The tariff is a clock-driven preference, not a comfort/model trial.
        # safe_sample already enforces fresh native frames, CH enabled,
        # no native fault, defrost/CWU/frost/service priority or pending write.
        r=self.rt
        if (r.control!='auto' or r.fault is not None or r.resume_requested or r.resume_error
                or not r._band6_site_matches()):
            return 'owner_or_operation'
        if not self.tariff_base_ok(base) or not 25<=base+sign<=45:
            return 'invalid_native_base_or_target'
        return None

    def tariff_start(self,s,base,room,wall,now,end,sign=1):
        # Only the existing single V9 owner writes; no comfort, Airwell,
        # heater, water, frequency, warmup or session cooldown gate.
        reason=self.tariff_guard(s,base,room,wall,now,starting=True,sign=sign)
        history=self.row.get('tariff_trials',[])
        prev=history[-1] if history else {}
        if s.target!=base:reason=reason or 'await_native_base'
        if end-wall<=5:reason=reason or 'tariff_boundary'
        # Bound repeated requests when native firmware repeatedly replaces the
        # target. A new tariff interval or base is never subject to this delay.
        if (prev.get('deadline')==end and prev.get('base')==base
                and prev.get('sign')==sign and wall-prev.get('ended',0)<30):
            reason=reason or 'retry_spacing'
        if reason:
            self.since=None
            self.tariff_reason=reason
            return
        self.save(dict(version=1,since=self.row['since'],trials=self.row['trials'],done=False,
                       tariff_trials=history,ended=self.row.get('ended',0),kind='g12w',deadline=end,manual_ch=bool(getattr(self,'ch_hold',None)),
                       start=wall,room=room if _ac03_num(room) else None,base=base,sign=sign,
                       decision=dict(owner='v9',mode='g12w',selected_sign=sign)))
        self.change('return','tariff_prepared')
        self.retries=self.next_try=self.sent=0
        self.until=now+end-wall
        if self.path.is_symlink() or json.loads(self.path.read_text())!=self.row:
            self.blocked=True
            raise ValueError('journal')
        s2,b2,_=self.safe_sample(time.monotonic())
        wall2=time.time()
        if (b2!=base or s2.target!=base or
                self.g12_schedule(wall2)!=((end,None,sign) if sign>0 else (None,end,sign))
                or end-wall2<=5 or self.tariff_guard(s2,b2,None,wall2,time.monotonic(),starting=True,sign=sign)
                or time.monotonic()-now>2):
            self.close('preflight_changed',wall2,room)
            return
        self.change('confirm','tariff_issued')
        self.command(base+sign,now)
    
    def close(self,result,wall,room):
        row=self.row
        start=row.get('confirmed')
        rec=dict(start=row['start'],base=row['base'],sign=row['sign'],room=row['room'],end_room=room,
                 duration=round(max(0,(row.get('triggered') or wall)-start)) if start else 0,
                 reason=row.get('cause',result),result=result,q=row.get('q'),final=row.get('final'),
                 ack=row.get('command_ack'),confirmed=start,return_ack=row.get('return_ack'),
                 restored=wall if result=='base_confirmed' else None,decision=row.get('decision'))
        stop=result not in ('base_confirmed','native_base','preflight_changed')
        if row.get('kind')=='g12w':
            rec.update(kind='g12w',deadline=row['deadline'],ended=wall)
            self.save(dict(row,done=True,disabled=stop,restored=rec['restored'],
                           tariff_trials=(row.get('tariff_trials',[])+[rec])[-64:]))
            self.tariff_reason=result
        else:
            self.save(dict(row,done=True,disabled=stop,ended=wall,restored=rec['restored'],
                           trials=(row['trials']+[rec])[-32:]))
        self.disabled=stop
        self.since=self.start_cycle=self.last_idle=None
        self.change('observe',result)

    def back(self,cause,wall):
        self.change('return',cause)
        if not self.row.get('cause'):
            self.row=dict(self.row,cause=cause,triggered=wall)
            try:
                self.save(self.row)
            except Exception:
                self.blocked=True

    def command(self,target,now,restore=False):
        r=self.rt
        self.sent=now
        if restore:
            self.retries+=1
            self.next_try=now+min(300,35*2**min(4,self.retries-1))
        r.learning.cancel()
        r.learning_before=None
        r.reg.reset()
        _,ok=r.g['new_tempchange']('heat',target,'1')
        if ok is True:
            key='return_ack' if restore else 'command_ack'
            self.row=dict(self.row,**{key:time.time()})
            self.save(self.row)
        else:
            self.back('missing_ack',time.time())

    def step(self,now,wall):
        end,peak,requested=self.g12_schedule(wall)
        self.g12_sample=(0,None,None)
        tariff=self.row.get('kind')=='g12w' and not self.row['done']
        if not self.row['done'] and self.state!='return':
            if tariff:
                if (requested!=self.row['sign'] or now>=self.until or (end if self.row['sign']>0 else peak)!=self.row['deadline'] or wall<self.row['start']
                        or wall>=self.row['deadline']):self.back('tariff_boundary',wall)
            elif now>=self.until or not 0<=wall-self.row['start']<self.DURATION-15:
                self.back('timeout',wall)
            elif end is not None or peak is not None:
                self.back('tariff_priority',wall)
        try:
            s,base,stamp=self.safe_sample(now)
            self.g12_sample=(stamp,base,s.target)
            self.ch_process(base,wall,now)
            end,peak,requested=self.g12_schedule(wall)
            if tariff and self.state!='return' and (requested!=self.row['sign'] or
                    (end if requested>0 else peak)!=self.row['deadline']):
                self.back('ch_selection_changed',wall)
        except Exception:
            self.since=self.start_cycle=self.last_idle=None
            if self.row['done']:
                self.reason='telemetry_or_priority'
                if end is not None or peak is not None:self.tariff_reason='native_telemetry_or_priority'
            else:
                self.back('telemetry_or_priority',wall)
            return
        try:
            room,source,stamp_room=self.room_input(wall)
        except Exception:
            if not (tariff or end is not None or peak is not None or getattr(self.rt,'_band6_site_matches',lambda:False)()):raise
            room,source,stamp_room=None,'missing',None
        self.room_snapshot=dict(value=room,source=source,report_age_s=round(wall-stamp_room) if _ac03_num(stamp_room) else None)
        if self.row['done']:
            if self.blocked:
                self.reason='locked'
                return
            if requested:
                # A prior external override does not permanently disable a
                # later tariff interval once the native base owns R101 again.
                self.tariff_start(s,base,room,wall,now,end if end is not None else peak,
                                  sign=requested)
                return
            # Keep the native curve on free days. Do not start legacy V9 trials.
            if getattr(self.rt,'_band6_site_matches',lambda:False)() and (end or peak or _h9_g12w_free_day(wall)):
                self.since=self.start_cycle=self.last_idle=None
                self.tariff_reason=self.reason='native_base_no_offset'
                return
            if self.disabled:
                self.reason='locked'
                return
            self.tariff_reason='schedule_unavailable'
            if isinstance(self.context,tuple) and self.context and self.context[0]=='g12w':self.since=None
            if s.hz==s.requested_hz==0:
                self.last_idle=now
                self.start_cycle=None
            elif min(s.hz,s.requested_hz)>0 and self.last_idle is not None:
                if 0<=now-self.last_idle<=45:
                    self.start_cycle=now
                self.last_idle=None
            if (self.start_cycle is None or not 0<=now-self.start_cycle<=900 or now-self.born<600
                    or wall-self.row.get('ended',0)<21600 or len(self.row['trials'])>=12
                    or not 0<=wall-self.row['since']<7*86400 or s.target!=base):
                self.since=None
                self.reason='wait_start_cooldown_or_limit'
                return
            why=self.guard(s,base,room,wall,now)
            sign,why=(0,why) if why else self.choose(s,base,room,wall)
            if not sign:
                self.since=None
                self.reason=why
                return
            if self.since is None or self.context!=(base,sign) or now-self.prev>15:
                self.since,self.context=now,(base,sign)
            self.prev=now
            self.reason='qualifying'
            if now-self.since<180:
                return
            f=self.forecast
            # Preserve the protective +1 path; for a downward trial record the
            # exact canonical estimate that was authorized by the sole owner.
            q=f['q']
            if sign<0:
                canonical=self.decision['forecast']
                if canonical['issued']!=f['issued'] or canonical['start']!=f['start']:
                    self.since=None
                    self.reason='forecast_changed'
                    return
                q=canonical['net_kwh']
            self.save(dict(version=1,since=self.row['since'],trials=self.row['trials'],done=False,
                           tariff_trials=self.row.get('tariff_trials',[]),
                           start=wall,room=room,base=base,sign=sign,q=q,final=f['final'],
                           decision=self.decision))
            self.change('return','prepared')
            self.retries=self.next_try=self.sent=0
            self.until=now+self.DURATION-15
            if self.path.is_symlink() or json.loads(self.path.read_text())!=self.row:
                self.blocked=True
                raise ValueError('journal')
            s2,b2,_=self.safe_sample(time.monotonic())
            wall2=time.time()
            room2=self.room_input(wall2)[0]
            if (b2!=base or s2.target!=base or room2!=room or self.guard(s2,b2,room2,wall2,time.monotonic())
                    or self.choose(s2,b2,room2,wall2)[0]!=sign or time.monotonic()-now>2):
                self.close('preflight_changed',wall2,room2)
                return
            self.change('confirm','issued')
            self.command(base+sign,now)
            return
        if stamp<=self.sent or stamp<=self.last_stamp:
            return
        self.last_stamp=stamp
        owned=self.row['base']+self.row['sign']
        if s.target!=owned:
            if now-self.sent<30 and self.state=='confirm':
                return
            if now-self.sent<12:
                return
            if s.target==base and (self.tariff_base_ok(base) if tariff else self.base_ok(base,wall)):
                good=all(self.row.get(k) for k in ('command_ack','confirmed','return_ack'))
                self.close('base_confirmed' if good else 'native_base',wall,room)
            else:
                self.close('external_target',wall,room)
            return
        if base==owned and (self.tariff_base_ok(base) if tariff else self.base_ok(base,wall)):
            self.close('native_base',wall,room)
            return
        if self.state!='return':
            why='curve_changed' if base!=self.row['base'] else (
                self.tariff_guard(s,base,room,wall,now,sign=self.row['sign']) if tariff else self.guard(s,base,room,wall,now))
            if why:
                self.back(why,wall)
            elif self.row.get('command_ack'):
                if not self.row.get('confirmed'):
                    self.save(dict(self.row,confirmed=wall))
                self.change('active','confirmed')
                return
            else:
                self.back('missing_ack',wall)
        if self.state=='return' and now>=self.next_try:
            if (self.rt.control!='auto' or self.rt.fault
                    or not (self.tariff_base_ok(base) if tariff else self.base_ok(base,wall))
                    or (not tariff and not _LocalCHMinus.heater_off(self))):
                self.reason='wait_safe_restore'
                return
            self.reason='await_restore'
            self.command(base,now,True)

    def run(self):
        while True:
            try:
                if getattr(self.rt,'_band6_site_matches',lambda:False)():
                    if not hasattr(self,'g12_config'):self.g12_config=(False,False,0,0,0)
                    try:self.ch_link()
                    except Exception:self.rt.g['logging'].exception('HaierPi CH MQTT link')
                    self.g12_read(time.monotonic())
                else:
                    _LocalCHMinus.poll_airwell(self,time.monotonic())
                with self.rt.lock,self.rt.serial_lock:
                    self.step(time.monotonic(),time.time())
                self.g12_publish()
            except Exception as exc:
                self.since=None
                if self.row['done']:
                    self.reason='guard_'+type(exc).__name__
                else:
                    self.back('recovery_'+type(exc).__name__,time.time())
            try:
                mark=(self.state,self.reason,self.fit_state)
                if mark!=self.last_log:
                    self.rt.g['logging'].info('ADAPTIVE_V9 %s',json.dumps(self.status(),allow_nan=False))
                    self.last_log=mark
            except Exception:
                pass
            time.sleep(3)

def _h9_start(rt):
    if getattr(rt,'_h9_started',False):
        return
    rt._h9_started=True
    try:
        job=_H9Pilot(rt)
        rt._h9_pilot=job
        threading.Thread(target=job.run,name='Adaptive-CH-v9',daemon=True).start()
        threading.Thread(target=job.forecasts,name='Adaptive-fit-v9',daemon=True).start()
    except Exception:
        rt.g['logging'].exception('ADAPTIVE_V9 startup failed')

def _h9_report(rt):
    try:
        return dict(rt._h9_pilot.status(),**getattr(rt,"_h10_snapshot",{}))
    except Exception:
        return dict(state='unavailable')


# Independent v10 learner and decision evidence. V9 owns the lease and every write.
def _h10_lib():
    from types import SimpleNamespace
    from datetime import datetime, timezone
    import bisect
    IDS=['sensor.haierpi_compressor_fact','sensor.haier_history_twi','sensor.haier_history_two',
         'sensor.haierpi_heating_curve_value','sensor.haierpi_outside_temperature',
         'binary_sensor.haierpi_defrost','binary_sensor.haierpi_dhw_heating_active',
         'binary_sensor.haierpi_flimiton','select.haierpi_preset','sensor.haierpi_active_error']
    M=60000
    H=60*M
    Z=timezone.utc
    def ms(s):
        v=datetime.fromisoformat(s)
        if v.tzinfo is None: raise ValueError('UTC offset required')
        return round(v.timestamp()*1000)
    def iso(t):return datetime.fromtimestamp(t/1000,Z).isoformat(timespec='milliseconds')
    def num(v):return type(v) in (float,int) and math.isfinite(v)
    class Span:
        def __init__(self,items):
            self.rows=[]
            for a,b,v in items:
                if b<=a or (self.rows and self.rows[-1][1]>a): raise ValueError('bad intervals')
                if self.rows and self.rows[-1][1:]==[a,v]:self.rows[-1][1]=b
                else:self.rows.append([a,b,v])
            self.keys=[x[0] for x in self.rows]
        def at(self,t):
            i=bisect.bisect_right(self.keys,t)-1
            if i>=0 and self.rows[i][1]>t:return self.rows[i][2]
            return None
        def cut(self,a,b):
            i=max(0,bisect.bisect_right(self.keys,a)-1)
            rr=[(max(a,u),min(b,v),x) for u,v,x in self.rows[i:bisect.bisect_left(self.keys,b)] if v>a]
            if b<=a or sum(v-u for u,v,x in rr)!=b-a:raise ValueError('gap')
            return rr
        def numeric(self,a,b):
            r=self.cut(a,b)
            if not all(num(x) for u,v,x in r):raise ValueError('missing reading')
            return r
        def const(self,a,b,x):return all(v==x for _,_,v in self.cut(a,b))
    class Trace:
        def __init__(self,source):
            self.s=[Span(seq) for seq in source]
            self.hz,self.wi,self.wo,self.curve,self.out,*self.flags=self.s
            if len(self.flags)!=5:raise ValueError('missing flags')
        def mode(self,a,b):
            return all(s.const(a,b,x) for s,x in zip(self.flags,['off','off','on','quiet','0']))
        def boosts(self,lo,hi):
            # only first 40 after 20; no carried state across a missing reading or a stop
            ready=None;prev=None
            for a,b,f in self.hz.rows:
                if a>=hi:break
                if prev!=a or not num(f) or f<=0:ready=None
                prev=b
                if f==20:ready=min(b,hi)
                if f==40 and ready is not None:
                    if a>=lo and ready>=lo:yield a,ready
                    ready=None
        def pulse(self,t,up):
            # No samples after first reported 40 Hz.
            if not (0<=t-up<=2*M and self.hz.at(up-1)==20 and self.hz.at(t)==40):
                raise ValueError('invalid edge')
            c=self.curve.at(t)
            if not self.mode(up-1,t+1) or not self.curve.const(up-1,t+1,c):raise ValueError('mode')
            wi,wo=self.wi.at(t),self.wo.at(t)
            if not all(num(x) for x in (c,wi,wo)):raise ValueError('water')
            for s in (self.wi,self.wo,self.hz):s.numeric(t-3*M,t+1)
            return dict(two_gap=wo-c,twi_gap=wi-c,return_rise=wi-self.wi.at(t-3*M),
                        supply_rise=wo-self.wo.at(t-3*M),ramp_s=(t-up)/1000)
        def label(self,t):
            # Post-event states are used only for labels and censoring.
            end=t+5*M
            for a,b,f in self.hz.cut(t,end):
                if not num(f):raise ValueError('censored')
                if f==0:end=a+1;break
            if not self.mode(t,end) or not self.curve.const(t,end,self.curve.at(t)):
                raise ValueError('changed mode')
            return int(self.hz.at(end-1)==0)
        def duty(self,a,b):
            rr=self.hz.numeric(a,b)
            if any(f<0 for _,_,f in rr):raise ValueError('bad Hz')
            minutes=sum(v-u for u,v,f in rr if f==0)/M
            stops=sum(f==0 and i>0 and rr[i-1][2]>0 for i,(u,v,f) in enumerate(rr))
            if rr[0][2]==0 and num(self.hz.at(a-1)) and self.hz.at(a-1)>0:stops+=1
            return minutes,stops
        def six(self,t,recovered=False):
            start=t-6*H
            for s in self.s[:5]:s.numeric(start,t)
            if not all(self.flags[i].const(start,t,x) for i,x in [(1,'off'),(4,'0')]):
                raise ValueError('defrost, DHW, error or gap')
            if recovered:
                df=self.flags[0].cut(start,t)
                if any(v not in ('off','on') for a,b,v in df):raise ValueError('unknown defrost')
            elif not self.flags[0].const(start,t,'off'):
                raise ValueError('defrost, DHW, error or gap')
            off,n=self.duty(start,t)
            recent,_=self.duty(t-H,t)
            c=self.curve.at(t-1)
            pulses=[]
            for a,up in self.boosts(start,t):
                if a<start+3*M:continue
                try:pulses.append((a,self.pulse(a,up)))
                except ValueError:continue
            f=self.hz.at(t-1)
            result=dict(off=off,stops=n,recent_off=recent,boosts=len(pulses),
              loaded=sum(x['two_gap']>=3.5 for a,x in pulses),
              water_gap=self.wi.at(t-1)-c,flow_gap=self.wo.at(t-1)-c,
              return_trend=self.wi.at(t-1)-self.wi.at(t-15*M),running=float(f>0),
              recent_load=sum(max(0,x['two_gap']-3)*math.exp((a-t)/(20*M)) for a,x in pulses))
            if recovered:
                result['defrost_minutes']=sum(b-a for a,b,v in df if v=='on')/M
            return result
    def score(model,x):
        val=model['bias']+sum(x[k]*v for k,v in model['coefficients'].items())
        if not math.isfinite(val):raise ValueError('bad value')
        return 1/(1+math.exp(-max(-50,min(50,val)))) if model['logit'] else val
    def predict_stop(trace,t,up,weights):
        if t<weights['cutoff']:raise ValueError('weights from future')
        x=trace.pulse(t,up)
        return dict(at=iso(t),p_stop_5m=score(weights['stop'],x),features=x,
                    oil_return='unknown',write_authorized=False)
    def enrich(base,trace,weights):
        out=dict(base,model='v10-shadow',write_authorized=False)
        if base['status']!='shadow' or base.get('heat_kwh') is None:
            out.update(pulse_status='base_excluded');return out
        t=ms(base['start'])
        if t<weights['cutoff']:raise ValueError('weights from future')
        try:x=trace.six(t,recovered=bool(weights.get('recovered')))
        except ValueError as ex:
            out.update(pulse_status='v9_only',reason_v10=str(ex));return out
        x.update(weather=base['outdoor_forecast_C'],v9=base['heat_kwh'])
        delta=max(-1.5,min(1.5,score(weights['residual'],x)))
        candidate=max(0,x['v9']+delta)
        out.update(pulse_status='shadow',features_v10=x,v9_kwh=x['v9'],experimental_kwh=candidate,
                   off_minutes=max(0,min(360,score(weights['off'],x))),
                   expected_stops=max(0,score(weights['count'],x)))
        # Energy adjustment is evaluated separately and never used by the controller.
        return out
    def idle_copy(trace,t):
        """Estimate only bounded idle restart signatures on a private copy."""
        lo=t-6*H
        rows=[list(s.cut(lo,t)) for s in trace.s]
        gaps=[]
        for i,seq in enumerate(rows):
            for j,(a,b,v) in enumerate(seq):
                if v not in (None,'unknown','unavailable'):continue
                if j==0 or j+1==len(seq) or b>t-20*M:
                    raise ValueError('edge or recent gap')
                left,right=seq[j-1][2],seq[j+1][2]
                if i<5 and not (num(left) and num(right)):raise ValueError('unbounded')
                if i in (1,2):
                    if abs(left-right)>.5:raise ValueError('water changed')
                elif left!=right or (i==0 and left!=0) or (i>=5 and
                        (v!='unavailable' or left!=['off','off','on','quiet','0'][i-5])):
                    raise ValueError('unsafe boundaries')
                gaps.append((a,b,i,j,left))
        anchors=[g for g in gaps if g[2]==0]
        if not 1<=len(anchors)<=2:raise ValueError('restart count')
        log=[]
        for a,b,_,_,_ in anchors:
            group=[g for g in gaps if abs(g[0]-a)<=10000]
            channels={g[2] for g in group}
            start=min(g[0] for g in group)
            end=max(g[1] for g in group)
            if (b-a>20000 or end-start>45000 or len(group)!=len(channels)
                    or not {0,3,4,5,6,7,8,9}<=channels or start-M<lo
                    or (log and start-log[-1]['end_ms']<2*M)):
                raise ValueError('restart signature')
            for u,v,i,j,left in group:
                if i!=7:rows[i][j]=(u,v,left)  # FLimit is never synthesized
            log.append(dict(start_ms=start,end_ms=end,fact_gap_s=(b-a)/1000,channels=sorted(channels)))
        copy=Trace(rows)
        for event in log:
            a,b=event['start_ms']-M,event['end_ms']+M
            if not (copy.hz.const(a,b,0) and copy.flags[3].const(a,b,'quiet')
                    and copy.curve.const(a,b,copy.curve.at(a))):
                raise ValueError('unstable idle')
        copy.six(t)
        return copy,log

    def training_copy(tr,lo,hi,output=False,recovered=False):
        """Isolated six-hour slice. Never look beyond the slice or bridge a missing block."""
        if hi-lo!=6*H:raise ValueError('duration')
        series=[]
        repairs=[]
        for i,s in enumerate(tr.s):
            if i in (7,8) or (output and i in (1,2,3,4)):
                series.append(s.cut(lo,hi) if not output else [])
                continue
            seq=s.cut(lo,hi)
            fixed=[]
            j=0
            total=0
            while j<len(seq):
                a,b,v=seq[j]
                if v not in (None,'unknown','unavailable'):
                    fixed.append((a,b,v))
                    j+=1
                    continue
                while j<len(seq) and seq[j][2] in (None,'unknown','unavailable'):
                    b=seq[j][1]
                    j+=1
                total+=b-a
                # Recorder timestamps include transport jitter. Allow 100 ms
                # at a 120-second boundary; the 216-second budget still holds.
                if not fixed or j==len(seq) or b-a>120100 or total>216000:
                    raise ValueError('unbounded or excessive gap')
                l,r=fixed[-1][2],seq[j][2]
                if i<5:
                    if not num(l) or not num(r):raise ValueError('non numeric')
                    if i==0 and (min(l,r)<0 or (l==0)!=(r==0) or
                                 (l>0 and (b-a>5000 or abs(l-r)>5))):
                        # Sub-second telemetry restart between two positive Hz
                        # values: same phase, bounded interpolation; count
                        # remains censored if any FACT output was repaired.
                        if not (recovered and 0<l<=120 and 0<r<=120 and
                                b-a<=1100 and abs(l-r)<=20):
                            raise ValueError('uncertain compressor phase')
                    if i and abs(l-r)>{1:.5,2:.5,3:0,4:.5}[i]:raise ValueError('jump')
                    val=(l+r)/2
                else:
                    allowed=('off','on') if recovered and i==5 else ({5:'off',6:'off',9:'0'}[i],)
                    if l!=r or l not in allowed:raise ValueError('mode')
                    val=l
                fixed.append((a,b,val))
                repairs.append((i,a,b,val))
            if i==0 and num(s.at(lo-1)):fixed.insert(0,(lo-1,lo,s.at(lo-1)))
            series.append(fixed)
        for i,a,b,v in repairs:
            if i>=5 and not any(k==0 and u-2000<=a and b<=z+2000 for k,u,z,_ in repairs):
                raise ValueError('isolated missing flag')
        derived=Trace(series)
        if not all(derived.flags[i].const(lo,hi,v) for i,v in [(1,'off'),(4,'0')]):
            raise ValueError('mode')
        if recovered:
            if any(v not in ('off','on') for a,b,v in derived.flags[0].cut(lo,hi)):
                raise ValueError('unknown defrost')
        elif not derived.flags[0].const(lo,hi,'off'):
            raise ValueError('mode')
        return derived,repairs

    def learned_preview(base,tr,w,prev):
        t=ms(base['start'])
        recovered=bool(w.get('recovered'))
        copy,gaps=training_copy(tr,t-6*H,t,recovered=recovered)
        out=enrich(base,copy,w)
        if out['pulse_status']!='shadow':raise ValueError('excluded')
        return dict(start=base['start'],quality='estimated_history' if gaps or recovered else 'observed_inputs',
                    write_authorized=False,training_allowed=False,repairs=len(gaps),
                    training_quality='recovered_history' if recovered else 'bounded_gaps',
                    missing_fact_s=sum(b-a for i,a,b,v in gaps if i==0)/1000,
                    **cycle_estimate(copy,t,out,prev))
    def cycle_estimate(tr,t,out,prev):
        # Exclude left/right censored segments from duration estimates.
        runs=[]
        for a,b,hz in tr.hz.numeric(t-6*H,t):
            if runs and runs[-1][0]==(hz>0):runs[-1][1]+=(b-a)/M
            else:runs.append([hz>0,(b-a)/M])
        on,off=([d for state,d in runs[1:-1] if state==s] for s in (True,False))
        x=out['features_v10']
        q=out['experimental_kwh']
        minutes=out['off_minutes']
        count=out['expected_stops']
        adjusted=False
        if on and off and min(on+off)>=5:
            cycles=360/(sum(on)/len(on)+sum(off)/len(off))
            count=(count+cycles)/2
            adjusted=True
        active=360-x['off']
        if active>=90 and num(prev) and prev>0 and 1<=60*prev/active<=10:
            minutes=(minutes+max(0,360-q*active/prev))/2
            adjusted=True
        return dict(heat_kwh=q,off_minutes=minutes,expected_stops=count,adjusted=adjusted)

    def preview(base,tr,w,out,prev):
        events=[]
        t=ms(base['start'])
        if out['pulse_status']=='v9_only':
            tr,events=idle_copy(tr,t)
            out=enrich(base,tr,w)
        if out['pulse_status']!='shadow':raise ValueError('excluded')
        est=cycle_estimate(tr,t,out,prev)
        return dict(start=base['start'],quality='estimated_idle' if events else 'observed_inputs',
                    write_authorized=False,training_allowed=False,gaps=events,**est)
    return SimpleNamespace(**locals())

def _h10_fit(rows,keys,y,alpha):
    """Standardised ridge or logistic regression, unpenalised intercept."""
    n=len(rows)
    means=[sum(r[k] for r in rows)/n for k in keys]
    sd=[math.sqrt(sum((r[k]-m)**2 for r in rows)/n) for k,m in zip(keys,means)]
    sd=[v if v>=1e-6 else 1. for v in sd]
    logit=y=='stop'
    data=[([1.]+[(r[k]-m)/s for k,m,s in zip(keys,means,sd)],r[y]) for r in rows]
    size=len(keys)+1
    beta=[0.]*size
    for _ in range(20):
        matrix=[[0.]*(size+1) for i in beta]
        for x,target in data:
            value=sum(b*v for b,v in zip(beta,x))
            pred=1/(1+math.exp(-max(-50,min(50,value)))) if logit else value
            weight=pred*(1-pred) if logit else 1.
            for i,row in enumerate(matrix):
                for j,u in enumerate(x):
                    row[j]+=x[i]*u*weight
                row[-1]+=x[i]*(target-pred)
        for i in range(1,size):
            matrix[i][i]+=alpha
            matrix[i][-1]-=alpha*beta[i]
        for i,row in enumerate(matrix):
            if row[i]<1e-10:raise ValueError('singular')
            matrix[i]=[x/row[i] for x in row]
            for j,line in enumerate(matrix):
                if i!=j:matrix[j]=[x-line[i]*z for x,z in zip(line,matrix[i])]
        delta=[line[-1] for line in matrix]
        beta=[a+b for a,b in zip(beta,delta)]
        if not logit or max(map(abs,delta))<1e-7:break
    else:raise ValueError('no convergence')
    if not all(map(math.isfinite,beta)):raise ValueError('invalid fit')
    coef=[v/s for v,s in zip(beta[1:],sd)]
    return dict(bias=beta[0]-sum(v*m for v,m in zip(coef,means)),
                coefficients=dict(zip(keys,coef)),logit=logit,n=n)

def _h10_read(rt,lib,p,lo,hi):
    """Bounded, non-truncated Recorder history. Millisecond precision, end exclusive."""
    root,headers=rt._indoor_event._minus_ha_probe
    body=dict(entity_id=p.IDS,start_time=lib.utc(lo/1000).isoformat(),
              end_time=lib.utc(hi/1000).isoformat(),allow_truncation=False)
    with rt.g['requests'].post(root+'/api/services/recorder/get_history?return_response',
            headers=headers,json=body,timeout=(3,12),allow_redirects=False) as res:
        res.raise_for_status()
        data=res.json()['service_response']
    if data.get('truncated'):raise ValueError('truncated')
    result=[]
    for i,k in enumerate(p.IDS):
        seq=[]
        for r in data['history'][k]:
            a,b=[round(lib.utc(r[key]).timestamp()*1000) for key in ('start','end')]
            if a==b:continue
            if not lo<=a<b<=hi:raise ValueError('bad bounds')
            val=r['state']
            if i<5:
                val=None if val in (None,'unknown','unavailable') else float(val)
                if not p.num(val):val=None
            seq.append([a,b,val])
        if len(seq)>2000:raise ValueError('oversize')
        p.Span(seq)
        result.append(seq)
    return result

def _h10_trace(rt,lib,p,lo,hi,training=False):
    data=[[] for _ in p.IDS]
    missed=0
    while lo<hi:
        end=min(lo+2*p.H,hi)
        try:
            block=_h10_read(rt,lib,p,lo,end)
        except Exception:
            if not training:raise
            missed+=1
            if missed>12:raise
        else:
            for seq,part in zip(data,block):seq.extend(part)
        lo=end
        if lo<hi:time.sleep(.25)
    return p.Trace(data),missed

def _h10_early_specs(p):
    return {'entry20':(8*p.M,30*1000), 'down35':(10*p.M,p.M)}

def _h10_early_edges(p,tr,kind,lo,hi):
    """Causal descending edges, grouped by uninterrupted positive FACT."""
    horizon,prior=_h10_early_specs(p)[kind]
    previous=None
    run=None
    for a,b,v in tr.hz.rows:
        if a>=hi:break
        old=previous
        previous=(a,b,v)
        if not p.num(v) or v<=0:
            run=None
            continue
        if not old or old[1]!=a or not p.num(old[2]) or old[2]<=0:
            run=a
            continue
        if a<lo:continue
        edge=(old[2]>20 and v==20) if kind=='entry20' else (old[2]>=35 and v<35)
        if not edge:continue
        try:
            values=tr.hz.numeric(a-prior,a)
            if not all(q>20 if kind=='entry20' else q>=35 for _,_,q in values):continue
            yield a,run
        except ValueError:continue

def _h10_early_features(p,tr,t):
    # Only observations at or before issue-origin. Include outdoor validity
    # to match the historical cohort, but do not use it as a fitted feature.
    c,wi,wo,ext=[x.at(t) for x in (tr.curve,tr.wi,tr.wo,tr.out)]
    if not all(p.num(v) for v in (c,wi,wo,ext)):raise ValueError('missing temp')
    a=t-3*p.M
    for span in (tr.hz,tr.wi,tr.wo):span.numeric(a,t+1)
    if not tr.mode(a,t+1) or not tr.curve.const(a,t+1,c):raise ValueError('changed mode')
    return dict(two_gap=wo-c,twi_gap=wi-c,return_rise=wi-tr.wi.at(a),supply_rise=wo-tr.wo.at(a))

def _h10_early_label(p,tr,t,horizon,covered):
    end=t+horizon
    for a,b,v in tr.hz.cut(t,end):
        if not p.num(v) or v<0:raise ValueError('gap')
        if v==0:end=a+1;break
    if not covered(t-3*p.M,end):raise ValueError('energy')
    if not tr.mode(t-3*p.M,end) or not tr.curve.const(t-3*p.M,end,tr.curve.at(t)):
        raise ValueError('mode')
    return int(tr.hz.at(end-1)==0)

def _h10_early_examples(p,tr,cut,covered,kind):
    horizon,_=_h10_early_specs(p)[kind]
    examples=[]
    last={}
    for t,run in _h10_early_edges(p,tr,kind,cut-216*p.H,cut):
        if t+horizon>cut or t-last.get(run,-10**15)<horizon:continue
        try:
            x=_h10_early_features(p,tr,t)
            y=_h10_early_label(p,tr,t,horizon,covered)
        except ValueError:continue
        examples.append(dict(t=t,run=run,stop=y,**x))
        last[run]=t
    return examples

def _h10_early_train(p,tr,cut,covered):
    models={}
    for kind in _h10_early_specs(p):
        rows=_h10_early_examples(p,tr,cut,covered,kind)
        positive=sum(r['stop'] for r in rows)
        if len(rows)>=40 and min(positive,len(rows)-positive)>=5:
            try:
                models[kind]=dict(_h10_fit(rows,'two_gap twi_gap return_rise supply_rise'.split(),'stop',4.),
                                  positives=positive)
            except (ValueError,ArithmeticError):continue
    return models

def _h10_full_pulse(p,tr,t,up):
    # Full low phase, including a real descent from >=35 Hz; no missing data.
    tr.pulse(t,up)
    rr=tr.hz.rows
    j=next((i for i in range(len(rr)-1,-1,-1) if rr[i][0]<=up-1<rr[i][1]),None)
    if j is None:raise ValueError('no plateau')
    while j>0 and rr[j-1][1]==rr[j][0] and p.num(rr[j-1][2]) and 0<rr[j-1][2]<35:j-=1
    a=rr[j][0]
    if j==0 or rr[j-1][1]!=a or not p.num(rr[j-1][2]) or rr[j-1][2]<35:
        raise ValueError('partial descent')
    if not tr.mode(a,t+1) or not tr.curve.const(a,t+1,tr.curve.at(t)):raise ValueError('mode')

def _h10_rhythm(p,tr,t,up):
    """Next boost timing conditional on continued same-mode compressor operation."""
    _h10_full_pulse(p,tr,t,up)
    lo=max(t-60*p.M,tr.hz.rows[0][0])
    candidates=[]
    for a,b in tr.boosts(lo,t):
        try:
            _h10_full_pulse(p,tr,a,b)
            candidates.append(a)
        except ValueError:continue
    if not candidates:return None
    prev=candidates[-1]
    if not (6*p.M<=t-prev<=60*p.M):return None
    try:
        if not all(v>0 for _,_,v in tr.hz.numeric(prev,t+1)):return None
        if not tr.mode(prev,t+1) or not tr.curve.const(prev,t+1,tr.curve.at(t)):return None
    except ValueError:return None
    return dict(at=t/1000,previous_at=prev/1000,interval_min=round((t-prev)/p.M,3),
                next_if_continuing=(t+t-prev)/1000,conditional=True)

def _h10_train(lib,p,history,tr,cut,augmented=False,recovered=False):
    """Replay only settled labels. Use an extra two-hour washout after excluded hours."""
    H=p.H
    clean={round(t.timestamp()*1000):r for t,r in history.items()
           if r['electric']>0 and 0<=r['airwell']<.04 and round(t.timestamp()*1000)+H<=cut}
    def covered(a,b):
        return all(t in clean for t in range(a//H*H-2*H,b,H))
    if recovered and not augmented:raise ValueError('recovered requires estimated fit')
    if augmented:
        weights=dict(cutoff=cut,repairs={},origins=[],partial=0)
        if recovered:weights.update(recovered=True,write_authorized=False,counter_origins=[],defrost_origins=[],recovered_membership={},recovered_count_origins=[],recovered_energy_origins=[])
    else:
        rows=[]
        for t,up in tr.boosts(cut-9*24*H,cut):
            if t+5*p.M>cut or not covered(t-3*p.M,t+5*p.M):continue
            try:rows.append(dict(stop=tr.label(t),**tr.pulse(t,up)))
            except ValueError:continue
        if len(rows)<40 or len({r['stop'] for r in rows})<2:raise ValueError('few_pulses')
        weights=dict(cutoff=cut,stop=_h10_fit(rows,'two_gap twi_gap return_rise supply_rise'.split(),'stop',4.),
                     early=_h10_early_train(p,tr,cut,covered))
    samples=[]
    baseline=None
    for t in range(cut-9*24*H+6*H,cut-5*H,H):
        if not covered(t-6*H,t+6*H):continue
        try:
            inp=target=tr
            if augmented:
                inp,gi=p.training_copy(tr,t-6*H,t,recovered=recovered)
                target,go=p.training_copy(tr,t,t+6*H,True,recovered=recovered)
            x=inp.six(t,recovered=recovered)
            off,count=target.duty(t,t+6*H)
            if not all(target.flags[i].const(t,t+6*H,s) for i,s in [(1,'off'),(4,'0')]):continue
            if not recovered and not target.flags[0].const(t,t+6*H,'off'):continue
            when=lib.utc(t/1000)
            if baseline is None or t-refit>=24*H:
                baseline=_h9_train(lib,history,when)
                refit=t
            last=[sum((b-a)*v for a,b,v in s.numeric(t-5*p.M,t))/(5*p.M)
                  for s in (inp.wi,inp.curve,inp.hz)]
            # Historical table versions in this campaign. Skip transition hour.
            if lib.utc('2026-12-25T15:00:00Z')<=when<lib.utc('2026-12-25T17:00:00Z'):continue
            table=lib.OLD if when<lib.utc('2026-12-25T15:00:00Z') else lib.CURRENT
            pred=lib.predict(when,[clean[u] for u in range(t-6*H,t,H)],last,baseline,table=table)
            if pred['status']=='shadow':
                q=pred['heat_kwh']
            elif augmented and pred['status']=='out_of_domain':
                q=pred['raw_kwh']
                weights.setdefault('domain_origins',[]).append(t)
            else:continue
            if augmented:
                for i,a,b,v in gi+go:weights['repairs'][str(i)+':'+str(a)]=[b,v]
                missing=sum(b-a for i,a,b,v in go if i==0)/p.M
                counter=recovered and any(clean[u].get('counter_repair') for u in range(t-6*H,t+6*H,H))
                if counter:
                    weights['counter_origins'].append(t)
                    for u in range(t-6*H,t+6*H,H):
                        if clean[u].get('counter_repair'):weights['recovered_membership'].setdefault(str(u),[]).append(t)
                    if pred['status']=='shadow':weights['recovered_energy_origins'].append(t)
                    if not missing:weights['recovered_count_origins'].append(t)
                if recovered and (x['defrost_minutes']>0 or
                        not target.flags[0].const(t,t+6*H,'off')):weights['defrost_origins'].append(t)
                if gi or go or counter:weights['partial']+=1
                lower=off-sum(b-a for i,a,b,v in go if i==0 and v==0)/p.M
                off=lower+missing/2
                if missing:count=None
                weights['origins'].append([t,len(gi),len(go),lower,lower+missing])
            samples.append(dict(x,in_domain=pred['status']=='shadow',weather=pred['outdoor_forecast_C'],v9=q,
                residual=sum(clean[u]['heat'] for u in range(t,t+6*H,H))-q,
                actual_off=off,actual_count=count))
        except (ValueError,KeyError,ArithmeticError):continue
    keys='off stops recent_off boosts loaded water_gap flow_gap return_trend running recent_load weather v9'.split()
    if recovered:keys.insert(-1,'defrost_minutes')
    counts=[r for r in samples if r['actual_count'] is not None]
    energy_rows=[r for r in samples if r['in_domain']]
    if len(energy_rows)>=12 and len(counts)>=12:
        weights.update(residual=_h10_fit(energy_rows,keys[:-1],'residual',100.),
                       off=_h10_fit(samples,keys,'actual_off',25.),
                       count=_h10_fit(counts,keys,'actual_count',25.))
    weights['windows']=len(samples)
    return weights

class _H10Shadow:
    def __init__(self,rt):
        self.rt=rt
        self.weights=None
        self.last=0
        self.summary={}
        self.next_fit=0
        self.next_forecast=0
        self.early_last={}
        self.early_pending={}
        self.publish(fit='waiting_v9',mode='decision_support',write_authorized=False)

    def publish(self,**kw):
        self.summary.update(kw)
        snap={'v10_'+k:v for k,v in self.summary.items()}
        if getattr(self.rt,'_h10_snapshot',None)!=snap:
            self.rt._h10_snapshot=snap
            try:self.rt.g['logging'].info('ADAPTIVE_V10 %s',json.dumps(snap,allow_nan=False))
            except Exception:pass

    def record(self,items):
        if not hasattr(self.rt,'resume_path'):return
        try:
            _h9_ledger(self.rt,items)
            self.publish(archive='ready')
        except Exception as exc:
            self.publish(archive='error_'+type(exc).__name__)
            raise

    def lookup(self,kind,t):
        return _h9_ledger(self.rt,lookup=(kind,t)) if hasattr(self.rt,'resume_path') else None

    def mod_report(self,**kw):
        self.publish(modulation=dict(self.summary.get('modulation',{}),**kw))

    def modulation(self,lib,p,tr,w,lo,hi):
        # Samples append to the shared archive. No setting writes. LEW and
        # counter eligibility are verified at the later daily historical refit.
        if not w.get('early'):return
        for kind,(horizon,prior) in _h10_early_specs(p).items():
            model=w['early'].get(kind)
            if not model:continue
            last=self.early_last.get(kind,-10**15)
            for t,run in _h10_early_edges(p,tr,kind,lo+3*p.M,hi):
                if t<=last or t<w['cutoff']:continue
                if t-last<horizon:
                    try:
                        if all(v>0 for _,_,v in tr.hz.numeric(last,t+1)):continue
                    except ValueError:pass
                try:
                    x=_h10_early_features(p,tr,t)
                    prob=p.score(model,x)
                except ValueError:continue
                key='early_'+kind
                old=self.lookup(key,t)
                if old is not None:
                    event=old
                else:
                    issued=time.time()
                    try:delayed=issued>=t/1000+65 or any(v==0 for _,_,v in tr.hz.numeric(t,hi))
                    except ValueError:delayed=True
                    event=dict(at=t/1000,issued=int(issued),risk=round(prob,4),
                               horizon_min=horizon//p.M,delayed=delayed,
                               qualification='pending_hour_validation',cutoff=w['cutoff'],
                               write_authorized=False,features=x)
                    self.record([(key,t,event)])
                self.early_pending[(kind,t)]=event
                self.early_last[kind]=last=t
                self.mod_report(**{kind:{k:v for k,v in event.items() if k!='features'}})
            # Archive observed outcomes separately; daily refit uses only clean
            # labels rebuilt from history. Never use these provisional labels
            # directly as training pairs.
        for (kind,t),event in list(self.early_pending.items()):
            horizon,_=_h10_early_specs(p)[kind]
            if t+horizon>hi:continue
            key='early_outcome_'+kind
            old=self.lookup(key,t)
            if old is None:
                try:
                    y=_h10_early_label(p,tr,t,horizon,lambda a,b:True)
                    result=dict(at=t/1000,stop=y,qualification='pending_hour_validation')
                except ValueError:
                    result=dict(at=t/1000,stop=None,qualification='censored')
                self.record([(key,t,result)])
            del self.early_pending[(kind,t)]

    def step(self,lib,p):
        rt=self.rt
        pilot=rt._h9_pilot
        shared=getattr(pilot,'_h10_history',None)
        if not shared:return
        epoch,history=shared
        est=getattr(pilot,'_h10_estimated_history',None)
        aug_history=history
        if est and est[0]>=epoch:
            aug_history=est[1]
        signature=tuple(sorted(int(t.timestamp()) for t,r in aug_history.items() if r.get('counter_repair')))
        changed=signature!=getattr(self,'recovered_signature',())
        now=time.time()
        if (now>=self.next_fit or changed) and (not self.weights or changed or epoch*1000-self.weights['cutoff']>=24*p.H):
            self.next_fit=now+3600
            self.recovered_signature=signature
            self.publish(fit='training')
            try:
                cut=epoch*1000
                trace,missing=_h10_trace(rt,lib,p,cut-9*24*p.H,cut,True)
                try:
                    hourly_duty=_h9_hourly_duty_train(lib,p,history,trace,cut)
                    self.record([('hourly_duty_weights',epoch,hourly_duty)])
                    pilot._hourly_duty_weights=hourly_duty
                    self.publish(hourly_duty_fit='ready',hourly_duty_duration_n=hourly_duty['duration_n'],
                                 hourly_duty_count_n=hourly_duty['count_n'])
                except (ValueError,KeyError,ArithmeticError):
                    self.publish(hourly_duty_fit='insufficient')
                w=_h10_train(lib,p,history,trace,cut)
                try:
                    aug=_h10_train(lib,p,aug_history,trace,cut,augmented=True,recovered=True)
                    if 'off' not in aug:raise ValueError('short training history')
                    self.record([('v10_gap_weights',epoch,aug)])
                    proof=dict(cutoff=aug['cutoff'],origins=aug['origins'],counter_origins=aug['counter_origins'],defrost_origins=aug['defrost_origins'],membership=aug['recovered_membership'],count_origins=aug['recovered_count_origins'],energy_origins=aug['recovered_energy_origins'],omitted_hours=[u*1000 for u in signature if str(u*1000) not in aug['recovered_membership']])
                    self.record([('v10_recovered_training_audit',epoch,proof)])
                    self.rt.g['logging'].info('ADAPTIVE_RC9_V10_TRAINING %s',json.dumps({k:v for k,v in proof.items() if k!='origins'},sort_keys=True))
                    w['augmented']={k:aug[k] for k in ('cutoff','off','count','residual','windows','recovered')}
                    self.publish(gap_fit='ready',gap_windows=aug['windows'],gap_partial=aug['partial'],gap_last=aug['origins'][-1][0]//1000,
                                 gap_counts=aug['count']['n'],gap_repairs=len(aug['repairs']),
                                 gap_counter_windows=len(aug['counter_origins']),gap_defrost_windows=len(aug['defrost_origins']))
                    self.recovered_signature=signature
                except Exception as exc:
                    self.publish(gap_fit='excluded_'+type(exc).__name__)
                self.record([('v10_weights',epoch,w),
                             ('v10_trace',epoch,dict(ids=p.IDS,series=[s.rows for s in trace.s],skipped=missing))])
                self.weights=w
                self.publish(fit='ready' if 'off' in w else 'pulse_only',cutoff=epoch,
                             pulses=w['stop']['n'],windows=w['windows'],skipped_blocks=missing)
                self.mod_report(fit='ready' if len(w['early'])==2 else 'partial',
                             samples={k:v['n'] for k,v in w['early'].items()},
                             positives={k:v['positives'] for k,v in w['early'].items()})
            except Exception as exc:
                self.publish(fit='fit_error_'+type(exc).__name__)
        w=self.weights
        now=int(time.time())
        if not w or not 0<=now*1000-w['cutoff']<48*p.H:
            self.publish(status='no_recent_fit',forecast=None)
            return
        hour=now//3600*3600
        f=pilot.forecast
        if self.summary.get('preview_hour')!=hour:
            self.publish(preview_hour=hour,preview=None)
        if (f and f['start']==hour and f['status']=='estimated_counter_history'
                and pilot.fit_state=='estimated_counter_history'):
            preview=self.summary.get('preview') or {}
            aug=w.get('augmented') or {}
            if not aug.get('recovered'):
                self.publish(status='base_estimated_counter_history',forecast=None,preview=None)
            elif ((preview.get('base_issued')!=f.get('issued') or preview.get('quality')=='excluded')
                    and now>=self.next_forecast):
                self.next_forecast=now+300
                try:
                    tr,_=_h10_trace(rt,lib,p,hour*1000-6*p.H-p.M,hour*1000)
                    base=dict(status='shadow',start=lib.utc(hour).isoformat(),heat_kwh=f['q'],
                              outdoor_forecast_C=f['mean_out'])
                    preview=p.learned_preview(base,tr,aug,f.get('prev_heat'))
                except Exception as exc:
                    preview=dict(quality='excluded',reason=str(exc)[:100],write_authorized=False)
                preview.update(origin=hour,base_issued=f.get('issued'),issued=int(time.time()))
                estimated=_h11_estimated(f,preview)
                if estimated:
                    previous=self.lookup('v11_estimated_forecast',hour)
                    if previous is None or previous.get('issued')!=estimated['issued']:
                        self.record([('v11_estimated_forecast',hour,estimated)])
                self.publish(status='base_estimated_counter_history',forecast=None,preview=preview)
            else:
                self.publish(status='base_estimated_counter_history',forecast=None)
        elif not f or f['start']!=hour or f['status']!='shadow' or pilot.fit_state!='shadow':
            self.publish(status='base_'+pilot.fit_state,forecast=None,preview=None)
        elif 'off' not in w:
            self.publish(status='few_windows',forecast=None,preview=None)
        elif ((self.summary.get('forecast') or {}).get('base_issued')!=f.get('issued')
              and now>=self.next_forecast):
            self.next_forecast=now+300
            try:
                tr,_=_h10_trace(rt,lib,p,hour*1000-6*p.H-p.M,hour*1000)
                base=dict(status='shadow',start=lib.utc(hour).isoformat(),heat_kwh=f['q'],
                          outdoor_forecast_C=f['mean_out'])
                out=p.enrich(base,tr,w)
                forecast=None
                if out['pulse_status']=='shadow':
                    forecast=dict(start=hour,issued=int(time.time()),base_issued=f.get('issued'),**{k:round(out[k],4) for k in
                                  ('off_minutes','expected_stops','experimental_kwh','v9_kwh')})
                    if hasattr(rt,'resume_path'):
                        joined=_h9_join(f,forecast)
                        if not joined or joined['source']!='v9+v10':raise ValueError('inconsistent forecast')
                        canonical=_h11_forecast(f,forecast)
                        if not canonical or canonical['status']!='complete':raise ValueError('invalid unified forecast')
                        self.record([('joined',hour,joined),('v10_features',hour,out['features_v10']),
                                     ('v11_forecast',hour,canonical)])
                try:
                    if 'augmented' in w:
                        preview=p.learned_preview(base,tr,w['augmented'],f.get('prev_heat'))
                    else:
                        preview=p.preview(base,tr,w,out,f.get('prev_heat'))
                except Exception as exc:
                    preview=dict(quality='excluded',reason=str(exc)[:100],write_authorized=False)
                preview.update(origin=hour,base_issued=f.get('issued'),issued=int(time.time()))
                estimated=_h11_estimated(f,preview)
                if estimated:
                    # Immutable first preview outcome is scored separately from
                    # strict forecasts. Retain each distinct base revision.
                    previous=self.lookup('v11_estimated_forecast',hour)
                    if previous is None or previous.get('issued')!=estimated['issued']:
                        self.record([('v11_estimated_forecast',hour,estimated)])
                detail=out.get('reason_v10')
                if not forecast and not estimated and _h11_hourly(f):
                    detail='hourly_forecast_available_minute_detail_incomplete'
                if estimated:detail='bounded_gaps_estimated_forecast_no_write'
                elif preview['quality']=='estimated_idle':
                    detail='short_idle_gaps_estimated_preview_only'
                self.publish(status=out['pulse_status'],forecast=forecast,detail=detail,preview=preview)
            except Exception as exc:self.publish(status='history_'+type(exc).__name__,forecast=None,preview=None)
        # Allow Recorder to settle. Report issue time so late observations are identifiable.
        # Leave headroom for clock skew between Recorder and the controller.
        hi=(int(time.time())-30)*1000
        lo=hi-15*p.M
        tr=_h10_trace(rt,lib,p,lo,hi)[0]
        try:tr.hz.numeric(hi-p.M,hi)
        except ValueError:
            self.publish(detector='incomplete_last_minute')
            return
        self.modulation(lib,p,tr,w,lo,hi)
        for t,up in tr.boosts(lo,hi):
            if t<=self.last or t<max(w['cutoff'],lo+3*p.M):continue
            try:event=p.predict_stop(tr,t,up,w)
            except ValueError:continue
            issued=time.time()
            pulse=dict(at=t/1000,issued=int(issued),p_stop_5m=round(event['p_stop_5m'],4),
                       delayed=issued>=t/1000+65 or any(v==0 for a,b,v in tr.hz.cut(t,hi)))
            self.record([('pulse',t,dict(pulse,features=event['features'],cutoff=w['cutoff']))])
            self.last=t
            self.publish(pulse=pulse)
            if w.get('early'):
                rhythm=self.lookup('modulation_rhythm',t)
                if rhythm is None:
                    try:
                        rhythm=_h10_rhythm(p,tr,t,up)
                        if rhythm is None and t-lo<60*p.M:
                            long,_=_h10_trace(rt,lib,p,t-63*p.M,t+1)
                            rhythm=_h10_rhythm(p,long,t,up)
                    except (ValueError,KeyError):rhythm=None
                    except Exception as exc:
                        self.mod_report(rhythm_status='read_error_'+type(exc).__name__)
                        rhythm=None
                    if rhythm is not None:
                        rhythm.update(issued=int(issued),delayed=pulse['delayed'],
                                      qualification='pending_hour_validation',write_authorized=False)
                        self.record([('modulation_rhythm',t,rhythm)])
                self.mod_report(rhythm=rhythm,rhythm_status='conditional' if rhythm else 'unavailable')
        rhythm=(self.summary.get('modulation') or {}).get('rhythm')
        if rhythm:
            origin=round(rhythm['at']*1000)
            try:
                continuing=(hi/1000<=rhythm['next_if_continuing'] and
                            all(v>0 for _,_,v in tr.hz.numeric(origin,hi)) and
                            tr.mode(origin,hi) and tr.curve.const(origin,hi,tr.curve.at(origin)))
            except ValueError:continuing=False
            if not continuing:self.mod_report(rhythm_status='expired')
        self.publish(detector='ready')

    def run(self):
        while True:
            try:
                lib=_h9_library(self.rt.g['config']['HOMEASSISTANT']['insidesensor'])
                self.step(lib,_h10_lib())
                time.sleep(30 if self.weights else 10)
            except Exception as exc:
                self.publish(detector='read_error_'+type(exc).__name__)
                time.sleep(120)

def _h10_start(rt):
    if getattr(rt,'_h10_started',False):return
    rt._h10_started=True
    try:
        job=_H10Shadow(rt)
        threading.Thread(target=job.run,name='Adaptive-shadow-v10',daemon=True).start()
    except Exception:
        rt._h10_snapshot=dict(v10_fit='startup_error')
