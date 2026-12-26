"""Offline regression tests for the shared archive. No live telemetry or network access."""
from test_pilot_v9 import _h9_import, _h9_join, _h9_ledger, _h9_outcome, _H9Pilot
from types import SimpleNamespace as NS
from pathlib import Path
import tempfile, sqlite3, json, base64, unittest

class JoinedHistory(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.rt=NS(resume_path=self.root/'owner')
        self.p=self.root/'.adaptive-v9-forecasts-1.json'
        self.db=self.root/'.adaptive-joined-1.sqlite3'
        self.f=dict(start=3600,issued=4000,status='shadow',q=14.44,final=21.)
        self.x=dict(start=3600,issued=4010,base_issued=4000,v9_kwh=14.44,
                    off_minutes=128,expected_stops=2.2,experimental_kwh=14.)
    def test_import_idempotent(self):
        rows=[dict(self.f,start=3600*i) for i in range(200)]
        self.p.write_text(json.dumps(rows,indent=2))
        orig=self.p.read_bytes()
        pilot=self.root/'.adaptive-v9-pilot-1.json'
        pilot.write_text(json.dumps(dict(version=1,done=True,trials=[{'sign':1}],since=123)))
        old=pilot.read_bytes()
        for i in range(2):
            self.assertEqual(_h9_import(self.rt,self.p),rows)
        self.assertEqual(orig,self.p.read_bytes())
        self.assertEqual(old,pilot.read_bytes())
        self.assertEqual(base64.b64decode(_h9_ledger(self.rt,lookup=('legacy_forecasts',0))),orig)
        self.assertEqual(base64.b64decode(_h9_ledger(self.rt,lookup=('legacy_pilot',0))),old)
        self.assertEqual(_H9Pilot(self.rt).status()['trials'],1)
        with sqlite3.connect(str(self.db)) as db:
            self.assertEqual(db.execute('select count(*) from events').fetchone()[0],202)
            self.assertEqual(db.execute('pragma integrity_check').fetchone()[0],'ok')
    def test_invalid_fails_closed(self):
        for raw in ('{','{}','[{"start":false}]'):
            self.p.write_text(raw)
            with self.assertRaises(ValueError):_h9_import(self.rt,self.p)
            self.assertEqual(self.p.read_text(),raw)
    def test_symlink(self):
        other=self.root/'other'
        other.write_text('[]')
        self.db.symlink_to(other)
        with self.assertRaises(ValueError):_h9_ledger(self.rt)
        self.assertEqual(other.read_text(),'[]')
    def test_atomic(self):
        with self.assertRaises(ValueError):
            _h9_ledger(self.rt,[('example',0,1),('invalid',1,float('inf'))])
        self.assertIsNone(_h9_ledger(self.rt,lookup=('example',0)))
    def test_stale_mismatch(self):
        for x in [None,dict(self.x,start=0),dict(self.x,base_issued=3999),dict(self.x,v9_kwh=14.2)]:
            out=_h9_join(self.f,x)
            self.assertEqual(out['source'],'v9')
            self.assertNotIn('experimental_kwh',out)
        self.assertIsNone(_h9_join(dict(self.f,status='out_of_domain'),self.x))
    def test_two_forecasts_one_outcome(self):
        out=_h9_join(self.f,self.x)
        self.assertEqual(out['source'],'v9+v10')
        self.assertEqual(out['net_kwh'],self.f['q'])
        self.assertEqual(out['off_minutes'],128)
        _h9_ledger(self.rt,[('joined',3600,out)])
        rec=dict(self.f,actual_kwh=14.2,actual_liw=3.55,actual_room=21.1,error_kwh=.24)
        result=_h9_outcome(self.rt,rec)
        self.assertEqual(result['cop'],4)
        self.assertEqual(result['error_kwh'],.24)
        self.assertAlmostEqual(result['experimental_error_kwh'],-.2)
        self.assertNotIn('experimental_error_kwh',_h9_outcome(self.rt,dict(rec,issued=3900)))
