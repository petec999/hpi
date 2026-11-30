import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from adaptive.curve_advisor import CurveAdvisor, night_id
from adaptive.energy import DEFAULT, EnergyMonitor


POINTS = [39, 38, 37, 36, 35, 34, 33, 32, 31, 30, 29, 28, 27, 24]
CURVE = {"mode": "manual", "points": POINTS}
FIRST = datetime(2026, 11, 20, 22)
METER = dict(DEFAULT, enabled=True, energy="sensor.zamel_liw_01_electricity_meter_value",
             flow_source="manual", manual_flow=1.15)


class AdvisorTests(unittest.TestCase):
    def setUp(self):
        self.monitor = EnergyMonitor({})
        self.monitor.save(METER)

    def night(self, number, indoor=20.9, supply=33, start=FIRST, target=33, curve=CURVE,
              outside=-1, group="co_run", owner="auto", watts=1200, delta_t=3,
              duration=7260, flow=True, meter=True, offset=0, hz=50):
        begin = (start + timedelta(days=number, seconds=offset)).timestamp()
        sample = SimpleNamespace(target=target, supply_temp=supply, hz=hz, requested_hz=hz)
        details = CurveAdvisor.context(curve, outside, indoor, sample, owner, 65)
        state = (group, "turbo / FLimit OFF", delta_t, None, outside, target, True, details)
        for seconds in range(0, duration + 1, 30):
            values = {}
            if flow:
                values["flow"] = 1.15
            if meter:
                values["energy"] = 100 + number * 100 + (offset + seconds) * watts / 3600000
            self.monitor.accept(begin + seconds, state, values, begin + seconds)
        return state

    def report(self, day=3, curve=CURVE, owner="auto"):
        return self.monitor.advisor.summary(curve, owner, (FIRST + timedelta(days=day)).timestamp(), True)

    def test_two_completed_nights_meter_and_heat_exact_target(self):
        self.night(0)
        self.night(1)
        self.assertIsNone(self.report(day=1)["proposal"])
        p = self.report()["proposal"]
        self.assertEqual((p["low"], p["high"], p["target"], p["proposed"], p["nights"]), (-2,0,33,32,2))
        self.assertAlmostEqual(p["heat_kw"], 1.163 * 1.15 * 3)
        self.assertAlmostEqual(p["kwh"], 1.2 * p["hours"])
        self.assertEqual(self.report()["meter"], METER["energy"])
        changed = dict(CURVE, points=[*POINTS[:6],32,*POINTS[7:]])
        self.assertIsNone(self.report(curve=changed)["proposal"])
        self.assertFalse(self.report(owner="shadow")["rows"])
        self.assertIsNone(self.report(day=14)["proposal"])
        self.assertEqual(POINTS[6], 33)

    def test_cold_room_and_water_attainment(self):
        for n in (0,1):
            self.night(n, indoor=19.4, supply=33)
        self.assertEqual(self.report()["proposal"]["proposed"], 34)
        self.setUp()
        for n in (0,1):
            self.night(n, indoor=19.4, supply=30)
        r = self.report()
        self.assertIsNone(r["proposal"])
        self.assertIn("FLimit", r["rows"][0]["reason"])

    def test_no_increase_at_ceiling_even_when_water_reaches_target(self):
        for n in (0,1):
            self.night(n, indoor=19.4, supply=33, hz=65)
        self.assertIsNone(self.report()["proposal"])

    def test_withhold_on_expensive_lower_setting_at_matched_heat_delivery(self):
        changed = dict(CURVE, points=[*POINTS[:6],32,*POINTS[7:]])
        for n in (0,1):
            self.night(n, target=32, supply=32, curve=changed, watts=1500)
        for n in (2,3):
            self.night(n)
        r = self.report(day=4)
        self.assertIsNone(r["proposal"])
        self.assertIn("pobór", r["rows"][0]["reason"])

    def test_excludes_experiment_bad_inputs_and_fragmented_nights(self):
        for number, kwargs in enumerate((dict(flow=False), dict(meter=False), dict(indoor=None),
                                        dict(owner="experiment"), dict(group="dhw"),
                                        dict(group="fault"), dict(target=32),
                                        dict(start=FIRST.replace(hour=12)))):
            self.night(number, **kwargs)
        self.assertFalse(self.monitor.advisor.nights)
        self.night(9, duration=3600)
        self.night(9, offset=3*3600, duration=3600)
        self.night(10)
        self.assertIsNone(self.report(day=11)["proposal"])

    def test_defrost_in_net_heat_and_meter_and_stable_source_across_restart(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/"energy.json"
            self.monitor = EnergyMonitor({}, path)
            self.monitor.save(METER)
            self.night(0, duration=7260)
            self.night(0, group="defrost", delta_t=-3, duration=600, offset=7290)
            self.night(1)
            p = self.report()["proposal"]
            self.assertLess(p["heat_kw"], 1.163 * 1.15 * 3)
            self.assertAlmostEqual(p["kwh"], 1.2 * p["hours"])
            self.monitor.advisor.save_if_due(10**12)
            self.monitor = EnergyMonitor({}, path)
            self.assertEqual(self.report()["proposal"], p)
            self.monitor.save(dict(METER, energy="sensor.other"))
            self.assertFalse(self.report()["rows"])

    def test_range_boundaries_and_local_night(self):
        for x, i in ((-16,0),(-15,1),(-4,5),(-2,6),(0,7),(15,13)):
            self.assertEqual(CurveAdvisor.context(CURVE,x,20,SimpleNamespace(
                target=POINTS[i],supply_temp=32,hz=40,requested_hz=40),"auto",65)[0], i)
        self.assertEqual(night_id(FIRST.timestamp()),night_id((FIRST+timedelta(hours=8)).timestamp()))
        self.assertIsNone(night_id((FIRST+timedelta(hours=9)).timestamp()))
