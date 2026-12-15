import copy
import unittest
try:
    from adaptive import provenance_export as p
    from adaptive import native_provenance as n
    from research.unified_fast_packet import build_fast_packet,consume_fast_packet
except ImportError:
    p=n=None

NOW=1800001000.
@unittest.skipIf(p is None,"requires pinned Unified Native Evidence v0.6.1 verifier")
class Fast(unittest.TestCase):
    def fixture(self):
        rs=[];ns=[]
        for i in range(40):
            at=NOW-10-(39-i)*30;mono=1000+i*30.
            row=dict(at=at,phase="co_run",quality="qualified",power_status="hold",power_reason="hold",variants=0,
                two=31.5,twi=29.8,target=30.,fact=40.,fset=40.,tao=5.,indoor=20.,a4a=False,issues=[])
            rs.append([row.get(k) for k in p.LEGACY])
            ns.append([at,mono,"confirmed","same_native_frame_set","auto","eco",False,30.,30.,mono+.1,mono-1,mono-1,mono-1,mono-1])
        return dict(version="0.3",diagnostic_only=True,write_authorized=False,columns=list(p.LEGACY),timeline=rs,
            native_provenance_v1=dict(schema=1,status="available",diagnostic_only=True,write_authorized=False,source=n.SOURCE,
                session_id="a"*32,columns=list(n.COLUMNS),samples=len(ns),timeline=ns))
    def test_valid(self):
        h=self.fixture();original=copy.deepcopy(h)
        packet=build_fast_packet(h,NOW)
        replay=consume_fast_packet(packet,NOW)
        self.assertEqual(len(replay["rows"]),40)
        self.assertEqual(replay["session_id"],"a"*32);self.assertEqual(h,original)
        self.assertFalse(packet["write_authorized"])
    def test_digest_mutation(self):
        packet=build_fast_packet(self.fixture(),NOW)
        packet["history"]["timeline"][-1][8]+=1
        with self.assertRaises(ValueError):consume_fast_packet(packet,NOW)
    def test_stale(self):
        packet=build_fast_packet(self.fixture(),NOW)
        with self.assertRaises(ValueError):consume_fast_packet(packet,NOW+66)
    def test_unqualified_evidence_preserved(self):
        h=self.fixture();r=h["native_provenance_v1"]["timeline"][-1]
        h["native_provenance_v1"]["timeline"][-1]=n.empty(r[0],r[1])
        replay=consume_fast_packet(build_fast_packet(h,NOW),NOW)
        self.assertFalse(replay["rows"][-1]["valid"])
    def test_wrong_native_stamps(self):
        h=self.fixture();h["native_provenance_v1"]["timeline"][-1][10]+=80
        with self.assertRaises(ValueError):build_fast_packet(h,NOW)
    def test_reused_frames(self):
        h=self.fixture();r=h["native_provenance_v1"]["timeline"]
        r[-1][10:]=r[-2][10:]
        with self.assertRaises(ValueError):build_fast_packet(h,NOW)
    def test_join_slow_and_fast_sources(self):
        from test_unified_joint_shadow import fixture
        from research.unified_joint_shadow import evaluate
        r,e,m=fixture()
        # Old capture is separate, same session and still spans the slow window.
        for row in r["rows"]:row["at"]-=120
        r["captured_at"]-=120;e["window_end"]=NOW-180
        h=self.fixture()
        # Make local current evidence compatible with the fixture's ongoing context.
        for row in h["timeline"]:
            row[p.LEGACY.index("power_status")]="review_only"
            row[p.LEGACY.index("variants")]=1
            row[p.LEGACY.index("frost_status")]="eligible_no_flag"
            row[p.LEGACY.index("frost_evaluated_at")]=row[0]
        packet=build_fast_packet(h,NOW)
        x=evaluate(r,e,m,NOW,packet)
        self.assertNotIn("native_sample_not_current",x["blockers"])
        self.assertNotIn("native_tick_not_aligned",x["blockers"])
        self.assertEqual(x["sources"]["live_source"],"verified_fast_history_packet_v1")
        self.assertEqual(x["selected_review"],"power")

if __name__=="__main__":unittest.main()
