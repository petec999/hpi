from test_pilot_v9 import _h11_forecast,_h9_ledger,_h9_outcome,Pilot,NS
from pathlib import Path
import tempfile,unittest
class Unified(unittest.TestCase):
    def setUp(self):
        self.b=dict(start=3600,issued=4000,status='shadow',q=12.,final=20.7)
        self.x=dict(start=3600,base_issued=4000,issued=4010,experimental_kwh=11.,
                    v9_kwh=12.,off_minutes=130.,expected_stops=2.2)
    def test_corrected_once(self):
        f=_h11_forecast(self.b,self.x)
        self.assertEqual(f['status'],'complete')
        self.assertEqual(f['net_kwh'],11.)
        self.assertAlmostEqual(f['mean_kw'],11/6)
        self.assertEqual(f['components']['modulation_residual_kwh'],-1.)
        self.assertEqual(f['off_minutes'],130.)
        self.assertEqual(f['final_room'],20.7)
    def test_incomplete_is_thermal_only(self):
        for x in (None,dict(self.x,base_issued=3999),dict(self.x,start=7200),
                  dict(self.x,issued=3990),dict(self.x,experimental_kwh=10.4),
                  dict(self.x,experimental_kwh=float('nan')),dict(self.x,expected_stops=-1),
                  dict(self.x,off_minutes=361),dict(self.x,v9_kwh=13)):
            with self.subTest(x=x):
                f=_h11_forecast(self.b,x)
                self.assertEqual(f['status'],'thermal_only');self.assertEqual(f['net_kwh'],12.)
                self.assertIsNone(f['off_minutes'])
        self.assertIsNone(_h11_forecast(dict(self.b,status='excluded'),self.x))
    def test_first_complete_immutable_across_restart(self):
        with tempfile.TemporaryDirectory() as t:
            rt=NS(resume_path=Path(t)/'owner')
            f=_h11_forecast(self.b,self.x)
            _h9_ledger(rt,[('v11_forecast',3600,f),('v11_forecast',3600,dict(f,issued=4100,net_kwh=11.2))])
            r=dict(self.b,issued=4100,actual_kwh=10.5,actual_room=20.5,actual_liw=3,error_kwh=1.5)
            out=_h9_outcome(rt,r)
            self.assertEqual(out['v11_issued'],4000)
            self.assertEqual(out['v11_error_kwh'],.5)
class UnifiedActuator(Pilot):
    def test_authoritative_result_used_in_lease(self):
        self.rt._h10_snapshot['v10_forecast']['experimental_kwh']=12.
        self.activate()
        self.assertEqual(self.j.row['q'],12.)
        self.assertEqual(self.j.row['decision']['forecast']['net_kwh'],12.)
        self.assertEqual(self.j.status()['heat_kwh'],12.)
        self.assertEqual(self.j.status()['thermal_heat_kwh'],13.)
    def test_incompatible_forecast_does_not_write(self):
        self.rt._h10_snapshot['v10_forecast']['experimental_kwh']=11.4
        self.qualify()
        self.cmd.assert_not_called()
    def test_unavailable_modulation_falls_back_no_down(self):
        self.rt._h10_snapshot['v10_forecast']=None
        self.qualify()
        self.cmd.assert_not_called()
        self.assertEqual(self.j.status()['unified_forecast']['status'],'thermal_only')
if __name__=='__main__':unittest.main()
