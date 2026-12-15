"""Offline candidate for the existing adaptive-report route, not an installer."""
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

if __name__=="__main__":
    if len(sys.argv)!=3:raise SystemExit("usage: build_native_frame_v03_gateway.py VERIFIED_GATEWAY_COPY NEW_OUTPUT")
    src,dst=map(Path,sys.argv[1:])
    if dst.exists() or src.resolve()==dst.resolve():raise SystemExit("output must be new")
    result=build(src.read_bytes())
    with dst.open("xb") as f:f.write(result)
    print("candidate_gateway_sha256="+sha(result))
