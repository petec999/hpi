import unittest
from adaptive.comfort_curve_shadow import evaluate, REQUIRED


def windows():
    rows = []
    for i in range(12):
        rows.append(dict(at=300*(i+1), room=19.1, room_max=19.4,
                         two=33.4, twi=30.4, native=31., outdoor=1.4,
                         owner="auto", band="example",
                         **{key: True for key in REQUIRED}))
    return rows


class ComfortShadowTests(unittest.TestCase):
    def assert_hold(self, rows, reason, now=3600, upper=40):
        result = evaluate(rows, now, upper)
        self.assertEqual(result["status"], "hold")
        self.assertEqual(result["reason"], reason)
        self.assertIsNone(result["candidate_curve_c"])
        self.assertIs(result["write_authorized"], False)

    def test_persistent_deficit(self):
        result = evaluate(windows(), 3600, 40)
        self.assertEqual(result["status"], "review_only")
        self.assertEqual(result["candidate_curve_c"], 32.)
        self.assertIs(result["write_authorized"], False)
        self.assertIs(result["weather_compensation_calibrated"], False)

    def test_missing_and_false_flags(self):
        for flag in REQUIRED:
            for value in (None, False, 1):
                rows = windows()
                rows[3][flag] = value
                self.assert_hold(rows, "unconfirmed_" + flag)

    def test_gaps_and_stale(self):
        rows = windows()
        rows[5]["at"] += 5
        self.assert_hold(rows, "gap_or_stale_window")
        self.assert_hold(windows(), "gap_or_stale_window", now=4201)

    def test_recovering_room(self):
        rows = windows()
        rows[0]["room"] = 18.9
        rows[-1]["room"] = 19.4
        self.assert_hold(rows, "room_already_recovering")

    def test_comfort_not_persistent(self):
        rows = windows()
        rows[4]["room_max"] = 19.7
        self.assert_hold(rows, "comfort_deficit_not_persistent")

    def test_water_not_met(self):
        rows = windows()
        rows[-1]["two"] = 30.
        self.assert_hold(rows, "water_target_not_sustained")

    def test_context_change(self):
        rows = windows()
        rows[4]["band"] = "other"
        self.assert_hold(rows, "changing_curve_context")

    def test_limit(self):
        self.assert_hold(windows(), "curve_bound", upper=31.5)

    def test_bad_values_and_incomplete(self):
        rows = windows()
        rows[4]["room"] = float("nan")
        self.assert_hold(rows, "missing_or_invalid_measurement")
        self.assert_hold(windows()[:-1], "insufficient_history")

    def test_wrong_owner(self):
        rows = windows()
        rows[0]["owner"] = "manual"
        self.assert_hold(rows, "wrong_owner")



class EventSensitivityTests(unittest.TestCase):
    def event_rows(self):
        rows = windows()
        for r in rows:
            r.update(room_confirmed=False, room_event_driven=True,
                     room_available=True, room_source_continuous=True,
                     room_report_basis="recorder_state_change",
                     room_report_at=0, room_report_value=19.1)
        return rows

    def test_provisional_is_not_strict_and_input_is_unchanged(self):
        from adaptive.comfort_curve_shadow import evaluate_event_sensitivity
        rows = self.event_rows()
        result = evaluate_event_sensitivity(rows, 3600, 40)
        self.assertEqual(result["strict"]["status"], "hold")
        for v in result["event_variants"]:
            self.assertEqual(v["status"], "provisional_review")
            self.assertEqual(v["hypothetical_curve_c"], 32.)
            self.assertIsNone(v["candidate_curve_c"])
            self.assertIs(v["write_authorized"], False)
        self.assertTrue(all(r["room_confirmed"] is False for r in rows))

    def test_provisional_respects_other_safety_flags(self):
        from adaptive.comfort_curve_shadow import evaluate_event_sensitivity
        for flag in REQUIRED:
            if flag == "room_confirmed":
                continue
            rows = self.event_rows()
            rows[5][flag] = False
            result = evaluate_event_sensitivity(rows, 3600, 40)
            self.assertTrue(all(v["status"] == "hold" for v in result["event_variants"]))

    def test_unavailable_unknown_source_or_sibling_report(self):
        from adaptive.comfort_curve_shadow import evaluate_event_sensitivity
        for key, value in (("room_available", False),
                           ("room_source_continuous", None),
                           ("room_event_driven", False),
                           ("room_report_basis", "sibling_report")):
            rows = self.event_rows()
            rows[4][key] = value
            result = evaluate_event_sensitivity(rows, 3600, 40)
            self.assertTrue(all(v["status"] == "hold" for v in result["event_variants"]))

    def test_report_age_sensitivity(self):
        from adaptive.comfort_curve_shadow import evaluate_event_sensitivity
        rows = self.event_rows()
        for r in rows:
            r["room_report_at"] = -5000
        variants = evaluate_event_sensitivity(rows, 3600, 40)["event_variants"]
        self.assertEqual(variants[0]["status"], "hold")
        self.assertEqual(variants[1]["status"], "provisional_review")

    def test_future_or_inconsistent_report(self):
        from adaptive.comfort_curve_shadow import evaluate_event_sensitivity
        for key, value in (("room_report_at", 100000), ("room_report_value", 20.3)):
            rows = self.event_rows()
            rows[4][key] = value
            result = evaluate_event_sensitivity(rows, 3600, 40)
            self.assertTrue(all(v["status"] == "hold" for v in result["event_variants"]))

    def test_strict_still_works(self):
        from adaptive.comfort_curve_shadow import evaluate_event_sensitivity
        result = evaluate_event_sensitivity(windows(), 3600, 40)
        self.assertEqual(result["strict"]["status"], "review_only")
        self.assertTrue(all(v["status"] == "strict_review" for v in result["event_variants"]))


if __name__ == "__main__":
    unittest.main()
