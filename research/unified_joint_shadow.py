"""Unified Joint Shadow v0.1: compose existing advisor outcomes without a writer.

The upstream native replay must be the verified result of
provenance_export.consume_views, external_analysis the actual HA Unified Analysis
report, maintenance the read-only authenticated Maintenance report. No I/O
except CLI reading local JSON. No runtime, actuator, config or ownership change.
"""
import argparse
from collections.abc import Mapping
import json
from math import isfinite
try:
    from .modulation_assist_shadow import analyze as modulation
except ImportError:
    from modulation_assist_shadow import analyze as modulation

VERSION="0.2"
FAST=65
SLOW=600
DEFROST_SETTLE=900

def mapping(x):
    return x if isinstance(x,Mapping) else {}

def num(x):
    return type(x) in (int,float) and isfinite(x)

def age(now,when,limit):
    return num(now) and num(when) and 0<=now-when<=limit

def near(a,b,tol):
    return num(a) and num(b) and abs(a-b)<=tol

def passive(x):
    return isinstance(x,Mapping) and x.get("diagnostic_only") is True and x.get("write_authorized") is False and x.get("intervention_authorized") is False

def status(x,default="unavailable"):
    x=mapping(x)
    return dict(status=x.get("status",default),reason=x.get("reason","not_reported"))

def relay(x):
    if type(x) is bool: return x
    if type(x) is int and x in (0,1):return bool(x)
    if x in ("0","1"):return x=="1"
    return None

def result(now):
    return dict(version=VERSION,diagnostic_only=True,write_authorized=False,
        intervention_authorized=False,as_of=now,status="hold",reason="input_unconfirmed",
        selected_review=None,advisors={},blockers=[],conflicts=[],
        native_protection_policy="do_not_suppress_unclassified_native_cycles")

def evaluate(replay, external, maintenance, now, fast_packet=None):
    """Single arbitration report. Existing coordinator retains precedence.

    A HOLD from the active native coordinator is not a request to change
    any live settings. A review is an auditable diagnostic recommendation,
    not a command, authorization or new guard policy.
    """
    out=result(now)
    def block(reason):
        if reason not in out["blockers"]:out["blockers"].append(reason)
    def finish():
        if out["blockers"]:out.update(status="hold",reason=out["blockers"][0],selected_review=None)
        return out
    if not num(now):
        block("clock_unconfirmed");return finish()
    try:
        # Validate archive envelope independently even if fast evidence is supplied.
        archive_modulation=modulation(replay)
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
        block("native_replay_invalid");return finish()
    nr=mapping(replay)
    archive_rows=nr.get("rows",[])
    archive_last=mapping(archive_rows[-1] if archive_rows else None)
    live=nr
    mr=archive_modulation
    # A slow MQTT archive may describe a different tick than the actual native
    # coordinator. The fast packet comes from the existing full RAM history.
    wire=mapping(maintenance).get("native_fast_packet")
    if fast_packet is None and isinstance(wire,Mapping) and wire.get("available") is True:
        try:
            try: from .unified_fast_transport import decode_transport
            except ImportError: from unified_fast_transport import decode_transport
            fast_packet=decode_transport(wire)
            # Same authenticated report, not a separately supplied timestamp.
            if not near(fast_packet.get("captured_at"),mapping(maintenance).get("at"),.001):
                raise ValueError("fast_transport_read_mismatch")
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError,ImportError):
            block("fast_transport_unconfirmed")
            fast_packet=None
    if fast_packet is not None:
        try:
            try: from .unified_fast_packet import consume_fast_packet
            except ImportError: from unified_fast_packet import consume_fast_packet
            live=consume_fast_packet(fast_packet,now)
            if live.get("session_id")!=nr.get("session_id"):raise ValueError("mixed_session")
            mr=modulation(live)
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError,ImportError):
            block("fast_native_packet_unconfirmed")
            live=nr
            mr=archive_modulation
    rows=live.get("rows",[])
    s=mapping(rows[-1] if rows else None)
    a=mapping(external); m=mapping(maintenance)
    native=mapping(m.get("adaptive")); values=mapping(m.get("values")); sections=mapping(m.get("sections"))
    audit=mapping(m.get("unified_audit")); ch=mapping(audit.get("coordination_history")); sh=mapping(audit.get("stop_history"))
    coord=mapping(ch.get("latest")); stop=mapping(sh.get("latest"))
    curve=mapping(a.get("comfort_curve_shadow")); cc=mapping(a.get("comfort_coordination"))
    thermal=mapping(a.get("thermal_demand_shadow"))
    fr=mapping(m.get("frames"))
    defrost=mapping(sections.get("defrost_trace")); heater=mapping(sections.get("heater_counter"))
    mod=mapping(mr.get("latest"))
    out["sources"]=dict(capture_id=nr.get("capture_id"),session_id=nr.get("session_id"),
        capture_at=nr.get("captured_at"),archive_last_at=archive_last.get("at"),native_sample_at=s.get("at"),
        live_source=live.get("source","mqtt_archive"),
        maintenance_at=m.get("at"),native_coordinator_at=coord.get("at"),
        external_as_of=a.get("as_of"),external_window_end=a.get("window_end"))
    # Preserve the individual evidence and make unknowns explicit.
    out["advisors"]=dict(
        power=dict(status=coord.get("power_status","unavailable"),reason=s.get("power_reason","not_reported"),
            archive_status=s.get("power_status"),live_native_reason=native.get("reason")),
        native_coordinator=status(coord),stop=status(stop),
        curve_band=dict(status=s.get("curve_status","unavailable"),reason=s.get("curve_reason","not_reported")),
        curve_comfort=status(curve),comfort_coordination=status(cc),
        modulation=dict(status=mod.get("status","unavailable"),reason=mod.get("reason","not_reported"),
            oil_return_status=mr.get("oil_return_status","unconfirmed")),
        frost=dict(status=s.get("frost_status","unavailable"),evaluated_at=s.get("frost_evaluated_at")),
        defrost=dict(status="active" if defrost.get("active") is True else "inactive" if defrost.get("active") is False else "unavailable"),
        heater=dict(status="disconnected_observe_only" if heater.get("connection")=="disconnected" else "observe_only" if heater.get("state") in (True,False) else "unavailable",
                    request=heater.get("state"),connection=heater.get("connection")),
        thermal_demand=status(thermal),
        energy=dict(status="qualified" if a.get("energy_windows")==12 else "unconfirmed",windows=a.get("energy_windows")),
        independent_supervisor=dict(status="confirmed" if a.get("supervisor_coverage_confirmed") is True else "unconfirmed",
            reason=mapping(a.get("supervisor_check")).get("reason","not_reported")),
        up_recheck=dict(status="observe_only",available=isinstance(audit.get("up_recheck"),Mapping)))
    # Ensure no mixed sources, stale ticks or unknown ownership are used.
    if not age(now,nr.get("captured_at"),1200):block("native_capture_stale")
    if not age(now,s.get("at"),FAST):block("native_sample_not_current")
    if (not age(now,m.get("at"),FAST) or m.get("report_revision")!="unified_audit_v01"
        or not passive(audit) or audit.get("available") is not True):
        block("maintenance_audit_unconfirmed")
    if audit.get("session_id")!=nr.get("session_id"):block("native_session_mismatch")
    if (ch.get("available") is not True or sh.get("available") is not True
        or not age(now,coord.get("at"),FAST) or not age(now,stop.get("at"),FAST)
        or not near(coord.get("at"),stop.get("at"),.01)):
        block("native_coordinator_stop_unconfirmed")
    if not near(coord.get("at"),s.get("at"),.05):block("native_tick_not_aligned")
    if (s.get("valid") is not True or s.get("quality")!="qualified" or s.get("issues")!=[]
        or s.get("phase")!="co_run" or s.get("a4a") is not False):
        block("native_co_quality_unconfirmed")
    if (native.get("control")!="auto" or native.get("ready") is not True
        or native.get("pending") is not False or native.get("fault") is not None
        or s.get("owner")!="auto" or native.get("mode")!=s.get("preset")
        or relay(native.get("relay")) is None or relay(native.get("relay"))!=s.get("flimit")
        or not near(native.get("curve"),s.get("target"),.11)):
        block("owner_or_current_context_unconfirmed")
    for k,tol in (("fact",2),("fset",2),("two",.2),("twi",.2)):
        if not near(values.get(k),s.get(k),tol):
            block("current_native_measurements_not_aligned");break
    if any(mapping(fr.get(k)).get("fresh") is not True or not num(mapping(fr.get(k)).get("age_s"))
           or not 0<=fr[k]["age_s"]<=60 for k in ("r141","r241")):
        block("native_frames_unconfirmed")
    # Slow-window evidence stays separate; never upgrade it from a fast snapshot.
    if (not passive(a) or not age(now,a.get("as_of"),SLOW)
        or not age(now,a.get("window_end"),SLOW)
        or a.get("native_verified") is not True or a.get("collector_verified") is not True
        or a.get("native_capture_id")!=nr.get("capture_id") or a.get("native_session")!=nr.get("session_id")):
        block("external_capture_or_window_unconfirmed")
    if (archive_last.get("valid") is not True or not num(archive_last.get("at"))
        or not num(a.get("window_end")) or not 0 <= archive_last["at"]-a["window_end"] <= SLOW
        or any(archive_last.get(k)!=s.get(k) for k in ("owner","preset","flimit"))
        or not near(archive_last.get("target"),s.get("target"),.11)):
        block("slow_window_current_context_unconfirmed")
    if a.get("supervisor_coverage_confirmed") is not True:block("independent_supervisor_evidence_missing")
    if a.get("energy_windows")!=12:block("energy_windows_incomplete")
    if a.get("active_co_windows")!=12 or a.get("native_target_windows")!=12:block("co_target_windows_incomplete")
    if a.get("strict_room_windows")!=12:block("room_comfort_unconfirmed")
    if a.get("gains_screened") is not True:block("unmeasured_gains_unconfirmed")
    if not passive(curve) or not passive(cc) or not passive(thermal):block("external_advisor_contract_unconfirmed")
    # Physical protection and unknown native behavior cannot become proposals.
    if values.get("defrost") is not False or defrost.get("active") is not False:
        block("defrost_active_or_unknown")
    else:
        recent=defrost.get("latest")
        complete=[x.get("end") for x in recent if isinstance(x,Mapping) and x.get("reason")=="complete" and num(x.get("end"))] if isinstance(recent,list) else []
        if not complete or not 0<=now-max(complete):block("defrost_recovery_unknown")
        elif now-max(complete)<DEFROST_SETTLE:block("post_defrost_settling")
    if heater.get("state") is not False or s.get("a4a") is not False:block("auxiliary_heat_or_unknown")
    if s.get("frost_status")!="eligible_no_flag" or not age(now,s.get("frost_evaluated_at"),SLOW):
        block("frost_evidence_missing_or_flagged")
    # Diagnostics may still show conflicts even while evidence blocks reviews.
    power_review=(coord.get("status")=="review_only" and coord.get("priority") in ("power","power_stop")
        and coord.get("power_status")=="review_only" and s.get("power_status")=="review_only")
    curve_review=cc.get("status")=="review_only" and cc.get("reason")=="strict_comfort_candidate_for_review"
    if power_review and curve_review:out["conflicts"].append("power_vs_comfort_curve")
    if curve_review and stop.get("status") in ("watch","review_only"):out["conflicts"].append("curve_vs_stop")
    if (power_review or curve_review) and (stop.get("frequency_variable") is True
        or stop.get("frequency_ramp_down") is True
        or mod.get("reason") in ("native_downramp_hold","stable_low_native_hold","recurrent_native_pattern_unclassified_at_minimum")):
        out["conflicts"].append("review_vs_native_modulation_or_protection")
    if power_review and s.get("preset")=="quiet" and s.get("flimit") is True:
        out["conflicts"].append("power_reduction_at_minimum")
    if out["conflicts"]:block("advisor_conflict")
    if stop.get("status") not in ("hold","watch","review_only") or coord.get("status") not in ("hold","watch","review_only"):
        block("native_advisor_status_unconfirmed")
    if out["blockers"]:return finish()
    # No new candidate class is invented. A single existing qualified review
    # can be selected for discussion; others are context-only and never write.
    if power_review:
        if mod.get("existing_power_review") is not True:
            block("modulation_review_not_aligned");return finish()
        out.update(status="review_only",reason="existing_power_review_jointly_correlated",selected_review="power")
        return out
    if curve_review:
        base=s.get("target"); candidate=cc.get("candidate_curve_c")
        if (curve.get("available") is not True or mapping(curve.get("strict")).get("status")!="review_only"
            or not near(candidate,base+1 if num(base) else None,.001)
            or not near(curve.get("native_curve_c"),base,.11)
            or stop.get("status")!="hold" or stop.get("reason")!="stop_not_in_horizon"
            or coord.get("reason") not in ("comfort_floor","no_joint_review_candidate")
            or mod.get("reason") not in ("minimum_available_envelope","no_qualified_existing_power_review")):
            block("strict_curve_review_not_aligned");return finish()
        out.update(status="review_only",reason="existing_strict_comfort_review_jointly_correlated",selected_review="curve_comfort")
        return out
    if stop.get("status") in ("watch","review_only") or coord.get("status")=="watch":
        out.update(status="watch",reason="existing_native_advisory_only")
    else:out.update(reason="no_existing_joint_review")
    return out

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("verified_replay");p.add_argument("external_analysis");p.add_argument("maintenance");p.add_argument("--now",type=float,required=True)
    p.add_argument("--fast-packet",help="verified same-read native fast packet")
    args=p.parse_args()
    def read(path):
        with open(path,encoding="utf-8") as f:return json.load(f)
    print(json.dumps(evaluate(read(args.verified_replay),read(args.external_analysis),read(args.maintenance),args.now,read(args.fast_packet) if args.fast_packet else None),allow_nan=False,indent=2))
if __name__=="__main__":main()
