"""Offline regression fixtures for the embedded source and Adaptive gate."""
from pathlib import Path
import ast, math, threading, time, unittest
from unittest.mock import MagicMock, patch
from datetime import datetime, timezone

tree = ast.parse(Path(__file__).with_name('_hpi_adaptive_runtime.py').read_text())
for node in tree.body:
    if getattr(node,'name','') == 'Runtime':
        node.body = [f for f in node.body if getattr(f,'name','') in ('fresh_room_sensor','raw','number')]
    if getattr(node,'name','') in ('Runtime','_IndoorEvent','_install_indoor_event'):
        exec(compile(ast.Module(body=[node],type_ignores=[]),'fixture','exec'))

class Indoor(unittest.TestCase):
    def setUp(self):
        self.wall = 1700000000
        self.mono = 100
        for key,fn in [('time',lambda:self.wall),('monotonic',lambda:self.mono)]:
            p = patch.object(time,key,fn)
            p.start()
            self.addCleanup(p.stop)
        self.r = Runtime()
        self.original = MagicMock(return_value='native')
        self.g = self.r.g = dict(config={'HOMEASSISTANT':dict(HAADDR='http://ha',HAPORT='8123',insidesensor='sensor.room')},
            requests=MagicMock(),_hpi_ha_number=self.original,_hpi_ha_temp_max_age=lambda:180,
            _temp_primary={},statusdict={})
        self.response = self.g['requests'].get.return_value.__enter__.return_value
        self.response.status_code = 200
        _install_indoor_event(self.r)
        _install_indoor_event(self.r)
        self.data = dict(entity_id='sensor.room',state='19.3',attributes=dict(device_class='temperature',unit_of_measurement='°C'))
        self.response.json.return_value = self.data
        self.age(6480)

    def age(self,n):
        self.data['last_reported'] = datetime.fromtimestamp(self.wall-n,timezone.utc).isoformat()

    def poll(self):
        v,t = self.g['_hpi_ha_number']('http://ha:8123/api/states/sensor.room',{},-40,80,(3,5),with_report=True)
        self.g['_temp_primary']['intemp'] = dict(value=v,ts=t,src='ha')
        self.g['statusdict'].update(intemp=dict(value=v),intemp_status=dict(value='ok'))
        return t

    def room(self):
        return self.r.fresh_room_sensor('intemp',self.wall)

    def test_restart_and_hold(self):
        self.assertIsNone(self.room())
        stamp = self.poll()
        self.assertEqual(stamp,self.wall-6480)
        self.assertEqual(self.room(),19.3)
        self.assertEqual(self.r._indoor_event.report()['state'],'held')
        self.mono += 181
        self.wall += 181
        self.assertIsNone(self.room())
        self.assertEqual(stamp,self.poll())
        self.assertEqual(self.room(),19.3)
        self.age(0)
        self.data['state']='20.1'
        self.poll()
        self.assertEqual(self.room(),20.1)
        self.assertEqual(self.r._indoor_event.report()['state'],'reported')

    def test_bad_states(self):
        for key,values in dict(state=['unknown','unavailable','nan','inf',True,81,-41,None],
                               attributes=[{},dict(self.data['attributes'],restored=True)],
                               entity_id=['sensor.other'],last_reported=[None,'2026-01-01','bad']).items():
            for value in values:
                self.poll()
                with patch.dict(self.data,{key:value}), self.assertRaises(ValueError):
                    self.poll()
                self.assertIsNone(self.room())

    def test_bounds(self):
        self.age(7200)
        self.poll()
        self.assertEqual(self.room(),19.3)
        for age in [43201,-6]:
            self.age(age)
            with self.assertRaises(ValueError):
                self.poll()
            self.assertIsNone(self.room())

    def test_failure(self):
        self.poll()
        self.response.status_code=503
        with self.assertRaises(ValueError):
            self.poll()
        self.assertIsNone(self.room())
        self.response.status_code=200
        self.poll()
        self.g['requests'].get.side_effect=TimeoutError()
        with self.assertRaises(TimeoutError):
            self.poll()
        self.assertIsNone(self.room())

    def test_non_room(self):
        read=self.g['_hpi_ha_number']
        self.assertEqual(read('outside',{},-55,125,3,with_report=True),'native')
        self.assertEqual(read('humidity',{},0,100,3),'native')
        self.g['requests'].get.assert_not_called()
        self.g['_temp_primary']['outtemp']=dict(value=4,src='ha',ts=self.wall-181)
        self.g['statusdict'].update(outtemp=dict(value=4),outtemp_status=dict(value='ok'))
        self.assertIsNone(self.r.fresh_room_sensor('outtemp',self.wall))

    def test_meta(self):
        self.data['last_updated']=self.data.pop('last_reported')
        self.poll()
        self.g['statusdict']['intemp_status']['value']='outdated'
        self.assertIsNone(self.room())
        self.poll()
        self.g['statusdict']['intemp']['value']=20
        self.assertIsNone(self.room())
        self.poll()
        self.g['_temp_primary']['intemp']['ts']+=1
        self.assertIsNone(self.room())

    def test_long_stable_state_does_not_authorize_control(self):
        for age in [7201,10740,29700,43200]:
            self.age(age)
            self.assertEqual(self.poll(),self.wall-age)
            self.assertEqual(self.r._indoor_event.report()['state'],'held_observation')
            self.assertIsNone(self.room())
        self.age(0)
        self.data['state']='19.2'
        self.poll()
        self.assertEqual(self.room(),19.2)

    def test_poll_cannot_renew_report(self):
        self.age(7190)
        stamp=self.poll()
        self.wall+=20
        self.mono+=20
        self.assertIsNone(self.room())
        self.assertEqual(self.poll(),stamp)
        self.assertIsNone(self.room())
        self.mono+=181
        self.assertEqual(self.r._indoor_event.report()['state'],'expired')
        self.data['state']='unavailable'
        with self.assertRaises(ValueError):
            self.poll()
        self.assertEqual(self.r._indoor_event.report()['state'],'no_valid_poll')
        self.assertIsNone(self.room())
