import unittest
from unittest.mock import patch, MagicMock
from test_pilot_v9 import _h9_library,_h9_weather_snapshot,_h9_load_reference,_h9_load_validation,_h9_hourly_outcome,NS
class RC6(unittest.TestCase):
 def setUp(self):
    self.lib=_h9_library('sensor.room')
    self.t=self.lib.utc('2026-12-27T20:00:00+01:00')
    self.epoch=self.t.timestamp()
    self.wx=[dict(datetime=(self.t+j*self.lib.HOUR).isoformat(),temperature=8-j) for j in range(7)]
    self.anchor=dict(start=(self.t-self.lib.HOUR).isoformat(),outside=8.)
 def snapshot(self,rows,anchor=None):
    req=MagicMock()
    req.get.return_value.__enter__.return_value.json.return_value=dict(state='cloudy',attributes=dict(temperature_unit='°C'))
    req.post.return_value.__enter__.return_value.json.return_value=dict(service_response={'weather.forecast_dom':dict(forecast=rows)})
    rt=NS(_indoor_event=NS(_minus_ha_probe=('http://ha',{})),g=dict(requests=req))
    with patch('time.time',return_value=self.epoch+360):
      return _h9_weather_snapshot(rt,self.lib,self.t,anchor)
 def test_ha_starts_next_hour(self):
    snap=self.snapshot(self.wx[1:],self.anchor)
    self.assertEqual(self.lib.weather(self.t,{},None,snap),[7.5,6.5,5.5,4.5,3.5,2.5])
    self.assertEqual(snap['origin_anchor']['source'],'previous_completed_local_hour_mean')
 def test_no_override_actual_origin(self):
    snap=self.snapshot(self.wx,dict(self.anchor,outside=25.))
    self.assertIsNone(snap['origin_anchor']);self.assertEqual(snap['forecast'][0]['temperature'],8.)
 def test_only_first_boundary_repair(self):
    for rows,anchor in ((self.wx[2:],self.anchor),(self.wx[1:]+[self.wx[2]],self.anchor),
       (self.wx[1:],None),(self.wx[1:],dict(self.anchor,start=self.t.isoformat())),
       (self.wx[1:],dict(self.anchor,outside=float('nan')))):
      with self.subTest(rows=len(rows),anchor=anchor):
       with self.assertRaises((ValueError,KeyError)):self.snapshot(rows,anchor)
 def test_reference_cooling(self):
    rows=[dict(heat=2.,room=21.,outside=9.,electric=.5,airwell=.001)]*6
    m=_h9_load_reference(self.lib,rows,[5.]*6)
    self.assertAlmostEqual(m['degree_load_kwh'],16.)
    self.assertEqual(m['persistence_kwh'],12.)
    self.assertFalse(m['write_authorized'])
    self.assertIsNone(_h9_load_reference(self.lib,[dict(r,airwell=.04) for r in rows],[5.]*6))
 def audit(self):
    return [dict(start=i*21600,actual_kwh=16.,actual_liw=4.,regime_forecast=dict(weather_source='ha_hourly',
      uncalibrated_kwh=11.,load_reference=dict(degree_load_kwh=15.8,persistence_kwh=13.))) for i in range(14)]
 def test_prospective_gate(self):
    a=self.audit()
    self.assertFalse(_h9_load_validation(a,11*21600,'ha_hourly')['enabled'])
    self.assertTrue(_h9_load_validation(a,12*21600,'ha_hourly')['enabled'])
    self.assertFalse(_h9_load_validation(a,14*21600,'local')['enabled'])
    self.assertFalse(_h9_load_validation([dict(z,start=i*3600) for i,z in enumerate(a)],20*21600,'ha_hourly')['enabled'])
 def test_reference_does_not_win_when_worse(self):
    a=self.audit()
    for z in a:z['regime_forecast']['load_reference']['degree_load_kwh']=4.
    self.assertFalse(_h9_load_validation(a,14*21600,'ha_hourly')['enabled'])
 def test_outcome_separate(self):
    r=dict(start=3600,actual_kwh=16.,actual_liw=4.,regime_forecast=dict(net_kwh=12.,issued=3900,
       weather_source='ha_hourly',load_reference=dict(degree_load_kwh=15.8,persistence_kwh=13.)))
    out=_h9_hourly_outcome(r)
    self.assertAlmostEqual(out['degree_load_error_kwh'],-.2);self.assertEqual(out['error_kwh'],-4.)
    self.assertFalse(out['write_authorized'])
