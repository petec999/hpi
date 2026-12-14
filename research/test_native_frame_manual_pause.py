"""Offline test of manual external CO pause, no HTTP writes or hardware."""
import contextlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import install_native_frame_watch_manual_pause as m

class Tests(unittest.TestCase):
    def simulate(self, apply=True, fail=False, bad_idle=False, no_restore=False):
        with tempfile.TemporaryDirectory() as d:
            raw,candidate=b"old",b"new"
            state={"main":raw,"co":"on","calls":[],"plan":{"state":"staged"}}
            class Blocked(Exception):
                pass
            def install(old,new,st):
                state["calls"].append("install")
                assert state["co"]=="off"
                base.require_idle()
                if fail:
                    raise RuntimeError("fake install failure")
                state["main"]=new
            base=SimpleNamespace(LOCK=str(Path(d)/"lock"),Blocked=Blocked,
                read_main=lambda:(state["main"],object()),require_idle=lambda:None,install=install)
            class Panel:
                def read(self):
                    return {"controls":{"pch":state["co"]}}
                # Deliberately no set_co/get/restore methods.
            def idle(*args):
                if bad_idle:
                    raise Blocked("fake blocked")
                if state["co"]=="on":
                    state["calls"].append("operator_off")
                    state["co"]="off"
                return "inv"
            def wait_on(*args):
                state["calls"].append("operator_restore")
                if no_restore:
                    return False
                state["co"]="on"
                return True
            pause=SimpleNamespace(Panel=Panel,can_pause=lambda *a:None,fresh_panel=lambda s:True)
            ext=SimpleNamespace(require_external_off=idle)
            v2=SimpleNamespace(localdir=lambda:None,lock=lambda *a:contextlib.nullcontext(),
                plan_status=lambda:dict(state["plan"]),verify_plan=lambda *a:(raw,candidate),
                validate_candidate=lambda *a:None,base=lambda:base,
                store=lambda p:state.update(plan=dict(p)))
            with patch.object(m,"OLD_MAIN",m.sha(raw)),patch.object(m,"NEW_MAIN",m.sha(candidate)),patch.object(m,"wait_co_on",wait_on):
                if fail or bad_idle or no_restore:
                    with patch.object(m.time,"monotonic",side_effect=[0,901]):
                        with self.assertRaises(RuntimeError):
                            m.run(v2,pause,ext,apply)
                else:
                    m.run(v2,pause,ext,apply)
            return state
    def test_preflight_has_no_side_effects(self):
        r=self.simulate(False)
        self.assertEqual(r["calls"],[])
        self.assertEqual(r["plan"]["state"],"staged")
    def test_success(self):
        r=self.simulate()
        self.assertEqual(r["calls"],["operator_off","install","operator_restore"])
        self.assertEqual(r["plan"]["state"],"applied")
        self.assertTrue(r["plan"]["co_restore_confirmed"])
    def test_failure_restore(self):
        r=self.simulate(fail=True)
        self.assertEqual(r["calls"],["operator_off","install","operator_restore"])
        self.assertEqual(r["co"],"on")
        self.assertEqual(r["plan"]["state"],"failed")
    def test_no_idle_no_install(self):
        r=self.simulate(bad_idle=True)
        self.assertEqual(r["calls"],["operator_restore"])
        self.assertEqual(r["plan"]["state"],"failed")
    def test_restore_unconfirmed_does_not_replay_install(self):
        r=self.simulate(no_restore=True)
        self.assertEqual(r["plan"]["state"],"applied")
        self.assertFalse(r["plan"]["co_restore_confirmed"])
        self.assertEqual(r["main"],b"new")
    def test_on_readback(self):
        pause=SimpleNamespace(fresh_panel=lambda s:True)
        panel=SimpleNamespace(read=lambda:{"controls":{"pch":"on"}})
        self.assertTrue(m.wait_co_on(pause,panel,1))

if __name__=="__main__":
    unittest.main(verbosity=2)
