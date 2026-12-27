"""Offline behavior checks: one V9 writer, continuous V10 decision support."""
import unittest
from copy import deepcopy
from test_pilot_v9 import Pilot,_h9_v10_decision
class Joint(unittest.TestCase):
    def setUp(self):
        self.now=2000000000.
        self.f=dict(start=self.now-360,issued=self.now-1,q=13.,status='shadow',final=20.8)
        self.snap=dict(v10_mode='decision_support',v10_fit='ready',v10_archive='ready',
            v10_detector='ready',v10_cutoff=self.now-3600,v10_status='shadow',
            v10_forecast=dict(start=self.f['start'],base_issued=self.f['issued'],
                issued=self.now,experimental_kwh=13.,v9_kwh=13.,off_minutes=90.,expected_stops=2.),
            v10_modulation=dict(fit='ready'))
    def check(self,sign=-1):
        return _h9_v10_decision(self.snap,self.f,sign,self.now,self.now-300)
    def test_consensus(self):
        s,d=self.check();self.assertEqual((s,d['status']),(-1,'joint_candidate'))
        self.assertEqual(d['expected_stops'],2)
    def test_disagree_hold(self):
        self.snap['v10_forecast']['experimental_kwh']=18.
        s,d=self.check();self.assertEqual((s,d['status']),(0,'heat_disagreement'))
    def test_no_evidence_no_down_but_comfort(self):
        self.snap={}
        self.assertEqual(self.check()[0],0)
        self.assertEqual(self.check(1)[0],1)
        self.assertEqual(self.check(0)[0],0)
    def test_forecast_fresh_exact_baseline(self):
        initial=deepcopy(self.snap)
        for key,v in [('start',self.now-361),('base_issued',self.now-2),
                      ('experimental_kwh',float('nan')),('expected_stops',-1),('v9_kwh',12.),('off_minutes',370)]:
            self.snap=deepcopy(initial);self.snap['v10_forecast'][key]=v
            self.assertEqual(self.check()[0],0,key)
        self.snap=deepcopy(initial);self.snap['v10_detector']='read_error_ValueError'
        self.assertEqual(self.check()[0],0)
    def test_stale_fit(self):
        self.snap['v10_cutoff']=self.now-48*3600
        self.assertEqual(self.check()[0],0)
    def test_live_risk_veto_not_positive(self):
        for kind,threshold in [('entry20',.3),('down35',.2)]:
            with self.subTest(kind=kind):
                entry=dict(at=self.now-45,issued=self.now-10,delayed=False,risk=threshold)
                self.snap['v10_modulation'][kind]=entry
                self.assertEqual(self.check()[1]['status'],'stop_risk_veto')
                self.assertEqual(self.check(1)[0],1)
                entry['delayed']=True
                self.assertEqual(self.check()[0],-1)
                entry['delayed']=False;entry['at']=self.now-500;entry['issued']=self.now-480
                self.assertEqual(self.check()[0],-1)
                self.snap['v10_modulation'].pop(kind)
        self.snap['v10_pulse']=dict(at=self.now-45,issued=self.now-9,delayed=False,p_stop_5m=.6)
        self.assertEqual(self.check()[1]['risk_source'],'boost40')
    def test_low_probabilities_not_summed(self):
        m=self.snap['v10_modulation']
        for k,r in [('entry20',.29),('down35',.19)]:
            m[k]=dict(at=self.now-50,issued=self.now-10,delayed=False,risk=r)
        self.snap['v10_pulse']=dict(at=self.now-45,issued=self.now-10,delayed=False,p_stop_5m=.49)
        self.assertEqual(self.check()[0],-1)

class ActualLease(Pilot):
    # Existing Pilot regressions are run separately; this subclass uses the
    # identical controlled fixture to test actual command-path behavior.
    def test_joint_hold_no_command(self):
        self.rt._h10_snapshot['v10_forecast']['experimental_kwh']=18.
        self.qualify()
        self.cmd.assert_not_called()
        self.assertEqual(self.j.reason,'heat_disagreement')
    def test_joint_not_ready_no_command(self):
        self.rt._h10_snapshot['v10_archive']='pending'
        self.qualify()
        self.cmd.assert_not_called()
    def test_decision_persisted_through_return(self):
        self.activate()
        self.assertEqual(self.j.row['decision']['status'],'joint_candidate')
        self.advance(1783)
        self.s.target=29
        self.advance(15)
        self.assertEqual(self.j.row['trials'][-1]['decision']['selected_sign'],-1)
        self.assertEqual(self.j.row['trials'][-1]['result'],'base_confirmed')
    def test_risk_veto_on_actual_candidate(self):
        self.rt._h10_snapshot['v10_modulation']['entry20']=dict(at=self.wall,issued=self.wall,delayed=False,risk=.7)
        self.qualify()
        self.cmd.assert_not_called()
        self.assertEqual(self.j.reason,'stop_risk_veto')

if __name__=='__main__':unittest.main()
