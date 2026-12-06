"""Read-only report contracts and exact UI insertion; no device access."""
import json
import runpy
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from adaptive.live_runtime import CurveShadowReport, _ac04_record, _ac04_report, _AC04_MAX

ROOT=Path(__file__).resolve().parents[1]

def status(t,raw=31,virtual=31,reason='hold_band',other=None):
    v={'reason':reason,'shadow_target':virtual,'candidate':None,'write_authorized':False}
    v.update(observed_at=t,raw_base=raw,native_curve=raw,confirmed_r101=raw,outside=0,
             two=33,twi=30,fact=45,fset=45,
             variants={k:dict(reason=reason,shadow_target=virtual if other is None else other,
                            candidate=None,write_authorized=False) for k in
                       ('time_only','hysteresis_unbounded')})
    return v

class ShadowReportTests(unittest.TestCase):
    def setUp(self):
        self.r=CurveShadowReport()
    def feed(self,t,**kwargs):
        self.r.add(t,1700000000+t,status(t,**kwargs))
    def test_matched_changes_not_candidates_or_seeds(self):
        self.feed(0,reason='seed')
        self.feed(30,raw=32)
        self.feed(60,raw=31)
        self.feed(90,raw=32,virtual=32,reason='shadow_band_changed',other=31)
        a=self.r.summary(90)
        self.assertEqual(a['paired_seconds'],90)
        self.assertEqual(a['changes'],dict(native_curve=3,shadow=1,time_only=0,hysteresis_unbounded=0))
        self.feed(120,raw=31,virtual=31,reason='seed')
        self.assertEqual(self.r.summary(120)['changes'],a['changes'])
    def test_block_gap_and_stale_report(self):
        self.feed(0)
        self.feed(30,reason='protected_or_pending')
        self.feed(60,reason='protected_or_pending')
        self.feed(90,raw=32,virtual=32)
        self.feed(200,raw=31,virtual=31)
        a=self.r.summary(200)
        self.assertEqual(a['changes']['native_curve'],0)
        self.assertEqual(a['paired_seconds'],0)
        self.assertEqual(a['blocked_seconds'],{'protected_or_pending':30})
        self.assertEqual(a['gap_seconds'],110)
        self.assertEqual(a['eligible_samples'],3)
        self.assertEqual(a['events'][1]['shadow'],None)
        self.assertEqual(self.r.summary(200+86401)['samples'],0)
    def test_invalid_or_partial_status(self):
        self.r.add(0,1700000000,{})
        s=status(30);s['confirmed_r101']=32
        self.r.add(30,1700000030,s)
        s=status(60);s['variants'].pop('time_only')
        self.r.add(60,1700000060,s)
        self.assertEqual(self.r.summary(60)['eligible_samples'],0)
        self.assertTrue(all(x['shadow'] is None for x in self.r.rows))
        self.r.add(60,1700000060,status(60))
        self.assertEqual(len(self.r.rows),3)
    def test_chart_and_retention(self):
        for t in range(0,600,30):self.feed(t)
        a=self.r.summary(600)
        self.assertEqual(len(a['chart']),2)
        self.assertTrue(all(x['shadow']==31 for x in a['chart']))
        self.assertIsNone(self.r.summary(570)['chart'][-1]['shadow'])
        self.feed(600,reason='not_running')
        for t in range(630,900,30):self.feed(t)
        self.assertIsNone(self.r.summary(900)['chart'][-1]['shadow'])
        for t in range(900,900+30*(_AC04_MAX+50),30):self.feed(t)
        a=self.r.summary(t)
        self.assertLessEqual(a['samples'],_AC04_MAX)
        self.assertLessEqual(len(a['chart']),289)
        self.assertLessEqual(len(a['events']),60)
        json.dumps(a,allow_nan=False)
    def test_readonly_and_failure_isolation(self):
        runtime=SimpleNamespace(_ac03_status=status(1000),g={'unchanged':True})
        with patch('adaptive.live_runtime._ac03_time.time',return_value=1700000000),patch('adaptive.live_runtime._ac03_time.monotonic',return_value=1000):
            _ac04_record(runtime,1000)
            a=_ac04_report(runtime)
            self.assertEqual(a['samples'],1)
            self.assertIs(a['write_authorized'],False)
            a['changes']['native_curve']=99
            self.assertEqual(_ac04_report(runtime)['changes']['native_curve'],0)
            self.assertEqual(runtime.g,{'unchanged':True})
            with patch.object(runtime._ac04_history,'add',side_effect=ValueError):
                _ac04_record(runtime,1030)
            with patch.object(runtime._ac04_history,'summary',side_effect=ValueError):
                self.assertFalse(_ac04_report(runtime)['available'])
    def test_ui_idempotent(self):
        p=runpy.run_path(str(ROOT/'tools/patch-adaptive-preview.py'))
        for report,stub,ident,hook in [(False,'<p id="am-reason">old</p><script>function amPaint(a){}</script>','ac04-live','ac04Live(a);'),
                                       (True,'<article id="curve-advice"></article><script>function paint(d){}</script>','curve-shadow-report','ac04Report(d.curve_shadow_report);')]:
            f=p['curve_shadow_report_ui'];out=f(stub,report)
            self.assertEqual(out.count('id="'+ident+'"'),1)
            self.assertEqual(out.count(hook),1)
            self.assertEqual(f(out,report),out)
            self.assertNotIn('fetch(',out)
