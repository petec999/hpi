"""Verify candidate projection against reconstructed, hash-pinned gateway."""
import ast
import json
from pathlib import Path
import runpy
import sys
import time
from build_native_frame_v03_gateway import build, sha, BASE_SHA

def test(base):
    candidate=build(base)
    tree=ast.parse(candidate)
    # Execute only pure projection/report functions; panel_get is a fake.
    funcs={"_nfw03_project","adaptive_report","bounded"}
    nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in funcs]
    import re
    masks={k:"0000"*45 for k in ("pre","onset","active","end","post")}
    source={"schema":3,"state":"running","session":"a"*32,"accepted":900,
            "completed":1,"written_bytes":123456,"source_fresh":True,
            "latest":{"bits":720,"samples":650,"bank_gaps":0,"pre_changed":15,
                      "duration_s":270.0,"pre_covered":True,"masks":masks},
            "password":"must-not-leak"}
    # Fill ordinary sections to force the late trace to be omitted.
    d={k:{"blob"+str(i):"x"*490 for i in range(40)}
       for k in ("current_streak","levels","learning","capacity_learning",
                 "capacity_effects","diagnostics","energy","curve_advice")}
    d["defrost_trace"]={"native_frame_watch":source,"oversized":{str(i):"z"*490 for i in range(40)}}
    ns={"time":time,"re":re,"encoded":lambda x:json.dumps(x,ensure_ascii=True,separators=(",",":")).encode(),
        "_ua_project":lambda d,s:{"available":True},"_ua_fields":lambda s,k:{},
        "_ua_map":lambda v:v if isinstance(v,dict) else {},
        "panel_get":lambda path,limit:d if path=="/v2/api/adaptive-report" else
            {"adaptive":{"control":"auto","ready":True},"values":{},"frames":{}}}
    exec(compile(ast.Module(body=nodes,type_ignores=[]),"gateway-functions-only","exec"),ns)
    r=ns["adaptive_report"]()
    assert r["native_frame_watch"]["latest"]["masks"]==masks
    assert "password" not in json.dumps(r["native_frame_watch"])
    assert r["native_frame_watch"]["write_authorized"] is False
    assert r["unified_audit"]["available"] is True
    assert len(ns["encoded"](r))<24000
    assert ns["_nfw03_project"]({})["available"] is False
    source["latest"]["masks"]["pre"]="invalid"
    assert "masks" not in ns["_nfw03_project"](d)["latest"]
    try:build(base+b"\n")
    except ValueError:pass
    else:raise AssertionError("wrong gateway pin accepted")
    print("gateway projection PASS; candidate_gateway_sha256="+sha(candidate))

if __name__=="__main__":
    if len(sys.argv)!=3:raise SystemExit("usage: test_native_frame_v03_gateway.py ORIGINAL_GATEWAY AUDIT_PATCH")
    base=runpy.run_path(sys.argv[2])["build"](Path(sys.argv[1]).read_bytes())
    assert sha(base)==BASE_SHA
    test(base)
