import unittest, tempfile, threading
from types import SimpleNamespace as S
from test_minus_lease import ns, clock
Lease=ns['_LocalCHLease']
ns['_ac03_points']=lambda points:tuple(points)
ns['_ac03_raw_band']=lambda outside:0
class Plus(unittest.TestCase):
 def setUp(self):
  self.t=tempfile.TemporaryDirectory();self.addCleanup(self.t.cleanup)
  clock.t=1000.;clock.w=1797855642.
  self.room=20.9;self.s=S(target=29,heating=True,mode='quiet',relay=True,hz=40,requested_hz=40,return_temp=28,supply_temp=30)
  self.rt=S(control='auto',fault=None,resume_requested=False,curve_settings=lambda:{'mode':'manual','points':[29]},fresh_room_sensor=lambda k,w:self.room if k=='intemp' else 8.,g={'hcman':[29],'_temp_primary':{},'new_tempchange':self.write},frames_lock=threading.Lock(),frames={'R141':(clock.t,[0,0,0,0])},learning=S(cancel=lambda:None),reg=S(reset=lambda:None))
  self.commands=[];self.job=Lease(self.rt,self.t.name);self.job.airwell=(clock.t,True);self.job.safe_sample=lambda now:(self.s,29,now);self.job.minus_clear=lambda:True
 def write(self,kind,value,mode):self.commands.append(value);self.s.target=value;return None,True
 def elig(self):return self.job.eligible(self.s,29,clock.w)
 def test_valid(self):self.assertIsNone(self.elig())
 def test_old_cold_case(self):self.room=19.;self.assertIsNone(self.elig())
 def test_upper(self):self.room=21.5;self.assertEqual(self.elig(),'comfort_or_sensor')
 def test_sensor_loss(self):self.room=None;self.assertEqual(self.elig(),'comfort_or_sensor')
 def test_relative_rise(self):self.job.row={'room':20.9};self.room=21.2;self.assertEqual(self.elig(),'room_rise')
 def test_airwell(self):self.job.airwell=None;self.assertEqual(self.elig(),'heater_or_airwell')
 def test_heater(self):self.rt.frames['R141']=(clock.t,[0,0,0,256]);self.assertEqual(self.elig(),'heater_or_airwell')
 def test_hz(self):self.s.hz=0;self.assertEqual(self.elig(),'operating_guard')
 def test_held(self):
  self.room=None;self.rt.g['_temp_primary']={'intemp':{'src':'ha','ts':clock.w-2400,'value':20.9}};self.rt.g['_hpi_ha_temp_max_age']=lambda:180;self.rt._indoor_event=S(valid=lambda *a,**k:k.get('observation') is True);self.rt.raw=lambda k:'ok' if k=='intemp_status' else 20.9;self.assertIsNone(self.elig());self.rt.g['_temp_primary']['intemp']['ts']=clock.w-7201;self.assertEqual(self.elig(),'comfort_or_sensor')
 def test_one_shot(self):
  self.job.born=clock.t-601
  for _ in range(101):
   self.job.airwell=(clock.t,True);self.rt.frames['R141']=(clock.t,[0,0,0,0]);self.job.step(clock.t,clock.w);clock.t+=3;clock.w+=3
  self.assertEqual(self.commands,[30]);self.assertEqual(self.job.state,'confirm');self.assertEqual(self.job.row['room'],20.9)
  self.job.airwell=(clock.t,True);self.rt.frames['R141']=(clock.t,[0,0,0,0]);self.job.step(clock.t,clock.w);self.assertEqual(self.job.state,'active')
  self.room=21.2;clock.t+=3;clock.w+=3;self.job.airwell=(clock.t,True);self.rt.frames['R141']=(clock.t,[0,0,0,0]);self.job.step(clock.t,clock.w);self.assertEqual(self.commands,[30,29]);clock.t+=13;clock.w+=13;self.job.step(clock.t,clock.w);self.assertEqual(self.job.state,'done');self.assertEqual(self.job.row['result'],'base_confirmed')
if __name__=='__main__':unittest.main(verbosity=2)
