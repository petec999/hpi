"""Reproducibly generate a single-module, one-shot diagnostic trial patch."""
import argparse
import ast
import hashlib
from pathlib import Path
import textwrap

BASE_SHA = "54a5482827c09882fa1cc459df5b4c023247a774735ea86f4aa240ce27f0a07d"
HOOKS = (
    (
        '                self.frames.pop(key,None)\n\n    def raw(self,key):',
        '                self.frames.pop(key,None)\n'
        '        try:\n            _nfw_offer(self)\n        except Exception:\n            pass\n'
        '\n    def raw(self,key):',
    ),
    (
        '            self.last_tick=now\n            _ac03_observe(self,now)',
        '            self.last_tick=now\n'
        '            try:\n                _nfw_start(self)\n            except Exception:\n                pass\n'
        '            _ac03_observe(self,now)',
    ),
    (
        '            data["defrost_trace"]=self.defrost_trace.summary()\n',
        '            data["defrost_trace"]=self.defrost_trace.summary()\n'
        '            data["defrost_trace"]["native_frame_watch"]=_nfw_summary(self)\n',
    ),
)


def sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def build(base, core, adapter):
    if sha(base) != BASE_SHA:
        raise ValueError("unexpected base runtime hash")
    result = base
    for old, new in HOOKS:
        if result.count(old) != 1:
            raise ValueError("unexpected hook layout")
        result = result.replace(old, new)
    restored = result
    for old, new in reversed(HOOKS):
        restored = restored.replace(new, old)
    if restored != base:
        raise AssertionError("unrelated runtime change")
    result += ("\n\n# NFW diagnostic-only trial; no new native bus I/O.\n"
               "def _nfw_build():\n" + textwrap.indent(core.rstrip(), "    ") +
               "\n    return FrameWatch\n\n_NFW_FrameWatch = _nfw_build()\n\n" +
               adapter.rstrip() + "\n")
    compile(result, "_hpi_adaptive_runtime", "exec")
    ast.parse(result)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("base", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    here = Path(__file__).parent
    result = build(args.base.read_text(encoding="utf-8"),
                   (here/"native_frame_watch.py").read_text(encoding="utf-8"),
                   (here/"native_frame_adapter.py").read_text(encoding="utf-8"))
    if args.check:
        if args.output.read_bytes() != result.encode("utf-8"):
            raise SystemExit("generated runtime mismatch")
    else:
        args.output.write_bytes(result.encode("utf-8"))
    print("runtime_sha256="+sha(result))
