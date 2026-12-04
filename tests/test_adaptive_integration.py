import os
import runpy
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import logging
from adaptive.live_runtime import Runtime

ROOT=Path(__file__).resolve().parents[1]

class FakeGPIO:
    values={1:"1",2:"1"}
    @classmethod
    def input(cls,pin):
        return cls.values[pin]

class Decoder:
    GetCHTemp=staticmethod(lambda r:32)
    GetTwiTwo=staticmethod(lambda r:[34,38])
    GetCompInfo=staticmethod(lambda r:[45,45,2,320,30])
    GetMode=staticmethod(lambda r:"turbo")
    Get3way=staticmethod(lambda r:"CH")
    GetDefrost=staticmethod(lambda r:"OFF")
    GetAntifreeze=staticmethod(lambda r:"OFF")
    GetError=staticmethod(lambda r:0)

class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.writes=[]
        self.g=dict(logging=logging,GPIO=FakeGPIO,PyHaier=Decoder,
                    freqlimitpin=1,heatdemandpin=2,get_temp_zone=lambda v:"normal",
                    statusdict={k:{"value":"off"} for k in ("defrost","antifreeze","service_set_pump","service_set_heater","antifreeze_custom","anti_legionella_active","ch_cooling")},
                    flimit="auto",presetautochange="auto",newframe=[])
        self.g["statusdict"].update(pch={"value":"on"},ch_heating={"value":"on"},hcurve={"value":32},outtemp={"value":1})
        self.g["new_presetchange"]=lambda v:(self.writes.append(("preset",v)),True)
        self.g["flimitchange"]=lambda v:(self.writes.append(("relay",v)),"success")
        self.r=Runtime(self.g)
        self.clock=patch("adaptive.live_runtime.time.monotonic",return_value=1000)
        self.now=self.clock.start()
        self.addCleanup(self.clock.stop)
        self.refresh()
    def refresh(self):
        for k,n in self.r.SIZES.items():
            self.r.note(k,[5]+[0]*(n-1))
    def test_legacy_default(self):
        self.r.tick()
        self.assertEqual(self.r.control,"legacy")
        self.assertFalse(self.writes)
        self.r.legacy("preset","eco","normal")
        self.assertEqual(self.writes,[("preset","eco")])

    def test_heater_request_observer_ignores_defrost_and_preserves_auto_writes(self):
        self.r.choose("auto","legacy")
        # Reference setting Turbo + FLimit has no higher preset. With these
        # water readings Auto may remove FLimit; use an acknowledged readback.
        self.g["flimitchange"] = lambda value: (self.writes.append(("relay",value)), "success")
        def read_gpio(pin):
            return self.writes[-1][1] if pin==1 and self.writes else "1"
        with patch.object(FakeGPIO,"input",side_effect=read_gpio), \
                patch.object(Decoder,"GetTwiTwo",return_value=[29,30]), \
                patch.object(Decoder,"GetDefrost") as defrost:
            for elapsed in range(0, 2701, 30):
                self.now.return_value=1000+elapsed
                self.refresh()
                frame=[0]*self.r.SIZES["R141"]
                frame[3]=0x0100 if elapsed>=30 else 0
                self.r.note("R141",frame)
                defrost.return_value="DEFROST" if 600<=elapsed<=870 else "OFF"
                self.r.tick()
                observations=[e for e in self.r.report.events if e["kind"].startswith("heater_")]
                if elapsed<2700:
                    self.assertEqual(observations,[])
            self.assertEqual([e["kind"] for e in observations],["heater_co_shortfall"])
            self.assertEqual(self.writes,[("relay","0")])
    def test_curve_advisor_receives_live_readback_and_fresh_sensors(self):
        self.g["config"] = {"SETTINGS": {
            "heatingcurve": "manual", "hcslope": "1", "hcpshift": "0", "hcamp": "0",
            "hcman": "39,38,37,36,35,34,33,32,31,30,29,28,27,24"}}
        with (patch.object(self.r.energy, "settings", return_value={"enabled": True}),
              patch.object(self.r.energy, "poll") as poll,
              patch.object(Decoder, "GetPump", return_value="ON", create=True),
              patch.object(self.r, "fresh_room_sensor", side_effect=lambda key, wall: 20.6 if key == "intemp" else 1)):
            self.r.tick()
            daily = poll.call_args.kwargs["daily"]
            self.assertEqual((daily[0]["points"][7],daily[2],daily[3]),(32,20.6,1))
            state = poll.call_args.args[1]
            self.assertEqual(state[0], "co_run")
            self.assertEqual(state[7], (7, 32, "legacy", 20.6, 38, False))
            # The config still says 32 but the live calculated target changed.
            self.g["statusdict"]["hcurve"]["value"] = 33
            self.now.return_value += self.r.PERIOD
            self.refresh()
            self.r.tick()
            self.assertEqual(len(poll.call_args.args[1]), 7)
        self.assertEqual(self.writes, [])

    def test_report_still_samples_bedroom_weather_when_compressor_frames_are_absent(self):
        with (patch.object(self.r.energy, "settings", return_value={"enabled": True}),
              patch.object(self.r.energy, "poll") as poll,
              patch.object(self.r, "snapshot", side_effect=ValueError("CO idle")),
              patch.object(self.r, "fresh_room_sensor", side_effect=lambda key, wall: 19.7 if key=="intemp" else -3)):
            self.r.tick()
        self.assertIsNone(poll.call_args.args[1])
        self.assertEqual(poll.call_args.kwargs["daily"][2:], (19.7,-3))

    def test_actual_readback_and_stale_frames(self):
        s,zone,curve,_=self.r.snapshot()
        self.assertEqual((s.target,s.hz,s.mode,s.relay),(32,45,"turbo",True))
        self.now.return_value=1061
        with self.assertRaises(ValueError):
            self.r.snapshot()
        with self.assertRaises(ValueError):
            self.r.choose("auto","legacy")
    def test_observer_uses_same_frames_for_decoding_and_stamps(self):
        captured=tuple(self.r.frames[k][0] for k in ("R101","R141","R201","R241"))
        original=Decoder.GetCHTemp
        def interleaved(regs):
            self.now.return_value=1030
            self.refresh()
            return original(regs)
        with patch.object(Decoder,"GetCHTemp",side_effect=interleaved):
            self.r.observe_hysteresis()
        self.assertEqual(self.r.observer_frames,captured)
        self.assertTrue(all(stamp==1030 for stamp,_ in self.r.frames.values()))

    def test_gpio_failure_not_a_valid_off_state(self):
        with patch.object(FakeGPIO,"input",return_value=False):
            with self.assertRaises(ValueError):
                self.r.snapshot()
            with self.assertRaises(ValueError):
                self.r.choose("auto","legacy")
    def test_manual_ownership(self):
        self.r.choose("manual","legacy")
        self.r.legacy("preset","eco","normal")
        self.r.legacy("relay","0","normal")
        self.assertFalse(self.writes)
        self.r.manual("preset","quiet")
        self.assertEqual(self.writes,[("preset","quiet")])
    def test_priority_override(self):
        self.r.choose("manual","legacy")
        self.r.legacy("preset","turbo","frost")
        self.r.priority_write("relay","0")
        self.assertEqual(self.writes,[("preset","turbo"),("relay","0")])
    def test_auto_owns_outputs_independent_of_legacy_settings(self):
        self.g.update(flimit="manual",presetautochange="manual")
        self.r.choose("auto","legacy")
        self.assertEqual(self.r.control,"auto")
        self.assertEqual(self.g["flimit"],"manual")
        self.assertEqual(self.g["presetautochange"],"manual")
        self.r.legacy("relay","0","normal")
        self.r.legacy("preset","quiet","normal")
        self.assertFalse(self.writes)
        for now in range(1000,1901,30):
            self.now.return_value=now
            self.refresh()
            self.r.tick()
            if self.r.pending:
                break
        self.assertEqual(self.writes,[("preset","eco")])
        self.assertEqual(self.r.control,"auto")

    def test_activation_blocker_and_priority_preserved(self):
        self.g["get_temp_zone"]=lambda v:"warm"
        self.assertFalse(self.r.view()["ready"])
        self.assertIn("strefa",self.r.view()["activation_blocker"])
        with self.assertRaisesRegex(ValueError,"strefa"):
            self.r.choose("auto","legacy")
        self.assertEqual(self.r.control,"legacy")
        self.assertFalse(self.writes)

    def test_curve_editor_roundtrip_and_conflict(self):
        import configparser
        c=configparser.ConfigParser()
        c.read_dict({"SETTINGS":{"heatingcurve":"manual","heatingcurve_last":"manual","hcslope":"0.5","hcpshift":"0","hcamp":"1","hcman":",".join(["32"]*14),"flimit":"manual"},"MQTT":{"address":"test"}})
        self.g.update(config=c,loadconfig=lambda:None)
        before=self.r.curve_settings()
        self.assertEqual(len(before["points"]),14)
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"config.ini"
            with path.open("w") as f:c.write(f)
            new=dict(before,points=[33.0]*14)
            self.r.save_curve(new,before,path)
            self.assertEqual(self.r.curve_settings(),new)
            reread=configparser.ConfigParser();reread.read(path)
            self.assertEqual(reread["MQTT"]["address"],"test")
            self.assertEqual(reread["SETTINGS"]["flimit"],"manual")
            with self.assertRaises(ValueError):self.r.save_curve(before,before,path)
            with self.assertRaises(ValueError):self.r.save_curve(dict(new,points=[100]*14),new,path)
            self.assertFalse(self.writes)
            self.assertEqual(self.r.control,"legacy")

    def test_pause_reason_stopped_compressor_and_resume(self):
        self.r.choose("auto","legacy")
        with patch.object(Decoder,"GetCompInfo",return_value=[0,0,2,320,30]):
            self.r.tick()
            self.assertEqual(self.r.status["risk"],"paused")
            self.assertIn("Postój sprężarki",self.r.status["reason_pl"])
            self.assertEqual(self.r.control,"auto")
            self.assertFalse(self.writes)
        self.now.return_value+=30
        self.refresh()
        self.r.tick()
        self.assertIn("Zbieranie pomiarów",self.r.status["reason_pl"])
        self.assertEqual(self.r.control,"auto")

    def test_idle_preparation_limits_then_quiet_and_does_not_learn(self):
        self.r.choose("auto","legacy")
        def relay_write(v):
            self.writes.append(("relay",v))
            FakeGPIO.values[1]=v
            return "limit","success"
        self.g["flimitchange"]=relay_write
        self.g["statusdict"]["ch_heating"]["value"]="off"
        with patch.dict(FakeGPIO.values,{1:"0",2:"0"}):
            with patch.object(Decoder,"GetCompInfo",return_value=[0,0,2,320,30]), patch.object(Decoder,"GetMode",return_value="turbo") as mode:
                self.r.tick()
                self.assertFalse(self.writes)
                self.assertEqual(self.r.status["proposed"],"quiet+FLimit")
                self.now.return_value+=30
                self.refresh()
                self.r.tick()
                self.assertEqual(self.writes,[("relay","1")])
                self.now.return_value+=30
                self.refresh()
                self.r.tick()
                self.assertEqual(self.writes,[("relay","1"),("preset","quiet")])
                mode.return_value="quiet"
                self.now.return_value+=30
                self.refresh()
                self.r.tick()
                self.assertIsNone(self.r.pending)
                self.assertIn("gotowe do startu",self.r.status["reason_pl"])
                self.assertEqual(self.r.learning.summary()["observations"],0)
                self.assertIsNone(self.r.learning.trial)
                self.assertEqual(self.r.control,"auto")
                self.now.return_value+=30
                self.refresh()
                self.r.tick()
                self.assertEqual(len(self.writes),2)

    def test_idle_no_writes_when_off_priority_or_starting(self):
        self.r.choose("auto","legacy")
        with patch.object(Decoder,"GetCompInfo",return_value=[0,0,2,320,30]) as comp:
            self.r.tick()
            self.g["statusdict"]["pch"]["value"]="off"
            self.g["statusdict"]["ch_heating"]["value"]="off"
            self.now.return_value+=30
            self.refresh()
            self.r.tick()
            self.assertFalse(self.writes)
            self.g["statusdict"]["pch"]["value"]="on"
            self.g["get_temp_zone"]=lambda v:"frost"
            self.now.return_value+=30
            self.refresh()
            self.r.tick()
            self.assertFalse(self.writes)
            self.g["get_temp_zone"]=lambda v:"normal"
            comp.return_value=[30,0,2,320,30]
            self.now.return_value+=30
            self.refresh()
            self.r.tick()
            self.assertFalse(self.writes)

    def test_real_idle_co_enabled_but_not_actively_heating(self):
        # Reproduce field telemetry: pch=on, ch_heating=off, demand=1,
        # normal zone, zero requested and actual Hz, turbo+FLimit.
        self.g["statusdict"]["ch_heating"]["value"]="off"
        self.r.choose("auto","legacy")
        with patch.object(Decoder,"GetCompInfo",return_value=[0,0,0,320,25]):
            self.r.tick()
            self.assertEqual(self.r.status["proposed"],"quiet+FLimit")
            self.now.return_value+=30
            self.refresh()
            self.r.tick()
            self.assertEqual(self.writes,[("preset","quiet")])
            self.assertEqual(self.r.control,"auto")
            self.assertIsNone(self.r.learning.trial)

    def test_idle_shadow_never_writes(self):
        self.r.choose("shadow","legacy")
        with patch.object(Decoder,"GetCompInfo",return_value=[0,0,2,320,30]):
            for offset in (0,30,60):
                self.now.return_value=1000+offset
                self.refresh()
                self.r.tick()
            self.assertFalse(self.writes)
            self.assertEqual(self.r.status["proposed"],"quiet+FLimit")

    def test_experiment_can_write_after_confirmed_natural_idle(self):
        with patch.dict(FakeGPIO.values,{1:"1",2:"1"}):
            self.r.choose("experiment","legacy")
            for t in range(1000,1181,30):
                self.now.return_value=t
                self.refresh()
                self.r.tick()
            self.assertFalse(self.writes)
            with patch.object(Decoder,"GetCompInfo",return_value=[0,0,0,320,25]):
                self.g["statusdict"]["ch_heating"]["value"]="off"
                for t in (1210,1240):
                    self.now.return_value=t
                    self.refresh()
                    self.r.tick()
                self.assertFalse(self.writes)
                self.now.return_value=1270
                self.refresh()
                self.r.tick()
                self.assertEqual(self.writes,[("preset","eco")])
                self.assertIsNotNone(self.r.pending)
                self.r.choose("shadow","experiment")
                self.assertEqual(self.r.control,"manual")

    def advance_experiment(self,start,end):
        for t in range(start,end+1,30):
            self.now.return_value=t
            self.refresh()
            self.r.tick()

    def test_experiment_advances_after_six_windows_without_compressor_stop(self):
        with (patch.dict(FakeGPIO.values,{1:"1",2:"1"}),
              patch.object(Decoder,"GetMode",return_value="quiet") as preset,
              patch.object(Decoder,"GetTwiTwo",return_value=[30,32]),
              patch.object(Decoder,"GetCompInfo",return_value=[30,30,0,320,25]),
              patch.object(self.r,"fresh_room_sensor",side_effect=lambda key,wall: 21 if key=="intemp" else 1),
              patch("adaptive.live_runtime.time.time",side_effect=lambda: 1700000000+self.now.return_value)):
            self.r.choose("experiment","legacy")
            self.r.experiment_counts_saved[:2]=[3,3]
            sixth_window_end=1000+900+6*1800+5*self.r.PERIOD
            self.advance_experiment(1000,sixth_window_end-30)
            self.assertEqual(len(self.r.experiment_windows[2]),5)
            self.assertEqual(self.writes,[])
            self.advance_experiment(sixth_window_end,sixth_window_end)
            completed=self.r.experiment_continuous[2]
            self.assertEqual((completed["blocks"],completed["seconds"],completed["starts"]),(6,10800,0))
            self.assertEqual(self.writes,[("preset","eco")])
            self.assertEqual(self.r.pending[:2],("eco",True))
            self.advance_experiment(sixth_window_end+30,sixth_window_end+30)
            self.assertIsNotNone(self.r.pending)
            preset.return_value="eco"
            confirmed_at=sixth_window_end+60
            self.advance_experiment(confirmed_at,confirmed_at+870)
            self.assertIsNone(self.r.pending)
            self.assertIsNone(self.r.continuous_trial.window)
            self.advance_experiment(confirmed_at+900,confirmed_at+900)
            self.assertIsNotNone(self.r.continuous_trial.window)
            self.assertEqual(self.writes,[("preset","eco")])

    def test_experiment_confirms_flimit_both_ways_during_running_co(self):
        for preset,initial,completed in (("quiet",False,2),("turbo",True,5)):
            with (self.subTest(preset=preset),
                  patch.dict(FakeGPIO.values,{1:str(int(initial)),2:"1"}),
                  patch.object(Decoder,"GetMode",return_value=preset),
                  patch.object(Decoder,"GetTwiTwo",return_value=[30,32]),
                  patch.object(Decoder,"GetCompInfo",return_value=[30,30,0,320,25])):
                self.writes.clear()
                self.r=Runtime(self.g)
                self.now.return_value=1000
                self.refresh()
                self.r.choose("experiment","legacy")
                self.r.experiment_counts_saved[:completed]=[3]*completed
                def relay_write(value):
                    self.writes.append(("relay",value))
                    FakeGPIO.values[1]=value
                    return "Frequency limit relay","success"
                with patch.dict(self.g,flimitchange=relay_write):
                    self.advance_experiment(1000,1870)
                    self.assertEqual(self.writes,[])
                    self.advance_experiment(1900,1900)
                    expected=str(int(not initial))
                    self.assertEqual(self.writes,[("relay",expected)])
                    self.assertEqual(self.r.pending[:2],(preset,not initial))
                    # An acknowledged relay and new R201 alone do not verify post-write compressor data.
                    self.now.return_value=1930
                    self.r.note("R201",[5])
                    self.r.tick()
                    self.assertIsNotNone(self.r.pending)
                    self.advance_experiment(1960,1960)
                    self.assertIsNone(self.r.pending)
                    self.assertEqual(self.writes,[("relay",expected)])
                    detail=self.r.report.events[-1]["detail"]
                    self.assertIn("actual/requested 30/30 Hz",detail)

    def test_experiment_disarms_on_wrong_running_relay_readback(self):
        with (patch.dict(FakeGPIO.values,{1:"0",2:"1"}),
              patch.object(Decoder,"GetMode",return_value="quiet"),
              patch.object(Decoder,"GetTwiTwo",return_value=[30,32])):
            self.r.choose("experiment","legacy")
            self.r.experiment_counts_saved[:2]=[3,3]
            self.advance_experiment(1000,1900)
            self.assertEqual(self.writes,[("relay","1")])
            self.assertEqual(self.r.control,"manual")
            self.assertIn("FLimit readback",self.r.fault)

    def test_experiment_defers_capacity_shortfall_and_releases_limit_first(self):
        with (patch.dict(FakeGPIO.values,{1:"1",2:"1"}),
              patch.object(Decoder,"GetMode",return_value="quiet"),
              patch.object(Decoder,"GetTwiTwo",return_value=[27,29]),
              patch.object(Decoder,"GetCompInfo",return_value=[40,40,0,320,25]),
              patch.object(self.r,"fresh_room_sensor",side_effect=lambda key,wall: 21 if key=="intemp" else 1)):
            self.r.choose("experiment","legacy")
            self.r.experiment_counts_saved[:2]=[3,3]
            def release_limit(value):
                self.writes.append(("relay",value))
                FakeGPIO.values[1]=value
                return "Frequency limit relay","success"
            with patch.dict(self.g,flimitchange=release_limit):
                self.advance_experiment(1000,2770)
                self.assertEqual(self.writes,[])
                self.advance_experiment(2800,2800)
                self.assertTrue(self.r.experiment_recovering)
                self.assertEqual(self.r.experiment_deferred[2]["reason"],"water_shortfall")
                self.assertIsNone(self.r.experiment_continuous[2])
                self.assertEqual(self.r.experiment_windows[2],[])
                self.assertIn("Niedobór mocy",self.r.status["reason_pl"])
                self.assertEqual(self.writes,[("relay","0")])
                self.assertEqual(self.r.pending[:2],("quiet",False))
                self.advance_experiment(2830,2830)
                self.assertEqual(self.writes,[("relay","0"),("preset","turbo")])

    def test_experiment_defrost_and_stop_risk_block_running_change(self):
        with (patch.dict(FakeGPIO.values,{1:"1",2:"1"}),
              patch.object(Decoder,"GetMode",return_value="quiet"),
              patch.object(Decoder,"GetTwiTwo",return_value=[30,32]) as water,
              patch.object(Decoder,"GetDefrost",return_value="OFF") as defrost):
            self.r.choose("experiment","legacy")
            self.r.experiment_counts_saved[:3]=[3,3,3]
            self.advance_experiment(1000,1870)
            defrost.return_value="DEFROST"
            self.advance_experiment(1900,1900)
            self.assertIn("Odszranianie",self.r.status["reason_pl"])
            defrost.return_value="OFF"
            self.advance_experiment(1930,2800)
            self.assertEqual(self.writes,[])
            water.return_value=[34,37]
            self.advance_experiment(2830,2830)
            self.assertIn("przewidywanego STOP",self.r.status["reason_pl"])
            self.assertEqual(self.writes,[])
            water.return_value=[30,32]
            self.advance_experiment(2860,2860)
            self.assertEqual(self.writes,[("preset","eco")])

    def test_experiment_has_no_calendar_timeout(self):
        self.r.choose("experiment","legacy")
        original=self.r.experiment_initial
        self.now.return_value+=8*86400
        self.refresh()
        s,zone,curve,_=self.r.snapshot()
        self.r.experiment_tick(s,zone,curve)
        self.assertEqual(self.r.control,"experiment")
        self.assertEqual(self.r.experiment_initial,original)
        self.assertEqual(self.r.status["proposed"],"eco / FLimit OFF")
        self.assertFalse(self.writes)

    def test_experiment_auto_resume_after_fresh_telemetry_and_cancel(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"learning.json"
            self.r=Runtime(self.g,path)
            self.refresh()
            self.r.choose("experiment","legacy")
            since=self.r.experiment_since
            self.r=Runtime(self.g,path)
            self.assertEqual(self.r.control,"manual")
            self.assertTrue(self.r.resume_requested)
            self.assertEqual(self.r.resume_mode,"experiment")
            self.r.fresh_room_sensor=lambda key,wall: 21 if key=="intemp" else 1
            self.refresh()
            self.r.tick()
            self.assertEqual(self.r.control,"manual")
            self.now.return_value+=30
            self.refresh()
            self.r.tick()
            self.assertEqual(self.r.control,"experiment")
            self.assertEqual(self.r.experiment_since,since)
            self.assertFalse(self.writes)
            self.r=Runtime(self.g,path)
            self.r.choose("manual","manual")
            self.assertFalse(Runtime(self.g,path).resume_requested)

    def test_schema_one_active_session_resumes_partial_without_recounting(self):
        from adaptive.regulator import ContinuousTrial, Sample
        import json
        import time
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"learning.json"
            since=time.time()-20000
            trial=ContinuousTrial(duration=1800)
            for t in range(0,1501,30):
                s=Sample(t,32,30,32,40,40,"turbo",True,True,False,True)
                trial.observe(s,21,1,21,19,True,since+18440+t)
            checkpoint=trial.checkpoint()
            self.assertEqual(checkpoint["seconds"],600)
            window=dict(start=since+900,stop=since+2700,seconds=1800,room_min=21,room_max=21,
                        outdoor_min=1,outdoor_max=1,target_min=32,target_max=32,run_seconds=1800,
                        idle_seconds=0,transition_seconds=0,defrost_seconds=0,starts=2,short_cycles=1,defrosts=0,energy=None)
            metrics=[[[since+100,900,25,3,1]],[],[],[],[],[]]
            session={"since":since,"initial":["eco",False],"counts":[1,0,0,0,0,0],
                     "watermark":since+100,"metrics":metrics,"guard_reference":21,"partial_window":checkpoint,
                     "windows":[[window],[],[],[],[],[]]}
            (path.parent/".adaptive-experiment-v1.json").write_text(json.dumps({"schema":1,"session":session}))
            (path.parent/".adaptive-owner-v1").write_text("experiment\n")
            self.r=Runtime(self.g,path)
            self.r.fresh_room_sensor=lambda key,wall: 21 if key=="intemp" else 1
            for _ in range(2):
                self.now.return_value+=30
                self.refresh()
                self.r.tick()
            self.assertEqual(self.r.control,"experiment")
            self.assertEqual(self.r.continuous_trial.checkpoint(),checkpoint)
            loaded=Runtime(self.g,path)
            self.assertTrue(loaded.resume_requested)
            self.assertEqual(loaded.continuous_trial.checkpoint(),checkpoint)
            self.assertEqual(loaded.experiment_since,since)
            self.assertEqual(loaded.experiment_counts(),session["counts"])
            self.assertEqual(loaded.experiment_metrics,metrics)
            self.assertEqual(loaded.experiment_windows[0],[window])
            self.assertEqual(loaded.experiment_watermark,session["watermark"])
            self.assertEqual(loaded.experiment_initial,("eco",False))
            self.assertFalse(self.writes)

    def test_experiment_checkpoint_manual_resume_and_new_session(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"learning.json"
            self.r=Runtime(self.g,path)
            self.refresh()
            with patch("adaptive.live_runtime.time.time",return_value=1700000000):
                self.r.choose("experiment","legacy")
            since=self.r.experiment_since
            original=self.r.experiment_initial
            self.r.observer.rows.append({"context":["experiment","eco",False,32],
                "start":{"at":since+1,"twi":[-2,-2],"two":[-2,-2]},
                "stop":{"at":since+900,"twi":[1,1],"two":[5,5]}})
            self.r.observer.dirty=True
            self.r.observer.save_if_due(1000)
            self.r=Runtime(self.g,path)
            self.assertEqual(self.r.control,"manual")
            self.assertTrue(self.r.resume_requested)
            self.assertTrue(self.r.view()["experiment"]["resume_available"])
            self.assertEqual(self.r.experiment_counts()[0],1)
            self.refresh()
            self.r.tick()
            self.assertFalse(self.writes)
            self.r.choose("experiment","manual")
            self.assertEqual(self.r.experiment_since,since)
            self.assertEqual(self.r.experiment_initial,original)
            self.assertEqual(self.r.experiment_counts()[0],1)
            with patch("adaptive.live_runtime.time.time",return_value=1700002000):
                self.r.choose("experiment_new","experiment")
            self.assertEqual(self.r.experiment_counts(),[0]*6)
            self.assertEqual(len(self.r.observer.rows),1)
            self.assertFalse(self.writes)

    def test_experiment_priority_cancels(self):
        self.r.choose("experiment","legacy")
        self.r.priority_write("preset","quiet")
        self.assertEqual(self.r.control,"manual")
        self.assertEqual(self.writes,[("preset","quiet")])

    def test_pause_reason_does_not_hide_bad_data(self):
        from dataclasses import replace
        s,_,_,_=self.r.snapshot()
        reason="paused: operating state or data invalid"
        self.assertIn("pomiarów",self.r.display_reason(replace(s,hz=0,fresh=False),reason))
        self.assertIn("kończy pracę",self.r.display_reason(replace(s,requested_hz=0),reason))
        self.assertIn("Brak aktywnego",self.r.display_reason(replace(s,heating=False),reason))

    def test_auto_manual_handoff(self):
        self.r.choose("auto","legacy")
        self.r.manual("preset","eco")
        self.assertEqual(self.r.control,"manual")
        self.assertEqual(self.writes,[("preset","eco")])
    def test_shadow_never_actuates(self):
        self.r.choose("shadow","legacy")
        for t in range(1000,1901,30):
            self.now.return_value=t
            self.refresh()
            self.r.tick()
        self.assertEqual(self.r.status["proposed"],"eco+FLimit")
        self.assertFalse(self.writes)
    def test_auto_increase_reported_only_after_actual_readback(self):
        self.r.choose("auto","legacy")
        old_relay=FakeGPIO.values[1]
        self.addCleanup(FakeGPIO.values.__setitem__,1,old_relay)
        def relay(state):
            self.writes.append(("relay",state))
            FakeGPIO.values[1]=state
            return None,"success"
        self.g["flimitchange"]=relay
        with patch.object(Decoder,"GetTwiTwo",return_value=[28,29]),patch.object(Decoder,"GetMode",return_value="eco"):
            for t in range(1000,1600,30):
                self.now.return_value=t
                self.refresh()
                self.r.tick()
                if self.r.pending:
                    break
            self.assertEqual(self.writes,[("relay","0")])
            self.assertFalse(self.r.report_view()["capacity_responses"])
            for now in range(t+30,t+961,30):
                self.now.return_value=now
                self.refresh()
                # Once acknowledged, return to ordinary modulation.
                with patch.object(Decoder,"GetTwiTwo",return_value=[30,32]):
                    self.r.tick()
            rows=self.r.report_view()["capacity_responses"]
            self.assertEqual([x["stage"] for x in rows],["before","+5min","+15min"])
            self.assertEqual(rows[0]["two_c"],29)
            self.assertEqual(rows[1]["two_c"],32)
            self.assertEqual(rows[-1]["flags"],[])
            self.assertEqual(self.writes,[("relay","0")])

    def test_auto_proposal_readback_pending_and_disarm(self):
        self.r.choose("auto","legacy")
        for t in range(1000,1901,30):
            self.now.return_value=t
            self.refresh()
            self.r.tick()
            if self.r.pending:
                break
        self.assertEqual(self.writes,[("preset","eco")])
        self.assertIsNotNone(self.r.pending)
        self.r.choose("manual","auto")
        self.assertEqual(self.r.control,"manual")
        self.now.return_value+=120
        self.refresh()
        self.r.tick()
        self.assertIsNone(self.r.pending)
        self.assertIsNotNone(self.r.fault)
        self.assertEqual(len(self.writes),1)
    def test_learning_requires_confirmed_auto_transition(self):
        self.r.choose("auto","legacy")
        with patch.object(Decoder,"GetMode",return_value="turbo") as mode, patch.object(Decoder,"GetCompInfo",return_value=[45,45,2,320,30]) as comp:
            for now in range(1000,1901,30):
                self.now.return_value=now
                self.refresh()
                self.r.tick()
                if self.r.pending:
                    break
            self.assertEqual(self.writes,[("preset","eco")])
            self.assertIsNone(self.r.learning.trial)
            mode.return_value="eco"
            comp.return_value=[40,40,2,320,30]
            for now in range(now+30,now+361,30):
                self.now.return_value=now
                self.refresh()
                self.r.tick()
            self.assertEqual(self.r.learning.summary()["observations"],1)
            self.assertEqual(self.r.view()["learning"]["contexts"],1)

    def test_auto_restart_waits_for_two_fresh_sets_and_priority_clear(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"learning.json"
            self.r=Runtime(self.g,path)
            self.refresh()
            self.r.choose("auto","legacy")
            self.r=Runtime(self.g,path)
            self.assertEqual(self.r.control,"manual")
            self.assertTrue(self.r.resume_requested)
            self.r.tick()
            self.assertFalse(self.writes)
            self.now.return_value+=30
            self.refresh()
            self.r.tick()
            self.assertEqual(self.r.control,"manual")
            self.now.return_value+=30
            self.refresh()
            self.g["get_temp_zone"]=lambda v:"frost"
            self.r.tick()
            self.assertEqual(self.r.control,"manual")
            self.now.return_value+=30
            self.refresh()
            self.g["get_temp_zone"]=lambda v:"normal"
            self.r.tick()
            self.assertEqual(self.r.control,"auto")
            self.assertFalse(self.writes)
            self.r.fail("test fault")
            self.r=Runtime(self.g,path)
            self.assertFalse(self.r.resume_requested)
            self.assertEqual(self.r.control,"manual")

    def test_manual_selection_cancels_pending_resume(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"learning.json"
            self.r=Runtime(self.g,path)
            self.refresh()
            self.r.choose("auto","legacy")
            self.r=Runtime(self.g,path)
            self.r.choose("manual","manual")
            self.assertFalse(Runtime(self.g,path).resume_requested)

    def test_manual_hold_even_if_storage_fails(self):
        from adaptive.live_runtime import SelectionBlocked
        self.r.choose("auto","legacy")
        with patch.object(self.r,"persist_owner",side_effect=SelectionBlocked("read-only")):
            with self.assertRaises(SelectionBlocked):
                self.r.choose("manual","auto")
        self.assertEqual(self.r.control,"manual")
        self.assertFalse(self.writes)

    def test_report_view_readonly_and_learning_values(self):
        self.r.learning.record("0:10:5:4",1,1,1,0)
        self.r.learning.record("0:10:5:4",1,1,1,0)
        self.r.learning.record("0:10:5:4",1,1,1,0)
        d=self.r.report_view()
        self.assertEqual(d["learning"]["contexts"],1)
        self.assertEqual(d["learning"]["rows"][0]["down_confirm"],60)
        self.assertEqual(d["scores"]["1"],3)
        self.assertEqual(self.r.control,"legacy")
        self.assertFalse(self.writes)
        d["learning"]["rows"][0]["score"]=-1
        self.assertEqual(self.r.report_view()["learning"]["rows"][0]["score"],1)

    def test_auto_disarm_on_lost_telemetry(self):
        self.r.choose("auto","legacy")
        for t in range(1090,1361,30):
            self.now.return_value=t
            self.r.tick()
        self.assertEqual(self.r.control,"manual")
        self.assertFalse(self.writes)

    def refresh_with_co_off(self):
        self.refresh()
        self.r.note("R101",[0]*self.r.SIZES["R101"])
        self.r.note("R141",[0]*self.r.SIZES["R141"])
        self.g["statusdict"]["pch"]["value"]="off"
        self.g["statusdict"]["ch_heating"]["value"]="off"

    def test_switching_co_off_preserves_auto_through_stop_and_restart(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"learning.json"
            self.r=Runtime(self.g,path)
            self.refresh()
            self.r.choose("auto","legacy")
            with patch.object(Decoder,"GetCompInfo",return_value=[0,0]), patch.object(Decoder,"Get3way",return_value=""):
                for t in range(1030,1391,30):
                    self.now.return_value=t
                    self.refresh_with_co_off()
                    self.r.tick()
                self.assertEqual(self.r.control,"auto")
                self.assertIsNone(self.r.fault)
                self.assertIn("CO wyłączone",self.r.view()["activation_blocker"])
                self.assertIn("CO wyłączone",self.r.status["reason_pl"])
                self.assertTrue(self.r.priority())
                self.assertFalse(self.writes)
            self.now.return_value+=30
            self.g["statusdict"]["pch"]["value"]="on"
            self.g["statusdict"]["ch_heating"]["value"]="on"
            self.refresh()
            self.r.tick()
            self.assertEqual(self.r.control,"auto")
            self.assertTrue(self.r.view()["ready"])
            self.assertNotIn("CO wyłączone",self.r.status["reason_pl"])
            self.r=Runtime(self.g,path)
            with patch.object(Decoder,"GetCompInfo",return_value=[0,0]), patch.object(Decoder,"Get3way",return_value=""):
                for _ in range(3):
                    self.now.return_value+=30
                    self.refresh_with_co_off()
                    self.r.tick()
                self.assertTrue(self.r.resume_requested)
                self.assertFalse(self.writes)
            self.g["statusdict"]["pch"]["value"]="on"
            self.g["statusdict"]["ch_heating"]["value"]="on"
            self.now.return_value+=30
            self.refresh()
            self.r.tick()
            self.assertEqual(self.r.control,"auto")
            self.assertFalse(self.writes)

    def test_maintenance_off_evidence_requires_confirmed_inactive_circuit(self):
        import json
        self.r.choose("auto","legacy")
        with patch.object(Decoder,"GetCompInfo",return_value=[0,0]), patch.object(Decoder,"Get3way",return_value=""), patch.object(logging,"info") as info:
            self.refresh_with_co_off()
            self.r.maintenance_observation()
            result=json.loads(info.call_args.args[1])
            self.assertTrue(result["idle"])
            self.assertTrue(result["co_off"])
            self.assertEqual((result["fact"],result["fset"]),(0,0))
            for flag in ("pending","resume_requested","fault"):
                original=getattr(self.r,flag)
                setattr(self.r,flag,True)
                self.r.maintenance_observation()
                self.assertFalse(json.loads(info.call_args.args[1])["idle"])
                setattr(self.r,flag,original)
            self.g["statusdict"]["defrost"]["value"]="on"
            with patch.object(Decoder,"GetDefrost",return_value="DEFROST"):
                self.r.maintenance_observation()
                self.assertFalse(json.loads(info.call_args.args[1])["idle"])
            self.g["statusdict"]["defrost"]["value"]="off"
            self.now.return_value+=70
            self.r.maintenance_observation()
            self.assertFalse(json.loads(info.call_args.args[1])["idle"])
        self.assertFalse(self.writes)

    def test_empty_circuit_in_active_co_still_disarms_auto(self):
        self.r.choose("auto","legacy")
        with patch.object(Decoder,"GetCompInfo",return_value=[0,0]), patch.object(Decoder,"Get3way",return_value=""):
            for t in range(1030,1241,30):
                self.now.return_value=t
                self.refresh()
                self.r.tick()
        self.assertEqual(self.r.control,"manual")
        self.assertEqual(self.r.fault,"telemetry lost; manual hold")
        self.assertFalse(self.writes)

    def test_confirmed_off_does_not_hide_unconfirmed_command(self):
        self.r.choose("auto","legacy")
        self.r.pending=("quiet",False,1090,1000)
        with patch.object(Decoder,"GetCompInfo",return_value=[0,0]), patch.object(Decoder,"Get3way",return_value=""):
            for t in range(1030,1121,30):
                self.now.return_value=t
                self.refresh_with_co_off()
                self.r.tick()
        self.assertEqual(self.r.control,"manual")
        self.assertEqual(self.r.fault,"command readback unavailable")
        self.assertFalse(self.writes)

    def test_loss_of_frames_after_confirmed_off_still_disarms_auto(self):
        self.r.choose("auto","legacy")
        with patch.object(Decoder,"GetCompInfo",return_value=[0,0]), patch.object(Decoder,"Get3way",return_value=""):
            self.refresh_with_co_off()
            for t in range(1000,1301,30):
                self.now.return_value=t
                self.r.tick()
        self.assertEqual(self.r.control,"manual")
        self.assertEqual(self.r.fault,"telemetry lost; manual hold")
        self.assertFalse(self.writes)

    def test_switch_off_during_idle_write_recheck_keeps_auto(self):
        self.r.choose("auto","legacy")
        with patch.object(Decoder,"GetCompInfo",return_value=[0,0]), patch.object(Decoder,"Get3way",return_value="CH") as valve:
            self.r.tick()
            self.now.return_value+=30
            self.refresh()
            read=self.r.snapshot
            def switch_off_before_live_read(frames=None):
                if frames is None:
                    self.refresh_with_co_off()
                    valve.return_value=""
                return read(frames)
            with patch.object(self.r,"snapshot",side_effect=switch_off_before_live_read):
                self.r.tick()
            self.assertEqual(valve.return_value,"")
            self.assertEqual(self.r.control,"auto")
            self.assertIsNone(self.r.fault)
            self.assertFalse(self.writes)

@unittest.skipUnless(os.environ.get("STABLE_ROOT"),"requires pinned extracted Stable")
class SourceIntegration(unittest.TestCase):
    def test_combined_patch_and_idempotence(self):
        installer=runpy.run_path(str(ROOT/"tools/install-adaptive-preview.py"))
        with tempfile.TemporaryDirectory() as td:
            d=Path(td)
            shutil.copyfile(Path(os.environ["STABLE_ROOT"])/"main.py",d/"main.py")
            (d/"HPi").mkdir()
            shutil.copyfile(ROOT/"tests/fixtures/HPi/GPIO.py",d/"HPi/GPIO.py")
            for path,_,new in installer["plan"](d):
                path.write_bytes(new)
            src=(d/"main.py").read_text()
            self.assertIn("_am.tick()",src)
            self.assertIn('GPIO.setup(modbuspin, GPIO.OUT, initial=GPIO.LOW)',src)
            self.assertIn("STABLE MQTT PUBACK HEALTH",src)
            self.assertIn("HOME-IOT WEB UI V2 BEGIN",src)
            import ast
            html=ast.literal_eval(next(l for l in src.splitlines() if l.startswith("_WV_HTML = ")).split("=",1)[1].strip())
            self.assertNotIn('href="/curvecalc"',html)
            self.assertIn('id="am-owner"',html)
            self.assertIn('id="heater-status-only"',html)
            self.assertNotIn('id="heater-on"',html)
            self.assertNotIn('out["heater_mode"]',src)
            self.assertNotIn('"/ch/heater/mode/set"',src)
            self.assertIn('_retired_heater_uid',src)
            self.assertIn('href="/v2/adaptive-report"',html)
            report_routes={n.name:n for n in ast.parse(src).body if isinstance(n,ast.FunctionDef) and n.name.startswith("_wv_adaptive_report_")}
            self.assertEqual(set(report_routes),{"_wv_adaptive_report_page","_wv_adaptive_report_json","_wv_adaptive_report_csv"})
            for name,n in report_routes.items():
                self.assertTrue(any(isinstance(d,ast.Name) and d.id=="login_required" for d in n.decorator_list))
                self.assertTrue(any(isinstance(d,ast.Call) and isinstance(d.func,ast.Attribute) and d.func.attr=="route" and any(k.arg=="methods" and ast.literal_eval(k.value)==["GET"] for k in d.keywords) for d in n.decorator_list))
            report_html=ast.literal_eval(next(l for l in src.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = ")).split("=",1)[1].strip())
            self.assertEqual(report_html.count('id="curve-advice"'),1)
            self.assertEqual(report_html.count('id="curve-comparison"'),1)
            self.assertIn('href="/v2/adaptive-report#curve-advice"',html)
            self.assertIn('id="compare"',report_html)
            self.assertIn('/v2/api/adaptive-report.csv?kind=learning',report_html)
            self.assertIn('id="events"',report_html)
            self.assertEqual(report_html.count('id="heater-auto-watch"'),1)
            self.assertIn('id="operation-24h"',report_html)
            self.assertIn('id="am-observer-diagnostics"',html)
            self.assertIn('activation_blocker',html)
            self.assertIn('id="am-curve-recalc"',html)
            self.assertIn('href="#am-curve-editor"',html)
            self.assertIn('id="am-c-save"',html)
            self.assertIn('v.reason_pl||v.reason',html)
            self.assertIn('podczas stabilnego CO',html)
            self.assertIn('settling:"15 min stabilizacji"',html)
            self.assertIn('id="am-return-temp"',html)
            self.assertIn('Temperatura wody na powrocie (Twi)',html)
            self.assertIn('v.risk_pl||',html)
            self.assertIn('v.fault_pl||v.reason_pl',html)
            self.assertIn('cap.state_pl||',html)
            self.assertIn('adaptiveEventNames[x.kind]',report_html)
            self.assertIn('id="am-stop-margin"',html)
            self.assertIn('paused:"Oczekiwanie"',html)
            self.assertEqual(html.count('id="am-curve-editor"'),1)
            self.assertTrue(all('id="am-cp-'+str(i)+'"' in html for i in range(14)))
            self.assertIn('g["curvecalc"]()',src)
            self.assertIn('"reason":str(exc)',src)
            for url in ("/","/scheduler","/settings","/parameters","/charts"):
                self.assertIn('href="'+url+'"',html)
            # Migrate the already installed learning UI without duplicating it.
            old=html.replace('<a href="#am-curve-editor">Krzywa grzewcza</a>','<a href="/curvecalc">Krzywa grzewcza</a>')
            line=next(l for l in src.splitlines() if l.startswith("_WV_HTML = "))
            (d/"main.py").write_text(src.replace(line,"_WV_HTML = "+repr(old),1))
            self.assertEqual(installer["plan"](d)[0][2].decode(),src)
            (d/"main.py").write_text(src)

            self.assertEqual(installer["plan"](d),[])
            self.assertIn('learning_path="/opt/haier/.adaptive-learning-two-v3.json"',src)
            self.assertIn('STABLE MQTT RECONNECT v2',src)
            self.assertIn('HOME-IOT MQTT WATCHDOG v2',src)
            # Simulate the previous embedded module: migration must keep all
            # core patches and leave the installed version idempotent.
            old=src.replace('learning_path="/opt/haier/.adaptive-learning-two-v3.json"','learning_path=None',1)
            (d/"main.py").write_text(old)
            planned=installer["plan"](d)
            self.assertEqual(len(planned),1)
            self.assertEqual(planned[0][0],d/"main.py")
            self.assertEqual(planned[0][2].decode(),src)

