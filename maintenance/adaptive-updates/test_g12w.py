"""G12w calendar and V9 actuator/return regressions (offline only)."""
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo
from unittest.mock import patch
import test_pilot_v9 as old
from test_pilot_v9 import _h9_g12w_cheap_until as cheap
TZ=ZoneInfo('Europe/Warsaw')
def ts(y,m,d,h,mi=0,fold=0):return datetime(y,m,d,h,mi,tzinfo=TZ,fold=fold).timestamp()
class Calendar(unittest.TestCase):
    def test_weekday(self):
        for h,mi,expected in [(5,59,6),(6,0,None),(12,59,None),(13,0,15),(14,59,15),(15,0,None),(21,59,None)]:
            with self.subTest(h=h,mi=mi):self.assertEqual(cheap(ts(2026,12,29,h,mi)),ts(2026,12,29,expected) if expected else None)
        self.assertEqual(cheap(ts(2026,12,29,22)),ts(2026,12,30,6))
    def test_weekend(self):
        for stamp in [ts(2027,1,8,22),ts(2027,1,9,13),ts(2027,1,10,15),ts(2027,1,11,5,59)]:
            self.assertEqual(cheap(stamp),ts(2027,1,11,6))
        self.assertIsNone(cheap(ts(2027,1,11,6)))
    def test_holidays(self):
        self.assertEqual(cheap(ts(2026,12,23,22)),ts(2026,12,28,6))
        self.assertEqual(cheap(ts(2027,1,1,15)),ts(2027,1,4,6))
        self.assertEqual(cheap(ts(2027,3,28,14)),ts(2027,3,30,6))
        self.assertEqual(cheap(ts(2027,5,27,14)),ts(2027,5,28,6))
    def test_dst(self):
        for fold in (0,1):self.assertEqual(cheap(ts(2027,10,31,2,30,fold)),ts(2027,11,2,6))
        self.assertEqual(cheap(ts(2027,3,28,3,30)),ts(2027,3,30,6))
    def test_clock_fail_closed(self):
        self.assertIsNone(cheap(float('nan')))
        with patch('zoneinfo.ZoneInfo',side_effect=KeyError):self.assertIsNone(cheap(ts(2026,12,29,13)))
class Tariff(unittest.TestCase):
    init=old.Pilot.init
    advance=old.Pilot.advance
    qualify=old.Pilot.qualify
    def setUp(self):
        old.Pilot.setUp(self)
        self.tariff_clock.stop()
        self.peak_clock.stop()
        self.wall=ts(2026,12,29,13)
        self.rt.g['_temp_primary']['intemp']['ts']=self.wall
        self.room=19.4
        self.init()
    def activate(self):
        self.qualify()
        self.cmd.assert_called_once_with('heat',30,'1')
        self.s.target=30
        self.advance()
        self.assertEqual(self.j.state,'active')
        self.assertEqual(self.j.row['kind'],'g12w')
    def test_plus_only_and_no_stacking(self):
        self.activate()
        self.advance(1800)
        self.assertEqual(self.cmd.call_count,1)
        self.assertEqual(len(self.j.row['trials']),0)
        self.assertTrue(self.j.tariff_status()['active'])
    def test_normal_idle(self):
        self.s.hz=self.s.requested_hz=0
        self.s.heating=False
        self.activate()
        self.assertEqual(self.cmd.call_count,1)
    def test_boundary_and_ack(self):
        self.activate()
        self.rt.g['_temp_primary']['intemp']['ts']=ts(2026,12,29,14,59)
        self.advance(ts(2026,12,29,15)-15-self.wall)
        self.assertEqual(self.j.row['cause'],'tariff_boundary')
        self.assertEqual(self.cmd.call_args.args[1],29)
        self.s.target=29
        self.advance(15)
        last=self.j.row['tariff_trials'][-1]
        self.assertEqual(last['result'],'base_confirmed')
        self.assertTrue(last['return_ack'])
        self.assertEqual(self.j.row['trials'],[])
    def test_recovery(self):
        self.activate()
        self.init()
        self.assertEqual(self.j.state,'return')
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],29)
    def test_stale(self):
        self.rt.g['_temp_primary']['intemp']['ts']=self.wall-7300
        self.qualify()
        self.cmd.assert_not_called()
    def test_ceiling(self):
        self.room=21.3
        self.qualify()
        self.cmd.assert_not_called()
    def test_comfort_return(self):
        self.activate()
        self.room=21.5
        self.advance()
        self.assertEqual(self.j.row['cause'],'comfort_ceiling')
        self.assertEqual(self.cmd.call_args.args[1],29)
    def test_priority_and_safe_restore(self):
        self.activate()
        with patch.object(self.j,'safe_sample',side_effect=ValueError):self.advance()
        self.assertEqual(self.cmd.call_count,1)
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],29)
    def test_no_start_missing_airwell(self):
        with patch.object(old._LocalCHMinus,'airwell_clear',return_value=False):self.qualify()
        self.cmd.assert_not_called()
    def test_native_reclaim_no_fight(self):
        self.activate()
        self.s.target=29
        self.advance(35)
        self.assertEqual(self.j.row['tariff_trials'][-1]['result'],'native_base')
        self.advance(901)
        self.qualify()
        self.assertEqual(self.cmd.call_count,1)
    def test_peak_no_tariff(self):
        self.wall=ts(2026,12,29,15)
        self.j.fit_state='unavailable'
        self.qualify()
        self.cmd.assert_not_called()
    def test_wrong_site(self):
        self.rt._band6_site_matches=lambda:False
        self.qualify()
        self.cmd.assert_not_called()
    def test_no_ack_returns(self):
        self.cmd.return_value=('',False)
        self.qualify()
        self.assertEqual(self.j.state,'return')
        self.s.target=30
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],29)
if __name__=='__main__':unittest.main()
