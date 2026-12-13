"""Unified Auto: one bounded deferral of a recovered, nonurgent up proposal.
No device commands. The original regulator and its serial-lock guards own all
outputs. Longer STOP evidence is logged, not an authorization to intervene.
"""
from dataclasses import replace
from math import isfinite
from _hpi_native_provenance import FIELD, FRAMES, valid_fields
from _hpi_stop_predictor_shadow import evaluate_stop

COOLDOWN_S = 900
ALLOWED_ISSUES = frozenset(('indoor_unconfirmed','meter_unconfirmed','refrigerant_unavailable'))


def num(x):
    return type(x) in (float,int) and isfinite(x)


def native_match(row, cur):
    p = row.get(FIELD)
    return (row.get('valid') is True and row.get('phase') == 'co_run'
            and row.get('owner') == 'auto' and row.get('preset') == cur.mode
            and type(row.get('flimit')) is bool and row['flimit'] == cur.relay
            and row.get('target') == cur.target and row.get('a4a') is False
            and isinstance(row.get('issues'),list)
            and all(isinstance(x,str) and x in ALLOWED_ISSUES for x in row['issues'])
            and all(num(row.get(k)) for k in ('at','mono','two','twi','fact','fset'))
            and min(row['fact'],row['fset']) >= 20
            and valid_fields(p) and p['owner'] == 'auto'
            and p['preset'] == cur.mode and p['flimit'] == cur.relay
            and p['r101_target_c'] == cur.target and p['at'] == row['at']
            and p['mono'] == row['mono'])


def recheck(s, d, current, curve, frames, rows, cfg, last=None):
    """Return a reason only for a safe one-tick deferral; else None.

    This is not a comfort or COP decision. It only avoids acting on a stale
    deficit when two native observations and the final live reread show that
    water supply has recovered. Missing room/meter data is not imputed. Urgent
    deficits, rollback, protection and all other original decisions pass through.
    """
    if d.reason != 'increase available capacity' or d.proposed == d.current or d.proposed is None:
        return None
    if not all(num(v) for v in (d.delta,d.supply_error,cfg.urgent_deficit)):
        return None
    # Stronger than the original urgent branch: do not veto any proposal
    # having a large median supply deficit, regardless of return/trend.
    if d.supply_error >= cfg.urgent_deficit:
        return None
    if not (current.fresh is True and current.heating and not current.defrost
            and not current.dhw and not current.override and current.error == 0
            and (s.mode,s.relay,s.target)==(current.mode,current.relay,current.target)
            and num(curve) and abs(curve-current.target)<=.11000001
            and all(num(v) for v in (current.now,current.target,current.supply_temp,
                                     current.return_temp,current.hz,current.requested_hz))
            and min(current.hz,current.requested_hz)>=20):
        return None
    if last is not None and (not num(last) or current.now-last<COOLDOWN_S):
        return None
    if not isinstance(rows,(list,tuple)) or len(rows)<2 or set(frames)!=set(FRAMES):
        return None
    a,b=rows[-2:]
    if not native_match(a,current) or not native_match(b,current):
        return None
    dt=b['mono']-a['mono']
    if not (20<=dt<=45 and abs(b['at']-a['at']-dt)<=5
            and 0<=current.now-b['mono']<=5):
        return None
    # Fresh, coherent final reread and two distinct observer frame sets.
    stamps=[frames[k][0] for k in FRAMES]
    old=[a[FIELD][k.lower()+'_mono'] for k in FRAMES]
    latest=[b[FIELD][k.lower()+'_mono'] for k in FRAMES]
    if not (all(num(t) and 0<=current.now-t<=60 for t in stamps)
            and max(stamps)-min(stamps)<=15
            and all(x<y<=z for x,y,z in zip(old,latest,stamps))):
        return None
    if not (a['two']>=current.target-.000001 and b['two']>=current.target+.2-.000001
            and current.supply_temp>=current.target+.3-.000001
            and b['two']>=a['two']-.05 and current.supply_temp>=b['two']-.1
            and b['twi']>=a['twi']-.1 and current.return_temp>=b['twi']-.1
            and abs(b['two']-current.supply_temp)<=.15
            and abs(b['twi']-current.return_temp)<=.15
            and abs(b['fact']-current.hz)<=1 and abs(b['fset']-current.requested_hz)<=1):
        return None
    return 'native_supply_recovered'


def apply(runtime, s, d, current, curve, frames):
    """Called under the original serial lock after all original write guards.

    Fail open to the original policy, not to an extra command. At most one
    skipped evaluation per 15 min. The original candidate confirmation stays
    intact so the next 30s tick can immediately execute a still-needed increase.
    """
    try:
        if runtime.control!='auto' or runtime.pending is not None or d.reason!='increase available capacity':
            return d
        history=getattr(runtime,'_diagnostic_advisors',None)
        rows=list(history.rows)[-36:] if history is not None else []
        why=recheck(s,d,current,curve,frames,rows,runtime.reg.cfg,
                    getattr(runtime,'_unified_up_recheck_last',None))
        if why is None:
            return d
        try:
            forecast=evaluate_stop(rows,current.now)
            stop_status=forecast.get('status','hold')
        except Exception:
            stop_status='hold'
        changed=replace(d,proposed=d.current,reason='hold: native supply recovered',risk='balanced')
        # Never treat the unissued proposal as an observed transition.
        runtime.reg.last_offer=None
        runtime._unified_up_recheck_last=current.now
        runtime.status.update(reason=changed.reason, reason_pl='Unified: zasilanie odzyskane – ponowna ocena za jeden cykl',
            proposed=runtime.status.get('actual'), risk='balanced',
            unified_up_recheck=dict(reason=why,at_mono=current.now,stop_status=stop_status,
                two=current.supply_temp,target=current.target,one_tick_only=True))
        try:
            runtime.report_event('unified_up_deferred', why+' / STOP '+str(stop_status))
        except Exception:
            pass
        return changed
    except Exception:
        return d
