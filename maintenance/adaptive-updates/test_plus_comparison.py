import unittest, tempfile, threading, json
from pathlib import Path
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
 def qualify(self):
  self.job.born=clock.t-601
  for _ in range(101):
   self.job.airwell=(clock.t,True);self.rt.frames['R141']=(clock.t,[0,0,0,0]);self.job.step(clock.t,clock.w);clock.t+=3;clock.w+=3
 def advance(self,n=3):
  clock.t+=n;clock.w+=n;self.job.airwell=(clock.t,True);self.rt.frames['R141']=(clock.t,[0,0,0,0]);self.job.step(clock.t,clock.w)
 def test_audit(self):
  self.qualify();self.advance()
  self.assertEqual(self.job.plus_report()['confirmed_target'],30)
  self.room=21.2;self.advance();self.advance(13)
  r=self.job.plus_report()
  self.assertEqual(r['result'],'base_confirmed')
  self.assertEqual(r['return_reason'],'room_rise')
  self.assertEqual(r['restored_target'],29)
  self.assertTrue(r['issued']<=r['command_ack']<=r['confirmed']<=r['last_confirmed']<=r['return_triggered']<=r['return_requested']<=r['return_ack']<=r['restored'])
 def test_no_readback(self):
  self.rt.g['new_tempchange']=lambda *args:(None,True)
  self.qualify();self.advance(35)
  self.assertEqual(self.job.plus_report()['result'],'correction_not_confirmed')
  self.assertIsNone(self.job.plus_report()['confirmed'])
 def test_spontaneous_base(self):
  self.qualify();self.advance();self.s.target=29;self.advance(15)
  self.assertEqual(self.job.plus_report()['result'],'native_base_without_return_ack')
  self.assertIsNone(self.job.plus_report()['return_ack'])
 def test_no_ack(self):
  self.rt.g['new_tempchange']=lambda *args:(None,False)
  self.qualify();self.advance(15)
  self.assertEqual(self.job.plus_report()['result'],'correction_not_confirmed')
  self.assertEqual(self.job.plus_report()['return_reason'],'no_ack')
 def test_guard_loss(self):
  self.qualify();self.advance();self.job.safe_sample=lambda now:(_ for _ in ()).throw(ValueError())
  self.advance();self.assertEqual(self.job.plus_report()['return_reason'],'guard_or_telemetry')
  self.job.safe_sample=lambda now:(self.s,29,now);self.advance();self.advance(13)
  self.assertEqual(self.job.plus_report()['result'],'base_confirmed')
 def test_repeat_only_once(self):
  old=self.job.path
  record=dict(version=1,base=29,start=clock.w-100,done=True,result='base_confirmed')
  old.write_text(json.dumps(record))
  new=Lease(self.rt,self.t.name)
  self.assertEqual(new.path.stem[-2:],'02');self.assertEqual(new.state,'armed')
  new.save(dict(record,confirmed=clock.w-50))
  again=Lease(self.rt,self.t.name)
  self.assertEqual(again.path,new.path);self.assertEqual(again.state,'done')
  self.assertEqual(json.loads(old.read_text()),record)
 def test_no_repeat_on_unresolved(self):
  self.job.save(dict(version=1,base=29,start=clock.w-100,done=False))
  new=Lease(self.rt,self.t.name)
  self.assertEqual(new.path,self.job.path);self.assertEqual(new.state,'return')
 def test_no_repeat_if_confirmed(self):
  self.job.save(dict(version=1,base=29,start=clock.w-100,done=True,result='base_confirmed',confirmed=clock.w-90))
  self.assertEqual(Lease(self.rt,self.t.name).state,'done')
 def test_return_waits_for_control(self):
  self.qualify();self.advance();self.rt.control='manual';self.advance()
  self.assertEqual(self.commands,[30]);self.assertEqual(self.job.state,'return')
  self.rt.control='auto';self.advance();self.advance(13);self.assertEqual(self.commands,[30,29])
if __name__=='__main__':unittest.main(verbosity=2)
