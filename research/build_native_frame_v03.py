"""Build an isolated candidate; never modifies installed files."""
import ast
import hashlib
from pathlib import Path
import textwrap
import sys

BASE_SHA="d4f69aa7da4c8cc1cee079edc79627f236f288db38f911a9b13d4199dd2b5251"
MARKER="# NFW diagnostic-only trial;"
HERE=Path(__file__).resolve().parent
MODULES=("native_frame_v03_codec","native_frame_v03_events","native_frame_v03_report",
         "native_frame_v03_worker","native_frame_v03_integrated")

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def body(name):
    source=(HERE/(name+".py")).read_text(encoding="utf-8")
    lines=source.splitlines(keepends=True)
    parts=[]
    for node in ast.parse(source).body:
        if isinstance(node,ast.ImportFrom) and (node.module=="native_frame_watch" or node.module in MODULES):
            continue
        if isinstance(node,ast.If) and isinstance(node.test,ast.Compare) and isinstance(node.test.left,ast.Name) and node.test.left.id=="__name__":
            continue
        parts.append("".join(lines[node.lineno-1:node.end_lineno]))
    return "".join(parts)

def build(raw):
    if sha(raw)!=BASE_SHA:
        raise ValueError("unexpected installed runtime baseline")
    source=raw.decode("utf-8")
    if source.count(MARKER)!=1:
        raise ValueError("unexpected diagnostic suffix")
    prefix=source.split(MARKER,1)[0]
    # Isolate v0.2 factory names (including its distinct telemetry decoder).
    core=(HERE/"native_frame_watch.py").read_text(encoding="utf-8")
    legacy="def _legacy():\n"+textwrap.indent(core.rstrip(),"    ")+"\n    return FrameWatch, Journal, MAX_AGE_S\n"
    inner=legacy+"\nFrameWatch, Journal, MAX_AGE_S = _legacy()\n"
    inner+="\n".join(body(name) for name in MODULES)
    inner+="\nreturn FrameWatchV03\n"
    adapter=(HERE/"native_frame_adapter.py").read_text(encoding="utf-8")
    old='_NFW_TRIAL_ID = "v01-a7af93fb-20261214"'
    if adapter.count(old)!=1:
        raise ValueError("trial anchor")
    adapter=adapter.replace(old,'_NFW_TRIAL_ID = "v03-d4f69aa7-research-20261215"')
    candidate=prefix+MARKER+" v0.3 candidate\n"+"def _nfw_build():\n"+textwrap.indent(inner,"    ")+"\n_NFW_FrameWatch = _nfw_build()\n\n"+adapter
    ast.parse(candidate)
    compile(candidate,"nfw-v03-candidate","exec")
    if candidate.split(MARKER,1)[0]!=prefix:
        raise AssertionError("unrelated runtime change")
    return candidate.encode("utf-8")

if __name__=="__main__":
    if len(sys.argv)!=3:
        raise SystemExit("usage: build_native_frame_v03.py VERIFIED_V02_COPY CANDIDATE_OUTPUT")
    src,dst=map(Path,sys.argv[1:])
    if src.resolve()==dst.resolve() or dst.exists():
        raise SystemExit("output must be new")
    result=build(src.read_bytes())
    # Exclusive creation of offline output only.
    with dst.open("xb") as f:f.write(result)
    print("candidate_runtime_sha256="+sha(result))
