"""Offline regression tests for early edges, archive, and conditional rhythm."""
from test_v10_shadow import _h10_lib,_h9_library,_h10_early_edges,_h10_early_features,_h10_early_label,_h10_rhythm,_h9_ledger,_H10Shadow
from types import SimpleNamespace as NS
from pathlib import Path
from unittest.mock import patch
import tempfile,unittest,time,sqlite3
class Modulation(unittest.TestCase):
    def setUp(self):
        self.p=p=_h10_lib();m=p.M;self.t=t=1800000000000
        self.rows=[[[t-25*m,t+15*m,v]] for v in [40,28.5,30.5,27,8,'off','off','on','quiet','0']]
        self.rows[0]=[[t-25*m,t-17*m,40],[t-17*m,t-15*m,30],
                      [t-15*m,t-13*m,20],[t-13*m,t-12*m,30],[t-12*m,t-7*m,40],
                      [t-7*m,t-5*m,30],[t-5*m,t-3*m,20],[t-3*m,t-2*m,30],
                      [t-2*m,t+1*m,40],[t+m,t+15*m,0]]
        self.tr=p.Trace(self.rows)
    def test_early_models_are_causal(self):
        p=self.p;t=self.t;m=p.M;tr=self.tr
        self.assertIn(t-5*m,[a for a,r in _h10_early_edges(p,tr,'entry20',t-10*m,t)])
        self.assertIn(t-7*m,[a for a,r in _h10_early_edges(p,tr,'down35',t-10*m,t)])
        x=_h10_early_features(p,tr,t-5*m)
        self.assertEqual(_h10_early_label(p,tr,t-5*m,8*m,lambda a,b:True),1)
        with self.assertRaises(ValueError):_h10_early_label(p,tr,t-5*m,8*m,lambda a,b:False)
        self.rows[0][-1][-1]=40
        self.rows[2]=[[t-25*m,t-5*m+1,30.5],[t-5*m+1,t+15*m,100.]]
        alternate=p.Trace(self.rows)
        self.assertEqual(_h10_early_features(p,alternate,t-5*m),x)
        self.assertEqual(_h10_early_label(p,alternate,t-5*m,8*m,lambda a,b:True),0)
    def test_rhythm_same_run_only(self):
        p=self.p;t=self.t;m=p.M
        out=_h10_rhythm(p,self.tr,t-2*m,t-3*m)
        self.assertEqual(out['interval_min'],10)
        self.assertEqual(out['next_if_continuing'],(t+8*m)/1000)
        self.rows[0][4]=[t-12*m,t-7*m,0] # destroys previous boost and continuity
        with self.assertRaises(ValueError):_h10_rhythm(p,p.Trace(self.rows),t-2*m,t-3*m)
    def test_mode_change_censors(self):
        p=self.p;t=self.t;m=p.M
        self.rows[3]=[[t-25*m,t,27],[t,t+15*m,28]]
        tr=p.Trace(self.rows)
        with self.assertRaises(ValueError):_h10_early_label(p,tr,t-5*m,8*m,lambda a,b:True)
    def test_archive_replay_no_duplicate(self):
        p=self.p;t=self.t;m=p.M;lib=_h9_library('sensor.test_indoor')
        with tempfile.TemporaryDirectory() as d:
            rt=NS(resume_path=Path(d)/'state',g={})
            w=dict(cutoff=t-25*m,early={k:dict(bias=0.,coefficients={},logit=True) for k in ('entry20','down35')})
            for _ in range(2):
                job=_H10Shadow(rt)
                with patch.object(time,'time',return_value=(t+4*m)/1000):
                    job.modulation(lib,p,self.tr,w,t-11*m,t+4*m)
                self.assertEqual(job.summary['modulation']['entry20']['risk'],.5)
            db=sqlite3.connect(str(rt.resume_path.with_name('.adaptive-joined-1.sqlite3')))
            self.assertEqual(db.execute("select count(*) from events where kind='early_entry20'").fetchone()[0],1)
            self.assertEqual(db.execute("select count(*) from events where kind='early_outcome_entry20'").fetchone()[0],1)
            self.assertEqual(_h9_ledger(rt,lookup=('early_outcome_entry20',t-5*m))['stop'],1)
            db.close()
