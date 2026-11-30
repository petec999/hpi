from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from adaptive.curve_advisor import CurveAdvisor, Night
from adaptive.curve_archive import CurveArchive, INDOOR, OUTDOOR, TARGET, periods, summarize
from adaptive.curve_comparison import CurveComparison, below, midnight
from adaptive.energy import DEFAULT, EnergyMonitor


METER = "sensor.test_electricity_meter"
POINTS = [39,38,37,36,35,34,33,32,31,30,29,28,27,24]
OLD = dict(mode="manual", points=POINTS)
NEW = dict(mode="manual", points=POINTS[:5]+[33]+POINTS[6:])
KEY = ["ha", METER, "kWh"]
CONTEXT = ["auto", "ha:bedroom", "ha:outdoor"]
START = date(2026, 2, 16)


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.timezone = patch.dict(os.environ, TZ="Europe/Warsaw")
        self.timezone.start()
        time.tzset()
        self.addCleanup(lambda: (self.timezone.stop(), time.tzset()))
        self.store = CurveComparison(None, KEY)

    def samples(self, day, curve, kw, start_energy, *, weather=-3, gap=None, context=CONTEXT):
        start = midnight(day)
        length = int(midnight(day+timedelta(days=1))-start)
        for s in range(0, length+1, 60):
            t=start+s
            if gap and gap[0] <= s < gap[1]:
                continue
            if self.store.previous and t == self.store.previous[1]:
                continue
            room = 19.5 if 3600 <= s < 7200 else 20.5
            self.store.observe(t,t,start_energy+kw*s/3600,(curve,context,room,weather),95)

    def test_matching_dates_energy_cold_minutes_and_mixed_day(self):
        for n in range(5):
            day=START+timedelta(days=n)
            if n == 2:
                self.store.note(NEW, midnight(day)+100)
            curve=OLD if n < 2 else NEW
            kw=1 if n < 2 else .8
            energy=100+n*24 if n < 2 else 148+(n-2)*19.2
            self.samples(day,curve,kw,energy,weather=-3 if n != 1 else +1)
        report=self.store.report(midnight(START+timedelta(days=5)),True)
        self.assertEqual(len(report["changes"]),1)
        change = report["changes"][0]
        self.assertEqual(len(change["pairs"]),1)
        pair=change["pairs"][0]
        self.assertEqual(pair["before"]["date"], START.isoformat())
        self.assertEqual(pair["after"]["date"], (START+timedelta(days=3)).isoformat())
        self.assertAlmostEqual(change["averages"]["before"]["kwh"],24)
        self.assertAlmostEqual(change["averages"]["after"]["kwh"],19.2)
        self.assertAlmostEqual(pair["before"]["cold_min"],60)
        self.assertEqual(pair["before"]["missing_min"],0)

    def test_threshold_and_missing_minutes_never_extrapolated(self):
        self.assertEqual(below(20,20),0)
        self.assertEqual(below(19,20),1)
        self.assertAlmostEqual(below(19.8,20.6),.25)
        self.samples(START,OLD,1,10,gap=(10020,16020))
        day=self.store.days[START.isoformat()].result(START)
        self.assertFalse(day["eligible"])
        self.assertIsNone(day["kwh"])
        self.assertGreater(day["missing_min"],100)

    def test_partial_install_day_and_meter_reset(self):
        self.samples(START, OLD, 1, 100, gap=(0,3600))
        result = self.store.days[START.isoformat()].result(START)
        self.assertIsNone(result["kwh"])
        self.samples(START+timedelta(days=1),OLD,1,50)
        row = self.store.days[(START+timedelta(days=1)).isoformat()]
        self.assertTrue(row.meter_error)
        self.assertFalse(row.result(START+timedelta(days=1))["eligible"])

    def test_dst_midnight_split_reset_and_persistence(self):
        for day, hours in ((date(2026,3,29),23),(date(2026,10,25),25)):
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp)/"days.json"
                self.store=CurveComparison(path,KEY)
                start=midnight(day)
                end=midnight(day+timedelta(days=1))
                for t in range(int(start)-20, int(end)+41, 60):
                    self.store.observe(t,t,120+(t-start)/3600,(OLD,CONTEXT,19,-3),95)
                self.store.save(end+900,force=True)
                restored=CurveComparison(path,KEY)
                row=restored.days[day.isoformat()].result(day)
                self.assertAlmostEqual(row["kwh"],hours)
                self.assertAlmostEqual(row["cold_min"],hours*60)
                self.assertEqual(row["hours"],hours)
                self.assertTrue(row["eligible"])
                self.assertFalse(CurveComparison(path,["ha","sensor.other","kWh"]).days)

    def test_changed_sensor_owner_wrong_band_or_weather_cannot_match(self):
        self.samples(START,OLD,1,100)
        day = START + timedelta(days=1)
        self.store.note(NEW,midnight(day))
        self.samples(day,NEW,1,124)
        self.samples(day+timedelta(days=1),NEW,1,148,context=["auto","ha:other","ha:outdoor"])
        self.samples(day+timedelta(days=2),NEW,1,172,weather=1)
        result=self.store.report(midnight(day+timedelta(days=3)),True)
        self.assertFalse(result["changes"][0]["pairs"])

    def test_archive_weights_only_matching_target_and_requires_fresh_nights(self):
        archive=CurveArchive({},None,dict(DEFAULT,energy=METER))
        archive.days={str(i):{"points":{"5:34":[2,2,38]}} for i in range(3)}
        archive.rebuild()
        advisor=CurveAdvisor(None,{"energy":METER,"flow_source":"manual"})
        for n in (0,1):
            day=START+timedelta(days=n)
            t=midnight(day)
            advisor.nights[day.isoformat(),5,34,"auto"]=Night(t,t+7200,20.45,20.45,20.45,
                seconds=7200,room_seconds=20.45*7200,outdoor_seconds=-3*7200,kwh=2,heat_kwh=6)
        now=midnight(START+timedelta(days=2))+36000
        self.assertIsNotNone(advisor.summary(OLD,"auto",now,True)["proposal"])
        self.assertIsNone(advisor.summary(OLD,"auto",now,True,archive.prior)["proposal"])
        self.assertIsNone(archive.prior(5,33))
        self.assertIsNone(archive.prior(5,34,{"1"}))
        advisor.nights.pop(next(iter(advisor.nights)))
        self.assertIsNone(advisor.summary(OLD,"auto",now,True,lambda *_:{"weight":.5,"room":24})["proposal"])

    def test_hourly_bounds_stable_bands_and_historical_reference(self):
        base=midnight(START)
        stats={k:[] for k in (METER,INDOOR,OUTDOOR,TARGET)}
        for hour in range(24):
            t=base+hour*3600
            times=dict(start=datetime.fromtimestamp(t).astimezone().isoformat(),
                       end=datetime.fromtimestamp(t+3600).astimezone().isoformat())
            for entity, data in ((METER,dict(change=1.25)),(OUTDOOR,dict(min=-3,mean=-3,max=-3)),
                    (TARGET,dict(min=34,mean=34,max=34)),(INDOOR,dict(min=19,mean=19.4,max=19.8)
                    if hour==0 else dict(min=19.9,mean=20,max=20.1) if hour==1 else dict(min=20,mean=20,max=20))):
                stats[entity].append(dict(times,**data))
        archive=CurveArchive({},None,dict(DEFAULT,energy=METER))
        archive.days=summarize(stats,METER,START,START+timedelta(days=1))
        day=archive.days[START.isoformat()]
        self.assertEqual((day["hours"],day["kwh"],day["cold_low"],day["cold_high"]),(24,30,60,120))
        self.assertEqual(day["points"]["5:34"][:2],[24,9])
        self.samples(START+timedelta(days=2),OLD,1,100)
        self.store.note(NEW,midnight(START+timedelta(days=3)))
        for i in (3,4):
            self.samples(START+timedelta(days=i),NEW,1,100+24*(i-2))
        report=self.store.report(midnight(START+timedelta(days=5)),True)
        result=archive.enrich(report,self.store.revisions,self.store.days)
        ref=result["changes"][0]["references"][0]
        self.assertEqual(ref["before"]["cold_high"],120)
        self.assertNotIn("cold_min",ref["before"])

    def test_local_recorder_request_parses_rest_response_without_redirects(self):
        client=MagicMock()
        response=client.post.return_value.__enter__.return_value
        response.iter_content.return_value=[json.dumps({"service_response":{"statistics":{METER:[]}}}).encode()]
        archive=CurveArchive(dict(requests=client, haaddr="http://ha.example", haport="8123",
                                  hakey="test"),None,dict(DEFAULT,energy=METER))
        self.assertEqual(archive.fetch(START,START+timedelta(days=1)), {METER:[]})
        args=client.post.call_args
        self.assertEqual(args.args[0],"http://ha.example:8123/api/services/recorder/get_statistics?return_response")
        self.assertFalse(args.kwargs["allow_redirects"])
        self.assertEqual(args.kwargs["json"]["units"]["energy"],"kWh")
        self.assertIn(INDOOR,args.kwargs["json"]["statistic_ids"])

    def test_import_checkpoint_restart_resumes_with_next_batch(self):
        with tempfile.TemporaryDirectory() as temp:
            cfg=dict(DEFAULT,energy=METER)
            store=CurveArchive({},Path(temp)/"config.json",cfg)
            now=midnight(START)
            class InlineThread:
                def __init__(self, *, target, **kwargs):
                    self.run=target
                def start(self):
                    self.run()
            with patch("adaptive.curve_archive.threading.Thread",InlineThread):
                with patch.object(store,"fetch",return_value={}) as first:
                    store.schedule(0,now,CONTEXT)
                reopened=CurveArchive({},Path(temp)/"config.json",cfg)
                with patch.object(reopened,"fetch",return_value={}) as second:
                    reopened.schedule(1,now+60,CONTEXT)
                self.assertNotEqual(first.call_args.args,second.call_args.args)
                self.assertEqual(len(reopened.done),2)

    def test_archive_periods_disjoint_and_do_not_include_live_dates(self):
        p=periods(date(2026,11,30))
        result=[a+timedelta(days=i) for a,b in p for i in range((b-a).days)]
        self.assertEqual(len(result),len(set(result)))
        self.assertEqual(max(result),date(2026,11,29))
        self.assertIn(date(2026,2,19),result)

    def test_no_meter_no_synthetic_kwh_or_experiment_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            monitor=EnergyMonitor({},Path(temp)/"energy.json")
            monitor.save(dict(DEFAULT,enabled=True,power="sensor.power"))
            monitor.note_curve(OLD,time.time())
            self.assertFalse(monitor.curve_comparison()["enabled"])
            self.assertFalse(monitor.comparison.revisions)
            self.assertFalse((Path(temp)/".adaptive-experiment-v1.json").exists())
