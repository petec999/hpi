#!/usr/bin/env python3
"""Local-only, exact-source upgrade of the Maintenance v2 read-only report.
No new SSH command, endpoint, credential access, heat-pump command or restart.
"""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import stat
import types

OLD_SHA = 'da9bb576a229c9ca0b43c71e66af56dc89b777d113ad8afa3e063cae780e6184'
GATEWAY = Path('/usr/local/sbin/haierpi-maintenance-v2')
BACKUP = Path('/var/lib/haierpi-maintenance-v2/gateway.before-audit-report-v01')
REVISION = 'unified_audit_v01'

# The source is inserted into the existing, hash-pinned gateway. It is also
# independently executable against synthetic report objects during self-test.
PROJECTION = '''def _ua_map(v):
    return v if isinstance(v,dict) else {}

def _ua_scalar(v):
    if v is None or type(v) is bool: return v
    if type(v) is int: return v if abs(v)<=10**15 else None
    if type(v) is float: return v if -1e15<=v<=1e15 else None
    if isinstance(v,str): return v[:120]
    return None

def _ua_fields(v,keys):
    v=_ua_map(v)
    return {k:_ua_scalar(v[k]) for k in keys.split() if k in v}

def _ua_counts(v,keys):
    v=_ua_map(v)
    return {k:(v[k] if type(v.get(k)) is int and 0<=v[k]<=1000000 else None) for k in keys.split()}

def _ua_valid(v):
    return (isinstance(v,dict) and v.get('diagnostic_only') is True
            and v.get('write_authorized') is False and v.get('intervention_authorized') is False
            and v.get('available') is True)

def _ua_history(v,latest_keys):
    if not _ua_valid(v): return {'available':False,'reason':'missing_or_invalid_history'}
    counts=_ua_counts(v.get('status_counts'),'hold watch review_only')
    raw=v.get('status_counts')
    if isinstance(raw,dict) and set(raw)<=set(counts) and all(type(x) is int and 0<=x<=2880 for x in raw.values()) and type(v.get('samples')) is int and sum(raw.values())==v['samples']:
        counts={k:raw.get(k,0) for k in counts}
    return dict(available=True, **_ua_fields(v,'version samples current_age_s retention retention_hours sample_limit'),
                status_counts=counts,
                latest=_ua_fields(v['latest'],latest_keys) if isinstance(v.get('latest'),dict) else None)

def _ua_project(d,state):
    h=_ua_map(d.get('unified_shadow_history')); n=_ua_map(h.get('native_provenance_v1'))
    out=dict(schema=1,diagnostic_only=True,write_authorized=False,intervention_authorized=False,
             available=False, reason='missing_or_invalid_unified_history')
    if h.get('version')=='0.3' and h.get('diagnostic_only') is True and h.get('write_authorized') is False and h.get('available') is not False:
        out.update(available=True,reason='native_ram_report',**_ua_fields(h,'version sampling samples current_age_s covered_seconds gap_seconds observer_errors retention_hours'))
        session=n.get('session_id')
        out['session_id']=session if (n.get('status')=='available' and n.get('diagnostic_only') is True and n.get('write_authorized') is False and isinstance(session,str) and len(session)==32 and all(c in '0123456789abcdef' for c in session)) else None
        out['stop_history']=_ua_history(h.get('stop_history'),'at status reason eta_min margin_k two_trend_k_min twi_trend_k_min frequency_variable frequency_ramp_down evidence_scope')
        out['coordination_history']=_ua_history(h.get('coordination_history'),'at status reason priority power_status stop_status curve_direction curve_delta_k frequency_variable')
        a=h.get('stop_forecast_audit')
        if _ua_valid(a):
            c=_ua_map(a.get('channels'))
            events=a.get('events')
            out['stop_forecast_audit']=dict(available=True,**_ua_fields(a,'version scope horizon_min idle_confirm_s samples qualified_samples latest_at current_age_s'),
                channels={k:_ua_counts(c.get(k),'hit early censored pending') | _ua_fields(c.get(k),'median_lead_min mean_abs_eta_error_min') for k in ('watch_or_review','review_only')},
                stop_coverage=_ua_counts(a.get('stop_coverage'),'observed_stops qualified_stops unqualified_stops watch_or_review_detected watch_or_review_missed review_only_detected review_only_missed'),
                retained_events=len(events) if isinstance(events,list) else None,
                events_tail=[_ua_fields(e,'mode at eta_min outcome reason stop_at lead_min') for e in events[-4:] if isinstance(e,dict)] if isinstance(events,list) else None)
        else: out['stop_forecast_audit']={'available':False,'reason':'missing_or_invalid_audit'}
    events=d.get('events')
    up=dict(available=False,scope='retained_report_events_only',count=None,events_tail=None)
    if isinstance(events,list) and len(events)<=512 and all(isinstance(e,dict) and type(e.get('at')) in (int,float) and 0<e['at']<1e15 and isinstance(e.get('kind'),str) for e in events):
        deferred=[e for e in events if e['kind']=='unified_up_deferred']
        tail=[]
        for e in deferred[-4:]:
            # Context only: an issued/confirmed event is not proof of causal effect.
            next_events=[z for z in events if e['at']<z['at']<=e['at']+120 and z['kind'] in ('issued','confirmed')]
            item=_ua_fields(e,'at kind owner detail')
            item['subsequent_control_events']=[_ua_fields(z,'at kind owner detail') for z in next_events[:2]]
            tail.append(item)
        up.update(available=True,count=len(deferred),retained_events=len(events),
                  first_at=min((e['at'] for e in events),default=None),last_at=max((e['at'] for e in events),default=None),
                  retention_limit=512,storage_error=_ua_scalar(d.get('storage_error')),events_tail=tail)
    up['last_runtime_status']=_ua_fields(_ua_map(state.get('adaptive')).get('unified_up_recheck'),'reason at_mono stop_status two target one_tick_only') or None
    out['up_recheck']=up
    # Keep priority section small even when all text fields reach their caps.
    if len(encoded(out))>8500:
        out['up_recheck']['events_tail']=None
        if isinstance(out.get('stop_forecast_audit'),dict):out['stop_forecast_audit']['events_tail']=None
        out['tails_omitted_for_budget']=True
    return out

'''


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def build(raw, check_pin=True):
    if check_pin:
        require(sha(raw)==OLD_SHA,'unexpected_gateway_sha256')
    text=raw.decode('utf-8','strict')
    anchor='def adaptive_report():\n'
    inject="    out['unified_audit']=_ua_project(d,state)\n    out['report_revision']='unified_audit_v01'\n"
    loop='    for k in keys:\n'
    require(text.count(anchor)==1,'adaptive_report_anchor')
    before,body=text.split(anchor,1)
    # Only the existing report function is changed. All command paths stay exact.
    end=body.index('\ndef dump(n):')
    report,tail=body[:end],body[end:]
    require(report.count(loop)==1,'report_loop_anchor')
    report=report.replace(loop,inject+loop,1)
    old="        if len(encoded(out))+len(encoded(value))<=24000:out['sections'][k]=value\n"
    new="        out['sections'][k]=value\n        if len(encoded(out))>23500:del out['sections'][k]\n"
    require(report.count(old)==1,'report_budget_anchor')
    report=report.replace(old,new,1)
    report=report.replace('>23500:del', '>22500:del',1)
    # Reserve room for the original metadata and prevent oversized base reports.
    report=report.replace("    out['report_revision']='unified_audit_v01'\n", "    out['report_revision']='unified_audit_v01'\n    if len(encoded(out))>22500:out['adaptive'].pop('experiment',None)\n    if len(encoded(out))>22500:\n        out['adaptive']=_ua_fields(state.get('adaptive'),'control ready fault activation_blocker pending mode actual proposed risk reason reason_pl curve return_temp supply_temp relay forecast')\n        out['values']=_ua_fields(state.get('values'),'two twi fact fset tao defrost')\n        out['frames']={k:_ua_fields(_ua_map(state.get('frames')).get(k),'fresh age_s') for k in ('r141','r241')}\n        out['base_report_compacted']=True\n",1)
    candidate=(before+PROJECTION+anchor+report+tail).encode('utf-8')
    tree=ast.parse(candidate); original=ast.parse(raw)
    def keep(t):
        return [ast.dump(x,include_attributes=False) for x in t.body if not (isinstance(x,ast.FunctionDef) and (x.name=='adaptive_report' or x.name.startswith('_ua_')))]
    require(keep(tree)==keep(original),'unrelated_gateway_change')
    compile(candidate,str(GATEWAY),'exec')
    return candidate


def load(raw):
    m=types.ModuleType('_hpi_gateway_audit_review')
    m.__file__=str(GATEWAY)
    exec(compile(raw,str(GATEWAY),'exec'),m.__dict__)
    return m


def projection_test():
    ns={'encoded':lambda x:json.dumps(x,ensure_ascii=True,separators=(',',':'),sort_keys=True).encode()}
    exec(PROJECTION,ns); f=ns['_ua_project']
    assert f({}, {})['up_recheck']['count'] is None
    assert f({'events':[]},{})['up_recheck']['count']==0
    assert f({'events':[{'at':1,'kind':'unified_up_deferred'},{'at':2,'kind':'issued'}]}, {})['up_recheck']['events_tail'][0]['subsequent_control_events'][0]['kind']=='issued'
    common=dict(available=True,diagnostic_only=True,write_authorized=False,intervention_authorized=False)
    h=dict(version='0.3',diagnostic_only=True,write_authorized=False,
           stop_history=dict(common,status_counts={'hold':7,'watch':0},latest={'status':'watch','eta_min':4,'token':'not-exported'}),
           coordination_history=dict(common,status_counts={'hold':3,'review_only':2}),
           stop_forecast_audit=dict(common,channels={'review_only':{'hit':0,'pending':1}},events=[]))
    a=f({'unified_shadow_history':h},{})
    assert a['stop_history']['status_counts']=={'hold':7,'watch':0,'review_only':None}
    assert 'token' not in a['stop_history']['latest']
    assert a['stop_forecast_audit']['channels']['review_only']['hit']==0
    assert a['stop_forecast_audit']['channels']['watch_or_review']['hit'] is None
    assert a['coordination_history']['status_counts']['review_only']==2
    h['stop_history']['write_authorized']=True
    assert f({'unified_shadow_history':h},{})['stop_history']['available'] is False
    assert not f({'events':[{'at':float('nan'),'kind':'unified_up_deferred'}]}, {})['up_recheck']['available']
    h['stop_history']=dict(common,samples=3,status_counts={'hold':3})
    assert f({'unified_shadow_history':h},{})['stop_history']['status_counts']=={'hold':3,'watch':0,'review_only':0}
    print(json.dumps({'state':'projection_tests_pass','checks':11}))


def main():
    p=argparse.ArgumentParser();g=p.add_mutually_exclusive_group(required=True)
    for arg in ('--self-test','--dry-run','--install','--rollback'):g.add_argument(arg,action='store_true')
    args=p.parse_args(); projection_test()
    if args.self_test:return
    require(os.geteuid()==0 and 'SSH_ORIGINAL_COMMAND' not in os.environ,'local_root_only')
    s=GATEWAY.lstat();require(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode&0o022 and s.st_size<1024*1024,'unsafe_gateway')
    current=GATEWAY.read_bytes()
    if args.rollback:
        require(BACKUP.is_file() and not BACKUP.is_symlink(),'missing_exact_backup')
        original=BACKUP.read_bytes(); require(sha(original)==OLD_SHA and current==build(original),'unexpected_rollback_source')
    elif sha(current)==OLD_SHA:original=current
    else:
        require(BACKUP.is_file() and not BACKUP.is_symlink(),'unexpected_gateway_sha256')
        original=BACKUP.read_bytes();require(sha(original)==OLD_SHA and current==build(original),'unexpected_gateway_sha256')
    old=load(original);candidate=build(original);new=load(candidate)
    old.localdir()
    with old.lock():
        require(old.checked(GATEWAY,1024*1024)==current,'gateway_changed')
        require(old.plan_status().get('state') not in ('queued','running'),'deployment_in_progress')
        before=old.info()
        r=old.adaptive_report() if args.rollback else new.adaptive_report()
        if not args.rollback:
            require(r.get('report_revision')==REVISION and isinstance(r.get('unified_audit'),dict),'audit_report_missing')
            require(len(new.encoded(r))<=24000,'report_too_large')
            require(r['unified_audit'].get('available') is True,'unified_history_missing')
        after=old.info();require(before['main_sha256']==after['main_sha256'] and before['invocation']==after['invocation'],'service_changed')
        if not args.dry_run:
            if args.rollback:old.atomic(GATEWAY,original,0o755)
            elif current!=candidate:
                if BACKUP.exists() or BACKUP.is_symlink():require(old.checked(BACKUP,1024*1024)==original,'backup_mismatch')
                else:old.atomic(BACKUP,original)
                old.atomic(GATEWAY,candidate,0o755)
        expected=current if args.dry_run else original if args.rollback else candidate
        require(old.checked(GATEWAY,1024*1024)==expected,'gateway_verification_failed')
        print(json.dumps(dict(state='dry_run_pass' if args.dry_run else 'rolled_back' if args.rollback else 'installed',
            revision=REVISION,gateway_sha256=sha(expected),candidate_sha256=sha(candidate),main_sha256=before['main_sha256'],
            service_restarted=False,report_bytes=len(new.encoded(r)),audit=r.get('unified_audit')),separators=(',',':')))

if __name__=='__main__':main()
