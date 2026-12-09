"""Synthetic diagnostics; no HA, GPIO or RS485 access."""
import json
import runpy
import unittest
from pathlib import Path
from unittest.mock import patch
from adaptive.diagnostic_advisors import (
    DiagnosticAdvisors, defrost_cycles, frost_report, replay, energy_window, record, report
)

ROOT=Path(__file__).resolve().parents[1]

def row(t,phase="co_run",**kw):
    d=dict(mono=t,at=1700000000+t,valid=True,phase=phase,owner="auto",
           target=31,two=33,twi=30,fact=55,fset=55,tao=0,evap=-4,
           preset="quiet",flimit=False,meter_generation=0,issues=[])
    d.update(kw)
    return d

def interval(t,e=.01,q=.035,dt=30,group="co_run"):
    return (t,group,"quiet / FLimit OFF",dt,e,q,1700000000+t,None,q,None)

class AdvisorTests(unittest.TestCase):
    def test_quality_gaps_retention_and_stale(self):
        h=DiagnosticAdvisors()
        for t in (0,30,120):
            h.add(row(t,issues=["meter_unconfirmed"]))
        a=h.report(120)
        self.assertEqual(a["quality"]["gaps"],1)
        self.assertEqual(a["quality"]["counts"]["meter_unconfirmed"],3)
        self.assertIsNone(h.report(186)["latest"])
        self.assertFalse(h.report(90000)["available"])
        for t in range(3000,3000+30*3000,30):
            h.add(row(t))
        self.assertLessEqual(len(h.rows),2880)
        json.dumps(h.report(t),allow_nan=False)

    def test_replay_baseline_and_reduction(self):
        post=[row(t) for t in range(0,331,30)]
        post += [row(t,fact=45,fset=45) for t in range(360,571,30)]
        a=replay(post,dict(twi=30,tao=0,target=31),0,True)[0]
        self.assertEqual(a["status"],"observed_reduction")
        self.assertEqual(a["lead_seconds"],60)
        self.assertEqual(replay(post,None,0,True)[0]["status"],"missing_baseline")
        low=[row(t,twi=28.8) for t in range(0,631,30)]
        self.assertTrue(all(x["candidate_at"] is None for x in replay(low,dict(twi=30,tao=0,target=31),0,False)))
        self.assertEqual(replay(post[:11],dict(twi=30,tao=0,target=31),0,False)[0]["status"],"censored")

    def test_defrost_cycles_no_gap_bridge(self):
        a=[row(t) for t in range(0,331,30)]
        a += [row(t,"defrost",fact=80,fset=80) for t in range(360,631,30)]
        a += [row(t) for t in range(660,1021,30)]
        d=defrost_cycles(a)[0]
        self.assertTrue(d["onset_known"])
        self.assertEqual(d["baseline"]["twi"],30)
        self.assertEqual(d["two_recovered_seconds"],0)
        self.assertFalse(d["closed"])
        self.assertEqual(defrost_cycles(a[:21]+[row(1200)]),[])

    def test_frost_requires_exact_meter_and_matched_conditions(self):
        a=[row(t) for t in range(0,301,30)]
        a += [row(t,evap=-8,two=32,twi=30) for t in range(330,631,30)]
        # First window 3.5 COP; second 2.5 COP. Both use measured counter deltas.
        intervals=[interval(t) for t in range(30,301,30)]
        intervals += [interval(t,q=.025) for t in range(330,631,30)]
        f=frost_report(a,intervals,True)
        self.assertEqual(f["eligible_windows"],2)
        self.assertEqual(f["events"][0]["kind"],"evaporator_degradation_candidate")
        self.assertEqual(frost_report(a,intervals,False)["eligible_windows"],0)
        self.assertIsNone(energy_window(a[:11],intervals[1:],True))
        self.assertEqual(frost_report(a[:11]+[dict(r,tao=3) for r in a[11:]],intervals,True)["events"],[])
        self.assertIsNone(energy_window(a[:11],[interval(t,e=-.01) for t in range(30,301,30)],True))

    def test_packaged_with_runtime(self):
        installer=(ROOT/"install-adaptive-preview.sh").read_text()
        files=installer.split("FILES=(",1)[1].split(")",1)[0].split()
        self.assertIn("adaptive/diagnostic_advisors.py",files)
        self.assertTrue(all((ROOT/p).is_file() for p in files))

    def test_fault_isolation_and_ui(self):
        class Broken:
            @property
            def frames_lock(self): raise RuntimeError()
        b=Broken()
        record(b,1)
        self.assertIs(report(b)["available"],False)
        p=runpy.run_path(str(ROOT/"tools/patch-adaptive-preview.py"))
        html='<article id="curve-advice"></article><script>function paint(d){}</script>'
        out=p["diagnostic_advisors_ui"](html)
        self.assertEqual(out.count('id="diagnostic-advisors"'),1)
        self.assertEqual(out.count('daPaint(d.diagnostic_advisors);'),1)
        self.assertEqual(p["diagnostic_advisors_ui"](out),out)
        self.assertNotIn("fetch(",out)
