"""Maintenance must never turn missing data into permission to restart."""
import copy
import runpy
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
I=runpy.run_path(str(ROOT/"tools/install-adaptive-preview.py"))
evidence=I["co_off_evidence"]
natural=I["idle_evidence"]
panel=I["confirmed_co_off_panel"]


def rows(legacy=False):
    snap=dict(compinfo=[0,0],error=0,tempzone="normal",threeway="")
    for key in ("pch","pdhw","ch_heating","defrost","dhw_heating","dhw_ondemand",
                "ch_cooling","antifreeze","antifreeze_custom","heater",
                "service_set_pump","service_set_heater","anti_legionella_active",
                "dhw_heater_assist_active"):
        snap[key]="off"
    out=[]
    for t in (940,970,1000):
        m=dict(time=t,frame=None,idle=False) if legacy else dict(
            time=t,frame=t-1,idle=True,co_off=True,fact=0,fset=0)
        out.extend([(t,"maintenance",m),(t,"snapshot",dict(snap))])
    return out


def panel_state():
    return dict(control_ready=True,
                adaptive=dict(ready=False,activation_blocker="CO wyłączone. Adaptive czeka na ponowne włączenie ogrzewania",
                              control="auto",pending=False,fault=None,
                              auto_resume_pending=False,experiment_resume_pending=False),
                controls=dict(pch="off",pdhw="off"),
                values=dict(fact=0,fset=0,defrost=False),
                frames=dict(r141=dict(fresh=True,age_s=1),r241=dict(fresh=True,age_s=1)))


class COOffMaintenanceTests(unittest.TestCase):
    def test_explicit_new_off_evidence(self):
        self.assertTrue(evidence(rows(),1001))
        self.assertFalse(natural(rows(),1001))

    def test_legacy_requires_independent_panel(self):
        self.assertFalse(evidence(rows(True),1001))
        self.assertTrue(evidence(rows(True),1001,panel_confirmed=True))
        self.assertFalse(natural(rows(True),1001,confirmed=True))

    def test_old_log_cannot_override_new_invalid_sample(self):
        r=rows(True)
        r[-2][2].update(frame=999,idle=False,fact=0,fset=0)
        self.assertFalse(evidence(r,1001,panel_confirmed=True))

    def test_mixed_legacy_new_not_accepted(self):
        r=rows()
        r[0]=(940,"maintenance",dict(time=940,frame=None,idle=False))
        self.assertFalse(evidence(r,1001,panel_confirmed=True))

    def test_stale_missing_repeated_frames(self):
        self.assertFalse(evidence(rows(),1036,panel_confirmed=True))
        self.assertFalse(evidence(rows()[2:],1001,panel_confirmed=True))
        r=rows()
        r[-2][2]["frame"]=969
        self.assertFalse(evidence(r,1001,panel_confirmed=True))

    def test_active_protections_and_nonzero_frequency_veto(self):
        for key,value in (("antifreeze","on"),("antifreeze_custom","on"),
                          ("defrost","on"),("dhw_heating","on"),("pdhw","on"),
                          ("pch","on"),("ch_heating","on"),("heater","on"),
                          ("threeway","DHW"),("error",117),("compinfo",[0,10]),
                          ("service_set_pump","on"),("anti_legionella_active","on")):
            with self.subTest(key=key):
                for legacy in (False,True):
                    r=rows(legacy)
                    r[-1][2][key]=value
                    self.assertFalse(evidence(r,1001,panel_confirmed=True))

    def test_real_inactive_snapshot_omits_threeway(self):
        for legacy in (False,True):
            r=rows(legacy)
            for _,kind,d in r:
                if kind=="snapshot":
                    del d["threeway"]
            self.assertFalse(natural(r,1001,confirmed=True))
            self.assertEqual(evidence(r,1001),not legacy)
            self.assertTrue(evidence(r,1001,panel_confirmed=True))
            # Explicit null/unknown/DHW are not equivalent to omitted key.
            for value in (None,"unknown","DHW"):
                altered=copy.deepcopy(r)
                altered[-1][2]["threeway"]=value
                self.assertFalse(evidence(altered,1001,panel_confirmed=True))
            altered=copy.deepcopy(r)
            altered[-1][2]["defrost"]="on"
            self.assertFalse(evidence(altered,1001,panel_confirmed=True))

    def test_unknown_protection_state_is_not_off(self):
        r=rows()
        del r[-1][2]["defrost"]
        self.assertFalse(evidence(r,1001,panel_confirmed=True))

    def test_natural_idle_path_preserved(self):
        r=rows()
        for _,kind,d in r:
            if kind=="maintenance":
                del d["co_off"]
            else:
                d.update(threeway="CH",pch="on")
        self.assertTrue(natural(r,1001))
        self.assertFalse(evidence(r,1001))

    def test_explicit_off_does_not_use_natural_path_with_cached_ch_valve(self):
        r=rows()
        for _,kind,d in r:
            if kind=="snapshot":
                d["threeway"]="CH"
        self.assertFalse(natural(r,1001))
        self.assertTrue(evidence(r,1001))

    def test_panel_requires_exact_positive_off_confirmation(self):
        self.assertTrue(panel(panel_state()))
        for block,key,value in (
            ("adaptive","activation_blocker","Brak pełnego, świeżego odczytu pompy lub GPIO"),
            ("adaptive","pending",True),("adaptive","fault","failure"),
            ("adaptive","auto_resume_pending",True),("adaptive","experiment_resume_pending",True),
            ("adaptive","control","experiment"),("controls","pch","on"),
            ("controls","pdhw","on"),("values","fact",1),("values","fset",1),
            ("values","defrost",True),("values","fact",False)):
            with self.subTest(block=block,key=key):
                d=panel_state()
                d[block][key]=value
                self.assertFalse(panel(d))
        d=panel_state()
        d["frames"]["r241"]["age_s"]=16
        self.assertFalse(panel(d))
        self.assertFalse(panel({}))

    def test_independent_live_panel_samples_reset_after_change(self):
        p=I["LocalPanelIdle"].__new__(I["LocalPanelIdle"])
        p.off_samples=[]
        p.off_invocation=None
        p.read=panel_state
        with patch("time.monotonic",return_value=940) as clock:
            self.assertFalse(p.observe_co_off("a"))
            clock.return_value=970
            self.assertFalse(p.observe_co_off("a"))
            clock.return_value=1000
            self.assertTrue(p.observe_co_off("a"))
            clock.return_value=1002
            self.assertTrue(p.observe_co_off("a"))
            self.assertFalse(p.observe_co_off("b"))
            clock.return_value=1030
            self.assertFalse(p.observe_co_off("b"))
            clock.return_value=1060
            self.assertTrue(p.observe_co_off("b"))
            p.read=lambda: {}
            clock.return_value=1061
            self.assertFalse(p.observe_co_off("b"))
            self.assertEqual(p.off_samples,[])


if __name__=="__main__":
    unittest.main()
