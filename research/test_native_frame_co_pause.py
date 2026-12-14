"""Offline local-installer orchestration tests; no panel/service/network access."""
import contextlib
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import install_native_frame_watch_co_pause as m

class Tests(unittest.TestCase):
    def simulate(self, apply=True, fail=False, bad_idle=False):
        with tempfile.TemporaryDirectory() as d:
            raw, candidate = b"old", b"new"
            state = {"main": raw, "co": "on", "calls": [], "plan": {"state":"staged"}}
            class Blocked(Exception):
                pass
            def install(old, new, st):
                state["calls"].append("install")
                base.require_idle()
                if fail:
                    raise RuntimeError("fake install failure")
                state["main"] = new
            base = SimpleNamespace(LOCK=str(Path(d)/"lock"), Blocked=Blocked,
                                   read_main=lambda:(state["main"],object()),
                                   require_idle=lambda:None, install=install)
            class Panel:
                def get(self,*args):
                    return ('<meta name="wv-csrf" content="'+'a'*64+'">').encode()
                def set_co(self,value,expected):
                    assert state["co"] == expected
                    state["calls"].append(value)
                    state["co"]=value
            def restore(panel):
                state["calls"].append("restore")
                state["co"]="on"
            def idle(*args):
                assert state["co"]=="off"
                if bad_idle:
                    raise Blocked("fake blocked")
                return "inv"
            pause=SimpleNamespace(Panel=Panel, can_pause=lambda *a:None, restore=restore,re=re)
            external=SimpleNamespace(require_external_off=idle)
            v2=SimpleNamespace(localdir=lambda:None, lock=lambda *a:contextlib.nullcontext(),
                               plan_status=lambda:dict(state["plan"]),
                               verify_plan=lambda *a:(raw,candidate),
                               validate_candidate=lambda *a:None,base=lambda:base,
                               store=lambda p:state.update(plan=dict(p)))
            with patch.object(m,"OLD_MAIN",m.sha(raw)),patch.object(m,"NEW_MAIN",m.sha(candidate)):
                if fail or bad_idle:
                    with patch.object(m.time,"monotonic",side_effect=[0,241]):
                        with self.assertRaises(RuntimeError):
                            m.run(v2,pause,external,apply)
                else:
                    m.run(v2,pause,external,apply)
            return state
    def test_preflight_has_no_side_effects(self):
        r=self.simulate(False)
        self.assertEqual(r["calls"],[])
        self.assertEqual(r["plan"]["state"],"staged")
    def test_success_restores_co(self):
        r=self.simulate()
        self.assertEqual(r["calls"],["off","install","restore"])
        self.assertEqual(r["co"],"on")
        self.assertEqual(r["plan"]["state"],"applied")
    def test_install_failure_restores_co(self):
        r=self.simulate(fail=True)
        self.assertEqual(r["calls"],["off","install","restore"])
        self.assertEqual(r["co"],"on")
        self.assertEqual(r["plan"]["state"],"failed")
    def test_no_idle_no_install(self):
        r=self.simulate(bad_idle=True)
        self.assertEqual(r["calls"],["off","restore"])
        self.assertEqual(r["plan"]["state"],"failed")
        self.assertEqual(r["co"],"on")

if __name__=="__main__":
    unittest.main(verbosity=2)
