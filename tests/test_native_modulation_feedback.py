import unittest
from datetime import datetime,timezone
from research.native_modulation_feedback import *

def iso(t):return datetime.fromtimestamp(1700000000+t,timezone.utc).isoformat()
def seg(a,b,v):return dict(start=iso(a),end=iso(b),state=str(v))
def make():
    f=[seg(0,120,40),seg(120,180,30),seg(180,300,20),seg(300,330,30),seg(330,490,40),seg(490,510,30)]
    h={FSET:f,FACT:f,TWO:[seg(0,510,31.5)],TWI:[seg(0,510,29.9)],TAO:[seg(0,510,5)],
       CURVE:[seg(0,510,30)],PRESET:[seg(0,510,"quiet")],MODE:[seg(0,510,"manual")],
       FLIMIT:[seg(0,510,"on")],**{k:[seg(0,510,v)] for k,v in GATES.items()}}
    return [{"histories":[h]}]
def history(d):return d[0]["histories"][0]

class Tests(unittest.TestCase):
    def test_wave(self):
        r=analyze(make())
        self.assertEqual(len(r["episodes"]),1)
        self.assertEqual(r["episodes"][0]["low_s"],120)
        self.assertEqual(r["episodes"][0]["low_exit_to_high_s"],30)
        self.assertEqual(len(r["local_ascents"]),1)
        self.assertFalse(r["intervention_authorized"])
        self.assertEqual(r["episodes"][0]["oil_return"],"unconfirmed")

    def test_context_switch_high_plateau(self):
        d=make();history(d)[CURVE]=[seg(0,350,29),seg(350,510,30)]
        r=analyze(d)
        self.assertEqual(len(r["episodes"]),0)
        self.assertEqual(len(r["local_ascents"]),1)
        self.assertEqual(r["local_ascents"][0]["target_c"],29)

    def test_context_switch_during_ascent(self):
        d=make();history(d)[CURVE]=[seg(0,310,29),seg(310,510,30)]
        r=analyze(d)
        self.assertEqual(len(r["episodes"]),0)
        self.assertEqual(len(r["local_ascents"]),0)

    def test_gate_off(self):
        d=make();history(d)["binary_sensor.haierpi_defrost"]=[seg(0,250,"off"),seg(250,260,"on"),seg(260,510,"off")]
        self.assertEqual(len(analyze(d)["episodes"]),0)
        self.assertEqual(len(analyze(d)["local_ascents"]),0)

    def test_actual_stop(self):
        d=make();history(d)[FACT]=[seg(0,250,20),seg(250,260,0),seg(260,510,40)]
        self.assertEqual(len(analyze(d)["episodes"]),0)

    def test_trace_gap(self):
        d=make();history(d)[TWO]=[seg(0,200,31.5),seg(201,510,31.5)]
        with self.assertRaises(ValueError):analyze(d)

    def test_unknown_trace(self):
        d=make();del history(d)[TWI]
        with self.assertRaises(ValueError):analyze(d)

    def test_unavailable_curve(self):
        d=make();history(d)[CURVE]=[seg(0,510,"unavailable")]
        self.assertEqual(len(analyze(d)["episodes"]),0)

    def test_unknown_mode(self):
        d=make();history(d)[MODE]=[seg(0,510,"unknown")]
        self.assertEqual(len(analyze(d)["local_ascents"]),0)

    def test_split_identical_state_merges(self):
        t=Trace([seg(0,50,20),seg(50,100,20),seg(100,110,21)])
        self.assertEqual(len(t.rows),2)
        self.assertEqual(t.rows[0][1]-t.rows[0][0],100)

    def test_boundary_censor(self):
        r=analyze(make())
        self.assertTrue(r["exact_plateaus"][0]["boundary_censored"])
        self.assertTrue(r["episodes"][0]["high_left_censored"])

    def test_no_future_value_used_as_prior(self):
        d=make();history(d)[TWO]=[seg(0,301,31.5),seg(301,510,33.0)]
        a=analyze(d)["local_ascents"][0]["two_state"]
        self.assertEqual(a["previous"],31.5)
        self.assertEqual(a["next"],33.0)
        self.assertFalse(a["previous_change_observed"])

if __name__=="__main__":unittest.main()
