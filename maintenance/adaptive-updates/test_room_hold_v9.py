"""Offline regression: reconstruct only verified Recorder room state intervals."""
import ast, math, time, threading, unittest
from pathlib import Path
from unittest.mock import patch
from test_pilot_v9 import Pilot, _h9_library, _h9_room_history_fill

p=Path(__file__).with_name('_hpi_adaptive_runtime.py')
tree=ast.parse(p.read_bytes())
tree.body=[n for n in tree.body if getattr(n,'name','')=='_IndoorEvent']
exec(compile(tree,str(p),'exec'))

class History(unittest.TestCase):
    def setUp(self):
        self.lib=_h9_library('sensor.room')
        self.lo=self.lib.utc('2026-12-27T02:00:00+01:00')
        self.hi=self.lo+self.lib.HOUR
    def span(self,a,b,state):
        from datetime import timedelta
        return dict(start=(self.lo+timedelta(minutes=a)).isoformat(),
                    end=(self.lo+timedelta(minutes=b)).isoformat(),state=state)
    def fill(self,spans,rows=(),period='hour'):
        return _h9_room_history_fill(self.lib,rows,self.lo,self.hi,period,spans)
    def test_constant(self):
        a=self.fill([self.span(0,60,'20.3')],period='5minute')
        self.assertEqual(len(a),12)
        self.assertTrue(all(x['room_source']=='recorder_state_interval' and abs(x['mean']-20.3)<1e-8 for x in a))
    def test_weighted(self):
        a=self.fill([self.span(0,15,'20.6'),self.span(15,60,'20.3')])
        self.assertAlmostEqual(a[0]['mean'],20.375)
    def test_unknown_gap_no_extrapolation(self):
        for spans in ([self.span(0,15,'20.3'),self.span(20,60,'20.3')],
                      [self.span(0,15,'20.3'),self.span(15,60,'unavailable')],
                      [self.span(10,60,'20.3')],[self.span(0,59,'20.3')]):
            self.assertEqual(self.fill(spans),[])
    def test_existing_mean_unchanged(self):
        row=self.span(0,60,'20.3');row['mean']=20.7
        self.assertEqual(self.fill([self.span(0,60,'20.3')],[row]),[row])
    def test_overlap_rejected(self):
        with self.assertRaises(ValueError):
            self.fill([self.span(0,35,'20.3'),self.span(30,60,'20.3')])

class HeldPilot(Pilot):
    def configure_held(self,age=12808):
        r=self.rt
        self.room=21.
        r.g['_temp_primary']['intemp'].update(ts=self.wall-age,src='ha',value=self.room)
        r.g.update(config={'HOMEASSISTANT':{'insidesensor':'sensor.room'}},
                   _hpi_ha_temp_max_age=lambda:180,_hpi_ha_number=lambda *a,**k:None)
        r.raw=lambda key: 'ok' if key=='intemp_status' else self.room
        r._indoor_event=_IndoorEvent(r.g)
        r._indoor_event.sample=(self.room,self.wall-age,self.now,'sensor.room')
        r.fresh_room_sensor=lambda k,t: None if k=='intemp' else self.outside
    def poll(self):
        sample=self.rt._indoor_event.sample
        self.rt._indoor_event.sample=(sample[0],sample[1],self.now,sample[3])
    def test_held_actual_command_and_fail_closed(self):
        self.configure_held()
        stamp=self.rt.g['_temp_primary']['intemp']['ts']
        for _ in range(61):
            self.poll()
            self.advance()
        self.cmd.assert_called_once_with('heat',28,'1')
        self.assertEqual(self.j.room_snapshot['source'],'ha_held')
        self.assertEqual(self.rt.g['_temp_primary']['intemp']['ts'],stamp)
        self.s.target=28
        self.poll()
        self.advance()
        self.assertEqual(self.j.state,'active')
        self.rt._indoor_event.sample=None
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],29)
        self.assertEqual(self.j.row['cause'],'room_missing')
    def test_stale_poll_rejected(self):
        self.configure_held()
        self.now+=181;self.wall+=181
        self.assertIsNone(self.j.room_input(self.wall)[0])
    def test_expired_report_rejected(self):
        self.configure_held(age=43201)
        self.assertIsNone(self.j.room_input(self.wall)[0])
    def test_unavailable_state_rejected(self):
        self.configure_held()
        self.rt.raw=lambda key:'unavailable' if key=='intemp_status' else self.room
        self.assertIsNone(self.j.room_input(self.wall)[0])
    def test_mismatch_rejected(self):
        self.configure_held()
        self.rt.raw=lambda key:'ok' if key=='intemp_status' else 19.5
        self.assertIsNone(self.j.room_input(self.wall)[0])
    def test_floor_no_lowering(self):
        self.configure_held()
        self.room=19.8
        self.rt.g['_temp_primary']['intemp']['value']=19.8
        self.rt._indoor_event.sample=(19.8,self.rt.g['_temp_primary']['intemp']['ts'],self.now,'sensor.room')
        for _ in range(61):
            self.poll()
            self.advance()
        self.cmd.assert_not_called()

if __name__=='__main__':unittest.main()
