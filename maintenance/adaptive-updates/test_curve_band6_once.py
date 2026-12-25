"""Offline tests of the exact runtime methods, with synthetic telemetry and INI.

Run with Python 3 in this directory. No access to a service, bus or real config.
A service rollback restores code only. Undo a completed curve edit in the
normal curve editor by restoring the single [6,8) point. Keep the claim file.
"""
import ast
import bisect
import configparser
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch


def offline_runtime():
    source = Path(__file__).with_name("_hpi_adaptive_runtime.py")
    tree = ast.parse(source.read_bytes())
    # No hardware imports and no controller startup. Keep production method
    # bodies including idle validation and the atomic configuration writer.
    names = {"flag", "raw", "number", "fresh_room_sensor", "prepare_idle",
             "idle_snapshot_valid", "activation_reason", "validate_curve",
             "curve_settings", "save_curve"}
    keep = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "_AC03_BOUNDS":
            keep.append(node)
        if isinstance(node, ast.FunctionDef) and node.name in ("_ac03_num", "_ac03_points", "_ac03_raw_band"):
            keep.append(node)
        if isinstance(node, ast.ClassDef) and node.name in ("SelectionBlocked", "InactiveCircuit"):
            keep.append(node)
        if isinstance(node, ast.ClassDef) and node.name == "Runtime":
            node.body = [n for n in node.body if
                         isinstance(n, ast.FunctionDef) and (n.name in names or n.name.startswith("_band6_"))
                         or isinstance(n, ast.Assign) and
                         (getattr(n.targets[0], "id", "").startswith("_BAND6_") or
                          getattr(n.targets[0], "id", "") == "MAX_AGE")]
            keep.append(node)
    tree.body = keep
    env = dict(globals(), _ac03_math=math, _ac03_bisect=bisect)
    exec(compile(tree, str(source), "exec"), env)
    return env


ENV = offline_runtime()
Runtime = ENV["Runtime"]
EVENTS = [[100.5, 110.0, 120.5], [130.25, 140.75, 150.25]]
TEST_SITE = hashlib.sha256(json.dumps(EVENTS, separators=(",", ":")).encode("ascii")).hexdigest()
OLD = "45,43,41,40,38,36,35,34,32,31, 29 ,26,25,23"
NEW = OLD.replace(" 29 ", " 28.0 ")
CONFIG = ("; keep 29 and whitespace\r\n[SETTINGS]\r\nheatingcurve = manual\r\n"
          "heatingcurve_last=static\r\nhcSlope=1\r\nhcPShift=0\r\nhcAmp=1\r\n"
          "hcMan  = " + OLD + "\r\n[OTHER]\r\nunchanged=29\r\n").encode()


class CurveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = self.root / "example.ini"
        self.cfg.write_bytes(CONFIG)
        self.cfg.chmod(0o640)
        self.marker = self.root / Runtime._BAND6_MARK
        self.clock = Runtime._BAND6_START + 500
        ENV["time"] = NS(time=lambda: self.clock, monotonic=lambda: 400)
        self.boot()

    def boot(self):
        r = self.r = Runtime()
        r.lock, r.serial_lock, r.frames_lock = threading.RLock(), threading.RLock(), threading.Lock()
        r.resume_path = self.root / "owner"
        r._band6_after, r._band6_finished = 210, False
        r._BAND6_SITE = TEST_SITE
        self.rows = [dict(state="done", result="base_confirmed", started=a, confirmed=b, return_ack=c)
                     for a, b, c in EVENTS]
        r._ch_minus_lease = NS(report=lambda: self.rows[0])
        r._ch_lease = NS(plus_report=lambda: self.rows[1])
        r.resume_error = r.pending = r.fault = r.idle_frame = None
        r.resume_requested, r.control, r.ready_log_count = False, "auto", 3
        r.frames = {"R101": (399, [5]), "R241": (365, [])}
        r.learning, r.reg, r.energy = Mock(), Mock(), Mock()
        r.reg.cfg = NS(down_confirm=1, surplus_band=1)
        r.capacity_learning = NS(startup_choice=lambda *_: (("quiet", True), "default"))
        r.thresholds = NS(model=lambda s: dict(start_margin=None, stop_target=36))
        self.s = NS(error=0, dhw=False, override=False, defrost=False, hz=0, requested_hz=0,
                    fresh=True, target=29, supply_temp=31, return_temp=30, relay=True, mode="quiet")
        r.snapshot = lambda: (self.s, "normal", self.s.target, 399)
        r.heater_view = lambda: {"state": False}
        r.g = dict(logging=Mock(), newframe=False, loadconfig=self.reload,
                   statusdict={"pch": {"value": "on"}, "pdhw": {"value": "off"}})
        self.outside(6.5)
        self.reload()
        save = r.save_curve
        r.save_curve = Mock(side_effect=lambda *a, **k: save(*a, path=self.cfg, **k))

    def outside(self, t):
        g = self.r.g
        g["_temp_primary"] = {"outtemp": dict(value=t, ts=self.clock)}
        g["statusdict"].update(outtemp={"value": t}, outtemp_status={"value": "ok"})

    def reload(self):
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(self.cfg.read_text())
        self.r.g.update(config=parser, heatingcurve=parser["SETTINGS"]["heatingcurve"],
                        hcman=parser["SETTINGS"]["hcman"].split(","))

    def idle(self, first=365, second=399):
        for stamp in (first, second):
            self.r.frames["R241"] = (stamp, [])
            with self.r.lock:
                self.r.prepare_idle(self.s, "normal", self.s.target)

    def untouched(self):
        self.assertEqual(self.cfg.read_bytes(), CONFIG)
        self.r.save_curve.assert_not_called()
        self.r.energy.note_curve.assert_not_called()

    def test_exact_delta(self):
        before = self.r.curve_settings()
        self.idle()
        self.assertEqual(self.cfg.read_bytes(), CONFIG.replace(OLD.encode(), NEW.encode()))
        after = self.r.curve_settings()
        before["points"][10] = 28
        self.assertEqual(after, before)
        self.assertEqual(self.cfg.stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.marker.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.r.control, self.s.mode, self.s.relay), ("auto", "quiet", True))
        self.r.energy.note_curve.assert_called_once_with(after, self.clock)
        self.r.g["logging"].exception.assert_not_called()

    def test_band_edges(self):
        self.idle()
        for t, target in [(5.999, 31), (6.0, 28), (7.999, 28), (8.0, 26)]:
            self.assertEqual(self.r.curve_settings()["points"][ENV["_ac03_raw_band"](t)], target)

    def test_other_active_band_keeps_target(self):
        self.outside(8)
        self.s.target = 26
        self.idle()
        self.assertEqual(self.r.curve_settings()["points"][10:12], [28, 26])
        self.assertEqual(self.s.target, 26)

    def test_no_replay_after_operator_restores_29_and_restarts(self):
        self.idle()
        self.assertTrue(self.marker.exists())
        self.cfg.write_bytes(CONFIG)
        self.boot()
        self.idle()
        self.untouched()

    def test_previous_claim_symlink(self):
        self.marker.symlink_to(self.root / "absent")
        self.idle()
        self.untouched()
        self.assertFalse((self.root / "absent").exists())

    def test_no_replay_if_already_edited(self):
        self.cfg.write_bytes(CONFIG.replace(b" 29 ", b" 27 "))
        self.reload()
        self.s.target = 27
        self.idle()
        self.assertTrue(self.marker.exists())
        self.cfg.write_bytes(CONFIG)
        self.boot()
        self.idle()
        self.untouched()

    def test_other_site_locked_out(self):
        del self.r._BAND6_SITE
        self.idle()
        self.untouched()
        self.assertFalse(self.marker.exists())

    def test_expired(self):
        self.clock = Runtime._BAND6_END
        self.outside(6.5)
        self.idle()
        self.untouched()

    def test_unsettled_lease(self):
        self.rows[1]["result"] = None
        self.idle()
        self.untouched()

    def test_still_starting(self):
        self.r._band6_after = 401
        self.idle()
        self.untouched()

    def test_duplicate_frame(self):
        self.idle(399, 399)
        self.untouched()

    def test_stale_frame(self):
        self.r.frames["R101"] = (300, [5])
        self.idle()
        self.untouched()

    def test_recheck_before_save(self):
        changed = NS(**vars(self.s))
        changed.requested_hz = 20
        self.r.snapshot = lambda: (changed, "normal", 29, 399)
        self.idle()
        self.untouched()

    def test_demand_during_claim(self):
        changed = NS(**vars(self.s))
        changed.requested_hz = 20
        self.r.snapshot = Mock(side_effect=[(self.s, "normal", 29, 396), (changed, "normal", 29, 399)])
        self.idle()
        self.assertTrue(self.marker.exists())
        self.untouched()
        self.boot()
        self.idle()
        self.untouched()

    def test_already_28(self):
        disk = CONFIG.replace(OLD.encode(), NEW.encode())
        self.cfg.write_bytes(disk)
        self.reload()
        self.s.target = 28
        self.idle()
        self.assertEqual(self.cfg.read_bytes(), disk)
        self.r.save_curve.assert_not_called()
        self.assertTrue(self.marker.exists())

    def test_reload_from_live_keys(self):
        def sync_globals():
            live = self.r.g["config"]["SETTINGS"]
            self.r.g.update(hcman=live["hcman"].split(","), heatingcurve=live["heatingcurve"])
        self.r.g["loadconfig"] = sync_globals
        self.idle()
        self.assertEqual(self.r.g["hcman"], NEW.split(","))
        self.assertEqual(self.r.g["config"]["SETTINGS"]["heatingcurve_last"], "static")

    def test_wait_for_outdoor(self):
        self.outside(6)
        self.clock += 181
        self.idle()
        self.untouched()
        self.assertFalse(self.marker.exists())

    def test_memory_conflict(self):
        self.r.g["hcman"][0] = "47"
        self.idle()
        self.untouched()

    def test_disk_drift(self):
        disk = CONFIG.replace(b"45,43", b"46,43")
        self.cfg.write_bytes(disk)
        self.idle()
        self.assertEqual(self.cfg.read_bytes(), disk)
        self.r.energy.note_curve.assert_not_called()

    def test_non_manual(self):
        self.r.g["config"]["SETTINGS"]["heatingcurve"] = "auto"
        self.idle()
        self.untouched()

    def test_neighbour_conflict(self):
        self.cfg.write_bytes(CONFIG.replace(b",26,", b",29,"))
        self.reload()
        self.idle()
        self.r.save_curve.assert_not_called()

    def test_pending_serial(self):
        self.r.g["newframe"] = True
        self.idle()
        self.untouched()

    def test_heater(self):
        self.r.heater_view = lambda: dict(state=True)
        self.idle()
        self.untouched()

    def test_dhw_enabled(self):
        self.r.g["statusdict"]["pdhw"]["value"] = "on"
        self.idle()
        self.untouched()

    def test_cannot_persist_claim(self):
        with patch.object(os, "fsync", side_effect=OSError("test")):
            self.idle()
        self.untouched()

    def test_rollback_on_stale_memory(self):
        def stale():
            if self.cfg.read_bytes() == CONFIG:
                self.reload()
        self.r.g["loadconfig"] = stale
        self.idle()
        self.assertEqual(self.cfg.read_bytes(), CONFIG)
        self.assertEqual(self.r.curve_settings()["points"][10], 29)
        self.r.g["logging"].exception.assert_called_once()
        self.r.energy.note_curve.assert_not_called()
        self.boot()
        self.idle()
        self.untouched()

    def test_reject_other_changes(self):
        before = self.r.curve_settings()
        value = dict(before, points=before["points"][:])
        value["points"][10] = 28
        value["points"][11] = 25
        with self.assertRaises(ENV["SelectionBlocked"]):
            self.r.save_curve(value, before, band6_once=True)
        self.assertEqual(self.cfg.read_bytes(), CONFIG)

    def test_normal_editor_is_unchanged(self):
        before = self.r.curve_settings()
        value = dict(before, shift=1.5)
        self.r.save_curve(value, before)
        self.assertEqual(self.r.curve_settings(), value)
        self.assertFalse(self.marker.exists())


def blocked(obj, field, value):
    def test(self):
        setattr(getattr(self, obj), field, value)
        self.idle()
        self.untouched()
    return test


for obj, cases in (
        ("r", dict(control="shadow", pending={}, fault="fault", resume_requested=True,
                   resume_error="error", ready_log_count=2)),
        ("s", dict(hz=20, requested_hz=20, fresh=False, override=True, defrost=True,
                   dhw=True, error=1, target=30))):
    for name, val in cases.items():
        setattr(CurveTest, "test_block_" + name, blocked(obj, name, val))

if __name__ == "__main__":
    unittest.main()
