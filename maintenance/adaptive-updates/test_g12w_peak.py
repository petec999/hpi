import unittest
from unittest.mock import patch
import test_pilot_v9 as old
import test_g12w as g12
from test_g12w import ts
from test_pilot_v9 import _h9_g12w_peak_until as peak
class Calendar(unittest.TestCase):
    def test_intervals(self):
        for h,m,end in [(5,59,None),(6,0,13),(12,59,13),(13,0,None),(15,0,22),(21,59,22),(22,0,None)]:
            self.assertEqual(peak(ts(2026,12,29,h,m)),ts(2026,12,29,end) if end else None)
        for day in (24,25,26,27):
            self.assertIsNone(peak(ts(2026,12,day,10)))
        self.assertIsNone(peak(float('nan')))
        with patch('zoneinfo.ZoneInfo',side_effect=KeyError):
            self.assertIsNone(peak(ts(2026,12,29,10)))
class Peak(unittest.TestCase):
    init=old.Pilot.init
    advance=old.Pilot.advance
    qualify=old.Pilot.qualify
    def setUp(self):
        g12.Tariff.setUp(self)
        self.wall=ts(2026,12,29,15)
        self.rt.g['_temp_primary']['intemp']['ts']=self.wall
        self.room=21.
        self.init()
    def activate(self):
        self.advance()
        self.cmd.assert_called_once_with('heat',28,'1')
        self.s.target=28
        self.advance()
        self.assertEqual(self.j.state,'active')
        self.assertEqual(self.j.row['sign'],-1)
        self.assertEqual(self.j.tariff_status()['confirmed_target'],28)
    def test_low_room(self):
        self.room=18.1
        self.j.fit_state='unavailable'
        self.activate()
    def test_floor_no_return(self):
        self.activate()
        self.room=18.1
        self.advance()
        self.assertEqual(self.j.state,'active')
        self.assertEqual(self.cmd.call_count,1)
    def test_return_boundary(self):
        self.activate()
        self.rt.g['_temp_primary']['intemp']['ts']=ts(2026,12,29,21,59)
        self.advance(ts(2026,12,29,22)-self.wall)
        self.assertEqual(self.j.row['cause'],'tariff_boundary')
        self.assertEqual(self.cmd.call_args.args[1],29)
        self.s.target=29
        self.advance(15)
        self.assertEqual(self.j.row['tariff_trials'][-1]['result'],'base_confirmed')
    def test_restart_return(self):
        self.activate()
        self.init()
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],29)
    def test_no_stacking(self):
        self.activate()
        self.rt.g['_temp_primary']['intemp']['ts']=self.wall
        self.advance(1800)
        self.assertEqual(self.cmd.call_count,1)
        self.assertEqual(self.j.row['trials'],[])
    def test_stale(self):
        self.rt.g['_temp_primary']['intemp']['ts']=self.wall-7300
        self.activate()
    def test_airwell_not_blocking(self):
        with patch.object(old._LocalCHMinus,'airwell_clear',side_effect=AssertionError):
            self.activate()
    def test_native_base(self):
        self.activate()
        self.s.target=29
        self.advance(35)
        self.assertEqual(self.j.row['tariff_trials'][-1]['result'],'native_base')
        self.advance(31)
        self.assertEqual(self.cmd.call_count,2)
    def test_new_native_base(self):
        self.activate()
        self.base=28
        self.s.target=28
        self.advance(15)
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],27)
    def test_peak_to_cheap_no_cooldown(self):
        self.activate()
        self.advance(ts(2026,12,29,22)-self.wall)
        self.s.target=29
        self.advance(15)
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],30)
    def test_valid_target_bounds(self):
        self.base=self.s.target=25
        self.advance()
        self.cmd.assert_not_called()
        self.assertEqual(self.j.tariff_status()['reason'],'invalid_native_base_or_target')
if __name__=='__main__':unittest.main()
