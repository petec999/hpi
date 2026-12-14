"""Check generated integration without importing or starting production Adaptive."""
import ast
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from test_native_frame_watch import frame

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT/"maintenance/adaptive-updates/_hpi_adaptive_runtime.py"
MANIFEST = ROOT/"maintenance/adaptive-updates/manifest.json"


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        src = MODULE.read_text(encoding="utf-8")
        tree = ast.parse(src)
        start = src.index("# NFW diagnostic-only trial;")
        # Only the appended diagnostic module is executed; no production imports.
        self.ns = {"threading": threading, "time": time}
        exec(compile(src[start:], "nfw-only", "exec"), self.ns)
        runtime = next(x for x in tree.body if isinstance(x, ast.ClassDef)
                       and x.name == "Runtime")
        self.methods = {x.name: x for x in runtime.body
                        if isinstance(x, ast.FunctionDef)}

    def test_hash_and_hook_positions(self):
        m = json.loads(MANIFEST.read_text())
        self.assertEqual(hashlib.sha256(MODULE.read_bytes()).hexdigest(),
                         m["modules"][0]["new_sha256"])
        self.assertEqual(len(m["modules"]), 1)
        note = self.methods["note"]
        self.assertIsInstance(note.body[-1], ast.Try)
        self.assertIn("_nfw_offer", ast.unparse(note.body[-1]))
        self.assertIn("_nfw_start", ast.unparse(self.methods["tick"]))
        self.assertIn("_nfw_summary", ast.unparse(self.methods["report_view"]))

    def test_real_embedded_worker_and_adapter(self):
        ns = self.ns
        class FakeRuntime:
            control = "auto"
            def __init__(self):
                self.frames_lock = threading.Lock()
                self.frames = {}
            def raw(self, name):
                return {"outtemp": 0.9, "intemp": 20.0}.get(name)
        with tempfile.TemporaryDirectory() as d:
            ns["_NFW_DIR"] = str(Path(d)/"capture")
            rt = FakeRuntime()
            ns["_nfw_start"](rt)
            w = rt._nfw_watch
            self.assertTrue(w.ready.wait(3))
            self.assertEqual(w.state, "running")
            try:
                now = time.monotonic()
                rt.frames = {k: (now, v) for k,v in frame().items()}
                # Lock contention must return without waiting.
                with rt.frames_lock:
                    ns["_nfw_offer"](rt)
                self.assertEqual(w.adapter_skipped, 1)
                ns["_nfw_offer"](rt)
                self.assertEqual(w.seq, 1)
                ns["_nfw_offer"](rt)
                self.assertEqual(w.seq, 1)
                # Synthetic later frame without real sleep.
                w.last_offer = None
                now = time.monotonic()
                rt.frames = {k:(now,v) for k,v in frame(f=30,defrost=True,high=1,eev=214).items()}
                ns["_nfw_offer"](rt)
                self.assertEqual(w.seq, 2)
                ns["_nfw_start"](rt)
                self.assertIs(rt._nfw_watch,w)
            finally:
                self.assertEqual(w.close(), "complete")
            files = list((Path(d)/"capture").glob("capture-*.jsonl"))
            rows = [json.loads(x) for x in files[0].read_text().splitlines()]
            self.assertTrue(any(x.get("decoded",{}).get("eev_word_candidate")==470 for x in rows))
            self.assertEqual(ns["_nfw_summary"](rt)["state"], "complete")
            self.assertFalse(ns["_nfw_summary"](rt)["write_authorized"])
            # New Runtime after restart cannot claim the same trial.
            rt2 = FakeRuntime()
            ns["_nfw_start"](rt2)
            self.assertTrue(rt2._nfw_watch.ready.wait(3))
            self.assertEqual(rt2._nfw_watch.state,"not_started")
            self.assertEqual(len(list((Path(d)/"capture").glob("capture-*.jsonl"))),1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
