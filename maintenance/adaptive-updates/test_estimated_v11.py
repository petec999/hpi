from test_v10_shadow import _h10_lib
from test_pilot_v9 import _h11_estimated,_h11_forecast,_h9_ledger,_h9_outcome,Pilot,NS
from pathlib import Path
import tempfile,unittest
class Estimated(unittest.TestCase):
 def setUp(self):
    self.b=dict(start=3600,issued=4000,status='shadow',q=12.,final=20.7)
    self.p=dict(origin=3600,base_issued=4000,issued=4010,heat_kwh=11.,
                off_minutes=131.,expected_stops=2.2,quality='estimated_history',
                write_authorized=False,repairs=12,missing_fact_s=14.)
 def test_valid(self):
    f=_h11_estimated(self.b,self.p)
    self.assertEqual(f['status'],'estimated_history')
    self.assertEqual(f['net_kwh'],11.)
    self.assertFalse(f['write_authorized'])
    self.assertEqual(f['off_minutes'],131.)
 def test_stale_bad_unsafe(self):
    for p in (dict(self.p,origin=7200),dict(self.p,base_issued=4001),
             dict(self.p,heat_kwh=9),dict(self.p,write_authorized=True),
             dict(self.p,quality='excluded'),dict(self.p,off_minutes=361)):
        self.assertIsNone(_h11_estimated(self.b,p))
 def test_audit_separate(self):
    with tempfile.TemporaryDirectory() as t:
        rt=NS(resume_path=Path(t)/'owner')
        f=_h11_estimated(self.b,self.p)
        _h9_ledger(rt,[('v11_estimated_forecast',3600,f)])
        r=dict(self.b,actual_kwh=10.5,actual_room=20.5,actual_liw=3,error_kwh=1.5)
        out=_h9_outcome(rt,r)
        self.assertEqual(out['estimated_v11']['error_kwh'],.5)
        self.assertNotIn('v11_error_kwh',out)
 def test_jitter(self):
    p=_h10_lib();end=6*p.H
    rows=[[[0,end,v]] for v in [0,27,28,27,7,'off','off','on','quiet','0']]
    rows[1]=[[0,p.H,27],[p.H,p.H+120007,None],[p.H+120007,end,26.9]]
    copy,log=p.training_copy(p.Trace(rows),0,end)
    self.assertAlmostEqual(copy.wi.at(p.H),26.95);self.assertEqual(len(log),1)
    rows[1]=[[0,p.H,27],[p.H,p.H+120101,None],[p.H+120101,end,26.9]]
    with self.assertRaises(ValueError):p.training_copy(p.Trace(rows),0,end)
class EstimatedControl(Pilot):
 def test_estimate_has_no_authority(self):
    f=self.j.forecast
    self.rt._h10_snapshot.update(v10_status='v9_only',v10_forecast=None,
       v10_preview=dict(origin=f['start'],base_issued=f['issued'],issued=f['issued']+5,
            heat_kwh=f['q']-.5,off_minutes=130,expected_stops=2.2,quality='estimated_history',
            write_authorized=False,repairs=6,missing_fact_s=14))
    self.qualify()
    self.cmd.assert_not_called()
    report=self.j.status()
    self.assertEqual(report['unified_forecast']['status'],'estimated_history')
    self.assertEqual(report['authoritative_heat_kwh'],f['q'])
