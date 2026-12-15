"""Attended, pinned Unified fast gateway update; no runtime writer changes."""
import argparse, ast, hashlib, inspect, json, os, stat, sys, types, signal
from pathlib import Path
from hashlib import sha256
def _uj_native_fast_project(d,out):
    import base64, hashlib, json, math, zlib
    def unavailable(reason):
        return dict(schema=1,available=False,diagnostic_only=True,write_authorized=False,
                    intervention_authorized=False,reason=reason)
    def enc(v):
        return json.dumps(v,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')
    def number(x):
        return type(x) in (float,int) and math.isfinite(x) and abs(x)<=1e15
    def atom(x):
        return x is None or type(x) is bool or number(x) or (type(x) is str and len(x)<=256)
    legacy=('at','phase','quality','power_status','power_reason','variants','defrost_exit_at',
        'baseline_twi_c','two','twi','target','fact','fset','tao','indoor','curve_status',
        'curve_reason','curve_native','curve_shadow','frost_status','frost_evaluated_at',
        'frost_eligible_windows','a4a','issues')
    columns=('at','mono','status','reason','owner','preset','flimit','r101_target_c','native_curve_c',
        'snapshot_mono','r101_mono','r141_mono','r201_mono','r241_mono')
    try:
        h=d['unified_shadow_history']; p=h['native_provenance_v1']
        a=out['unified_audit']; now=out['at']; session=p['session_id']
        if not (h.get('version')=='0.3' and h.get('diagnostic_only') is True and h.get('write_authorized') is False
             and p.get('schema')==1 and p.get('status')=='available' and p.get('diagnostic_only') is True
             and p.get('write_authorized') is False and p.get('source')=='DiagnosticAdvisors.capture/Runtime.snapshot/GetCHTemp(R101)'
             and h.get('columns')==list(legacy) and p.get('columns')==list(columns)
             and type(session) is str and len(session)==32 and all(x in '0123456789abcdef' for x in session)
             and a.get('session_id')==session):
            return unavailable('native_contract_or_session')
        xs=h['timeline']; ys=p['timeline']
        if not (type(xs) is list and type(ys) is list and type(p.get('samples')) is int
             and len(xs)==len(ys)==p['samples'] and 1<=len(xs)<=2880):
            return unavailable('native_row_count')
        xs=xs[-48:];ys=ys[-48:]
        for x,y in zip(xs,ys):
            if not (type(x) is list and len(x)==len(legacy) and all(atom(z) for z in x[:-1])
                 and type(x[-1]) is list and len(x[-1])<=24 and all(type(z) is str and len(z)<=120 for z in x[-1])
                 and type(y) is list and len(y)==len(columns) and all(atom(z) for z in y)
                 and number(x[0]) and number(y[0]) and x[0]==y[0] and number(y[1])):
                return unavailable('native_row_shape')
        if not number(now) or not 0<=now-xs[-1][0]<=65:
            return unavailable('native_sample_stale')
        for k in ('coordination_history','stop_history'):
            z=a[k]['latest']['at']
            if not number(z) or abs(z-xs[-1][0])>.01 or a[k].get('available') is not True:
                return unavailable('native_tick_mismatch')
        # No caller-supplied packet, arbitrary report sections or raw frames.
        tail=dict(version='0.3',diagnostic_only=True,write_authorized=False,columns=list(legacy),timeline=xs,
            native_provenance_v1=dict(schema=1,status='available',diagnostic_only=True,write_authorized=False,
               source=p['source'],session_id=session,columns=list(columns),samples=len(ys),timeline=ys))
        body=dict(schema=1,diagnostic_only=True,write_authorized=False,intervention_authorized=False,
                  captured_at=now,session_id=session,history=tail)
        packet=dict(body,packet_sha256=hashlib.sha256(enc(body)).hexdigest())
        raw=enc(packet)
        if len(raw)>40000:return unavailable('native_raw_budget')
        data=base64.b64encode(zlib.compress(raw,6)).decode('ascii')
        if len(data)>9000:return unavailable('native_wire_budget')
        return dict(schema=1,available=True,diagnostic_only=True,write_authorized=False,
                    intervention_authorized=False,encoding='zlib+base64',raw_bytes=len(raw),
                    sha256=hashlib.sha256(raw).hexdigest(),data=data)
    except (AttributeError,KeyError,TypeError,ValueError,IndexError,OverflowError):
        return unavailable('native_projection_unavailable')


def _uj_attach_fast(d,out):
    """Preserve existing report or omit only explicitly labelled long history."""
    import json
    def encoded(x):
        return json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()
    packet=_uj_native_fast_project(d,out)
    candidate=dict(out,native_fast_packet=packet)
    if len(encoded(candidate))<=24000:return candidate
    # The previously installed report already permits experiment omission for
    # budget. Prefer only its long archived continuous detail, never a gate.
    a=out.get('adaptive')
    if (packet.get('available') is True and isinstance(a,dict) and a.get('control')=='auto'
        and isinstance(a.get('experiment'),dict) and 'continuous' in a['experiment']):
        x=dict(a); e=dict(x['experiment']);e.pop('continuous');x['experiment']=e
        candidate=dict(candidate,adaptive=x,fast_budget_omissions=['adaptive.experiment.continuous'])
        if len(encoded(candidate))<=24000:return candidate
    # No destructive truncation. Preserve all original output if necessary.
    candidate=dict(out,native_fast_packet=dict(schema=1,available=False,diagnostic_only=True,
        write_authorized=False,intervention_authorized=False,reason='report_budget'))
    return candidate if len(encoded(candidate))<=24000 else out


BASES={
    'd94c50d936de2e091f312e88a5faf99a8afa33e18609dec9ef07ecc8035d98c2',
    '3581b0244887750b80130c086b17d278177f82b1fa4f969e76b22f2521ad92af',
}

def build(raw):
    if sha256(raw).hexdigest() not in BASES:raise ValueError('unreviewed_gateway_baseline')
    s=raw.decode('utf-8')
    anchor='def adaptive_report():\n'
    if s.count(anchor)!=1:raise ValueError('report_anchor')
    before,rest=s.split(anchor);report,tail=rest.split('\ndef dump(n):',1)
    if report.count('    return out\n')!=1 or 'unified_audit_v01' not in report:raise ValueError('report_layout')
    # Preserve exact existing acquisition and reporting steps; attach projection
    # after metadata budgeting, on the same d/out objects. No new read.
    projection='\n'+inspect.getsource(_uj_native_fast_project)+'\n'+inspect.getsource(_uj_attach_fast)+'\n'
    candidate=before+projection+anchor+report.replace('    return out\n','    return _uj_attach_fast(d,out)\n')+'\ndef dump(n):'+tail
    names={'adaptive_report','_uj_native_fast_project','_uj_attach_fast'}
    def keep(tree):
        return [ast.dump(x,include_attributes=False) for x in tree.body if not (isinstance(x,ast.FunctionDef) and x.name in names)]
    if keep(ast.parse(candidate))!=keep(ast.parse(s)):raise ValueError('unexpected_unrelated_change')
    compile(candidate,'unified_fast_gateway_candidate','exec')
    return candidate.encode('utf-8')


# Only the already-reviewed Native Frame Watch v0.3 gateway is accepted.
BASE_SHA="3581b0244887750b80130c086b17d278177f82b1fa4f969e76b22f2521ad92af"
TARGET_SHA="90ceb477f6c14c47939944b42fc6a8cb670543545bc2dc68e22351c670af9b32"
HELPER_SHA="854294e6368e24e8aa82c30c9dd91f76d1f3c86034f1d77dd4a790fa70c5f347"
GATEWAY=Path("/usr/local/sbin/haierpi-maintenance-v2")
HELPER=Path("/var/lib/haierpi-maintenance-v2/base.py")
BACKUP=Path("/var/lib/haierpi-maintenance-v2/gateway.before-unified-fast-v01")
LIMIT=1024*1024

def require(ok,reason):
    if not ok: raise RuntimeError(reason)

def sha(raw): return hashlib.sha256(raw).hexdigest()

def read_checked(path):
    s=path.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode&0o022 and s.st_size<=LIMIT,"unsafe_file:"+path.name)
    raw=path.read_bytes()
    require(len(raw)==s.st_size,"file_size_changed")
    return raw

def load(raw):
    m=types.ModuleType("_unified_fast_gateway_review")
    m.__file__=str(GATEWAY)
    exec(compile(raw,str(GATEWAY),"exec"),m.__dict__)
    return m

def identity(g):
    i=g.info()
    require(i.get("service")=="active","service_not_active")
    require(isinstance(i.get("main_sha256"),str) and len(i["main_sha256"])==64,"main_sha_missing")
    require(isinstance(i.get("invocation"),str) and bool(i["invocation"]),"invocation_missing")
    return i["main_sha256"],i["invocation"]

def check_plan(g):
    p=g.plan_status()
    require(p.get("state") not in ("queued","running"),"deployment_in_progress")
    # Staged plans, if any, must be identical before and after the gateway-only transaction.
    return p

def report_check(g,projected):
    r=g.adaptive_report()
    require(isinstance(r,dict) and len(g.encoded(r))<=24000,"report_invalid_or_too_large")
    require(r.get("report_revision")=="unified_audit_v01" and isinstance(r.get("unified_audit"),dict) and r["unified_audit"].get("available") is True,"unified_audit_missing")
    for k in ("adaptive","values","frames","sections"):
        require(isinstance(r.get(k),dict),"report_missing:"+k)
    n=r.get("native_frame_watch")
    require(isinstance(n,dict) and n.get("schema")==3 and n.get("diagnostic_only") is True and n.get("write_authorized") is False,"native_projection_missing")
    if projected:
        f=r.get("native_fast_packet")
        require(isinstance(f,dict) and f.get("schema")==1 and f.get("available") is True and f.get("diagnostic_only") is True and f.get("write_authorized") is False and f.get("intervention_authorized") is False,"fast_packet_unavailable")
    return r

def transact(mode):
    current=read_checked(GATEWAY)
    require(sha(read_checked(HELPER))==HELPER_SHA,"base_helper_mismatch")
    if sha(current)==BASE_SHA:
        original=current
    elif sha(current)==TARGET_SHA:
        original=read_checked(BACKUP)
        require(sha(original)==BASE_SHA,"backup_mismatch")
    else:
        raise RuntimeError("unexpected_gateway_sha256:"+sha(current))
    candidate=build(original)
    require(sha(candidate)==TARGET_SHA,"candidate_hash_mismatch")
    require(current==candidate if mode=="rollback" else current==original,"gateway_state_mismatch")
    old,new=load(original),load(candidate)
    old.localdir()
    with old.lock():
        require(read_checked(GATEWAY)==current,"gateway_changed")
        require(sha(read_checked(HELPER))==HELPER_SHA,"base_helper_changed")
        plan=check_plan(old);before=identity(old)
        if BACKUP.exists() or BACKUP.is_symlink():
            require(read_checked(BACKUP)==original,"backup_mismatch")
        report_check(old,False)
        if mode!="rollback":
            r=report_check(new,True)
        else:
            r=report_check(old,False)
        require(identity(old)==before and old.plan_status()==plan,"concurrent_change")
        require(read_checked(GATEWAY)==current,"gateway_changed")
        target=original if mode=="rollback" else candidate
        if mode=="dry-run":
            state="dry_run_pass"
        else:
            if mode=="install" and not BACKUP.exists():
                old.atomic(BACKUP,original,0o600)
            require(read_checked(BACKUP)==original,"backup_verification_failed")
            try:
                require(read_checked(GATEWAY)==current,"gateway_changed_before_write")
                old.atomic(GATEWAY,target,0o755)
                require(read_checked(GATEWAY)==target,"post_write_mismatch")
                installed=load(read_checked(GATEWAY))
                r=report_check(installed,mode=="install")
                require(identity(installed)==before and installed.plan_status()==plan,"concurrent_change_after_write")
            except BaseException as exc:
                if read_checked(GATEWAY)==target: old.atomic(GATEWAY,current,0o755)
                require(read_checked(GATEWAY)==current,"automatic_restore_failed")
                raise RuntimeError("transaction_failed_original_restored:"+type(exc).__name__+":"+str(exc)[:160]) from exc
            state="installed" if mode=="install" else "rolled_back"
        require(read_checked(GATEWAY)==(current if mode=="dry-run" else target),"final_hash_mismatch")
        fast=r.get("native_fast_packet",{})
        return dict(state=state,gateway_sha256=sha(read_checked(GATEWAY)),candidate_sha256=TARGET_SHA,
                    main_sha256=before[0],invocation=before[1],service_restarted=False,
                    report_bytes=len(new.encoded(r)),native_fast_available=fast.get("available") is True,
                    native_fast_raw_bytes=fast.get("raw_bytes"))

def main():
    p=argparse.ArgumentParser(description="Attended gateway-only Unified fast history update")
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run",action="store_true")
    g.add_argument("--install",metavar="APPROVAL")
    g.add_argument("--rollback",metavar="APPROVAL")
    a=p.parse_args()
    require(os.geteuid()==0 and "SSH_ORIGINAL_COMMAND" not in os.environ,"local_root_required")
    if a.install is not None:require(a.install=="APPLY:"+TARGET_SHA[:16],"wrong_install_approval")
    if a.rollback is not None:require(a.rollback=="ROLLBACK:"+BASE_SHA[:16],"wrong_rollback_approval")
    print(json.dumps(transact("dry-run" if a.dry_run else "install" if a.install else "rollback"),separators=(",",":")))

if __name__=="__main__":
    def interrupted(signum,frame):raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupted)
    signal.signal(signal.SIGHUP,interrupted)
    try:main()
    except (Exception,KeyboardInterrupt) as e:
        print(json.dumps(dict(state="error",reason=type(e).__name__+":"+str(e)[:300])),file=sys.stderr)
        sys.exit(1)
