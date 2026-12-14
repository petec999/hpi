#!/usr/bin/env python3
"""Offline, exploratory temperature-approach comparison.

No runtime integration, actuator calls, hardware access, or claimed OEM logic.
The two thresholds are post-hoc hypotheses from a small selected-window pilot,
not validated operational thresholds. Compare on future independent full streams.
"""
import json
import math
from pathlib import Path
import sys
import unittest

OUTSIDE_THRESHOLD_K = 6.5
NATIVE_THRESHOLD_K = 5.5
MIN_COVERAGE = 0.95

def finite(x):
    return type(x) in (float, int) and math.isfinite(x)

def features(stats):
    names = ("tdef", "tao", "outside", "hz")
    if not isinstance(stats, dict) or any(
        not isinstance(stats.get(k), dict)
        or not finite(stats[k].get("mean"))
        or not finite(stats[k].get("coverage"))
        or not MIN_COVERAGE <= stats[k]["coverage"] <= 1
        for k in names
    ):
        return {"available": False, "reason": "missing_or_incomplete_window"}
    td, ta, out, hz = (stats[k]["mean"] for k in names)
    if not (-50 <= td <= 100 and -50 <= ta <= 70 and -50 <= out <= 70 and 0 <= hz <= 150):
        return {"available": False, "reason": "out_of_range"}
    delta_out, delta_native, bias = out-td, ta-td, ta-out
    if hz <= 0 or td > 0:
        state = "not_cold_running"
    else:
        state = "temperature_approach_only"
    valid = state == "temperature_approach_only"
    return {
        "available": True, "state": state,
        "diagnostic_only": True, "write_authorized": False,
        "outside_delta_k": round(delta_out, 3),
        "native_delta_k": round(delta_native, 3),
        "tao_bias_k": round(bias, 3),
        "hz_mean": hz, "tdef_mean_c": td,
        "outside_flag": valid and delta_out >= OUTSIDE_THRESHOLD_K,
        "native_flag": valid and delta_native >= NATIVE_THRESHOLD_K,
        "warning": "exploratory threshold, not a calibrated probability or command",
    }

def replay(rows):
    results = []
    counts = {k: {"pre_event_flag":0, "pre_event_no_flag":0,
                  "comparison_flag":0, "comparison_no_flag":0}
              for k in ("outside_flag","native_flag")}
    skipped = 0
    for row in rows:
        f = features(row.get("stats"))
        if not f["available"]:
            skipped += 1
            continue
        if row.get("kind") == "lead_5min":
            label = "pre_event"
        elif row.get("kind") in ("control_20min","stable_control"):
            label = "comparison"
        else:
            skipped += 1
            continue
        for k, counter in counts.items():
            counter[label+("_flag" if f[k] else "_no_flag")] += 1
        results.append({"event":row["event"], "kind":row["kind"],
                        "end_utc":row["end_utc"], **f})
    return {"scope":"selected windows; no population false alarm rate",
            "thresholds_post_hoc":True, "diagnostic_only":True,
            "write_authorized":False, "skipped":skipped, "counts":counts,
            "rows":results}

class Tests(unittest.TestCase):
    def stats(self, td=-5.0, ta=0.0, out=1.5, hz=40):
        return {k:{"mean":v,"coverage":1} for k,v in
                zip(("tdef","tao","outside","hz"),(td,ta,out,hz))}
    def test_bias_and_independent_flag(self):
        r=features(self.stats())
        self.assertEqual(r["tao_bias_k"],-1.5)
        self.assertTrue(r["outside_flag"])
        self.assertFalse(r["native_flag"])
    def test_missing_and_nan(self):
        self.assertFalse(features({})["available"])
        s=self.stats()
        s["tao"]["mean"]=float("nan")
        self.assertFalse(features(s)["available"])
    def test_coverage(self):
        s=self.stats()
        s["outside"]["coverage"]=0.94
        self.assertFalse(features(s)["available"])
    def test_idle_and_warm(self):
        self.assertFalse(features(self.stats(hz=0))["outside_flag"])
        self.assertFalse(features(self.stats(td=2,out=10))["outside_flag"])
    def test_pilot_replay(self):
        data=json.loads(Path(__file__).with_name("defrost_delta_pilot_2026-12-14.json").read_text())
        r=replay(data["rows"])
        self.assertEqual(r["skipped"],0)
        expected={"pre_event_flag":5,"pre_event_no_flag":0,
                  "comparison_flag":1,"comparison_no_flag":7}
        self.assertEqual(r["counts"]["outside_flag"],expected)
        self.assertEqual(r["counts"]["native_flag"],expected)

if __name__=="__main__":
    if sys.argv[1:]==["--self-test"]:
        unittest.main(argv=[sys.argv[0]], verbosity=2)
    elif not sys.argv[1:]:
        data=json.loads(Path(__file__).with_name("defrost_delta_pilot_2026-12-14.json").read_text())
        print(json.dumps(replay(data["rows"]),indent=2))
    else:
        raise SystemExit("use --self-test or no arguments")
