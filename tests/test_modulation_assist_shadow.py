import unittest
from copy import deepcopy
from research.modulation_assist_shadow import analyze, low_episodes, segment_rows

def row(i,hz=40,**kw):
    d=dict(at=1700000000+i*30.,mono=i*30.,valid=True,phase="co_run",
        owner="auto",preset="quiet",flimit=True,target=30.,two=32.,twi=29.8,tao=5.,
        fact=float(hz),fset=float(hz),a4a=False,issues=[],quality="qualified",
        power_status="hold",variants=0)
    d.update(kw)
    return d

def envelope(rows):
    return dict(capture_id="a"*32,session_id="b"*32,captured_at=rows[-1]["at"]+30,
                diagnostic_only=True,write_authorized=False,rows=rows)

def wave(i=0, **kw):
    return [row(i+j,hz,**kw) for j,hz in enumerate([40,40,30,24,22,20,20,22,32,40,40])]

class TestModulation(unittest.TestCase):
    def test_wave(self):
        r=analyze(envelope(wave()))
        self.assertEqual(r["groups"][0]["completed_waves"],1)
        self.assertEqual(r["episodes"][0]["observed_s"],120)
        self.assertFalse(r["episodes"][0]["stable_sufficient_low"])

    def test_stable_native_hold(self):
        r=analyze(envelope([row(i,20) for i in range(12)]))
        self.assertEqual(r["latest"]["reason"],"stable_low_native_hold")
        self.assertEqual(r["groups"][0]["stable_low_bouts"],1)
        self.assertTrue(r["episodes"][0]["left_censored"])
        self.assertTrue(r["episodes"][0]["right_censored"])

    def test_later_stable_after_early_variation(self):
        r=analyze(envelope([row(0,25),row(1,24)]+[row(i,20) for i in range(2,15)]))
        self.assertTrue(r["episodes"][0]["stable_sufficient_latest"])

    def test_low_does_not_imply_sufficient_heat(self):
        r=analyze(envelope([row(i,20,two=29.) for i in range(15)]))
        self.assertFalse(r["episodes"][0]["stable_sufficient_low"])
        self.assertEqual(r["latest"]["reason"],"supply_below_target")

    def test_invalid_breaks_both_wave_and_duration(self):
        rs=wave()
        rs[5]["valid"]=False
        r=analyze(envelope(rs))
        self.assertEqual(r["groups"][0]["completed_waves"],0)
        self.assertEqual(r["segments"],2)
        self.assertEqual(r["qualified_technical_rows"],len(rs)-1)

    def test_time_gap(self):
        rs=wave()
        for x in rs[6:]:
            x["mono"]+=100
            x["at"]+=100
        self.assertEqual(analyze(envelope(rs))["segments"],2)

    def test_clock_mismatch(self):
        rs=wave()
        for x in rs[6:]: x["at"]+=10
        self.assertEqual(analyze(envelope(rs))["segments"],2)

    def test_context_switch(self):
        rs=wave()
        for x in rs[5:]: x["target"]=29.
        r=analyze(envelope(rs))
        self.assertEqual(len(r["groups"]),2)
        self.assertEqual(sum(g["completed_waves"] for g in r["groups"]),0)

    def test_defrost_break(self):
        rs=wave()
        rs[5]["phase"]="defrost"
        self.assertEqual(analyze(envelope(rs))["segments"],2)

    def test_a4a_break(self):
        rs=wave()
        rs[5]["a4a"]=True
        self.assertEqual(analyze(envelope(rs))["segments"],2)

    def test_unqualified_zero_is_not_stop(self):
        rs=wave()
        rs[5]["fact"]=0
        self.assertEqual(analyze(envelope(rs))["segments"],2)

    def test_latest_unknown(self):
        rs=wave(); rs[-1]["valid"]=False
        self.assertEqual(analyze(envelope(rs))["latest"]["reason"],"latest_unqualified")

    def test_latest_stale(self):
        data=envelope(wave()); data["captured_at"]+=120
        self.assertEqual(analyze(data)["latest"]["reason"],"capture_latest_stale")

    def test_minimum_oscillation_review_no_write(self):
        rs=wave(0)+wave(11)+wave(22)+[row(i) for i in range(33,38)]
        r=analyze(envelope(rs))
        self.assertEqual(r["latest"]["status"],"review_only")
        self.assertEqual(r["latest"]["reason"],"recurrent_native_pattern_unclassified_at_minimum")
        self.assertFalse(r["write_authorized"]); self.assertFalse(r["intervention_authorized"])

    def test_comfort_limited_technical_only(self):
        rs=wave(0,quality="limited",issues=["indoor_unconfirmed"])
        r=analyze(envelope(rs))
        self.assertEqual(r["groups"][0]["completed_waves"],1)
        self.assertEqual(r["groups"][0]["comfort_confirmed_rows"],0)

    def test_existing_reduction_only_after_settle(self):
        rs=[row(i,preset="eco",flimit=False,power_status="review_only",variants=1) for i in range(32)]
        r=analyze(envelope(rs))
        self.assertTrue(r["latest"]["existing_power_review"])
        self.assertFalse(r["intervention_authorized"])
        self.assertEqual(analyze(envelope(rs[:20]))["latest"]["reason"],"collecting_context")

    def test_comfort_missing_never_recommends_reduction(self):
        rs=[row(i,preset="eco",flimit=False,power_status="review_only",variants=1,
                issues=["indoor_unconfirmed"],quality="limited") for i in range(32)]
        self.assertFalse(analyze(envelope(rs))["latest"]["existing_power_review"])

    def test_downramp_hold_even_existing_review(self):
        rs=[row(i,preset="eco",flimit=False,power_status="review_only",variants=1) for i in range(32)]
        rs[-2]["fact"]=rs[-2]["fset"]=35.;rs[-1]["fact"]=rs[-1]["fset"]=30.
        self.assertEqual(analyze(envelope(rs))["latest"]["reason"],"native_downramp_hold")

    def test_no_double_count_one_wave(self):
        r=analyze(envelope(wave()+[row(i) for i in range(11,45)]))
        self.assertEqual(r["groups"][0]["completed_waves"],1)

    def test_reject_unverified_or_unordered(self):
        r=envelope(wave());r["write_authorized"]=True
        with self.assertRaises(ValueError): analyze(r)
        r=envelope(wave());r["rows"][2]["at"]=r["rows"][1]["at"]
        with self.assertRaises(ValueError): analyze(r)

    def test_input_untouched(self):
        e=envelope(wave());before=deepcopy(e);analyze(e);self.assertEqual(e,before)

if __name__ == "__main__": unittest.main()
