import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from adaptive.live_runtime import Runtime

class StorageAudit(unittest.TestCase):
    def runtime(self, path):
        r = Runtime.__new__(Runtime)
        r.experiment_path = path
        r.experiment_since = None
        r.experiment_initial = None
        r.experiment_saved = False
        r.experiment_error = None
        r.experiment_counts_saved = [0]*len(r.EXPERIMENT_LEVELS)
        r.experiment_watermark = 0
        r.experiment_metrics = [[] for _ in r.EXPERIMENT_LEVELS]
        r.observer = SimpleNamespace(rows=[])
        r.load_experiment()
        return r

    def test_migration_restart_and_eviction(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/".adaptive-experiment.json"
            since = time.time()-100
            path.write_text(json.dumps({"schema":1,"session":{"since":since,"initial":["eco",False]}}))
            r = self.runtime(path)
            row = {"context":["experiment","eco",False],"start":{"at":since+1}}
            r.observer.rows = [row]
            r.checkpoint_experiment_progress()
            self.assertEqual(r.experiment_counts()[0],1)
            r = self.runtime(path)
            self.assertEqual(r.experiment_counts()[0],1)
            r.observer.rows = [row]
            self.assertEqual(r.experiment_counts()[0],1)
            r.observer.rows = []
            self.assertEqual(r.experiment_counts()[0],1)
            r.observer.rows = [{"context":["experiment","eco",False],"start":{"at":since+i}} for i in range(2,7)]
            r.checkpoint_experiment_progress()
            self.assertEqual(self.runtime(path).experiment_counts()[0],3)

    def test_metrics_survive_eviction_and_finished_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/".adaptive-experiment.json"
            since=time.time()-100
            path.write_text(json.dumps({"schema":1,"session":{"since":since,"initial":["eco",False]}}))
            r=self.runtime(path)
            r.observer.rows=[{"context":["experiment","eco",False],"start":{"at":since+1},
                "stop":{"two":[35],"twi":[30],"fact":[25],"outdoor":2},"run_seconds":600}]
            r.checkpoint_experiment_progress()
            r=self.runtime(path)
            self.assertEqual(r.experiment_comparison()["rows"][0]["run_seconds"],600)
            self.assertEqual(r.experiment_comparison()["rows"][0]["stop_delta"],5)
            r.persist_experiment({"since":since,"initial":["eco",False],"counts":r.experiment_counts(),
                "watermark":r.experiment_watermark,"metrics":r.experiment_metrics,"finished":True})
            r=self.runtime(path)
            self.assertFalse(r.experiment_saved)
            self.assertEqual(r.experiment_comparison()["rows"][0]["retained"],1)

    def test_building_trend(self):
        r=self.runtime(None)
        r.building_rates=[(30,0.01,20)]*30
        self.assertAlmostEqual(r.building_summary()["room_trend_k_h"],1.2)
        r.building_rates=[]
        self.assertIsNone(r.building_summary()["room_trend_k_h"])

    def test_building_trend_ignores_stale_temperature(self):
        from adaptive.regulator import Sample
        r=self.runtime(None)
        sample=Sample(now=1000,target=32,return_temp=30,supply_temp=32,hz=40,
                      requested_hz=40,mode="quiet",relay=True,heating=True,defrost=False,fresh=True)
        r.fresh_room_sensor=lambda key,wall: 21 if key=="intemp" else None
        r.observe_building(sample,1000)
        self.assertIsNone(r.building_previous)
        r.fresh_room_sensor=lambda key,wall: 21 if key=="intemp" else 1
        r.observe_building(sample,1030)
        r.observe_building(sample,1060)
        self.assertEqual(len(r.building_rates),1)
        r.fresh_room_sensor=lambda key,wall: None
        r.observe_building(sample,1090)
        self.assertIsNone(r.building_previous)
        self.assertEqual(len(r.building_rates),1)

    def test_diagnostics_read_only(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/".adaptive-test.json"
            path.write_text("test")
            before = path.stat().st_mtime_ns
            r = self.runtime(Path(d)/".adaptive-experiment.json")
            data = r.storage_diagnostics()
            self.assertEqual(data["state_files"][path.name],4)
            self.assertGreater(data["disk_total_bytes"],0)
            self.assertEqual(path.stat().st_mtime_ns,before)
            self.assertEqual(list(Path(d).iterdir()),[path])


class ExperimentGuardTests(unittest.TestCase):
    def sample(self,t,**kw):
        from adaptive.regulator import Sample
        data=dict(now=t,target=35,return_temp=30,supply_temp=32,hz=25,
                  requested_hz=25,mode="quiet",relay=True,heating=True,
                  defrost=False,fresh=True)
        data.update(kw)
        return Sample(**data)

    def test_long_run_with_comfort_is_not_a_failure(self):
        from adaptive.regulator import ExperimentGuard
        g=ExperimentGuard()
        for t in range(0,7201,30):
            hz=25+(t//30)%4
            self.assertIsNone(g.observe(self.sample(t,supply_temp=35,hz=hz,requested_hz=hz),21,True))
        self.assertEqual(g.heating_state,"modulating")
        self.assertEqual(g.water_seconds,0)

    def test_flat_water_deficit_on_frequency_plateau_is_capacity_shortfall(self):
        from adaptive.regulator import ExperimentGuard
        g=ExperimentGuard()
        for t in range(0,1800,30):
            self.assertIsNone(g.observe(self.sample(t,hz=40,requested_hz=40),21,True))
        self.assertEqual(g.observe(self.sample(1800,hz=40,requested_hz=40),21,True),"water_shortfall")
        self.assertEqual(g.heating_state,"capacity_shortfall")

    def test_plateau_below_limit_not_capacity_shortfall(self):
        from adaptive.regulator import ExperimentGuard
        g=ExperimentGuard()
        for t in range(0,3601,30):
            self.assertIsNone(g.observe(self.sample(t,hz=25,requested_hz=25),21,True))
        self.assertEqual(g.capacity_state,"modulating_shortfall")
        self.assertEqual(g.water_seconds,3600)

    def test_capacity_learning_persistence_and_probe_guard(self):
        from adaptive.regulator import CapacityLearning
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/".adaptive-capacity-v1.json"
            model=CapacityLearning(path)
            wall=time.time()-14400
            for t in range(0,12601,30):
                model.observe(self.sample(t,hz=40,requested_hz=40),1,True,wall+t)
            self.assertTrue(model.avoid_probe(self.sample(12600),1,("quiet",True)))
            self.assertFalse(model.avoid_probe(self.sample(12600),1,("eco",True)))
            self.assertFalse(model.avoid_probe(self.sample(12600),5,("quiet",True)))
            model.save_if_due(12600)
            self.assertIsNone(model.error)
            loaded=CapacityLearning(path)
            self.assertIsNone(loaded.error)
            self.assertTrue(loaded.avoid_probe(self.sample(12600),1,("quiet",True)))
            before=loaded.summary()["hours"]
            loaded.observe(self.sample(13000,hz=40,requested_hz=40),1,True,wall+13000)
            loaded.observe(self.sample(13030,hz=40,requested_hz=40),1,True,wall+13030)
            self.assertEqual(loaded.summary()["hours"],before)

    def test_learned_startup_requires_recent_baseline_and_adequate_alternative(self):
        from adaptive.regulator import CapacityLearning
        model=CapacityLearning()
        sample=self.sample(0)
        wall=time.time()
        def add(pair,shortfall,limited,deficit,last=wall):
            key=model.key(sample,1,pair)
            model.rows[key]=dict(seconds=14400,limited_seconds=limited,
                shortfall_seconds=shortfall,limited_shortfall_seconds=min(shortfall,limited),
                fact_hz_seconds=40*14400,fset_hz_seconds=40*14400,
                deficit_k_seconds=deficit*14400,last=last)
        self.assertEqual(model.startup_choice(sample,1,wall),(("quiet",True),"default"))
        add(("quiet",True),7200,14400,2)
        self.assertEqual(model.startup_choice(sample,1,wall),(("quiet",True),"no_valid_alternative"))
        add(("eco",True),0,1000,.2)
        add(("turbo",True),0,500,.1)
        self.assertEqual(model.startup_choice(sample,1,wall),(("eco",True),"learned"))
        self.assertEqual(model.startup_choice(sample,5,wall),(("quiet",True),"default"))
        self.assertEqual(model.startup_choice(sample,1,wall+31*86400),(("quiet",True),"default"))
        self.assertEqual(model.startup_choice(sample,None,wall),(("quiet",True),"default"))

    def test_capacity_status_summary_matches_report_metadata(self):
        from adaptive.regulator import CapacityLearning
        model=CapacityLearning()
        for t in range(0,1201,30):
            model.observe(self.sample(t,hz=40,requested_hz=40),1,True,1000+t)
        full=model.summary()
        compact=model.summary(include_rows=False)
        self.assertEqual(compact,{k:v for k,v in full.items() if k!="rows"})

    def test_capacity_learning_old_evidence_loses_weight(self):
        from adaptive.regulator import CapacityLearning
        model=CapacityLearning()
        sample=self.sample(0)
        wall=time.time()
        key=model.key(sample,1,("quiet",True))
        model.rows[key]=dict(seconds=14400,limited_seconds=14400,shortfall_seconds=7200,
            limited_shortfall_seconds=7200,fact_hz_seconds=40*14400,
            fset_hz_seconds=40*14400,deficit_k_seconds=2*14400,last=wall-30*86400)
        self.assertFalse(model.avoid_probe(sample,1,("quiet",True)))
        for t in range(0,931,30):
            model.observe(self.sample(t,hz=40,requested_hz=40),1,True,wall+t)
        self.assertLess(model.rows[key]["seconds"],7300)
        self.assertGreater(model.rows[key]["seconds"],7200)
        self.assertFalse(model.avoid_probe(sample,1,("quiet",True)))

    def test_capacity_learning_excludes_defrost_and_gap(self):
        from adaptive.regulator import CapacityLearning
        model=CapacityLearning()
        for t in range(0,1201,30):
            model.observe(self.sample(t,hz=40,requested_hz=40),1,True,1000+t)
        # Ten measured 30 s intervals, with the new half-life weighting.
        expected=sum(30*2**(-i*30/(30*86400)) for i in range(10))/3600
        self.assertAlmostEqual(model.summary()["hours"],expected)
        before=model.summary()["hours"]
        model.observe(self.sample(1230,defrost=True),1,True,2230)
        model.observe(self.sample(1260,hz=40,requested_hz=40),1,True,2260)
        model.observe(self.sample(1500,hz=40,requested_hz=40),1,True,2500)
        self.assertEqual(model.summary()["hours"],before)

    def test_rising_twi_or_two_does_not_confirm_capacity_shortfall(self):
        from adaptive.regulator import ExperimentGuard
        for sensor in ("return_temp","supply_temp"):
            with self.subTest(sensor=sensor):
                g=ExperimentGuard()
                for t in range(0,1801,30):
                    self.assertIsNone(g.observe(self.sample(t,hz=40,requested_hz=40,**{sensor:29+t/600}),21,True))
                self.assertEqual(g.water_seconds,1800)
                self.assertEqual(g.heating_state,"water_below_target")

    def test_duplicate_frames_and_gaps_do_not_build_running_stability(self):
        from adaptive.regulator import ExperimentGuard
        g=ExperimentGuard()
        for t in range(0,1801,30):
            g.observe(self.sample(t,supply_temp=35),21,True,frame_at=0)
        self.assertEqual(g.running_seconds,0)
        for t in range(1830,2731,30):
            g.observe(self.sample(t,supply_temp=35),21,True)
        self.assertTrue(g.running_stable(self.sample(2730)))
        ramp=self.sample(2760,hz=40,requested_hz=40)
        g.observe(ramp,21,True)
        self.assertFalse(g.running_stable(ramp))
        after_gap=self.sample(3000)
        g.observe(after_gap,21,True)
        self.assertEqual(g.running_seconds,0)

    def test_room_drop_and_recovery(self):
        from adaptive.regulator import ExperimentGuard
        g=ExperimentGuard()
        self.assertIsNone(g.observe(self.sample(0),21,True))
        for t in range(30,630,30):
            self.assertIsNone(g.observe(self.sample(t),20.5,True))
        self.assertEqual(g.observe(self.sample(630),20.5,True),"room_shortfall")
        g.reset()
        for t in range(660,1560,30):
            self.assertIsNone(g.observe(self.sample(t,mode="turbo",relay=False,supply_temp=35),20.9,True,True))
        self.assertEqual(g.observe(self.sample(1560,mode="turbo",relay=False,supply_temp=35),20.9,True,True),"recovered")

    def test_water_only_when_room_unavailable(self):
        from adaptive.regulator import ExperimentGuard
        g=ExperimentGuard()
        for t in range(0,1800,30):
            self.assertIsNone(g.observe(self.sample(t,return_temp=34),None,True))
        self.assertEqual(g.observe(self.sample(1800,return_temp=34),None,True),"water_shortfall")
        # A fresh comfort reading cancels the water-only fallback.
        self.assertIsNone(g.observe(self.sample(1830,return_temp=34),21,True))
        self.assertIsNone(g.observe(self.sample(1860,defrost=True),None,True))
        self.assertEqual(g.water_seconds,0)
        self.assertIsNone(g.observe(self.sample(2000),None,True))

    def test_weather_retry_and_validation(self):
        from adaptive.regulator import ExperimentGuard
        g=ExperimentGuard()
        self.assertFalse(g.can_retry({"outdoor":-2},-1))
        self.assertTrue(g.can_retry({"outdoor":-2},0))
        self.assertFalse(g.can_retry({"outdoor":None},0))
        self.assertFalse(g.can_retry({"outdoor":-2},None))
        with self.assertRaises(ValueError):
            ExperimentGuard(dict(g.DEFAULT,water_minutes=0))

    def test_continuous_trial_separate_from_hysteresis(self):
        from adaptive.regulator import ContinuousTrial
        g=ContinuousTrial()
        for t in range(0,11700,30):
            self.assertIsNone(g.observe(self.sample(t),21,1,21,19,True,1000+t))
        trial=g.observe(self.sample(11700),21,1,21,19,True,12700)
        self.assertEqual(trial["seconds"],10800)
        self.assertEqual(trial["start"],1900)
        self.assertEqual(trial["stop"],12700)
        self.assertEqual(g.seconds,0)
        for t in range(12000,12960,30):
            g.observe(self.sample(t),21,1,21,19,True,1000+t)
        self.assertGreater(g.seconds,0)
        g.observe(self.sample(12960,defrost=True),21,1,21,19,True,13960)
        self.assertGreater(g.seconds,0)
        self.assertIsNotNone(g.window)
        g.observe(self.sample(13000,dhw=True),21,1,21,19,True,14000)
        self.assertEqual(g.seconds,0)
        self.assertIsNone(g.window)

    def test_partial_window_restore_counts_only_observed_seconds(self):
        from adaptive.regulator import ContinuousTrial
        g=ContinuousTrial(duration=1800)
        for t in range(0,1501,30):
            self.assertIsNone(g.observe(self.sample(t),21,1,21,19,True,1000+t))
        record=json.loads(json.dumps(g.checkpoint()))
        self.assertEqual(record["seconds"],600)
        g=ContinuousTrial(duration=1800)
        g.restore(record)
        for t in range(0,2100,30):
            self.assertIsNone(g.observe(self.sample(t),21,1,21,19,True,2800+t))
        trial=g.observe(self.sample(2100),21,1,21,19,True,4900)
        self.assertEqual(trial["seconds"],1800)
        self.assertEqual(trial["run_seconds"],1800)
        self.assertTrue(trial["interrupted"])
        self.assertGreater(trial["stop"]-trial["start"],1800)
        self.assertEqual(trial["starts"],0)
        self.assertIsNone(g.checkpoint())

    def test_partial_window_invalid_context_or_long_gap_discards_old_time(self):
        from adaptive.regulator import ContinuousTrial
        g=ContinuousTrial(duration=1800)
        for t in range(0,1501,30):
            g.observe(self.sample(t),21,1,21,19,True,1000+t)
        record=g.checkpoint()
        for wall,room,mode in ((3500,21,"quiet"),(2800,21.6,"quiet"),(2800,21,"eco")):
            g=ContinuousTrial(duration=1800)
            g.restore(record)
            for t in range(0,901,30):
                g.observe(self.sample(t,mode=mode),room,1,room,19,True,wall+t)
            self.assertIsNone(g.resume_record)
            self.assertEqual(g.seconds,0)
        g.restore(dict(record,seconds=99999))
        self.assertIsNone(g.resume_record)

    def test_window_counts_fact_edges_across_requested_frequency_transitions(self):
        from adaptive.regulator import ContinuousTrial
        g=ContinuousTrial(duration=1800)
        for t in range(0,2701,30):
            actual=25 if 1230<=t<1560 or t>=2100 else 0
            requested=25 if actual or t in (1200,1560,2070) else 0
            result=g.observe(self.sample(t,hz=actual,requested_hz=requested),21,1,21,19,True,1000+t)
        self.assertEqual((result["starts"],result["short_cycles"]),(2,1))

    def test_no_start_across_defrost_or_gap(self):
        from adaptive.regulator import ContinuousTrial
        g=ContinuousTrial(duration=1800)
        for t in range(0,2101,30):
            defrost=1200<=t<=1290
            g.observe(self.sample(t,defrost=defrost,hz=0 if defrost else 25),21,1,21,19,True,1000+t)
        self.assertEqual((g.stats["starts"],g.stats["short_cycles"]),(0,0))
        g.observe(self.sample(2130,hz=0,requested_hz=0),21,1,21,19,True,3130)
        for t in range(2250,3181,30):
            g.observe(self.sample(t),21,1,21,19,True,1000+t)
        self.assertEqual(g.stats["starts"],0)

    def test_cop_windows_keep_separate_sources_and_legacy_progress(self):
        from adaptive.energy import DEFAULT, EnergyMonitor
        from adaptive.regulator import ContinuousTrial
        since=time.time()-24000
        mode="quiet + FLimit"
        meter=EnergyMonitor({})
        windows=[]
        for i in range(6):
            flow=1.0 if i<3 else 1.5
            meter.save(dict(DEFAULT,enabled=True,energy="sensor.meter",flow_source="manual",manual_flow=flow))
            trial=ContinuousTrial(duration=1800)
            for t in range(0,2701,30):
                now=i*3600+t
                wall=since+now
                meter.accept(now,("co_run",mode,3,since,1,35,True),{"energy":now/3600,"flow":flow},wall)
                record=trial.observe(self.sample(now),21,1,21,19,True,wall)
            record["energy"]=meter.window_summary(record["start"],record["stop"],mode,since)
            windows.append(record)
        self.assertAlmostEqual(windows[0]["energy"]["cop_net"],3.489)
        self.assertAlmostEqual(windows[-1]["energy"]["cop_net"],5.2335)
        combined=Runtime.combine_trial_windows(windows)
        self.assertIsNone(combined["energy"]["cop_net"])
        matching=Runtime.combine_trial_windows(windows[:3])
        self.assertAlmostEqual(matching["energy"]["cop_net"],3.489)
        self.assertEqual(matching["energy"]["measurement_source"]["manual_flow"],1)
        # Old windows remain readable even without meter/flow identity.
        del windows[0]["energy"]["measurement_source"]
        self.assertIsNone(Runtime.combine_trial_windows(windows[:3])["energy"]["cop_net"])
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"experiment.json"
            path.write_text(json.dumps({"schema":1,"session":{"since":since,"initial":["quiet",True],
                "counts":[1,2,0,0,0,0],"windows":[[],[],windows,[],[],[]],
                "continuous":[None,None,combined,None,None,None]}}))
            for _ in range(2):
                loaded=StorageAudit().runtime(path)
                self.assertIsNone(loaded.experiment_error)
                self.assertEqual(loaded.experiment_counts(),[1,2,0,0,0,0])
                self.assertEqual(loaded.experiment_windows[2],windows)
                self.assertEqual(loaded.experiment_continuous[2],combined)
                loaded.save_guard_checkpoint()

    def test_finished_schema_one_windows_stay_visible_without_restarting(self):
        from adaptive.energy import DEFAULT, EnergyMonitor
        since=time.time()-80000
        totals=dict(seconds=10800,kwh=3.,paired_seconds=10800,paired_kwh=3.,net_heat_kwh=10.,
                    defrost_kwh=0.,defrost_heat_kwh=0.,defrost_seconds=0,defrost_paired_seconds=0)
        energy=dict(EnergyMonitor.net_result(totals,10800),flow_estimated=True,electricity_estimated=False)
        finished=[]
        for i in range(6):
            start=since+i*12000
            finished.append(dict(start=start,stop=start+10800,seconds=10800,blocks=6,room_min=21,room_max=21,
                        outdoor_min=1,outdoor_max=1,target_min=32,target_max=32,run_seconds=10800,idle_seconds=0,
                        transition_seconds=0,defrost_seconds=0,starts=2,short_cycles=1,defrosts=0,energy=dict(energy)))
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"learning.json"
            state=path.with_name(".adaptive-experiment-v1.json")
            raw=json.dumps({"schema":1,"session":{"since":since,"initial":["eco",False],"finished":True,
                           "continuous":finished,"windows":[[] for _ in range(6)],"counts":[0]*6}})
            state.write_text(raw)
            path.with_name(".adaptive-owner-v1").write_text("manual\n")
            r=Runtime({},path)
            self.assertFalse(r.experiment_saved)
            self.assertFalse(r.resume_requested)
            self.assertEqual(r.control,"manual")
            self.assertEqual(r.experiment_continuous,finished)
            self.assertEqual(state.read_text(),raw)
            def ranked():
                return any("Najwyższy zaobserwowany COP" in note for note in r.experiment_comparison()["observations"])
            self.assertFalse(ranked())
            cfg=dict(DEFAULT,enabled=True,energy="sensor.meter",manual_flow=1.,flow_source="manual")
            for record in r.experiment_continuous:
                record["energy"]["measurement_source"]=EnergyMonitor.measurement_source(cfg)
            self.assertTrue(ranked())
            r.experiment_continuous[0]["energy"]["measurement_source"]["manual_flow"]=1.5
            self.assertFalse(ranked())

    def test_winter_blocks_include_defrost_and_idle_and_reject_idle_only(self):
        from adaptive.regulator import ContinuousTrial
        g=ContinuousTrial(duration=1800)
        trial=None
        for t in range(0,2701,30):
            idle=1200<=t<1380
            d=1500<=t<1680
            trial=g.observe(self.sample(t,defrost=d,heating=not idle,hz=0 if idle else 25,
                          requested_hz=0 if idle else 25),21,1 if t<1800 else 2,21,19,True,1000+t)
        self.assertIsNotNone(trial)
        self.assertEqual(trial["seconds"],1800)
        self.assertEqual(trial["defrosts"],1)
        self.assertEqual(trial["starts"],1)
        self.assertGreater(trial["idle_seconds"],0)
        self.assertGreater(trial["defrost_seconds"],0)
        self.assertEqual(sum(trial[k] for k in ("run_seconds","idle_seconds","defrost_seconds","transition_seconds")),1800)
        g=ContinuousTrial(duration=1800)
        for t in range(0,2701,30):
            self.assertIsNone(g.observe(self.sample(t,hz=0,requested_hz=0,heating=False),21,1,21,19,True,1000+t))
        self.assertEqual(g.reason,"insufficient_heating")

    def test_winter_partial_windows_survive_restart_and_exclude_gaps(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/".adaptive-experiment.json"
            since=time.time()-20000
            path.write_text(json.dumps({"schema":1,"session":{"since":since,"initial":["eco",False],"counts":[1,0,0,0,0,0]}}))
            r=StorageAudit().runtime(path)
            def window(i):
                start=since+100+i*3000
                return dict(start=start,stop=start+1800,seconds=1800,
                    outdoor_min=0,outdoor_max=1,target_min=35,target_max=36,room_min=20.8,room_max=21,
                    run_seconds=1440,idle_seconds=120,defrost_seconds=180,transition_seconds=60,
                    starts=1,short_cycles=0,defrosts=1,energy=None)
            r.experiment_windows[0]=[window(i) for i in range(3)]
            r.save_guard_checkpoint()
            r=StorageAudit().runtime(path)
            self.assertEqual(len(r.experiment_windows[0]),3)
            self.assertEqual(r.experiment_counts()[0],1)
            r.experiment_windows[0].extend(window(i) for i in range(3,6))
            result=r.combine_trial_windows(r.experiment_windows[0])
            self.assertEqual(result["seconds"],10800)
            self.assertEqual(result["blocks"],6)
            self.assertEqual(result["defrosts"],6)
            self.assertGreater(result["stop"]-result["start"],result["seconds"])
            r.experiment_continuous[0]=result
            r.experiment_windows[0]=[]
            r.save_guard_checkpoint()
            r=StorageAudit().runtime(path)
            self.assertEqual(r.experiment_continuous[0]["seconds"],10800)
            self.assertEqual(r.experiment_continuous[0]["starts"],6)
            self.assertFalse(r.experiment_windows[0])

    def test_continuous_trial_checkpoint(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/".adaptive-experiment.json"
            since=time.time()-12000
            path.write_text(json.dumps({"schema":1,"session":{"since":since,"initial":["eco",False],"counts":[1,0,0,0,0,0]}}))
            r=StorageAudit().runtime(path)
            r.experiment_continuous[0]={"start":since+900,"stop":since+11700,"seconds":10800,
                "outdoor_min":0,"outdoor_max":1,"target_min":35,"target_max":35.5,"room_min":21,"room_max":21.1,"energy":None}
            r.save_guard_checkpoint()
            resumed=StorageAudit().runtime(path)
            self.assertEqual(resumed.experiment_counts()[0],1)
            self.assertEqual(resumed.experiment_comparison()["rows"][0]["quality"],"continuous")
            self.assertEqual(resumed.experiment_continuous[0]["seconds"],10800)

    def test_guard_checkpoint_preserves_cycles_and_deferrals(self):
        from adaptive.regulator import ExperimentGuard
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/".adaptive-experiment.json"
            since=time.time()-1000
            path.write_text(json.dumps({"schema":1,"session":{"since":since,"initial":["eco",False],"counts":[1,0,0,0,0,0]}}))
            r=StorageAudit().runtime(path)
            r.experiment_guard.reference=21
            r.experiment_deferred[1]={"at":since+500,"outdoor":-2,"room":20.5,"target":35,"two":32,"reason":"room_shortfall"}
            r.experiment_recovering=True
            r.save_guard_checkpoint()
            resumed=StorageAudit().runtime(path)
            self.assertEqual(resumed.experiment_counts()[0],1)
            self.assertEqual(resumed.experiment_deferred[1]["outdoor"],-2)
            self.assertEqual(resumed.experiment_guard.reference,21)
            self.assertTrue(resumed.experiment_recovering)

class NotificationTests(unittest.TestCase):
    def test_notification_transitions(self):
        import runpy
        path=Path(__file__).resolve().parents[1]/"tools/haierpi-notify.py"
        runpy.run_path(str(path))["selftest"]()


class PassiveInsightTests(unittest.TestCase):
    def sample(self,now,hz=0,defrost=False,**kw):
        return SimpleNamespace(now=now,hz=hz,defrost=defrost,fresh=True,
            dhw=kw.get("dhw",False),error=0,override=False)

    def test_thermal_requires_continuity_and_distinct_states(self):
        from adaptive.regulator import PassiveInsights
        p=PassiveInsights()
        for i in range(361):
            p.observe(self.sample(i*30),True,22-i*30/3600*0.4,2)
        d=p.summary(10800)["thermal"]
        self.assertGreaterEqual(d["idle"]["windows"],3)
        self.assertAlmostEqual(d["idle"]["median_k_h"],-.4,places=2)
        self.assertIsNotNone(d["cooling_proxy_h"])
        self.assertEqual(d["run"]["windows"],0)
        p.observe(self.sample(11000,hz=25),True,21,2)
        self.assertIsNone(p.segment["start"])
        p.observe(self.sample(11030,hz=25),True,None,2)
        self.assertIsNone(p.segment)

    def test_defrost_duration_recovery_and_gap(self):
        from adaptive.regulator import PassiveInsights
        p=PassiveInsights()
        for i in range(0,301,30):
            p.observe(self.sample(i,hz=25,defrost=30<=i<210),True)
        d=p.summary(300)["defrost_24h"]
        self.assertEqual(d["completed"],1)
        self.assertEqual(d["median_seconds"],180)
        self.assertEqual(d["recovery_median_seconds"],0)
        p.observe(self.sample(330,hz=25,defrost=True),True)
        p.observe(self.sample(500,hz=25),True)
        self.assertEqual(p.summary(500)["defrost_24h"]["completed"],1)

    def test_defrost_groups_use_observed_heater_and_exclude_gaps(self):
        from adaptive.regulator import PassiveInsights
        p=PassiveInsights()
        for start,flags in ((0,[False,True,True]),(150,[False,False,False]),
                            (300,[False,None,False])):
            p.observe(self.sample(start,hz=40),True,heater=False)
            for i,flag in enumerate(flags,1):
                p.observe(self.sample(start+30*i,hz=80,defrost=True),True,heater=flag)
            p.observe(self.sample(start+120,hz=40),True,heater=False)
        groups=p.summary(420)["defrost_24h"]["by_heater"]
        self.assertEqual(groups["heater_seen"]["completed"],1)
        self.assertEqual(groups["heater_seen"]["heater_on_observed_seconds"],30)
        self.assertEqual(groups["heater_not_seen"]["completed"],1)
        self.assertEqual(groups["unknown"]["completed"],1)
        self.assertEqual(groups["unknown"]["median_seconds"],90)
        p.observe(self.sample(450,hz=80,defrost=True),True,heater=True)
        p.observe(self.sample(600,hz=40),True,heater=False)
        self.assertEqual(p.summary(600)["defrost_24h"]["completed"],3)
        p.observe(self.sample(630,hz=80,defrost=True),True,heater=None)
        p.observe(self.sample(660,hz=80,defrost=True),True,heater=True)
        p.observe(self.sample(690,hz=40),True,heater=False)
        groups=p.summary(690)["defrost_24h"]["by_heater"]
        self.assertEqual(groups["heater_seen"]["completed"],2)

    def test_stability_is_bounded_and_reports_coverage(self):
        from adaptive.regulator import PassiveInsights
        p=PassiveInsights()
        for i in range(1000):
            p.resource(i*900,{"VmRSS_bytes":100+i,"threads":3,"open_fds":8,
                                "write_bytes_bytes":i*4096})
        self.assertLessEqual(len(p.resources),673)
        d=p.summary(999*900)
        self.assertTrue(d["stability_24h"]["complete"])
        self.assertEqual(d["stability_24h"]["write_bytes_per_day"],96*4096)
        self.assertEqual(d["stability_24h"]["threads"]["delta"],0)
        self.assertTrue(d["stability_7d"]["complete"])
        self.assertFalse(p.summary(999*900+4000)["stability_24h"]["complete"])

    def test_experiment_weather_spread_uses_all_samples(self):
        r=Runtime.__new__(Runtime)
        r.experiment_since=1
        r.experiment_counts=lambda:[3]*6
        groups=[[[i*3+j+1,600+60*i,25,5,2] for j in range(3)] for i in range(6)]
        r.experiment_samples=lambda:groups
        self.assertTrue(r.experiment_comparison()["comparable"])
        self.assertIn("Najdłuższa",r.experiment_comparison()["observations"][0])
        groups[0][0][4]=8
        self.assertFalse(r.experiment_comparison()["comparable"])
        groups[0][0][4]=None
        self.assertFalse(r.experiment_comparison()["comparable"])


class BackupTests(unittest.TestCase):
    def test_backup_manifest_rotation_and_path_validation(self):
        import runpy
        import tarfile
        import io
        from unittest.mock import patch
        b=runpy.run_path(str(Path(__file__).resolve().parents[1]/"tools/haierpi-backup.py"))
        g=b["create"].__globals__
        payload={"opt/config.ini":b"[HA]\nkey=value\n","opt/haier/main.py":b"pass\n",
                 "opt/haier/HPi/GPIO.py":b"pass\n","opt/haier/.adaptive-experiment-v1.json":b"{}"}
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"backups"
            with patch.dict(g,{"STORE":root,"sources":lambda:payload}):
                for _ in range(8):
                    name=b["create"]()
                    self.assertEqual(b["validate"](root/name),payload)
                self.assertEqual(len(b["archives"]()),7)
                self.assertEqual(root.stat().st_mode&0o777,0o700)
                with self.assertRaises(ValueError):
                    b["archive_path"]("../outside")
                bad=root/"bad.tar.gz"
                with tarfile.open(bad,"w:gz") as t:
                    m=tarfile.TarInfo("../outside");m.size=1
                    t.addfile(m,io.BytesIO(b"x"))
                with self.assertRaises(ValueError):
                    b["validate"](bad)
                with tarfile.open(bad,"w:gz") as t:
                    m=tarfile.TarInfo("opt/config.ini");m.type=tarfile.SYMTYPE;m.linkname="/etc/passwd"
                    t.addfile(m)
                with self.assertRaises(ValueError):
                    b["validate"](bad)
                with tarfile.open(bad,"w:gz") as t:
                    m=tarfile.TarInfo("manifest.json");m.size=2
                    t.addfile(m,io.BytesIO(b"{}"))
                with self.assertRaises(ValueError):
                    b["validate"](bad)

    def test_backup_web_patch_and_access_controls(self):
        import runpy
        b=runpy.run_path(str(Path(__file__).resolve().parents[1]/"tools/patch-backup.py"))
        source='_WV_HTML = "<nav></nav>"\n# HOME-IOT WEB UI V2 END\n'
        result=b["patch"](source)
        self.assertEqual(b["patch"](result),result)
        self.assertIn('href="/v2/backup"',result)
        self.assertEqual(result.count("@login_required"),3)
        self.assertIn("X-HaierPi-CSRF",result)
        self.assertIn("systemd-run",result)
        compile(result,"main.py","exec")

class WinterDashboardTests(unittest.TestCase):
    def test_existing_dashboard_const_collision_and_idempotence(self):
        import runpy
        import shutil
        import subprocess
        patch=runpy.run_path(str(Path(__file__).resolve().parents[1]/"tools/patch-adaptive-preview.py"))
        upgrade=patch["winter_status_ui"]
        html='''<p id="am-continuous-status"></p>
<script>
function amPaint(v){
 const ex=v.experiment;
 const continuous=[];
 const reasons={target_changed:"change"};
 $("am-continuous-status").textContent=ex?"old":"";
}
</script>'''
        fixed=upgrade(html)
        self.assertIn("const amWinterReasons=",fixed)
        self.assertEqual(fixed.count("const reasons="),1)
        broken=fixed.replace("amWinterReasons","reasons")
        self.assertEqual(upgrade(broken),fixed)
        self.assertEqual(upgrade(fixed),fixed)
        node=shutil.which("node")
        if node:
            js=fixed.split("<script>",1)[1].split("</script>",1)[0]
            subprocess.run([node,"--check","-"],input=js,text=True,check=True)

class MaintenanceGuardTests(unittest.TestCase):
    def setUp(self):
        import ast
        import math
        path=Path(__file__).resolve().parents[1]/"tools/install-adaptive-preview.py"
        tree=ast.parse(path.read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="idle_evidence")
        ns={"math":math}
        exec(compile(ast.Module(body=[node],type_ignores=[]),str(path),"exec"),ns)
        self.guard=ns["idle_evidence"]
        self.snapshot=dict(compinfo=[0,0],error=0,threeway="CH",tempzone="normal")
        for key in ("defrost","dhw_heating","dhw_ondemand","ch_cooling","antifreeze",
                    "antifreeze_custom","heater","service_set_pump","service_set_heater",
                    "anti_legionella_active","dhw_heater_assist_active"):
            self.snapshot[key]="off"
        self.rows=[]
        for t in (40,70,100):
            self.rows.extend([(t,"snapshot",dict(self.snapshot)),
                              (t,"maintenance",dict(idle=True,fact=0,fset=0,frame=t-2))])

    def test_idle_only(self):
        self.assertTrue(self.guard(self.rows,102))
        self.assertFalse(self.guard(self.rows,136))
        self.assertFalse(self.guard(self.rows[:-2],102))
        self.rows[-1][2]["frame"]=68
        self.assertFalse(self.guard(self.rows,102))
        self.assertFalse(self.guard(self.rows,102,confirmed=True))

    def test_running_and_priorities_veto(self):
        for key,value in (("compinfo",[0,40]),("compinfo",[40,0]),("defrost","on"),
                          ("dhw_heating","on"),("heater","on"),("error",117)):
            with self.subTest(key=key,value=value):
                rows=self.rows[:-2]+[(100,"snapshot",dict(self.snapshot,**{key:value})),self.rows[-1]]
                self.assertFalse(self.guard(rows,102))
                self.assertFalse(self.guard(rows,102,confirmed=True))

    def test_bootstrap_requires_explicit_confirmation(self):
        rows=[r for r in self.rows if r[1]=="snapshot"]
        self.assertFalse(self.guard(rows,102))
        self.assertTrue(self.guard(rows,102,confirmed=True))
        self.assertFalse(self.guard(rows,150,confirmed=True))

class DeferredInstallTests(unittest.TestCase):
    def setUp(self):
        import runpy
        from unittest.mock import Mock, patch
        self.install=runpy.run_path(str(Path(__file__).resolve().parents[1]/"tools/install-adaptive-preview.py"))
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.main=self.root/"main.py"
        self.main.write_text("Adaptive maintenance: ")
        self.plan=Mock(return_value=[(self.main,b"old",b"new")])
        self.apply=Mock()
        self.check=Mock()
        self.sleep=Mock()
        ns=self.install["apply_when_idle"].__globals__
        replacements=dict(plan=self.plan,apply=self.apply,require_natural_idle=self.check,time=SimpleNamespace(sleep=self.sleep))
        patches=patch.dict(ns,replacements)
        patches.start()
        self.addCleanup(patches.stop)

    def test_wait_for_evidence_and_recheck_if_idle_ends_during_staging(self):
        blocked=self.install["MaintenanceBlocked"]
        self.check.side_effect=[blocked("running"),None,None]
        self.apply.side_effect=[blocked("no longer idle"),None]
        self.install["apply_when_idle"](self.root)
        self.assertEqual(self.check.call_count,3)
        self.assertEqual(self.apply.call_count,2)
        for call in self.apply.call_args_list:
            self.assertIs(call.kwargs["confirmed"],False)
            self.assertIn(self.main,call.kwargs["expected"])
        self.assertEqual(self.sleep.call_count,2)

    def test_already_installed_and_legacy_panel_bootstrap(self):
        self.plan.return_value=[]
        self.install["apply_when_idle"](self.root)
        self.check.assert_not_called()
        self.plan.return_value=[(self.main,b"old",b"new")]
        self.main.write_text("old app")
        from unittest.mock import patch
        with patch.dict(self.install["apply_when_idle"].__globals__,LocalPanelIdle=lambda root: "local panel"):
            self.install["apply_when_idle"](self.root)
        self.check.assert_called_once_with(panel="local panel",off_panel=None)
        self.assertEqual(self.apply.call_args.kwargs["panel"],"local panel")
        self.assertIsNone(self.apply.call_args.kwargs["off_panel"])
        self.assertIs(self.apply.call_args.kwargs["confirmed"],False)

    def test_existing_runtime_passes_independent_off_panel_to_every_check(self):
        from unittest.mock import patch, sentinel
        with patch.dict(self.install["apply_when_idle"].__globals__,LocalPanelIdle=lambda root: sentinel.off_panel):
            self.install["apply_when_idle"](self.root)
        self.check.assert_called_once_with(panel=None,off_panel=sentinel.off_panel)
        self.assertIs(self.apply.call_args.kwargs["off_panel"],sentinel.off_panel)
        self.assertIs(self.apply.call_args.kwargs["confirmed"],False)

    def test_a_real_install_failure_is_not_retried(self):
        self.apply.side_effect=RuntimeError("file changed")
        with self.assertRaisesRegex(RuntimeError,"file changed"):
            self.install["apply_when_idle"](self.root)
        self.apply.assert_called_once()
        self.sleep.assert_not_called()

class PanelIdleTests(unittest.TestCase):
    def setUp(self):
        import runpy
        from unittest.mock import Mock, patch
        module=runpy.run_path(str(Path(__file__).resolve().parents[1]/"tools/install-adaptive-preview.py"))
        cls=module["LocalPanelIdle"]
        self.blocked=module["MaintenanceBlocked"]
        self.panel=cls.__new__(cls)
        self.panel.samples=[]
        self.panel.invocation=None
        self.state={"control_ready":True,"adaptive":{"ready":True,"zone":"normal","pending":False,"fault":None,
            "activation_blocker":None,"auto_resume_pending":False,"experiment_resume_pending":False,
            "capacity_live":{"state":"idle","fact":0,"fset":0}},"values":{"defrost":False,"fact":0,"fset":0},
            "frames":{"r141":{"fresh":True,"age_s":1},"r241":{"fresh":True,"age_s":1}}}
        self.panel.read=Mock(return_value=self.state)
        self.clock=Mock()
        clock_patch=patch.dict(cls.observe.__globals__,time=SimpleNamespace(monotonic=self.clock))
        clock_patch.start()
        self.addCleanup(clock_patch.stop)

    def observe(self,at,invocation="instance"):
        self.clock.return_value=at
        return self.panel.observe(invocation)

    def test_three_distinct_idle_observations_and_immediate_veto(self):
        for at in (0,1,29,45):
            self.assertFalse(self.observe(at))
        self.assertTrue(self.observe(60))
        self.assertTrue(self.observe(61))
        self.state["values"]["fset"]=1
        self.assertFalse(self.observe(62))
        self.state["values"]["fset"]=0
        self.assertFalse(self.observe(63))

    def test_stale_frames_gap_restart_and_protection_reset_the_window(self):
        self.observe(0)
        self.observe(30)
        self.state["frames"]["r241"]["age_s"]=31
        self.assertFalse(self.observe(60))
        self.state["frames"]["r241"]["age_s"]=1
        self.observe(90)
        self.observe(120)
        self.assertFalse(self.observe(155,"other instance"))
        self.assertFalse(self.observe(185,"other instance"))
        self.assertFalse(self.observe(240,"other instance"))
        self.observe(270,"other instance")
        self.state["values"]["defrost"]=True
        self.assertFalse(self.observe(300,"other instance"))
        self.assertEqual(self.panel.samples,[])

    def test_panel_outage_and_stale_optimistic_zero(self):
        from urllib.error import URLError
        self.observe(0)
        self.observe(30)
        self.panel.read.side_effect=URLError("offline")
        with self.assertRaises(self.blocked):
            self.observe(60)
        self.assertEqual(self.panel.samples,[])
        self.panel.read.side_effect=None
        self.state["adaptive"]["capacity_live"]["fact"]=40
        self.assertFalse(self.observe(90))
        self.assertFalse(self.panel.samples)
        self.state["adaptive"]["capacity_live"]["fact"]=0
        self.clock.side_effect=[100,108]
        self.assertFalse(self.panel.observe("instance"))

if __name__ == "__main__":
    unittest.main()
