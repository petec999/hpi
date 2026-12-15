import copy
import unittest
from research.unified_joint_shadow import evaluate

NOW=1800001000.
SESSION="a"*32
CAPTURE="b"*32

def passive(**k):
    return dict(diagnostic_only=True,write_authorized=False,intervention_authorized=False,**k)

def fixture():
    rows=[]
    for i in range(32):
        at=NOW-10-(31-i)*30
        rows.append(dict(at=at,mono=1000+i*30.,valid=True,phase="co_run",quality="qualified",issues=[],
            owner="auto",preset="eco",flimit=False,target=30.,two=31.5,twi=29.8,tao=5.,fact=40.,fset=40.,
            a4a=False,power_status="review_only",power_reason="qualified",variants=1,
            curve_status="hold",curve_reason="same",frost_status="eligible_no_flag",frost_evaluated_at=at))
    r=dict(capture_id=CAPTURE,session_id=SESSION,captured_at=NOW-5,rows=rows,
        diagnostic_only=True,write_authorized=False)
    e=passive(as_of=NOW-5,window_end=NOW-60,native_verified=True,collector_verified=True,
        native_capture_id=CAPTURE,native_session=SESSION,supervisor_coverage_confirmed=True,
        energy_windows=12,active_co_windows=12,native_target_windows=12,strict_room_windows=12,gains_screened=True,
        comfort_curve_shadow=passive(status="hold",available=True),
        comfort_coordination=passive(status="hold"),
        thermal_demand_shadow=passive(status="hold"))
    tick=rows[-1]["at"]
    m=dict(at=NOW-5,report_revision="unified_audit_v01",
        adaptive=dict(control="auto",ready=True,pending=False,fault=None,mode="eco",relay="0",curve=30.),
        values=dict(defrost=False,fact=40.,fset=40.,two=31.5,twi=29.8),
        frames=dict(r141=dict(fresh=True,age_s=1.),r241=dict(fresh=True,age_s=1.)),
        sections=dict(defrost_trace=dict(active=False,latest=[dict(end=NOW-1000,reason="complete")]),
                      heater_counter=dict(state=False,connection="disconnected")),
        unified_audit=passive(available=True,session_id=SESSION,
            coordination_history=dict(available=True,latest=dict(at=tick,status="review_only",priority="power",power_status="review_only",reason="power_evidence_only")),
            stop_history=dict(available=True,latest=dict(at=tick,status="hold",reason="stop_not_in_horizon",frequency_variable=False,frequency_ramp_down=False))))
    return r,e,m

class Joint(unittest.TestCase):
    def run_(self,r,e,m,**kw):return evaluate(r,e,m,NOW,**kw)
    def test_existing_power_review_only(self):
        x=self.run_(*fixture())
        self.assertEqual(x["selected_review"],"power")
        self.assertEqual(x["status"],"review_only")
        self.assertFalse(x["write_authorized"]);self.assertFalse(x["intervention_authorized"])

    def test_supervisor_missing(self):
        r,e,m=fixture();e["supervisor_coverage_confirmed"]=False
        x=self.run_(r,e,m)
        self.assertEqual(x["status"],"hold");self.assertIn("independent_supervisor_evidence_missing",x["blockers"])
        self.assertIsNone(x["selected_review"])

    def test_energy_or_comfort_missing(self):
        r,e,m=fixture();e["energy_windows"]=None;e["strict_room_windows"]=0
        self.assertIn("energy_windows_incomplete",self.run_(r,e,m)["blockers"])
        self.assertIn("room_comfort_unconfirmed",self.run_(r,e,m)["blockers"])

    def test_session_mismatch(self):
        r,e,m=fixture();m["unified_audit"]["session_id"]="c"*32
        self.assertIn("native_session_mismatch",self.run_(r,e,m)["blockers"])

    def test_mixed_capture(self):
        r,e,m=fixture();e["native_capture_id"]="d"*32
        self.assertIn("external_capture_or_window_unconfirmed",self.run_(r,e,m)["blockers"])

    def test_stale_native_tick(self):
        r,e,m=fixture()
        for row in r["rows"]:row["at"]-=120
        self.assertIn("native_sample_not_current",self.run_(r,e,m)["blockers"])
        self.assertIn("native_tick_not_aligned",self.run_(r,e,m)["blockers"])

    def test_different_tick_not_allowed(self):
        r,e,m=fixture();m["unified_audit"]["coordination_history"]["latest"]["at"]-=30
        self.assertIn("native_tick_not_aligned",self.run_(r,e,m)["blockers"])

    def test_defrost_protection(self):
        r,e,m=fixture();m["values"]["defrost"]=True
        self.assertIn("defrost_active_or_unknown",self.run_(r,e,m)["blockers"])

    def test_post_defrost(self):
        r,e,m=fixture();m["sections"]["defrost_trace"]["latest"][0]["end"]=NOW-200
        self.assertIn("post_defrost_settling",self.run_(r,e,m)["blockers"])

    def test_aux_and_frost(self):
        r,e,m=fixture();m["sections"]["heater_counter"]["state"]=True;r["rows"][-1]["frost_status"]="candidate_recent_window"
        x=self.run_(r,e,m)
        self.assertIn("auxiliary_heat_or_unknown",x["blockers"]);self.assertIn("frost_evidence_missing_or_flagged",x["blockers"])

    def test_native_ramp_veto(self):
        r,e,m=fixture();m["unified_audit"]["stop_history"]["latest"]["frequency_ramp_down"]=True
        self.assertIn("review_vs_native_modulation_or_protection",self.run_(r,e,m)["conflicts"])

    def test_two_review_conflict(self):
        r,e,m=fixture();e["comfort_coordination"].update(status="review_only",reason="strict_comfort_candidate_for_review",candidate_curve_c=31)
        self.assertIn("power_vs_comfort_curve",self.run_(r,e,m)["conflicts"])

    def test_no_review_at_minimum(self):
        r,e,m=fixture()
        for row in r["rows"]:row.update(preset="quiet",flimit=True)
        m["adaptive"].update(mode="quiet",relay="1")
        self.assertIn("power_reduction_at_minimum",self.run_(r,e,m)["conflicts"])

    def test_curve_review_existing_only(self):
        r,e,m=fixture()
        for row in r["rows"]:row.update(power_status="hold",variants=0)
        m["unified_audit"]["coordination_history"]["latest"].update(status="hold",priority="hold",power_status="hold",reason="comfort_floor")
        e["comfort_coordination"].update(status="review_only",reason="strict_comfort_candidate_for_review",candidate_curve_c=31)
        e["comfort_curve_shadow"].update(available=True,native_curve_c=30,strict=dict(status="review_only"))
        x=self.run_(r,e,m)
        self.assertEqual(x["selected_review"],"curve_comfort")
        self.assertFalse(x["write_authorized"])

    def test_no_review_when_gains_unknown(self):
        r,e,m=fixture();e["gains_screened"]=False
        self.assertIn("unmeasured_gains_unconfirmed",self.run_(r,e,m)["blockers"])

    def test_no_mutation(self):
        t=fixture();before=copy.deepcopy(t);self.run_(*t);self.assertEqual(t,before)

    def test_malformed_fast_packet(self):
        t=fixture()
        self.assertIn("fast_native_packet_unconfirmed",self.run_(*t,fast_packet={})["blockers"])

if __name__=="__main__":unittest.main()
