import unittest, time
from unittest.mock import patch,MagicMock
from test_pilot_v9 import (_h9_library,_h9_weather_snapshot,_h9_regime_bias,_h9_outcome,
                           _h9_ledger,_h11_hourly,NS,Pilot)
from pathlib import Path
import tempfile
class Weather(unittest.TestCase):
 def setUp(self):
    self.lib=_h9_library('sensor.room')
    self.t=self.lib.utc('2026-12-27T20:00:00+01:00')
    self.epoch=self.t.timestamp()
    wx=[dict(datetime=(self.t+j*self.lib.HOUR).isoformat(),temperature=8-j) for j in range(7)]
    self.s=dict(available_by=self.lib.utc(self.epoch+360).isoformat(),
      issued_at=self.lib.utc(self.epoch+360).isoformat(),unit='°C',forecast=wx)
 def test_issued_snapshot_valid(self):
    self.assertEqual(self.lib.weather(self.t,{},None,self.s),[7.5,6.5,5.5,4.5,3.5,2.5])
 def test_snapshot_future_timestamp_or_gap(self):
    for s in (dict(self.s,issued_at=self.t.isoformat()),dict(self.s,forecast=self.s['forecast'][:-1]),
              dict(self.s,unit='F'),dict(self.s,issued_at=self.lib.utc(self.epoch+1500).isoformat())):
      with self.assertRaises((ValueError,KeyError)):self.lib.weather(self.t,{},None,s)
 def test_read_only_api(self):
    req=MagicMock()
    req.get.return_value.__enter__.return_value.json.return_value=dict(state='cloudy',attributes=dict(temperature_unit='°C'))
    req.post.return_value.__enter__.return_value.json.return_value=dict(service_response={'weather.forecast_dom':dict(forecast=self.s['forecast'])})
    rt=NS(_indoor_event=NS(_minus_ha_probe=('http://ha',{})),g=dict(requests=req))
    with patch('time.time',return_value=self.epoch+360):
      snap=_h9_weather_snapshot(rt,self.lib,self.t)
    self.assertEqual(snap['entity'],'weather.forecast_dom')
    self.assertEqual(req.post.call_args.kwargs['json']['type'],'hourly')
 def test_bias_uses_closed_disjoint_and_same_source(self):
    rows=[dict(start=i*21600,actual_kwh=12.,regime_forecast=dict(weather_source='ha_hourly',uncalibrated_kwh=10.)) for i in range(20)]
    self.assertEqual(_h9_regime_bias(rows,2*21600,'ha_hourly')['applied_kwh'],0)
    self.assertEqual(_h9_regime_bias(rows,20*21600,'local')['samples'],0)
    self.assertEqual(_h9_regime_bias(rows,20*21600,'ha_hourly')['applied_kwh'],1.)
 def test_fallback_separate(self):
    f=dict(start=3600,issued=4000,q=12.,status='shadow',regime_forecast=dict(start=3600,issued=4010,net_kwh=14.,uncalibrated_kwh=14.,bias=dict(applied_kwh=0),weather_source='ha_hourly',write_authorized=False))
    self.assertEqual(_h11_hourly(f)['net_kwh'],14)
    with tempfile.TemporaryDirectory() as d:
      rt=NS(resume_path=Path(d)/'state')
      result=_h9_outcome(rt,dict(f,actual_kwh=15.,actual_liw=3.,actual_room=20.7,error_kwh=-3.))
      self.assertEqual(result['hourly_weather_outcome']['error_kwh'],-1.)
      self.assertNotIn('v11_error_kwh',result)
if __name__=='__main__':unittest.main()
