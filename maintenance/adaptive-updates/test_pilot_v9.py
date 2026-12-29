import ast, math, time, threading, tempfile, os, json, bisect
from pathlib import Path
_ac03_math=math
_ac03_bisect=bisect
p=Path(__file__).with_name('_hpi_adaptive_runtime.py')
tree=ast.parse(p.read_bytes())
tree.body=[n for n in tree.body if getattr(n,'name','').startswith(('_h11','_h9','_H9','_LocalCH','_ac03_')) or isinstance(n,ast.Assign) and getattr(n.targets[0],'id','')=='_AC03_BOUNDS']
exec(compile(tree,str(p),'exec'))

import unittest
from unittest.mock import Mock,patch
from types import SimpleNamespace as NS

class Pilot(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now=2000.
        self.wall=2000000000.
        # Regression suite exercises the original non-tariff V9 path.
        self.tariff_clock=patch(__name__+'._h9_g12w_cheap_until',return_value=None)
        self.tariff_clock.start()
        self.addCleanup(self.tariff_clock.stop)
        self.peak_clock=patch(__name__+'._h9_g12w_peak_until',return_value=None)
        self.peak_clock.start()
        self.addCleanup(self.peak_clock.stop)
        for key,fn in [('time',lambda:self.wall),('monotonic',lambda:self.now)]:
            p=patch.object(time,key,fn)
            p.start()
            self.addCleanup(p.stop)
        self.room=21.
        self.base=29
        self.outside=5
        self.points=[35]*8+[30,29,28,27,26,25]
        self.s=NS(mode='quiet',relay=True,heating=True,target=29,hz=40,requested_hz=40,
                  return_temp=27,supply_temp=30)
        self.cmd=Mock(return_value=('',True))
        self.rt=NS(resume_path=Path(tmp.name)/'owner',g=dict(hcman=self.points,new_tempchange=self.cmd,
            _temp_primary=dict(intemp=dict(ts=self.wall))),control='auto',fault=None,resume_error=None,
            resume_requested=False,curve_settings=lambda:dict(mode='manual',points=self.points),
            fresh_room_sensor=lambda k,t:self.room if k=='intemp' else self.outside,
            _band6_site_matches=lambda:True,learning=Mock(),reg=Mock(),frames_lock=threading.Lock(),
            frames={'R141':(self.now,[0]*4)})
        self.init()
    def init(self):
        self.j=_H9Pilot(self.rt)
        self.j.safe_sample=lambda t:(self.s,self.base,t-.5)
        self.j.born=self.now-700
        self.j.forecast=dict(start=self.wall,issued=self.wall,q=13.,final=20.8,room=self.room,
                             status='shadow',table=self.points[:])
        self.j.fit_state='shadow'
        self.rt._h10_snapshot=dict(v10_mode='decision_support',v10_fit='ready',
            v10_archive='ready',v10_detector='ready',v10_cutoff=self.wall,
            v10_status='shadow',
            v10_modulation=dict(fit='ready'),
            v10_forecast=dict(start=self.wall,base_issued=self.wall,issued=self.wall,
                              experimental_kwh=13.,v9_kwh=13.,off_minutes=80.,expected_stops=2.))
        self.j.start_cycle=self.now
    def advance(self,seconds=3):
        self.now+=seconds
        self.wall+=seconds
        self.j.airwell=(self.now,True)
        self.rt.frames['R141']=(self.now,[0]*4)
        self.j.step(self.now,self.wall)
    def qualify(self):
        for i in range(61):
            self.advance()
    def activate(self,sign=-1):
        if sign>0:
            self.room=20.
            self.j.forecast.update(q=16,final=19.9,room=20.)
        self.qualify()
        self.cmd.assert_called_once_with('heat',29+sign,'1')
        self.s.target=29+sign
        self.advance()
        self.assertEqual(self.j.state,'active')
    def test_timeout(self):
        self.activate()
        self.advance(1783)
        self.assertEqual(self.cmd.call_args.args[1],29)
        self.s.target=29
        self.advance(15)
        self.assertEqual(self.j.row['trials'][-1]['result'],'base_confirmed')
        self.init()
        self.qualify()
        self.assertEqual(self.cmd.call_count,2)
    def test_positive(self):
        self.activate(1)
        self.room=20.3
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],29)
    def test_comfort(self):
        self.activate()
        self.room=20.7
        self.advance()
        self.assertEqual(self.j.row['cause'],'comfort')
        self.assertEqual(self.cmd.call_args.args[1],29)
    def test_recover(self):
        self.activate()
        self.init()
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],29)
    def test_no_external_overwrite(self):
        self.activate()
        self.s.target=31
        self.advance(13)
        self.assertTrue(self.j.disabled)
        self.assertEqual(self.cmd.call_count,1)
    def test_native(self):
        self.activate()
        self.base=28
        self.outside=7
        self.advance()
        self.assertEqual(self.cmd.call_count,1)
        self.assertTrue(self.j.row['done'])
    def test_current_base_on_change(self):
        self.activate()
        self.base=30
        self.outside=3
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],30)
    def test_no_ack(self):
        self.cmd.return_value=('',False)
        self.qualify()
        self.assertEqual(self.j.state,'return')
        self.s.target=28
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],29)
    def test_telemetry_recovery(self):
        self.activate()
        with patch.object(self.j,'safe_sample',side_effect=ValueError):
            self.advance()
        self.assertEqual(self.cmd.call_count,1)
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],29)
    def test_priority_manual(self):
        self.activate()
        self.rt.control='manual'
        self.advance()
        self.assertEqual(self.cmd.call_count,1)
    def test_stale(self):
        self.rt.g['_temp_primary']['intemp']['ts']-=2000
        self.qualify()
        self.cmd.assert_not_called()
    def test_absent_airwell(self):
        with patch.object(_LocalCHMinus,'airwell_clear',return_value=False):
            self.qualify()
        self.cmd.assert_not_called()
    def test_bad_log(self):
        self.j.path.write_text('{}')
        with self.assertRaises(ValueError):
            self.init()
    def test_input_guards(self):
        for obj,key,value in [(self.rt,'fault','fault'),(self.s,'hz',20),(self.s,'mode','eco'),
                             (self.rt,'resume_requested',True),(self.s,'relay',False),(self.s,'supply_temp',35),
                             (self,'room',19.8),(self,'room',None),(self.j,'fit_state','unavailable'),
                             (self,'outside',8),(self.j,'start_cycle',None),(self.j,'forecast',None)]:
            with self.subTest(key=key):
                was_job=isinstance(obj,_H9Pilot)
                self.init()
                with patch.object(self.j if was_job else obj,key,value):
                    self.qualify()
                self.cmd.assert_not_called()
    def test_previous_adverse(self):
        self.j.row['trials']=[dict(duration=500,reason='comfort',base=29,start=self.wall-23000,sign=-1)]
        self.qualify()
        self.cmd.assert_not_called()

if __name__=='__main__':
    unittest.main()
