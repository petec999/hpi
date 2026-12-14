"""Offline tests: synthetic timing plus three observed native word patterns."""
import importlib.util
import json
from pathlib import Path
import tempfile
import time
import unittest

P = Path(__file__).with_name("native_frame_watch.py")
spec = importlib.util.spec_from_file_location("native_frame_watch", P)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def frame(f=65, defrost=False, flimit=False, high=0, eev=82, hours=3):
    return {"R101": (0xdd05, 0x3e1e, 0, 0xdd01, 0xdd64, 0x641e),
            "R141": (0x2400 if defrost else 0x0400, 0, 0x50, 0x1a3e,
                     0xe000, 0xd411, 0x2b52, 0x1153, 0xb300,
                     hours<<8, hours<<8 | 8, 0x600, 0, 0x1dc,
                     0x16 if flimit else 6, 0xc61c if defrost else 0xc60c),
            "R201": (2,),
            "R241": (0xe00 if defrost else 0x600, 0x2900, f,
                     (f<<8) | 30, high, (eev<<8) | 119, 0x5211,
                     0x9067, 0x2b17, 0xf038, 0x94f2, 0x1aa2,
                     0xfffc, 0xa90e, 0xd4fa, 0x164c, 0, 0,
                     0x0806, 0x756e, 0x6fff, 0x0f00)}


def row(i, banks=None, mono=None, stamp=None, valid=True, context=None):
    mono = float(i) if mono is None else mono
    return {"seq": i, "mono": mono, "wall": 100000+mono, "valid": valid,
            "banks": frame() if banks is None else banks,
            "stamps": {k: mono if stamp is None else stamp for k in m.BANKS},
            "context": context or {}}


class DecodeTests(unittest.TestCase):
    def test_eev_and_status(self):
        for high, low, full in [(0,82,82),(1,214,470),(0,120,120)]:
            v = m.decode(frame(high=high, eev=low, defrost=bool(high)))
            self.assertEqual(v["eev_legacy"], low)
            self.assertEqual(v["eev_word_candidate"], full)
            self.assertEqual(v["defrost"], bool(high))

    def test_packed_candidates(self):
        v = m.decode(frame(f=45, flimit=True, hours=4))
        self.assertEqual(v["freq_a_r243_low"], 45)
        self.assertEqual(v["freq_b_r244_high"], 45)
        self.assertEqual(v["a57_hours_candidate"], 4)
        self.assertEqual(v["a58_hours_candidate"], 4)
        self.assertEqual(v["a51_raw_candidate"], 0)
        self.assertEqual(v["a52_c_candidate"], -30)
        self.assertEqual(v["toil_c_candidate"], -30)
        self.assertEqual(v["outdoor_archive_candidate"], [117,110,111])
        self.assertTrue(v["flimit_native_candidate"])


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.out = []
        self.c = m.Core(self.out.append, pre_s=5, post_s=4)

    def test_prebuffer_heartbeat_and_no_duplicates(self):
        for i in range(1,8):
            self.c.feed(row(i))
        self.c.feed(row(8, frame(f=30)))
        self.c.feed(row(9, frame(f=30,defrost=True,high=1,eev=214)))
        for i in range(10,15):
            self.c.feed(row(i,frame(f=30,defrost=True,high=1,eev=214)))
        f = [x for x in self.out if x["kind"] in ("frame","backfill")]
        seqs = [x["seq"] for x in f]
        self.assertEqual(len(seqs),len(set(seqs)))
        self.assertTrue(set(range(3,14)).issubset(seqs))
        self.assertTrue(any("predefrost_35" in x["events"] for x in f))
        self.assertTrue(any("defrost" in x["events"] for x in f))
        self.assertTrue(any(x["kind"]=="window_end" for x in self.out))

    def test_backfill_before_heartbeat(self):
        self.c = m.Core(self.out.append, pre_s=300, post_s=4)
        for i in range(1,36):
            self.c.feed(row(i))
        self.c.feed(row(36,frame(f=30)))
        f = [x for x in self.out if x["kind"] in ("frame","backfill")]
        self.assertEqual(sorted(x["seq"] for x in f),list(range(1,37)))
        self.assertTrue(any(x["kind"]=="backfill" for x in f))

    def test_no_false_initial_or_gap_edges(self):
        self.c.feed(row(1,frame(defrost=True)))
        self.assertEqual(self.c.events,0)
        self.c.feed(row(3,frame(defrost=False)))
        self.assertEqual(self.c.events,0)
        self.assertEqual(self.c.gaps,1)
        self.c.feed(row(4,valid=False))
        self.c.feed(row(5,frame(defrost=True)))
        self.assertEqual(self.c.events,0)

    def test_duplicate_and_timestamp_conflict(self):
        self.c.feed(row(1))
        self.c.feed(row(2,stamp=1))
        self.assertEqual(self.c.duplicates,1)
        self.c.feed(row(3,frame(defrost=True),stamp=1))
        self.assertEqual(self.c.invalid,1)
        self.assertEqual(self.c.events,0)
        self.assertTrue(any(x.get("reason")=="bank_content_changed_without_timestamp"
                            for x in self.out))

    def test_flimit_in_both_directions(self):
        self.c.feed(row(1,frame(flimit=False)))
        self.c.feed(row(2,frame(flimit=True)))
        self.c.feed(row(3,frame(flimit=False)))
        self.assertEqual(self.c.events,2)

    def test_normal_32_to_30_not_predictor(self):
        self.c.feed(row(1,frame(f=32)))
        self.c.feed(row(2,frame(f=30)))
        self.assertEqual(self.out[-1]["events"], ["ordinary_30hz_control"])

    def test_34_rule_is_separate(self):
        self.c.feed(row(1,frame(f=34)))
        self.c.feed(row(2,frame(f=30)))
        events=self.out[-1]["events"]
        self.assertIn("predefrost_34_exploratory", events)
        self.assertNotIn("predefrost_35", events)

    def test_ring_bound(self):
        self.c = m.Core(lambda x: None)
        for i in range(1,2000):
            self.c.feed(row(i,mono=float(i)))
        self.assertLessEqual(len(self.c.ring),m.RING_MAX)
        self.assertLessEqual(len(self.c.persisted_recent),m.RING_MAX)


class WorkerTests(unittest.TestCase):
    def test_worker_writes_and_stops(self):
        with tempfile.TemporaryDirectory() as d:
            w = m.FrameWatch(Path(d)/"capture")
            self.assertEqual(w.state,"new")
            w.start()
            self.assertTrue(w.ready.wait(3))
            self.assertEqual(w.state,"running")
            now=time.monotonic()
            self.assertTrue(w.offer(frame(),{k:now for k in m.BANKS},mono=now))
            self.assertTrue(w.offer(frame(defrost=True,high=1,eev=214),
                                    {k:now+1 for k in m.BANKS},mono=now+1))
            self.assertEqual(w.close(), "complete")
            files=list((Path(d)/"capture").glob("capture-*.jsonl"))
            self.assertEqual(len(files),1)
            rec=[json.loads(s) for s in files[0].read_text().splitlines()]
            self.assertEqual(rec[0]["kind"],"header")
            self.assertTrue(any(x.get("decoded",{}).get("eev_word_candidate")==470 for x in rec))
            self.assertEqual(rec[-1]["kind"],"end")
            self.assertTrue(rec[-1]["window_incomplete"])

    def test_lock(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"capture"
            j=m.Journal(p,"one")
            try:
                with self.assertRaises(OSError):
                    m.Journal(p,"two")
            finally:
                j.close()

    def test_trial_claim_once(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"capture"
            j=m.Journal(p,"one","test")
            j.close()
            with self.assertRaises(FileExistsError):
                m.Journal(p,"two","test")
            self.assertEqual(len(list(p.glob("capture-*.jsonl"))),1)

    def test_quota(self):
        with tempfile.TemporaryDirectory() as d:
            j=m.Journal(Path(d)/"capture","one")
            j.budget=10
            try:
                with self.assertRaises(OSError):
                    j.add({"payload":"x"*20})
            finally:
                j.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
