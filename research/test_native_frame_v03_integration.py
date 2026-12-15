"""Offline tests. Never imports production runtime or connects to HA."""
import ast
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from build_native_frame_v03 import build, MARKER, BASE_SHA, sha
from native_frame_v03_codec import BANKS, decode
from native_frame_v03_events import Events
from native_frame_v03_worker import Worker
from native_frame_v03_integrated import FrameWatchV03
from native_frame_v03_report import report, bit_report

ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/"maintenance/adaptive-updates/_hpi_adaptive_runtime.py"

def row(t, on=True):
    banks={k:[0]*n for k,n in BANKS.items()}
    banks["R141"][0]=8192 if on and 400<=t<670 else 0
    banks["R141"][15]=16 if on and 400<=t<670 else 0
    banks["R241"][0]=2048 if on and 400<=t<670 else 0
    banks["R241"][2]=30 if 370<=t<670 else 40
    banks["R241"][4]=1 if 400<=t<670 else 0
    banks["R241"][5]=0xd677 if 400<=t<670 else 0x5277
    banks["R241"][11]=(t*17)%65536
    return dict(seq=t,mono=float(t),wall=1797245441.+t,
                stamps={k:float(t) for k in BANKS},banks=banks,
                context={"outside_c":2.0,"owner":"auto"},valid=True)

class Tests(unittest.TestCase):
    def test_exact_runtime_prefix_and_embedded_adapter(self):
        raw=BASE.read_bytes()
        self.assertEqual(sha(raw),BASE_SHA)
        candidate=build(raw)
        self.assertEqual(candidate.split(MARKER.encode(),1)[0],
                         raw.split(MARKER.encode(),1)[0])
        with self.assertRaises(ValueError):
            build(raw+b"\n")
        # Only the appended diagnostic code runs, never production Runtime.
        ns={"threading":threading,"time":time}
        exec(compile(candidate.decode().split(MARKER,1)[1].split("\n",1)[1],
                     "diagnostic-only","exec"),ns)
        self.assertEqual(ns["_NFW_FrameWatch"].__name__,"FrameWatchV03")
        self.assertNotEqual(ns["_NFW_TRIAL_ID"],"v01-a7af93fb-20261214")
        class FakeRuntime:
            control="auto"
            def __init__(self):
                self.frames_lock=threading.Lock()
                self.frames={}
            def raw(self,k):
                return {"outtemp":2.0,"intemp":21.0}.get(k)
        with tempfile.TemporaryDirectory() as d:
            ns["_NFW_DIR"]=str(Path(d)/"capture")
            rt=FakeRuntime()
            ns["_nfw_start"](rt)
            w=rt._nfw_watch
            self.assertTrue(w.ready.wait(3))
            self.assertEqual(w.state,"running")
            try:
                now=time.monotonic()
                rt.frames={k:(now,tuple(v)) for k,v in row(1)["banks"].items()}
                with rt.frames_lock:
                    ns["_nfw_offer"](rt)
                self.assertEqual(w.adapter_skipped,1)
                ns["_nfw_offer"](rt)
                ns["_nfw_offer"](rt)
                self.assertEqual(w.seq,1)
                deadline=time.monotonic()+3
                while w.stats.get("accepted",0)<1 and time.monotonic()<deadline:
                    time.sleep(.02)
                self.assertEqual(w.stats.get("accepted"),1)
                ns["_nfw_start"](rt)
                self.assertIs(rt._nfw_watch,w)
                self.assertFalse(ns["_nfw_summary"](rt)["write_authorized"])
            finally:
                self.assertEqual(w.close(),"complete")
            rt2=FakeRuntime()
            ns["_nfw_start"](rt2)
            self.assertTrue(rt2._nfw_watch.ready.wait(3))
            self.assertEqual(rt2._nfw_watch.state,"not_started")
            self.assertEqual(len(list((Path(d)/"capture").glob("capture-*.jsonl"))),1)

    def test_lossless_disk_event_and_previous_capture_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"capture"
            root.mkdir(mode=0o700)
            previous=root/"capture-v02.jsonl"
            previous.write_bytes(b"old-evidence\n")
            w=Worker(root,"new","test-v03")
            try:
                for t in range(1,800):
                    w.feed(row(t))
                s=w.summary()
                self.assertEqual(s["completed"],1)
                self.assertEqual(s["latest"]["duration_s"],270)
                self.assertTrue(s["latest"]["pre_covered"])
                self.assertEqual(s["latest"]["bank_gaps"],0)
                self.assertLess(len(json.dumps(report(w))),1024)
                self.assertLess(len(json.dumps(bit_report(w))),4096)
            finally:
                w.close()
            self.assertEqual(previous.read_bytes(),b"old-evidence\n")
            entries=[json.loads(x) for x in (root/"capture-new.jsonl").read_text().splitlines()]
            self.assertEqual(entries[0]["schema"],3)
            self.assertEqual(entries[-1]["kind"],"end")
            self.assertEqual(entries[-1]["completed"],1)
            restored=None
            for x in entries:
                if x["kind"]=="delta":
                    restored=decode(x["data"],restored)
                    expected=row(restored["seq"])
                    expected.pop("valid")
                    self.assertEqual(restored,expected)
            self.assertEqual(restored["seq"],760)
            self.assertLess((root/"capture-new.jsonl").stat().st_size,16*1024*1024)

    def test_gaps_duplicates_and_normal_quota(self):
        e=Events()
        for t in range(1,800):
            if t==500:continue
            e.feed(row(t))
        self.assertEqual(e.completed,0)
        self.assertEqual(e.incomplete,1)
        self.assertGreaterEqual(e.gaps,1)
        e=Events()
        a=row(1);b=row(2)
        b["stamps"]=dict(a["stamps"]);b["banks"]=a["banks"]
        e.feed(a);e.feed(b)
        self.assertEqual(e.duplicates,1)
        self.assertEqual(len(e.ring),1)
        with tempfile.TemporaryDirectory() as d:
            w=Worker(Path(d)/"capture","quota","test-quota")
            w.journal.budget=4096
            try:
                for t in range(1,800):w.feed(row(t))
                self.assertEqual(w.state,"quota_complete")
                self.assertEqual(w.committed,0)
            finally:
                w.close("capture_quota")
            p=Path(d)/"capture/capture-quota.jsonl"
            self.assertLessEqual(p.stat().st_size,4096)
            self.assertEqual(json.loads(p.read_text().splitlines()[-1])["reason"],"capture_quota")

if __name__=="__main__":
    unittest.main(verbosity=2)
