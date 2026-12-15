"""Recorder-only native modulation feedback trace (v0.1).

Source is event history, NOT cryptographically verified native provenance.
No actuation, inferred protection status, savings claims, or causal attribution.
"""
import argparse
from bisect import bisect_right
from datetime import datetime
import json
from math import isfinite

FSET="sensor.haierpi_compressor_fset"
FACT="sensor.haierpi_compressor_fact"
TWO="sensor.haier_history_two"
TWI="sensor.haier_history_twi"
TAO="sensor.haier_history_tao"
CURVE="sensor.haierpi_heating_curve_value"
PRESET="select.haierpi_preset"
MODE="select.haierpi_preset_mode"
FLIMIT="binary_sensor.haierpi_flimiton"
GATES={
    "binary_sensor.haierpi_defrost":"off",
    "binary_sensor.haierpi_ch_heating_active":"on",
    "binary_sensor.haierpi_dhw_heating_active":"off",
    "binary_sensor.haierpi_heater":"off",
    "binary_sensor.haierpi_connected":"on",
    "binary_sensor.haierpi_r141_telemetry_fresh":"on",
    "binary_sensor.haierpi_r241_telemetry_fresh":"on",
    "sensor.haierpi_active_error":"0",
}
REQUIRED=(FSET,FACT,TWO,TWI,TAO,CURVE,PRESET,MODE,FLIMIT,*GATES)
LOW=25
HIGH=35
MAX_FLANK_S=600
MIN_LOW_S=60
EPS=.001

def stamp(s):
    d=datetime.fromisoformat(s)
    if d.tzinfo is None:
        raise ValueError("timezone missing")
    return d.timestamp()

def number(s):
    try:
        v=float(s)
        return v if isfinite(v) else None
    except (ValueError,TypeError):
        return None

class Trace:
    def __init__(self, rs):
        self.rows=[]
        for r in rs:
            a,b=stamp(r["start"]),stamp(r["end"])
            v=r["state"]
            if not isinstance(v,str) or b<=a:
                raise ValueError("invalid state segment")
            if self.rows:
                prev=self.rows[-1]
                if abs(a-prev[1])>EPS:
                    raise ValueError("gap/overlap: do not interpolate or repair")
                a=prev[1]
                if v==prev[2]:
                    self.rows[-1]=(prev[0],b,v)
                    continue
            self.rows.append((a,b,v))
        if not self.rows:
            raise ValueError("empty trace")
        self.starts=[r[0] for r in self.rows]
    def at(self,t):
        i=bisect_right(self.starts,t)-1
        if i<0 or t>=self.rows[i][1]:
            return None
        return self.rows[i][2]
    def interval(self,a,b):
        if a<self.rows[0][0]-EPS or b>self.rows[-1][1]+EPS or b<=a:
            return []
        i=max(0,bisect_right(self.starts,a)-1)
        vals=[]
        while i<len(self.rows) and self.rows[i][0]<b:
            x,y,v=self.rows[i]
            if y>a: vals.append((max(a,x),min(b,y),v))
            i+=1
        return vals
    def fixed(self,a,b):
        v={r[2] for r in self.interval(a,b)}
        return next(iter(v)) if len(v)==1 else None
    def state_bracket(self,t):
        i=bisect_right(self.starts,t)-1
        if i<0 or t>=self.rows[i][1]:
            return None
        a,b,v=self.rows[i]
        # Prior value is last recorded state, not necessarily fresh sample;
        # next is future context for offline review, never a predictor input.
        return dict(previous=number(v),previous_change_age_s=round(t-a,3),
            next=number(self.rows[i+1][2]) if i+1<len(self.rows) else None,
            next_change_s=round(b-t,3) if i+1<len(self.rows) else None,
            previous_change_observed=(i>0))

def from_blocks(blocks):
    merged={k:[] for k in REQUIRED}
    for block in blocks:
        histories=block["histories"]
        source={}
        for h in histories:
            for k,rs in h.items():
                if k in source: raise ValueError("duplicate trace in block")
                source[k]=rs
        for k in REQUIRED:
            if k not in source: raise ValueError("missing "+k)
            merged[k].extend(source[k])
    traces={k:Trace(rs) for k,rs in merged.items()}
    ends={(t.rows[0][0],t.rows[-1][1]) for t in traces.values()}
    if len(ends)!=1: raise ValueError("unequal capture bounds")
    return traces

def flank(rows,i,step,reference):
    while 0<=i<len(rows):
        a,b,v=rows[i]
        hz=number(v)
        if hz is None or hz<=LOW: return None
        # nearest observed instant at this interval's edge
        delta=reference-b if step<0 else a-reference
        if delta>MAX_FLANK_S: return None
        if hz>=HIGH: return i
        i+=step
    return None

def fixed_context(traces,a,b):
    if any(traces[k].fixed(a,b)!=v for k,v in GATES.items()):
        return None
    ctx={k:traces[k].fixed(a,b) for k in (PRESET,MODE,FLIMIT,CURVE)}
    curve=number(ctx[CURVE])
    if (curve is None or not 6<=curve<=65 or ctx[PRESET] not in ("quiet","eco","turbo")
            or ctx[FLIMIT] not in ("on","off") or ctx[MODE] is None
            or not ctx[MODE] or ctx[MODE] in ("unknown","unavailable")):
        return None
    return dict(target_c=curve,preset=ctx[PRESET],flimit=ctx[FLIMIT],preset_mode=ctx[MODE])


def actual_running(traces,a,b):
    facts=[number(v) for _,_,v in traces[FACT].interval(a,b)]
    return bool(facts and all(v is not None and 0<v<=180 for v in facts))


def plateau_observations(traces):
    """Report observed exact 20/40 states separately, no mode inference."""
    f=traces[FSET].rows
    out=[]
    for i,(a,b,v) in enumerate(f):
        hz=number(v)
        if hz not in (20,40):
            continue
        ctx=fixed_context(traces,a,b)
        if ctx is None or not actual_running(traces,a,b):
            continue
        out.append(dict(hz=hz,start_at=a,end_at=b,observed_s=round(b-a,3),
            boundary_censored=i==0 or i==len(f)-1,**ctx))
    return out


def analyze(blocks):
    traces=from_blocks(blocks)
    f=traces[FSET].rows
    episodes=[]
    ascents=[]
    rejected={}
    i=0
    while i<len(f):
        hz=number(f[i][2])
        if hz is None or not 0<hz<=LOW:
            i+=1; continue
        lo=i
        while i+1<len(f):
            v=number(f[i+1][2])
            if v is None or not 0<v<=LOW: break
            i+=1
        hi=i
        a,b=f[lo][0],f[hi][1]
        left=flank(f,lo-1,-1,a)
        right=flank(f,hi+1,1,b)
        if b-a<MIN_LOW_S or left is None or right is None:
            reason="short_or_censored"
            rejected[reason]=rejected.get(reason,0)+1
            i+=1; continue
        # Check entire wave, including the complete high-band segments.
        first=f[left][0]
        last=f[right][1]
        while left-1>=0 and number(f[left-1][2]) is not None and number(f[left-1][2])>=HIGH:
            left-=1; first=f[left][0]
        right_first=f[right][0]
        while right+1<len(f) and number(f[right+1][2]) is not None and number(f[right+1][2])>=HIGH:
            right+=1; last=f[right][1]
        # Separate local ascent review: unchanged context from onset of low
        # through crossing >=35, even when a prior/next high plateau changes context.
        # This is NOT a complete wave under a stable context.
        lc=fixed_context(traces,a,right_first+EPS)
        if lc is not None and actual_running(traces,a,right_first+EPS):
            t2=traces[TWO].state_bracket(b)
            ti=traces[TWI].state_bracket(b)
            ao=number(traces[TAO].at(b))
            if t2 and ti and t2["previous"] is not None and ti["previous"] is not None and ao is not None:
                ascents.append(dict(low_start=a,low_exit=b,high_return=right_first,
                    low_observed_s=round(b-a,3),rise_25_to_35_s=round(right_first-b,3),
                    two_state=t2,twi_state=ti,tao_state_c=ao,
                    two_margin_state_k=round(t2["previous"]-lc["target_c"],3),
                    delta_state_k=round(t2["previous"]-ti["previous"],3),
                    timing_marker="FSET_exit_low_band_not_proven_trigger",
                    **lc))
        if any(traces[k].fixed(first,last)!=v for k,v in GATES.items()):
            reason="gate_changed_or_invalid"
            rejected[reason]=rejected.get(reason,0)+1
            i+=1;continue
        ctx=fixed_context(traces,first,last)
        if ctx is None:
            reason="context_changed_or_invalid"
            rejected[reason]=rejected.get(reason,0)+1
            i+=1;continue
        if not actual_running(traces,first,last):
            reason="actual_frequency_missing_or_stop"
            rejected[reason]=rejected.get(reason,0)+1
            i+=1;continue
        curve=ctx["target_c"]
        low_hz=[number(v) for _,_,v in f[lo:hi+1]]
        bottom=min(low_hz)
        # Last exit from the observed minimum in this bout (not the proven trigger).
        bottom_exit=max(y for x,y,v in f[lo:hi+1] if number(v)==bottom)
        # right high rise event, and plateau duration at high band.
        two=traces[TWO].state_bracket(bottom_exit)
        twi=traces[TWI].state_bracket(bottom_exit)
        tao=number(traces[TAO].at(bottom_exit))
        if (not two or not twi or two["previous"] is None or twi["previous"] is None or tao is None):
            reason="temperature_state_missing"
            rejected[reason]=rejected.get(reason,0)+1
            i+=1;continue
        episodes.append(dict(low_start=a,low_exit=b,bottom_exit=bottom_exit,
            high_return=right_first,high_end=last,low_s=round(b-a,3),bottom_hz=bottom,
            bottom_s=round(sum(y-x for x,y,v in f[lo:hi+1] if number(v)==bottom),3),
            low_exit_to_high_s=round(right_first-b,3),
            bottom_exit_to_high_s=round(right_first-bottom_exit,3),
            reinforcing_high_s=round(last-right_first,3),
            high_right_censored=(right==len(f)-1),
            high_left_censored=(left==0),
            **ctx,
            two_before=two,twi_before=twi,tao_state_c=tao,
            two_margin_state_k=round(two["previous"]-curve,3),
            delta_state_k=round(two["previous"]-twi["previous"],3),
            source="recorder_state_intervals",
            native_reason="unresolved",oil_return="unconfirmed"))
        i+=1
    # Compare consecutive accepted event intervals only if same context, and
    # no rejected/gap event lies between them: confirm all gates continuously,
    # and FSET contains exactly one qualifying low-band exit between onsets.
    for j,e in enumerate(episodes):
        e["previous_bottom_exit_period_s"]=None
        if j==0: continue
        p=episodes[j-1]
        a,b=p["bottom_exit"],e["bottom_exit"]
        ctxkeys=("target_c","preset","flimit","preset_mode")
        if any(p[k]!=e[k] for k in ctxkeys): continue
        ctx=fixed_context(traces,a,b)
        if ctx is None or not actual_running(traces,a,b) or any(ctx[k]!=e[k] for k in ctxkeys):continue
        # exactly one high return after prior onset and before current onset
        # (brief numerical dips within high band are not counted as new highs).
        # Instead require exactly one contiguous low band between the two low exits.
        between=traces[FSET].interval(p["low_exit"],e["low_exit"])
        transitions=sum(1 for x,y,v in between if number(v) is not None and number(v)<=LOW
                        and (x==between[0][0] or number(traces[FSET].at(x-.0001)) is None or number(traces[FSET].at(x-.0001))>LOW))
        if transitions==1:e["previous_bottom_exit_period_s"]=round(b-a,3)
    return dict(schema=1,diagnostic_only=True,write_authorized=False,intervention_authorized=False,
        provenance="recorder_only_not_native_confirmation",native_protection_policy="do_not_suppress_unclassified_native_cycles",
        observed_start=traces[FSET].rows[0][0],observed_end=traces[FSET].rows[-1][1],
        episodes=episodes,local_ascents=ascents,exact_plateaus=plateau_observations(traces),rejected=rejected)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("recorder_blocks")
    args=p.parse_args()
    with open(args.recorder_blocks,encoding="utf-8") as f:r=analyze(json.load(f))
    print(json.dumps(r,allow_nan=False,indent=2))
if __name__=="__main__":main()
