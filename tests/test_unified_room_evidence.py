import unittest
from research.unified_room_evidence import snapshot, windows, SOURCE

def row(end, report, temp="20.0"):
    from datetime import datetime, timezone
    gen=datetime.fromtimestamp(end+50,timezone.utc).isoformat()
    return dict(state=gen,attributes=dict(schema=1,diagnostic_only=True,
        write_authorized=False,intervention_authorized=False,status="raw_only",
        window_end=end,context={"room":dict(entity_id=SOURCE,unit="°C",state=temp,last_reported=report)}))

class Tests(unittest.TestCase):
    def test_twelve_fresh(self):
        self.assertEqual(windows([row(b,b-10) for b in range(300,3601,300)],0,3600)["candidate_windows"],12)
    def test_twelve_reads_of_one_report(self):
        self.assertEqual(windows([row(b,100) for b in range(300,3601,300)],0,3600)["candidate_windows"],1)
    def test_no_report_in_hour(self):
        self.assertEqual(windows([row(b,-10) for b in range(300,3601,300)],0,3600)["candidate_windows"],0)
    def test_late_capture_not_retroactive(self):
        self.assertEqual(windows([row(900,100)],0,3600)["candidate_windows"],0)
    def test_exact_boundary(self):
        self.assertEqual(windows([row(300,300)],0,3600)["windows"][0]["status"],"strict_candidate")
    def test_same_value_new_report(self):
        self.assertEqual(windows([row(300,100),row(600,400)],0,3600)["candidate_windows"],2)
    def test_conflict(self):
        with self.assertRaisesRegex(ValueError,"report_conflict"):
            windows([row(300,100),row(600,100,"20.3")],0,3600)
    def test_generation_conflict(self):
        with self.assertRaisesRegex(ValueError,"generation_conflict"):
            windows([row(300,100),row(300,200)],0,3600)
    def test_future(self):
        with self.assertRaisesRegex(ValueError,"future_report"):
            snapshot(row(300,400))
    def test_wrong_source(self):
        x=row(300,100); x["attributes"]["context"]["room"]["entity_id"]="sensor.other"
        with self.assertRaisesRegex(ValueError,"room_source"):snapshot(x)
    def test_invalid_temperature(self):
        with self.assertRaisesRegex(ValueError,"invalid_temperature"):snapshot(row(300,100,"nan"))
    def test_no_authorization(self):
        x=windows([row(300,100)],0,3600)
        self.assertFalse(x["write_authorized"]);self.assertFalse(x["intervention_authorized"])
if __name__=="__main__":unittest.main()
