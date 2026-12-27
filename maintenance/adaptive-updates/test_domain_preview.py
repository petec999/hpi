from test_pilot_v9 import _h9_domain,_h9_score_domain,_h11_forecast,_h9_join
import unittest
class Domain(unittest.TestCase):
 def setUp(self):
    self.p=dict(status='out_of_domain',raw_kwh=12.,raw_room_C=21.,extrapolation={'room_change':dict(relative=.1)})
    self.f=dict(start=3600,issued=4000,status='out_of_domain',q=None,final=None,domain_preview=_h9_domain(self.p,3600,4000))
 def test_no_control(self):
    self.assertFalse(self.f['domain_preview']['write_authorized'])
    self.assertIsNone(_h11_forecast(self.f,None))
    self.assertIsNone(_h9_join(self.f,None))
 def test_distance(self):
    self.p['extrapolation']['room_change']['relative']=.5
    self.assertLess(_h9_domain(self.p,3600,4000)['support'],self.f['domain_preview']['support'])
 def test_bad_number(self):
    self.assertIsNone(_h9_domain(dict(self.p,raw_kwh=float('nan')),3600,4000))
 def test_regular(self):
    self.assertIsNone(_h9_domain(dict(self.p,status='shadow'),3600,4000))
 def test_outcome(self):
    f=dict(self.f,actual_kwh=13.,actual_liw=3.)
    self.assertEqual(_h9_score_domain(f)['error_kwh'],-1)
    self.assertIsNone(_h9_score_domain(dict(f,actual_liw=0)))
    self.assertIsNone(_h9_score_domain(dict(f,start=7200)))
    self.assertIsNone(_h9_score_domain(self.f))
