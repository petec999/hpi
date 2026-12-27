"""Pure offline tests with synthetic spans. No connection to HA or serial hardware."""
import ast, math, time, threading, json, unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch,MagicMock
path=Path(__file__).with_name('_hpi_adaptive_runtime.py')
tree=ast.parse(path.read_bytes())
tree.body=[node for node in tree.body if getattr(node,'name','').startswith(('_h11','_h10','_H10','_h9_','_ac03_num'))]
exec(compile(tree,str(path),'exec'))

class Shadow(unittest.TestCase):
    def setUp(self):
        self.p=p=_h10_lib()
        self.t=t=1800000000000
        self.lib=_h9_library('sensor.test_indoor')
        self.rows=[[[t-7*p.H,t+6*p.H,x]] for x in [20,27,29,27,6,'off','off','on','quiet','0']]
        self.rows[0]=[[t-7*p.H,t,20],[t,t+p.M,40],[t+p.M,t+6*p.H,0]]
        self.tr=p.Trace(self.rows)
        self.w=dict(cutoff=t,stop=dict(logit=True,bias=0,coefficients={}))
    def test_pulse(self):
        t=self.t;p=self.p
        self.assertEqual(list(self.tr.boosts(t-p.M,t+p.M)),[(t,t)])
        out=p.predict_stop(self.tr,t,t,self.w)
        self.assertFalse(out['write_authorized'])
        self.assertEqual(out['oil_return'],'unknown')
        self.assertEqual(self.tr.label(t),1)
        self.assertEqual(self.tr.duty(t,t+6*p.H),(359,1))
        self.rows[0][-1][-1]=20
        self.assertEqual(p.predict_stop(p.Trace(self.rows),t,t,self.w),out)
        self.assertEqual(p.Trace(self.rows).label(t),0)
    def test_gap_and_mode(self):
        self.rows[0][0][1]-=1
        self.assertFalse(list(self.p.Trace(self.rows).boosts(self.t-100,self.t+1)))
        self.rows[5][0][-1]='on'
        with self.assertRaises(ValueError):self.p.Trace(self.rows).six(self.t)
    def test_future_and_exclusion(self):
        with self.assertRaises(ValueError):self.p.predict_stop(self.tr,self.t,self.t,dict(self.w,cutoff=self.t+1))
        out=self.p.enrich(dict(status='out_of_domain'),self.tr,self.w)
        self.assertEqual(out['pulse_status'],'base_excluded')
        self.assertFalse(out['write_authorized'])
    def test_models(self):
        rows=[dict(x=i,stop=int(i>0),y=2*i+1) for i in range(-10,11)]
        self.assertAlmostEqual(self.p.score(_h10_fit(rows,['x'],'y',21),dict(x=1)),2)
        fit=_h10_fit(rows,['x'],'stop',4)
        self.assertGreater(self.p.score(fit,dict(x=10)),.5)
        self.assertLess(self.p.score(fit,dict(x=-10)),.5)
    def test_observe_only(self):
        pilot=NS(fit_state='excluded_lew_or_zero_liw',forecast=None,_h10_history=(self.t//1000,{}))
        rt=NS(_h9_pilot=pilot,g={})
        job=_H10Shadow(rt)
        job.weights=self.w
        with patch.dict(globals(),_h10_trace=lambda *args:(self.tr,0)),patch.object(time,'time',return_value=self.t/1000+100):
            job.step(self.lib,self.p)
        self.assertIsNone(job.summary['forecast'])
        self.assertTrue(job.summary['pulse']['delayed'])
        self.assertFalse(job.summary['write_authorized'])
        self.assertEqual(pilot.fit_state,'excluded_lew_or_zero_liw')
        self.assertIsNone(pilot.forecast)
    def test_request(self):
        rt=NS(g={'requests':MagicMock()},_indoor_event=NS(_minus_ha_probe=('test',{})))
        post=rt.g['requests'].post
        post.return_value.__enter__.return_value.json.return_value={'service_response':{'truncated':True}}
        with self.assertRaises(ValueError):_h10_read(rt,self.lib,self.p,self.t,self.t+100)
        self.assertTrue(post.call_args[0][0].endswith('/recorder/get_history?return_response'))
        self.assertFalse(post.call_args[1]['json']['allow_truncation'])
        self.assertFalse(post.call_args[1]['allow_redirects'])
    def test_allowed_forecast_keeps_base(self):
        p=self.p
        hour=self.t//1000
        base=dict(start=hour,status='shadow',q=12.,mean_out=6.)
        pilot=NS(fit_state='shadow',forecast=base.copy(),_h10_history=(hour,{}))
        job=_H10Shadow(NS(_h9_pilot=pilot,g={}))
        constant=lambda v:dict(logit=False,bias=v,coefficients={})
        job.weights=dict(self.w,off=constant(70),count=constant(2),residual=constant(6))
        with patch.dict(globals(),_h10_trace=lambda *args:(self.tr,0)),patch.object(time,'time',return_value=hour+450):
            job.step(self.lib,p)
            self.assertEqual(job.summary['forecast']['experimental_kwh'],13.5)
            self.assertEqual(job.summary['forecast']['off_minutes'],70)
            self.assertEqual(job.summary['forecast']['expected_stops'],2)
            self.assertEqual(pilot.forecast,base)
            pilot.fit_state='excluded_lew_or_zero_liw'
            job.step(self.lib,p)
            self.assertIsNone(job.summary['forecast'])
