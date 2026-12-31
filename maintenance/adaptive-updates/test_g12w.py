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
    def test_free_days(self):
        for day in [(2026,12,24),(2027,1,1),(2027,1,2),(2027,1,3),(2027,3,28),(2027,3,29),(2027,5,27),(2027,10,31)]:
            for h in range(24):
                self.assertIsNone(cheap(ts(*day,h)))
                self.assertIsNone(old._h9_g12w_peak_until(ts(*day,h)))
        self.assertEqual(cheap(ts(2026,12,31,22)),ts(2027,1,1,0))
        self.assertEqual(cheap(ts(2027,1,8,22)),ts(2027,1,9,0))
        self.assertEqual(cheap(ts(2027,1,4,0)),ts(2027,1,4,6))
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
        self.advance()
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
    def test_free_day_return(self):
        self.wall=ts(2026,12,31,23,59)
        self.activate()
        self.advance(65)
        self.assertEqual(self.cmd.call_args.args[1],29)
        self.s.target=29
        self.advance(15)
        self.advance(600)
        self.assertEqual(self.cmd.call_count,2)
        self.assertEqual(self.j.tariff_status()['requested_offset'],0)
        self.assertEqual(self.j.tariff_reason,'native_base_no_offset')
    def test_disable_active(self):
        self.activate()
        self.j.g12_config=(False,True,3,-3,float('inf'))
        self.advance(20)
        self.assertEqual(self.cmd.call_args.args[1],29)
        self.s.target=29
        self.advance(20)
        self.advance(30)
        self.assertEqual(self.cmd.call_count,2)
    def test_plus3_change(self):
        self.j.g12_config=(True,False,3,-2,float('inf'))
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],32)
        self.s.target=32
        self.advance()
        self.assertEqual(self.j.tariff_status()['active_offset'],3)
        self.j.g12_config=(True,False,2,-2,float('inf'))
        self.advance(20)
        self.assertEqual(self.cmd.call_args.args[1],29)
        self.s.target=29
        self.advance(20)
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],31)
    def test_peak3(self):
        self.wall=ts(2026,12,29,17)
        self.j.g12_config=(True,False,2,-3,float('inf'))
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],26)
    def test_free_on(self):
        self.wall=ts(2027,1,1,10)
        self.j.g12_config=(True,True,2,-3,float('inf'))
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],31)
    def test_zero_and_expiry(self):
        for cfg in [(True,True,0,-1,float('inf')),(True,True,2,-1,0)]:
            self.j.g12_config=cfg
            self.advance()
            self.cmd.assert_not_called()
    def test_config(self):
        from unittest.mock import MagicMock
        req=self.rt.g['requests']=MagicMock()
        self.rt._indoor_event=MagicMock()
        self.rt._indoor_event._minus_ha_probe=('http://localhost',{})
        res=req.get.return_value.__enter__.return_value
        res.status_code=200
        for i,state in enumerate(['v1:on:off:2:-3','v1:on:on:4:-3','v1:on:on:1:2']):
            res.json.return_value=dict(entity_id='sensor.haierpi_g12w_config_v1',state=state)
            self.j.g12_read(100+i*30)
            self.assertEqual(self.j.g12_config,(True,False,2,-3,220))
    def test_normal_idle(self):
        self.s.hz=self.s.requested_hz=0
        self.s.heating=False
        self.activate()
        self.assertEqual(self.cmd.call_count,1)
    def test_boundary_and_ack(self):
        self.activate()
        self.rt.g['_temp_primary']['intemp']['ts']=ts(2026,12,29,14,59)
        self.advance(ts(2026,12,29,15)-self.wall)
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
    def test_stale_is_diagnostic(self):
        self.rt.g['_temp_primary']['intemp']['ts']=self.wall-7300
        self.activate()
        self.assertIsNone(self.j.row['room'])
        self.init()
        self.assertEqual(self.j.state,'return')
    def test_ceiling_not_a_gate(self):
        self.room=24.
        self.activate()
    def test_comfort_not_a_return(self):
        self.activate()
        self.room=25.
        self.advance()
        self.assertEqual(self.j.state,'active')
        self.assertEqual(self.cmd.call_count,1)
    def test_water_frequency_preset_independent(self):
        self.s.hz,self.s.requested_hz=14,48
        self.s.supply_temp,self.s.return_temp=37,32
        self.s.mode,self.s.relay='turbo',False
        self.activate()
    def test_no_room_sensor(self):
        with patch.object(self.j,'room_input',side_effect=ValueError):
            self.activate()
        self.assertIsNone(self.j.row['room'])
    def test_no_heater_dependency(self):
        with patch.object(old._LocalCHMinus,'heater_off',side_effect=AssertionError):
            self.activate()
    def test_no_warmup(self):
        self.j.born=self.now
        self.activate()
    def test_priority_and_safe_restore(self):
        self.activate()
        with patch.object(self.j,'safe_sample',side_effect=ValueError):self.advance()
        self.assertEqual(self.cmd.call_count,1)
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],29)
    def test_airwell_not_a_gate(self):
        with patch.object(old._LocalCHMinus,'airwell_clear',side_effect=AssertionError):self.activate()
    def test_native_reclaim_reapplies(self):
        self.activate()
        self.s.target=29
        self.advance(35)
        self.assertEqual(self.j.row['tariff_trials'][-1]['result'],'native_base')
        self.advance(3)
        self.assertEqual(self.cmd.call_count,1)
        self.advance(31)
        self.assertEqual(self.cmd.call_count,2)
        self.assertEqual(self.cmd.call_args.args[1],30)
    def test_cheap_to_peak_no_cooldown(self):
        self.activate()
        self.advance(ts(2026,12,29,15)-self.wall)
        self.assertEqual(self.cmd.call_args.args[1],29)
        self.s.target=29
        self.advance(15)
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],28)
        self.s.target=28
        self.advance()
        self.assertEqual(self.j.tariff_status()['confirmed_target'],28)
    def test_no_external_override(self):
        self.s.target=31
        self.advance()
        self.cmd.assert_not_called()
        self.s.target=29
        self.activate()
    def test_native_priority_blocks(self):
        with patch.object(self.j,'safe_sample',side_effect=ValueError):
            self.advance()
        self.cmd.assert_not_called()
    def test_wrong_site(self):
        self.rt._band6_site_matches=lambda:False
        self.qualify()
        self.cmd.assert_not_called()
    def test_no_ack_returns(self):
        self.cmd.return_value=('',False)
        self.advance()
        self.assertEqual(self.j.state,'return')
        self.s.target=30
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],29)
if __name__=='__main__':unittest.main()
