import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from adaptive.energy import EnergyMonitor
from adaptive.live_runtime import CapacityResponse, Runtime
from adaptive.regulator import AdaptiveReport, Regulator, Sample


class DecisionDiagnosticsTest(unittest.TestCase):
    baseline=Sample(0,34,30,32.8,39,39,"eco",True,True,False,True)

    def test_overlapping_confirmed_increases_and_defrost(self):
        tracker=CapacityResponse()
        report=AdaptiveReport()
        eco=replace(self.baseline,relay=False)
        turbo=replace(eco,mode="turbo")
        tracker.issue(0,self.baseline,("eco",False),1.4,True)
        tracker.confirm(report,0,30,eco)
        for t in range(30,1300,30):
            if t==360:
                tracker.issue(t,eco,("turbo",False),None,True)
            if t==390:
                tracker.confirm(report,360,t,turbo)
            sample=eco if t<390 else turbo
            tracker.observe(report,t,replace(sample,defrost=t==780),1.5,"auto",t)
        rows=[json.loads(e["detail"]) for e in report.events]
        self.assertEqual(len(rows),6)
        first=[r for r in rows if r["id"]==rows[0]["id"]]
        second=[r for r in rows if r["id"]!=rows[0]["id"]]
        self.assertEqual([r["stage"] for r in first],["before","+5min","+15min"])
        self.assertEqual(first[0]["two_minus_target_k"],-1.2)
        self.assertEqual(first[1]["flags"],[])
        self.assertEqual(first[2]["flags"],["another_command","defrost","setting_changed"])
        self.assertIsNone(second[0]["power_kw"])
        self.assertEqual(second[2]["flags"],["defrost"])
        self.assertFalse(tracker.active)

    def test_no_response_for_unconfirmed_change_or_reduction(self):
        t=CapacityResponse()
        r=AdaptiveReport()
        t.issue(1,self.baseline,("eco",False),1,True)
        t.confirm(r,2,30,replace(self.baseline,relay=False))
        t.issue(40,self.baseline,("quiet",True),1,False)
        t.confirm(r,40,70,replace(self.baseline,mode="quiet"))
        self.assertFalse(r.events)

    def test_missing_checkpoint_and_interrupted_run(self):
        t=CapacityResponse()
        r=AdaptiveReport()
        s=replace(self.baseline,relay=False)
        t.issue(0,self.baseline,("eco",False),1,True)
        t.confirm(r,0,10,s)
        t.observe(r,309,replace(s,target=35,hz=0),None,"manual",309)
        t.observe(r,310,s,None,"auto",309)
        self.assertEqual(len(r.events),1)
        t.observe(r,375,None,None,"auto",None)
        row=json.loads(r.events[-1]["detail"])
        self.assertEqual(row["stage"],"+5min")
        self.assertNotIn("fact_hz",row)
        self.assertEqual(set(row["flags"]),{"telemetry_gap","compressor_stop","owner_changed","target_changed","missing_checkpoint"})

    def test_stabilization_ramp_probe_and_recovery_reasons(self):
        def series(s,power=None,model=None,end=1080,supply=None):
            r=Regulator()
            for t in range(0,end+1,30):
                hz=power(t) if power else s.hz
                d=r.step(replace(s,now=t,hz=hz,requested_hz=hz,supply_temp=supply(t) if supply else s.supply_temp),
                         capacity_model=model,outdoor=0)
            return d
        s=replace(self.baseline,return_temp=34,supply_temp=34,relay=False)
        model=Mock()
        model.avoid_probe.return_value=True
        self.assertEqual(series(s,model=model).reason,"hold: learned lower capacity shortfall")
        self.assertEqual(series(replace(s,return_temp=30)).reason,"hold: supply sufficient")
        self.assertEqual(series(replace(s,return_temp=31,supply_temp=33),end=90).reason,"hold: stabilizing after start or change")
        self.assertEqual(series(replace(s,supply_temp=39),lambda t:120-t/15,end=510).reason,"hold: inverter ramping down")
        self.assertEqual(series(s,end=360,supply=lambda t:32+t/300).reason,"hold: supply recovering")

    def test_power_expiry_connection_declaration_and_reason_republish(self):
        m=EnergyMonitor({})
        m.cfg["enabled"]=True
        m.current,m.current_at={"power":1.23},20
        self.assertEqual(m.recent_power_kw(57),1.23)
        self.assertIsNone(m.recent_power_kw(81))
        with tempfile.TemporaryDirectory() as folder:
            client=Mock()
            client.publish.return_value=SimpleNamespace(rc=0)
            r=Runtime({"services":[client],"mqtt_topic":"hpi"},Path(folder)/"learning")
            marker=Path(folder)/".adaptive-heater-connection"
            for value,expected in ((None,"unknown"),("invalid","unknown"),("disconnected","disconnected"),("connected","connected")):
                if value:
                    marker.write_text(value)
                self.assertEqual(r.heater_view()["connection"],expected)
                self.assertEqual(r.heater_view()["power_kw"],0 if expected=="disconnected" else None)
            r.publish_reason(0)
            r.publish_reason(30)
            self.assertEqual(client.publish.call_count,1)
            r.status={"reason_pl":"Postój"}
            r.publish_reason(31)
            r.publish_reason(91)
            client.is_connected.return_value=False
            r.publish_reason(92)
            client.is_connected.return_value=True
            r.publish_reason(93)
            self.assertEqual(client.publish.call_count,4)
