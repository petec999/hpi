"""Attended, checksum-pinned gateway-only transaction; no pump restart."""
import ast
import hashlib
from pathlib import Path
import sys

BASE_SHA="d94c50d936de2e091f312e88a5faf99a8afa33e18609dec9ef07ecc8035d98c2"
PROJECTION=r'''
def _nfw03_project(d):
    trace=d.get("defrost_trace")
    v=trace.get("native_frame_watch") if isinstance(trace,dict) else None
    if not isinstance(v,dict) or v.get("schema")!=3:
        return {"available":False,"schema":3,"diagnostic_only":True,
                "write_authorized":False,"reason":"no_v03_summary"}
    out={"available":True,"schema":3,"diagnostic_only":True,
         "write_authorized":False}
    for k in ("accepted","invalid","gaps","duplicates","incomplete","completed",
              "written_bytes","queue_high_water","dropped","adapter_errors"):
        a=v.get(k)
        if type(a) is int and 0<=a<=10**12:
            out[k]=a
    for k in ("source_fresh","active_window"):
        if type(v.get(k)) is bool:
            out[k]=v[k]
    state=v.get("state")
    out["state"]=state if state in ("new","running","complete","failed","not_started","summary_unavailable") else "unknown"
    reason=v.get("stop_reason")
    out["stop_reason"]=reason if reason in (None,"requested","capture_quota","trial_duration","source_stale","producer_overload","worker_cpu_budget","trial_already_claimed_or_file_exists") else "other"
    session=v.get("session")
    if type(session) is str and len(session)==32 and all(c in "0123456789abcdef" for c in session):
        out["session"]=session
    latest=v.get("latest")
    if isinstance(latest,dict) and latest.get("bits")==720:
        ev={"bits":720}
        for k in ("samples","bank_gaps","pre_changed"):
            a=latest.get(k)
            if type(a) is int and 0<=a<=100000:
                ev[k]=a
        for k in ("duration_s","on_wall"):
            a=latest.get(k)
            if type(a) in (float,int) and 0<=a<=10**12:
                ev[k]=a
        if type(latest.get("pre_covered")) is bool:
            ev["pre_covered"]=latest["pre_covered"]
        masks=latest.get("masks")
        if isinstance(masks,dict):
            m={}
            for k in ("pre","onset","active","end","post"):
                a=masks.get(k)
                if type(a) is str and len(a)==180 and all(c in "0123456789abcdef" for c in a):
                    m[k]=a
            if len(m)==5:
                ev["masks"]=m
        out["latest"]=ev
    return out

'''

def sha(raw):return hashlib.sha256(raw).hexdigest()

def build(raw):
    if sha(raw)!=BASE_SHA:
        raise ValueError("unexpected installed gateway baseline")
    source=raw.decode("utf-8")
    anchor="def adaptive_report():\n"
    if source.count(anchor)!=1:
        raise ValueError("report anchor")
    prefix,tail=source.split(anchor,1)
    report,suffix=tail.split("\ndef dump(n):",1)
    loop="    for k in keys:\n"
    if report.count(loop)!=1 or "unified_audit_v01" not in report or ">22500:del" not in report:
        raise ValueError("report layout")
    inject="""    out['native_frame_watch']=_nfw03_project(d)
    if len(encoded(out))>22500:
        out['native_frame_watch'].pop('latest',None)
        out['native_frame_watch']['detail_omitted_for_budget']=True
    if len(encoded(out))>22500:
        out.pop('native_frame_watch',None)
"""
    candidate=prefix+PROJECTION+anchor+report.replace(loop,inject+loop,1)+"\ndef dump(n):"+suffix
    def unchanged(tree):
        return [ast.dump(n,include_attributes=False) for n in tree.body
                if not (isinstance(n,ast.FunctionDef) and n.name in ("adaptive_report","_nfw03_project"))]
    if unchanged(ast.parse(candidate))!=unchanged(ast.parse(source)):
        raise AssertionError("unrelated gateway change")
    compile(candidate,"nfw03-gateway-candidate","exec")
    return candidate.encode("utf-8")

# Local attended installer. The builder above is identical to the CI-tested one.
import argparse
import json
import os
import stat
import signal
import types

TARGET_SHA="3581b0244887750b80130c086b17d278177f82b1fa4f969e76b22f2521ad92af"
HELPER_SHA="854294e6368e24e8aa82c30c9dd91f76d1f3c86034f1d77dd4a790fa70c5f347"
OLD_MAIN="6e71512f82646f64762bb74d055a7751327ee315f5808f5be3ae049dc09e5a67"
NEW_MAIN="d41b0b3eb8dcadc15a734ec867b748e815ae5115398bf18128147aa35033eb8c"
PLAN_ID="96f86851dcaa6de164023d921ef8799f"
PLAN_DIGEST="98f30514742767a69cd3f819e81d6bc59d8e4bb26e53921e0511e927ead94f8c"
GATEWAY=Path("/usr/local/sbin/haierpi-maintenance-v2")
HELPER=Path("/var/lib/haierpi-maintenance-v2/base.py")
BACKUP=Path("/var/lib/haierpi-maintenance-v2/gateway.before-native-frame-v03")
LIMIT=1024*1024

def require(ok, reason):
    if not ok: raise RuntimeError(reason)

def read_checked(path):
    s=path.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1
            and not s.st_mode&0o022 and s.st_size<=LIMIT,"unsafe_file:"+path.name)
    return path.read_bytes()

def load(raw):
    m=types.ModuleType("_nfw03_gateway_review")
    m.__file__=str(GATEWAY)
    exec(compile(raw,str(GATEWAY),"exec"),m.__dict__)
    return m

def identity(g):
    i=g.info()
    require(i.get("service")=="active","service_not_active")
    require(i.get("main_sha256") in (OLD_MAIN,NEW_MAIN),"unexpected_main")
    require(isinstance(i.get("invocation"),str) and bool(i["invocation"]),"invocation_missing")
    return i["main_sha256"],i["invocation"]

def check_plan(g,mode):
    p=g.plan_status()
    require(p.get("state") not in ("queued","running"),"deployment_in_progress")
    if mode!="rollback":
        require(p.get("state")=="staged" and p.get("immutable",{}).get("id")==PLAN_ID
                and p.get("digest")==PLAN_DIGEST
                and sha(g.encoded(p["immutable"]))==PLAN_DIGEST,"staged_plan_changed")
        require(g.verify_plan(p,PLAN_ID,PLAN_DIGEST,"staged") is not None,"plan_verification_failed")
    return p

def report_check(g,projected):
    r=g.adaptive_report()
    require(isinstance(r,dict) and len(g.encoded(r))<=24000,"report_invalid_or_too_large")
    require(r.get("report_revision")=="unified_audit_v01" and
            isinstance(r.get("unified_audit"),dict) and
            r["unified_audit"].get("available") is True,"unified_audit_missing")
    for k in ("adaptive","values","frames","sections"):
        require(isinstance(r.get(k),dict),"report_missing:"+k)
    if projected:
        n=r.get("native_frame_watch")
        require(isinstance(n,dict) and n.get("schema")==3 and
                n.get("diagnostic_only") is True and n.get("write_authorized") is False,
                "native_projection_missing")
        require(type(n.get("available")) is bool,"native_projection_invalid")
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
        raise RuntimeError("unexpected_gateway_sha256")
    candidate=build(original)
    require(sha(candidate)==TARGET_SHA,"candidate_hash_mismatch")
    require(current in (original,candidate),"gateway_content_mismatch")
    if mode=="rollback":
        require(current==candidate,"rollback_requires_v03")
    else:
        require(current==original,"gateway_already_updated")
    old,new=load(original),load(candidate)
    old.localdir()
    with old.lock():
        require(read_checked(GATEWAY)==current,"gateway_changed")
        require(sha(read_checked(HELPER))==HELPER_SHA,"base_helper_changed")
        plan=check_plan(old,mode)
        before=identity(old)
        if mode!="rollback":
            require(before[0]==OLD_MAIN,"runtime_already_changed")
        if BACKUP.exists() or BACKUP.is_symlink():
            require(read_checked(BACKUP)==original,"backup_mismatch")
        report_check(new if mode=="rollback" else old,mode=="rollback")
        report_check(old if mode=="rollback" else new,mode!="rollback")
        require(identity(old)==before and old.plan_status()==plan,"concurrent_change")
        require(read_checked(GATEWAY)==current,"gateway_changed")
        target=original if mode=="rollback" else candidate
        if mode=="dry-run":
            result=report_check(new,True)
            require(identity(old)==before and old.plan_status()==plan,"concurrent_change")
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
                result=report_check(installed,mode=="install")
                require(identity(installed)==before and installed.plan_status()==plan,
                        "concurrent_change_after_write")
            except BaseException as exc:
                observed=read_checked(GATEWAY)
                if observed==target:
                    old.atomic(GATEWAY,current,0o755)
                require(read_checked(GATEWAY)==current,"automatic_restore_failed")
                raise RuntimeError("transaction_failed_original_restored:"+type(exc).__name__+":"+str(exc)[:160]) from exc
            state="installed" if mode=="install" else "rolled_back"
        require(read_checked(GATEWAY)==(current if mode=="dry-run" else target),"final_hash_mismatch")
        return {"state":state,"gateway_sha256":sha(read_checked(GATEWAY)),
                "candidate_sha256":TARGET_SHA,"main_sha256":before[0],
                "invocation":before[1],"service_restarted":False,
                "plan_id":plan.get("immutable",{}).get("id"),
                "report_bytes":len(new.encoded(result)),
                "native_frame_watch":result.get("native_frame_watch")}

def main():
    p=argparse.ArgumentParser(description="Attended gateway-only v0.3 update")
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run",action="store_true")
    g.add_argument("--install",metavar="APPROVAL")
    g.add_argument("--rollback",metavar="APPROVAL")
    args=p.parse_args()
    require(os.geteuid()==0 and "SSH_ORIGINAL_COMMAND" not in os.environ,"local_root_required")
    if args.install is not None:
        require(args.install=="APPLY:"+TARGET_SHA[:16],"wrong_install_approval")
    if args.rollback is not None:
        require(args.rollback=="ROLLBACK:"+BASE_SHA[:16],"wrong_rollback_approval")
    result=transact("dry-run" if args.dry_run else "install" if args.install else "rollback")
    print(json.dumps(result,separators=(",",":")))

if __name__=="__main__":
    def interrupted(signum,frame):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupted)
    signal.signal(signal.SIGHUP,interrupted)
    try: main()
    except (Exception,KeyboardInterrupt) as exc:
        print(json.dumps({"state":"error","reason":type(exc).__name__+":"+str(exc)[:300]}),file=sys.stderr)
        sys.exit(1)
