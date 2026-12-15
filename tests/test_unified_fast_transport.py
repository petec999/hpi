import base64
import copy
import hashlib
import json
import unittest
import zlib
from research.unified_fast_transport import _uj_native_fast_project,_uj_attach_fast,decode_transport
from research.unified_fast_packet import consume_fast_packet
from research.unified_joint_shadow import evaluate
from research.build_unified_fast_gateway import build
from adaptive.provenance_export import LEGACY
import test_unified_fast_packet as fp
NOW=fp.NOW
from test_unified_joint_shadow import fixture

def inputs():
    r,e,m=fixture()
    h=fp.Fast().fixture()
    for row in h['timeline']:
        row[LEGACY.index('power_status')]='review_only'
        row[LEGACY.index('variants')]=1
        row[LEGACY.index('frost_status')]='eligible_no_flag'
        row[LEGACY.index('frost_evaluated_at')]=row[0]
    return r,e,m,dict(unified_shadow_history=h)

def packet(x=None):
    r,e,m,d=inputs() if x is None else x
    return _uj_native_fast_project(d,m)

class Transport(unittest.TestCase):
    def test_roundtrip(self):
        x=inputs(); w=packet(x)
        self.assertTrue(w['available'])
        p=decode_transport(w)
        r=consume_fast_packet(p,NOW)
        self.assertEqual(len(r['rows']),40)
        self.assertEqual(r['rows'][-1]['at'],x[2]['unified_audit']['stop_history']['latest']['at'])
        self.assertEqual(p['captured_at'],x[2]['at'])
    def test_actual_coordinator_mismatch(self):
        x=inputs();x[2]['unified_audit']['coordination_history']['latest']['at']-=30
        self.assertEqual(packet(x)['reason'],'native_tick_mismatch')
    def test_stale(self):
        x=inputs();x[2]['at']+=80
        self.assertEqual(packet(x)['reason'],'native_sample_stale')
    def test_wrong_session(self):
        x=inputs();x[2]['unified_audit']['session_id']='c'*32
        self.assertEqual(packet(x)['reason'],'native_contract_or_session')
    def test_malformed_row(self):
        x=inputs();x[3]['unified_shadow_history']['timeline'][-1][-1]={'private':'not a row'}
        self.assertEqual(packet(x)['reason'],'native_row_shape')
    def test_no_extra_keys(self):
        x=inputs();x[3]['unified_shadow_history']['native_provenance_v1']['other_field']='not exported'
        self.assertNotIn('other_field',decode_transport(packet(x))['history']['native_provenance_v1'])
    def test_corruption(self):
        w=packet();w['sha256']='0'*64
        with self.assertRaises(ValueError):decode_transport(w)
    def test_trailing_stream(self):
        w=packet();w['data']=base64.b64encode(base64.b64decode(w['data'])+zlib.compress(b'other')).decode()
        with self.assertRaises(ValueError):decode_transport(w)
    def test_decompression_bomb(self):
        w=packet();w['data']=base64.b64encode(zlib.compress(b'A'*150000)).decode()
        with self.assertRaises(ValueError):decode_transport(w)
    def test_exact_native_verification_required(self):
        x=inputs();x[3]['unified_shadow_history']['native_provenance_v1']['timeline'][-1][10]+=80
        w=packet(x)
        self.assertTrue(w['available']) # transport producer is not qualifier
        with self.assertRaises(ValueError):consume_fast_packet(decode_transport(w),NOW)
    def test_attach_budget(self):
        r,e,m,d=inputs();m['adaptive']['experiment']={'continuous':['x'*20000],'guard':{'ok':True}}
        m['sections']['unrelated']={'value':'x'*1500}
        original=copy.deepcopy(m)
        out=_uj_attach_fast(d,m)
        self.assertTrue(out['native_fast_packet']['available'])
        self.assertEqual(out['fast_budget_omissions'],['adaptive.experiment.continuous'])
        self.assertEqual(out['adaptive']['experiment']['guard'],m['adaptive']['experiment']['guard'])
        self.assertEqual(out['sections'],m['sections']);self.assertEqual(m,original)
        self.assertLessEqual(len(json.dumps(out,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()),24000)
    def test_report_budget_fail_closed(self):
        r,e,m,d=inputs();m['sections']['unrelated']='x'*21700
        out=_uj_attach_fast(d,m)
        self.assertFalse(out.get('native_fast_packet',{}).get('available',False))
        self.assertEqual(out['sections'],m['sections'])
    def test_joint_uses_report_packet(self):
        r,e,m,d=inputs()
        for row in r['rows']:row['at']-=120
        r['captured_at']-=120;e['window_end']=NOW-180
        m['native_fast_packet']=_uj_native_fast_project(d,m)
        out=evaluate(r,e,m,NOW)
        self.assertEqual(out['selected_review'],'power')
        self.assertEqual(out['sources']['live_source'],'verified_fast_history_packet_v1')
    def test_joint_cross_read_packet(self):
        r,e,m,d=inputs()
        m['native_fast_packet']=_uj_native_fast_project(d,m)
        m['at']+=1
        out=evaluate(r,e,m,NOW)
        self.assertIn('fast_transport_unconfirmed',out['blockers'])
        self.assertIsNone(out['selected_review'])
    def test_builder_refuses_unreviewed(self):
        with self.assertRaises(ValueError):build(b'print(123)')

if __name__=='__main__':unittest.main()
