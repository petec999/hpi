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


if __name__ == "__main__":
    unittest.main()
