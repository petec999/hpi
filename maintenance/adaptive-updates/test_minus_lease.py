import ast, json, math, os, tempfile, threading, unittest
from pathlib import Path
from types import SimpleNamespace
source=Path(__file__).with_name('_hpi_adaptive_runtime.py').read_text()
tree=ast.parse(source)
nodes=[n for n in tree.body if isinstance(n,ast.ClassDef) and n.name in ('_LocalCHLease','_LocalCHMinus')]
clock=SimpleNamespace(t=1000.,w=1797843600.,monotonic=lambda:clock.t,time=lambda:clock.w)
ns=dict(time=clock,Path=Path,math=math,json=json,os=os,tempfile=tempfile,threading=threading,_ac03_num=lambda n:type(n) in (float,int) and math.isfinite(n))
exec(compile(ast.Module(body=nodes,type_ignores=[]),'lease','exec'),ns)
Lease=ns['_LocalCHMinus']
class Tests(unittest.TestCase):
 def setUp(self):
  clock.t=1000.;clock.w=1797843600.
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
  self.commands=[]
  self.s=SimpleNamespace(target=30.,hz=40.,requested_hz=40.,return_temp=29.,supply_temp=31.,heating=True,mode='quiet',relay=True)
  self.rt=SimpleNamespace(_ch_lease=SimpleNamespace(state='expired',row={}),control='auto',fault=None,resume_requested=False,
    g={'new_tempchange':self.write,'_temp_primary':{'intemp':{'ts':clock.w-30}}},learning=SimpleNamespace(cancel=lambda:None),reg=SimpleNamespace(reset=lambda:None))
  self.room=20.6;self.base=30;self.air=True;self.heater=True;self.safe=True;self.ack=True
  self.job=self.make()
 def write(self,kind,value,mode):
  self.commands.append(value)
  if self.ack:self.s.target=value
  return None,self.ack
 def make(self):
  j=Lease(self.rt,self.tmp.name)
  j.safe_sample=lambda now:(self.s,self.base,clock.t) if self.safe else (_ for _ in ()).throw(ValueError())
  j.current_base=lambda base,wall:True
  j.heater_off=lambda:self.heater
  j.airwell_clear=lambda now:self.air
  self.rt.fresh_room_sensor=lambda key,wall:self.room
  return j
 def advance(self,n=3):
  clock.t+=n;clock.w+=n;self.job.step(clock.t,clock.w)
 def start(self):
  self.job.born=clock.t-1000
  self.job.room_reports=[(clock.w-120,20.3),(clock.w-30,20.6)]
  self.s.hz=self.s.requested_hz=0
  self.advance()
  self.s.hz=self.s.requested_hz=40
  for _ in range(63):self.advance()
  self.assertEqual(self.commands, [29]);self.assertEqual(self.job.state,'active')
 def test_start_then_stop(self):
  self.start();self.s.hz=self.s.requested_hz=0
  self.advance();self.assertEqual(self.commands,[29,30])
  self.advance(13);self.assertEqual(self.job.state,'done');self.assertEqual(self.job.row['result'],'base_confirmed')
 def test_room_drop(self):
  self.start();self.room=20.0;self.advance();self.assertEqual(self.commands,[29,30])
 def test_room_loss(self):
  self.start();self.room=None;self.advance();self.assertEqual(self.commands,[29,30])
 def test_airwell_start(self):
  self.start();self.air=False;self.advance();self.assertEqual(self.commands,[29,30])
 def test_ownership_change(self):
  self.start();self.rt.control='manual';self.advance();self.assertEqual(self.commands,[29]);self.assertEqual(self.job.state,'return')
 def test_external_target(self):
  self.start();self.s.target=32;self.advance(13);self.assertEqual(self.commands,[29]);self.assertEqual(self.job.state,'done')
 def test_native_curve_changed(self):
  self.start();self.base=31;self.advance();self.assertEqual(self.commands,[29,31])
 def test_curve_matches_owned(self):
  self.start();self.base=29;self.advance();self.assertEqual(self.commands,[29]);self.assertEqual(self.job.row['result'],'native_base_now_matches')
 def test_restart_return(self):
  self.start();self.job=self.make();self.advance();self.assertEqual(self.commands,[29,30]);self.advance(13);self.assertEqual(self.job.state,'done')
 def test_timeout(self):
  self.start();self.advance(7200);self.assertEqual(self.commands,[29,30])
 def test_protection_wait(self):
  self.start();self.safe=False;self.advance();self.assertEqual(self.commands,[29])
  self.safe=True;self.advance();self.assertEqual(self.commands,[29,30])
 def test_heater_wait(self):
  self.start();self.heater=False;self.advance();self.assertEqual(self.commands,[29]);self.heater=True;self.advance();self.assertEqual(self.commands,[29,30])
 def test_plus_gate(self):
  self.rt._ch_lease.state='active';self.job.born=0;self.advance();self.assertEqual(self.job.reason,'plus_active_or_unresolved');self.assertEqual(self.commands,[])
 def test_plus_external_target(self):
  self.rt._ch_lease.state='done';self.rt._ch_lease.row={'done':True,'result':'external_target'};self.assertFalse(self.job.plus_clear())
 def test_no_two_report_gate_but_cycle_still_required(self):
  self.job.born=0;self.advance();self.assertEqual(self.job.reason,'wait_natural_start')
 def hold_room(self,seconds):
  for _ in range(seconds//3):
   clock.t+=3;clock.w+=3;self.job.observed_room(clock.w)
 def test_valid_event_hold_qualifies_without_second_report(self):
  self.job.observed_room(clock.w);self.hold_room(600)
  self.assertEqual(len(self.job.room_reports),1)
  self.assertTrue(self.job.room_qualified(self.room))
  self.job.born=clock.t-1000;self.s.hz=self.s.requested_hz=0;self.advance()
  self.s.hz=self.s.requested_hz=40
  for _ in range(63):self.advance()
  self.assertEqual(self.commands,[29]);self.assertEqual(self.job.state,'active')
 def test_real_clock_order_step_and_preflight(self):
  # The old test clock returned exactly the same timestamp for every read.
  # Real monotonic advances even within one guard tick.
  previous=clock.monotonic
  self.addCleanup(setattr,clock,'monotonic',previous)
  def monotonic():
   clock.t+=0.0001
   return clock.t
  clock.monotonic=monotonic
  self.test_valid_event_hold_qualifies_without_second_report()
 def test_guard_after_observation_uses_current_time(self):
  self.job.observed_room(clock.w);self.hold_room(600)
  tick=clock.t
  clock.t+=0.001
  self.job.observed_room(clock.w)
  self.job.cycle_start=tick-60
  self.assertIsNone(self.job.guard(self.s,self.base,tick,clock.w,self.room,True))
 def test_held_before_old_threshold_qualifies(self):
  self.job.observed_room(clock.w);self.hold_room(597)
  self.assertTrue(self.job.room_qualified(self.room))
 def test_valid_room_after_missing_poll_no_trend_delay(self):
  self.job.observed_room(clock.w);self.hold_room(600)
  self.room=None;self.assertIsNone(self.job.observed_room(clock.w));self.room=20.6
  self.job.observed_room(clock.w)
  self.assertTrue(self.job.room_qualified(self.room))
 def test_held_stale_timestamp_rejected(self):
  self.job.observed_room(clock.w);self.hold_room(600)
  self.rt.g['_temp_primary']['intemp']['ts']=clock.w-7201
  self.assertIsNone(self.job.observed_room(clock.w))
 def test_decline_above_floor_does_not_block_start(self):
  self.job.observed_room(clock.w);self.hold_room(600)
  self.room=20.3;self.rt.g['_temp_primary']['intemp']['ts']=clock.w
  self.job.observed_room(clock.w)
  self.assertTrue(self.job.room_qualified(self.room));self.hold_room(600)
  self.assertTrue(self.job.room_qualified(self.room))
 def test_below_floor_never_qualifies(self):
  self.room=19.9;self.job.observed_room(clock.w);self.hold_room(600)
  self.assertFalse(self.job.room_qualified(self.room))
 def test_floor_20_start_and_restart_recovery(self):
  self.room=20.0
  self.test_valid_event_hold_qualifies_without_second_report()
  self.assertEqual(self.job.row['room'],20.0)
  self.job=self.make();self.advance()
  self.assertEqual(self.commands,[29,30])
  self.advance(13);self.assertEqual(self.job.state,'done')
 def test_floor_20_return_on_any_drop_below_floor(self):
  self.room=20.0
  self.test_valid_event_hold_qualifies_without_second_report()
  self.room=19.9;self.advance()
  self.assertEqual(self.commands,[29,30])
 def test_gap_then_valid_report_no_trend_delay(self):
  self.job.observed_room(clock.w);self.hold_room(600)
  clock.t+=21;clock.w+=21;self.job.observed_room(clock.w)
  self.assertTrue(self.job.room_qualified(self.room))
 def test_held_report_does_not_change_timestamp(self):
  stamp=self.rt.g['_temp_primary']['intemp']['ts'];self.job.observed_room(clock.w);self.hold_room(600)
  self.assertEqual(self.job.room_reports,[(stamp,self.room)])
  self.assertEqual(self.rt.g['_temp_primary']['intemp']['ts'],stamp)
 def test_airwell_stale(self):
  self.air=False;self.job.born=0;self.advance();self.assertEqual(self.job.reason,'heater_or_airwell')
 def test_low_room(self):
  self.room=19.9;self.advance();self.assertEqual(self.job.reason,'room_trend_or_margin')
 def test_no_retry_after_done(self):
  self.test_start_then_stop();self.job=self.make();self.advance();self.assertEqual(self.commands,[29,30])
 def test_unconfirmed_write(self):
  self.ack=False;self.job.born=0;self.job.room_reports=[(clock.w-120,20.3),(clock.w-30,20.6)]
  self.s.hz=self.s.requested_hz=0;self.advance();self.s.hz=self.s.requested_hz=40
  for _ in range(64):self.advance()
  self.assertEqual(self.commands,[29]);self.advance(30);self.assertEqual(self.job.row['result'],'correction_not_confirmed')
 def test_deadline(self):
  clock.w=self.job.STOP;self.advance();self.assertEqual(self.job.state,'expired')
 def test_minus_permitted_while_plus_armed(self):
  self.rt._ch_lease.state='armed';self.start()
 def test_minus_blocked_while_plus_recovering(self):
  self.rt._ch_lease.state='return';self.job.born=0;self.advance();self.assertEqual(self.job.reason,'plus_active_or_unresolved')
 def positive(self):
  pos=ns['_LocalCHLease'](self.rt,self.tmp.name)
  pos.born=0
  pos.safe_sample=lambda now:(self.s,self.base,clock.t)
  pos.eligible=lambda s,b,w:None
  self.rt._ch_minus_lease=self.job
  return pos
 def test_plus_waits_while_minus_armed(self):
  pos=self.positive();pos.step(clock.t,clock.w);self.assertEqual(pos.reason,'minus_not_terminal');self.assertEqual(self.commands,[])
 def test_plus_waits_while_minus_active(self):
  self.start();pos=self.positive();pos.step(clock.t,clock.w);self.assertEqual(pos.reason,'minus_not_terminal')
 def test_plus_waits_while_minus_return_pending(self):
  self.start();self.job.state='return';pos=self.positive();self.assertFalse(pos.minus_clear())
 def test_plus_allowed_only_after_proven_return(self):
  self.test_start_then_stop();pos=self.positive();self.assertTrue(pos.minus_clear())
 def test_plus_rejects_minus_ambiguous_finish(self):
  self.test_external_target();pos=self.positive();self.assertFalse(pos.minus_clear())
 def test_plus_allowed_if_minus_expired_unsent(self):
  self.job.state='expired';pos=self.positive();self.assertTrue(pos.minus_clear())
 def test_plus_ignores_minus_gate_when_recovering(self):
  pos=self.positive();pos.save(dict(version=1,base=30,start=clock.w-100,done=False));pos.change('return','recovered')
  self.rt.curve_settings=lambda:{'mode':'manual','points':[30]};self.rt.g['hcman']=[30];self.rt.frames_lock=threading.Lock();self.rt.frames={'R141':(clock.t,[0,0,0,0])}
  ns['_ac03_points']=lambda points:tuple(points);ns['_ac03_raw_band']=lambda outside:0
  self.s.target=31;pos.step(clock.t,clock.w)
  self.assertEqual(self.commands,[30])
 def test_missing_minus_blocks_positive(self):
  pos=self.positive()
  del self.rt._ch_minus_lease
  self.assertFalse(pos.minus_clear())
 def interrupted_journal(self,**changes):
  row=dict(version=1,done=True,base=30,start=1797840000.,
    confirmed=1797840005.,return_reason='heater_or_airwell',return_requested=1797840900.,
    return_ack=1797840902.,restored=1797840914.5,ended=1797840914,room=20,
    result='base_confirmed')
  row.update(changes)
  old=Path(self.tmp.name)/'.adaptive-ch-minus-one-shot-01.json'
  old.write_text(json.dumps(row));return old
 def test_repeat_only_interrupted_exact_trial(self):
  old=self.interrupted_journal();before=old.read_bytes();self.job=self.make()
  self.assertEqual(self.job.path.name,'.adaptive-ch-minus-one-shot-02.json')
  self.assertEqual(self.job.state,'armed');self.assertEqual(self.commands,[])
  self.start();self.assertEqual(old.read_bytes(),before)
  self.job=self.make();self.advance();self.advance(13)
  self.assertEqual(self.job.state,'done');self.assertEqual(self.commands,[29,30])
  self.job=self.make();self.assertEqual(self.job.state,'done');self.advance()
  self.assertEqual(self.commands,[29,30]);self.assertEqual(old.read_bytes(),before)
 def test_no_repeat_on_other_return_reason(self):
  self.interrupted_journal(return_reason='room_drop');self.job=self.make()
  self.assertEqual(self.job.state,'done');self.assertEqual(self.job.path.name,'.adaptive-ch-minus-one-shot-01.json')
 def test_no_repeat_without_ack(self):
  self.interrupted_journal(return_ack=None);self.job=self.make()
  self.assertEqual(self.job.state,'done');self.assertEqual(self.commands,[])
 def test_no_repeat_for_unfinished_original(self):
  self.interrupted_journal(done=False);self.job=self.make()
  self.assertEqual(self.job.state,'return');self.assertEqual(self.job.path.name,'.adaptive-ch-minus-one-shot-01.json')
 def test_repeat_preserves_plus_gate(self):
  self.interrupted_journal();self.job=self.make();pos=self.positive()
  self.assertFalse(pos.minus_clear())
  self.rt._ch_lease.state='active';self.job.born=0;self.advance()
  self.assertEqual(self.job.reason,'plus_active_or_unresolved');self.assertEqual(self.commands,[])
 def test_repeat_recovers_if_original_audit_missing(self):
  old=self.interrupted_journal();self.job=self.make();self.start()
  old.unlink();self.job=self.make();self.assertEqual(self.job.state,'return')
  self.advance();self.advance(13);self.assertEqual(self.commands,[29,30])
  self.assertEqual(self.job.state,'done')
 def test_one_valid_report_floor_start(self):
  self.room=20.0;self.job.born=clock.t-1000
  self.s.hz=self.s.requested_hz=0;self.advance()
  self.s.hz=self.s.requested_hz=40
  for _ in range(63):self.advance()
  self.assertEqual(self.commands,[29]);self.assertEqual(self.job.state,'active')
 def test_stale_room_blocks_actual_start(self):
  self.job.born=0;self.rt.g['_temp_primary']['intemp']['ts']=clock.w-7201
  self.advance();self.assertEqual(self.job.reason,'comfort_or_sensor');self.assertEqual(self.commands,[])
 def test_invalid_room_direct(self):
  for value in (None,float('nan'),19.9):
   self.assertFalse(self.job.room_qualified(value))
 def second_terminal(self,**changes):
  old=self.interrupted_journal()
  row=json.loads(old.read_text())
  row.update(return_reason='cycle_ended_or_frequency')
  row.update(changes)
  second=old.with_name('.adaptive-ch-minus-one-shot-02.json')
  second.write_text(json.dumps(row));return old,second
 def test_third_preserves_prior_journals(self):
  old,second=self.second_terminal();prior=[x.read_bytes() for x in (old,second)]
  self.job=self.make();self.assertEqual(self.job.path.name,'.adaptive-ch-minus-one-shot-03.json')
  self.start();self.assertEqual([x.read_bytes() for x in (old,second)],prior)
  self.s.hz=self.s.requested_hz=0;self.advance();self.advance(13)
  self.assertEqual(self.job.state,'done');self.job=self.make();self.assertEqual(self.job.state,'done')
  self.advance();self.assertEqual(self.commands,[29,30])
 def test_third_no_repeat_after_other_reason(self):
  _,second=self.second_terminal(return_reason='room_drop')
  self.job=self.make();self.assertEqual(self.job.path,second);self.assertEqual(self.job.state,'done')
 def test_third_no_repeat_without_ack(self):
  _,second=self.second_terminal(return_ack=None)
  self.job=self.make();self.assertEqual(self.job.path,second)
 def test_third_recovers_if_audit_files_missing(self):
  old,second=self.second_terminal();self.job=self.make();self.start()
  old.unlink();second.unlink();self.job=self.make();self.assertEqual(self.job.state,'return')
  self.advance();self.advance(13);self.assertEqual(self.job.state,'done')
  self.assertEqual(self.commands,[29,30])
 def test_third_does_not_override_active_second(self):
  _,second=self.second_terminal(done=False)
  self.job=self.make();self.assertEqual(self.job.path,second);self.assertEqual(self.job.state,'return')
 def held_observation(self,valid=True,age=10000):
  row=self.rt.g['_temp_primary']['intemp']
  row.update(src='ha',value=20.6,ts=clock.w-age)
  self.rt._indoor_event=SimpleNamespace(STATE_HOLD=43200,valid=lambda *a,**k:valid)
  self.rt.g['_hpi_ha_temp_max_age']=lambda:180
  self.rt.raw=lambda key:'ok' if key=='intemp_status' else 20.6
  self.room=None
 def test_held_ha_observation_not_confused_with_lost_poll(self):
  self.held_observation();self.assertEqual(self.job.observed_room(clock.w),20.6)
  self.job.born=clock.t-1000;self.s.hz=self.s.requested_hz=0;self.advance()
  self.s.hz=self.s.requested_hz=40
  for _ in range(63):self.advance()
  self.assertEqual(self.commands,[29]);self.assertEqual(self.job.state,'active')
  self.rt._indoor_event.valid=lambda *a,**k:False
  self.advance();self.assertEqual(self.commands,[29,30])
 def test_held_ha_observation_expired(self):
  self.held_observation(age=43201);self.assertIsNone(self.job.observed_room(clock.w))
 def test_held_ha_observation_bad_poll(self):
  self.held_observation(valid=False);self.assertIsNone(self.job.observed_room(clock.w))
 def test_held_ha_observation_invalid_status(self):
  self.held_observation();self.rt.raw=lambda key:'unknown'
  self.assertIsNone(self.job.observed_room(clock.w))

 def third_collision(self,**changes):
  old,second=self.second_terminal()
  row=dict(version=1,done=True,base=29,start=clock.w-250,
    confirmed=clock.w-245,ended=int(clock.w-9),room=21.5,
    result='native_base_now_matches',return_reason='base_unconfirmed')
  row.update(changes)
  third=second.with_name('.adaptive-ch-minus-one-shot-03.json')
  third.write_text(json.dumps(row));return old,second,third
 def test_fourth_arms_only_verified_legacy_collision(self):
  prior=self.third_collision();data=[x.read_bytes() for x in prior]
  self.job=self.make();self.assertEqual(self.job.path.stem[-2:],'04')
  self.start();self.assertEqual([x.read_bytes() for x in prior],data)
 def test_fourth_no_retry_on_safety_return(self):
  self.third_collision(return_reason='room_drop');self.job=self.make()
  self.assertEqual(self.job.state,'done');self.assertEqual(self.job.path.stem[-2:],'03')
 def test_fourth_no_retry_without_confirm(self):
  self.third_collision(confirmed=None);self.job=self.make()
  self.assertEqual(self.job.path.stem[-2:],'03')
 def test_fourth_no_retry_after_return_write(self):
  self.third_collision(return_requested=clock.w-10);self.job=self.make()
  self.assertEqual(self.job.path.stem[-2:],'03')
 def test_fourth_no_retry_after_long_collision(self):
  self.third_collision(start=clock.w-600);self.job=self.make()
  self.assertEqual(self.job.path.stem[-2:],'03')
 def test_fourth_rearm_next_natural_cycle_without_write(self):
  self.third_collision();self.job=self.make();self.start()
  fourth=self.job.path
  self.base=29;self.advance()
  self.assertEqual(self.job.path.stem[-2:],'05')
  self.assertEqual(self.job.state,'armed');self.assertEqual(self.commands,[29])
  saved=fourth.read_bytes();self.assertTrue(json.loads(saved)['retry_eligible'])
  for _ in range(80):self.advance()
  self.assertEqual(self.commands,[29])
  self.s.hz=self.s.requested_hz=0;self.advance()
  self.s.hz=self.s.requested_hz=40
  for _ in range(63):self.advance()
  self.assertEqual(self.commands,[29,28]);self.assertEqual(self.job.state,'active')
  self.assertEqual(fourth.read_bytes(),saved)
  self.base=28;self.advance()
  self.assertEqual(self.job.state,'done');self.assertEqual(self.commands,[29,28])
  self.job=self.make();self.assertEqual(self.job.path.stem[-2:],'05')
  self.assertEqual(self.job.state,'done')
 def test_fifth_recovery_after_restart_before_new_trial(self):
  self.third_collision();self.job=self.make();self.start()
  self.base=29;self.advance();self.job=self.make()
  self.assertEqual(self.job.path.stem[-2:],'05');self.assertEqual(self.job.state,'armed')
  self.assertEqual(self.commands,[29])
 def test_fourth_match_with_room_drop_no_retry(self):
  self.third_collision();self.job=self.make();self.start()
  self.base=29;self.room=19.9;self.advance()
  self.assertEqual(self.job.state,'done');self.assertEqual(self.job.path.stem[-2:],'04')
  self.job=self.make();self.assertEqual(self.job.path.stem[-2:],'04')
 def test_fourth_unverified_matching_base_no_retry(self):
  self.third_collision();self.job=self.make();self.start()
  self.base=29;self.job.current_base=lambda b,w:False;self.advance()
  self.assertEqual(self.job.state,'return');self.assertEqual(self.commands,[29])
 def test_fourth_proven_return_no_fifth(self):
  self.third_collision();self.job=self.make();self.test_start_then_stop()
  self.job=self.make();self.assertEqual(self.job.path.stem[-2:],'04')
  self.assertEqual(self.job.state,'done')

 def fourth_room_stop(self,**changes):
  prior=self.third_collision()
  row=dict(version=1,done=True,base=28,start=clock.w-185,
           confirmed=clock.w-180,return_requested=clock.w-108,
           return_ack=clock.w-106,restored=clock.w-94.5,
           ended=int(clock.w-94.5),room=21.2,
           return_reason='room_drop',result='base_confirmed')
  row.update(changes)
  fourth=prior[-1].with_name('.adaptive-ch-minus-one-shot-04.json')
  fourth.write_text(json.dumps(row));return (*prior,fourth)
 def test_sixth_rearms_after_exact_short_room_stop(self):
  prior=self.fourth_room_stop();saved=[x.read_bytes() for x in prior]
  self.job=self.make();self.assertEqual(self.job.path.stem[-2:],'06')
  self.start()
  self.assertEqual(self.job.row['room_reference_at'],self.rt.g['_temp_primary']['intemp']['ts'])
  self.assertEqual([x.read_bytes() for x in prior],saved)
 def test_sixth_rejects_stale_room_reference_then_new_event(self):
  self.fourth_room_stop();self.job=self.make();self.job.born=clock.t-1000
  self.rt.g['_temp_primary']['intemp']['ts']=self.job.room_reference_after-1
  self.s.hz=self.s.requested_hz=0;self.advance()
  self.s.hz=self.s.requested_hz=40
  for _ in range(63):self.advance()
  self.assertEqual(self.commands,[]);self.assertEqual(self.job.reason,'await_updated_room_reference')
  self.room=20.9;self.rt.g['_temp_primary']['intemp']['ts']=clock.w
  for _ in range(63):self.advance()
  self.assertEqual(self.commands,[29]);self.assertEqual(self.job.row['room'],20.9)
 def test_sixth_early_drop_still_immediate_and_no_retry(self):
  self.fourth_room_stop();self.job=self.make();self.start()
  self.room=20.3;self.advance()
  self.assertEqual(self.commands,[29,30]);self.advance(13)
  self.assertEqual(self.job.row['return_reason'],'room_drop')
  self.job=self.make();self.assertEqual(self.job.path.stem[-2:],'06')
  self.assertEqual(self.job.state,'done')
 def test_sixth_no_repeat_without_ack(self):
  self.fourth_room_stop(return_ack=None);self.job=self.make()
  self.assertEqual(self.job.path.stem[-2:],'04')
 def test_sixth_no_repeat_for_unknown_return(self):
  self.fourth_room_stop(return_reason='heater_or_airwell');self.job=self.make()
  self.assertEqual(self.job.path.stem[-2:],'04')
 def test_sixth_no_repeat_for_long_room_drop(self):
  self.fourth_room_stop(start=clock.w-500,confirmed=clock.w-495)
  self.job=self.make();self.assertEqual(self.job.path.stem[-2:],'04')
 def test_sixth_recovery_preserves_previous_journals(self):
  prior=self.fourth_room_stop();saved=[x.read_bytes() for x in prior]
  self.job=self.make();self.start()
  self.job=self.make();self.assertEqual(self.job.state,'return')
  self.advance();self.advance(13)
  self.assertEqual(self.commands,[29,30]);self.assertEqual(self.job.state,'done')
  self.assertEqual([x.read_bytes() for x in prior],saved)
 def test_sixth_does_not_override_existing_fifth(self):
  prior=self.fourth_room_stop()
  fifth=prior[-1].with_name('.adaptive-ch-minus-one-shot-05.json')
  fifth.write_bytes(prior[-1].read_bytes())
  self.job=self.make();self.assertEqual(self.job.path.stem[-2:],'05')
 def test_sixth_fresh_floor_unchanged(self):
  self.fourth_room_stop();self.job=self.make();self.room=19.9
  self.advance();self.assertEqual(self.job.reason,'room_trend_or_margin')
  self.assertEqual(self.commands,[])

if __name__=='__main__':unittest.main(verbosity=2)
