"""Opt-in passive research recorder. No serial, network, GPIO or controller I/O.

Call offer() from a SINGLE producer after copying existing cached native banks.
The producer never performs disk I/O or waits for the worker. All field
interpretations marked candidate remain hypotheses; raw words are authoritative.
"""
from collections import deque
import fcntl
import json
import math
import os
from pathlib import Path
import queue
import stat
import threading
import time
import uuid

BANKS = {"R101": 6, "R141": 16, "R201": 1, "R241": 22}
CONTEXT = frozenset(("flimit_gpio", "heat_demand", "cool_demand", "preset",
                     "outside_c", "inside_c", "meter_w", "meter_age_s",
                     "target_c", "owner", "heater_connected"))
PRE_S, POST_S = 300, 1200
MIN_PERIOD_S, MAX_AGE_S, MAX_SKEW_S = 1.0, 5.0, 3.0
QUEUE_MAX, RING_MAX = 64, 302
HEARTBEAT_S, FLUSH_S, BATCH_MAX = 30, 60, 256
SESSION_BYTES, TOTAL_BYTES, MAX_FILES = 16*1024*1024, 64*1024*1024, 8


def finite(x):
    try:
        return type(x) in (int, float) and math.isfinite(x)
    except OverflowError:
        return False


def signed12(x):
    return (x - 4096 if x & 0x800 else x) / 10


def decode(b):
    a, h, m, o = (b[k] for k in BANKS)
    return {
        "defrost": bool(h[0] & 0x2000),
        "heater_reported": bool(h[3] & 0x0100),
        "pump_reported": bool(h[3] & 0x0200),
        "water_valve_bits": h[0] & 0x0600,
        "r101_mode_bits": a[0] & 0x0087,
        "preset_raw": m[0],
        "freq_a_r243_low": o[2] & 255,
        "freq_b_r244_high": o[3] >> 8,
        "fan1_raw": o[3] & 255,
        "fan2_raw": o[4] >> 8,
        "eev_high_candidate": o[4] & 255,
        "eev_legacy": o[5] >> 8,
        "eev_word_candidate": ((o[4] & 255) << 8) | (o[5] >> 8),
        "a57_hours_candidate": ((h[8] & 255) << 8) | (h[9] >> 8),
        "a58_hours_candidate": ((h[9] & 255) << 8) | (h[10] >> 8),
        "r144_high": h[3] >> 8, "a50_raw_candidate": h[3] & 255,
        "a51_raw_candidate": ((h[4] >> 8 & 15) << 8) | (h[4] & 255),
        "a52_c_candidate": signed12(((h[4] >> 12) << 8) | (h[5] >> 8)),
        "r155": h[14], "r156": h[15], "r241": o[0],
        "r242": o[1], "r243_high": o[2] >> 8,
        "active_error_raw": h[0] & 255, "outdoor_error_raw": o[0] & 255,
        "outdoor_archive_candidate": [o[19] >> 8, o[19] & 255, o[20] >> 8],
        "twi_c": (((h[5] & 15) << 8) | (h[6] >> 8)) / 10,
        "two_c": (((h[5] >> 4 & 15) << 8) | (h[6] & 255)) / 10,
        "tao_c": signed12(o[12] & 4095),
        "tdef_c": signed12(((o[12] >> 12) << 8) | (o[13] >> 8)),
        "toil_c_candidate": signed12(((o[13] & 15) << 8) | (o[14] >> 8)),
        "compressor_current_a": (o[15] >> 8) * 0.2,
        "compressor_voltage_v": (o[15] & 255) * 4,
        "pd_target_gauge_bar_candidate": (o[5] & 255) * 0.2,
        "ps_target_gauge_bar_candidate": (o[8] >> 8) * 0.2,
        "flimit_native_candidate": bool(h[14] & 0x10),
        "pd_gauge_bar_candidate": (o[6] >> 8) * 0.2,
        "ps_gauge_bar_candidate": (o[8] & 255) * 0.2,
    }


def triggers(old, new):
    a, b = old["decoded"], new["decoded"]
    out = []
    for k in ("defrost", "heater_reported", "pump_reported",
              "water_valve_bits", "r101_mode_bits", "preset_raw",
              "flimit_native_candidate", "a57_hours_candidate",
              "a58_hours_candidate", "eev_high_candidate"):
        if a[k] != b[k]:
            out.append(k)
    for k, mask in (("r144_high", 0xff), ("r155", 0xffff),
                    ("r156", 0xffff), ("r241", 0xffff),
                    ("r242", 0xffff), ("r243_high", 0xff),
                    ("active_error_raw", 0xff), ("a50_raw_candidate", 0xff)):
        if (a[k] ^ b[k]) & mask:
            out.append(k + "_mask")
    for k in ("freq_a_r243_low", "freq_b_r244_high"):
        if (a[k] == 0) != (b[k] == 0):
            out.append(k + "_zero_edge")
    if not a["defrost"] and not b["defrost"]:
        prior, current = a["freq_a_r243_low"], b["freq_a_r243_low"]
        if current == 30 and prior >= 34:
            out.append("predefrost_35" if prior >= 35 else "predefrost_34_exploratory")
        elif current == 30 and 30 < prior < 34:
            out.append("ordinary_30hz_control")
    for k in ("flimit_gpio", "heat_demand", "cool_demand", "preset"):
        x, y = old["context"].get(k), new["context"].get(k)
        if x is not None and y is not None and x != y:
            out.append("context_" + k)
    return out


class Core:
    """Single worker; deterministic capture logic with injectable journal."""
    def __init__(self, emit, pre_s=PRE_S, post_s=POST_S):
        self.emit = emit
        self.pre_s, self.post_s = pre_s, post_s
        self.ring = deque(maxlen=RING_MAX)
        self.persisted_recent = set()
        self.previous = None
        self.last_seq = None
        self.last_written = -1
        self.last_heartbeat = None
        self.active_until = None
        self.invalid = self.duplicates = self.accepted = self.events = self.gaps = 0

    def gap(self, row, reason):
        self.gaps += 1
        self.emit({"kind": "gap", "seq": row["seq"], "wall": row["wall"],
                   "mono": row["mono"], "reason": reason})
        self.previous = None
        self.active_until = None
        self.ring.clear()
        self.persisted_recent.clear()
        self.last_heartbeat = None

    def write(self, row):
        if row["seq"] > self.last_written:
            self.emit(row)
            self.last_written = row["seq"]
            self.persisted_recent.add(row["seq"])

    def feed(self, row):
        seq, now = row["seq"], row["mono"]
        if self.last_seq is not None and seq != self.last_seq + 1:
            self.gap(row, "producer_queue_drop")
        self.last_seq = seq
        if not row.get("valid", False):
            self.invalid += 1
            if self.previous is not None or not self.gaps:
                self.gap(row, "invalid_or_stale_source")
            return
        prev = self.previous
        if prev is not None:
            if now <= prev["mono"] or now-prev["mono"] > MAX_AGE_S:
                self.gap(row, "sample_gap")
                prev = None
            elif any(row["stamps"][k] < prev["stamps"][k] for k in BANKS):
                self.gap(row, "bank_timestamp_regression")
                prev = None
            elif any(row["stamps"][k] == prev["stamps"][k] and
                     row["banks"][k] != prev["banks"][k] for k in BANKS):
                self.invalid += 1
                self.gap(row, "bank_content_changed_without_timestamp")
                return
            elif row["stamps"] == prev["stamps"]:
                self.duplicates += 1
                return
        row["kind"] = "frame"
        row["decoded"] = decode(row["banks"])
        row["changed_banks"] = [k for k in BANKS
                                if prev is None or row["stamps"][k] > prev["stamps"][k]]
        reasons = triggers(prev, row) if prev is not None else []
        row["events"] = reasons
        self.accepted += 1
        self.previous = row
        while self.ring and now-self.ring[0]["mono"] > self.pre_s:
            self.ring.popleft()
        self.ring.append(row)

        if reasons:
            self.events += 1
            duration = min(90, self.post_s) if reasons == ["ordinary_30hz_control"] else self.post_s
            self.active_until = max(self.active_until or now, now+duration)
            # Earlier low-rate heartbeats may already be on disk. A separate
            # sequence-indexed backfill record avoids losing the RAM prehistory.
            # Backfill contains ONLY previously unwritten rows.
            for x in self.ring:
                if x["seq"] > self.last_written:
                    self.write(x)
                elif x["seq"] not in self.persisted_recent:
                    self.emit(dict(x, kind="backfill"))
                    self.persisted_recent.add(x["seq"])
        elif self.active_until is not None and now <= self.active_until:
            self.write(row)
        else:
            if self.active_until is not None:
                self.emit({"kind": "window_end", "seq": seq, "wall": row["wall"],
                           "mono": now})
                self.active_until = None
            if self.last_heartbeat is None or now-self.last_heartbeat >= HEARTBEAT_S:
                self.write(row)
                self.last_heartbeat = now

        # Bounded by ring size; forget sequence identifiers older than RAM.
        self.persisted_recent.intersection_update(x["seq"] for x in self.ring)


class Journal:
    """Append-only session, hard quotas, no deletion of previous captures."""
    def __init__(self, directory, session, trial_id=None):
        self.path = Path(directory)
        self.path.mkdir(mode=0o700, parents=False, exist_ok=True)
        s = self.path.lstat()
        if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.geteuid() or s.st_mode & 0o077:
            raise OSError("unsafe research directory")
        self.lock = os.open(self.path/"capture.lock",
                            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        self.fd = None
        self.pending = []
        self.pending_bytes = self.written = self.flushes = 0
        self.last_flush = time.monotonic()
        try:
            st = os.fstat(self.lock)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_nlink != 1:
                raise OSError("unsafe research lock")
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            files = list(self.path.glob("capture-*.jsonl"))
            sizes = []
            for p in files:
                st = p.lstat()
                if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
                    raise OSError("unsafe existing capture")
                sizes.append(st.st_size)
            if len(files) >= MAX_FILES or sum(sizes) >= TOTAL_BYTES:
                raise OSError("research retention quota reached")
            self.budget = min(SESSION_BYTES, TOTAL_BYTES-sum(sizes))
            if trial_id is not None:
                if not isinstance(trial_id, str) or not 1 <= len(trial_id) <= 64 or not all(c.isascii() and (c.isalnum() or c in "-_") for c in trial_id):
                    raise OSError("invalid trial id")
                claim = os.open(self.path/("trial-"+trial_id+".used"),
                                os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                try:
                    os.write(claim, (session+"\n").encode("ascii"))
                    os.fsync(claim)
                finally:
                    os.close(claim)
            self.file = self.path/("capture-"+session+".jsonl")
            self.fd = os.open(self.file, os.O_CREAT | os.O_EXCL | os.O_WRONLY |
                              os.O_NOFOLLOW, 0o600)
        except BaseException:
            os.close(self.lock)
            raise

    def add(self, row):
        line = (json.dumps(row, separators=(",", ":"), allow_nan=False)+"\n").encode()
        if len(line) > 8192 or self.written+self.pending_bytes+len(line) > self.budget:
            self.flush(force=True)
            raise OSError("research capture quota reached")
        self.pending.append(line)
        self.pending_bytes += len(line)
        if len(self.pending) >= BATCH_MAX:
            self.flush()

    def flush(self, force=False):
        if not self.pending or (not force and len(self.pending) < BATCH_MAX and
                                time.monotonic()-self.last_flush < FLUSH_S):
            return
        data = memoryview(b"".join(self.pending))
        while data:
            n = os.write(self.fd, data)
            if n <= 0:
                raise OSError("short capture write")
            self.written += n
            data = data[n:]
        os.fsync(self.fd)
        self.pending.clear()
        self.pending_bytes = 0
        self.flushes += 1
        self.last_flush = time.monotonic()

    def close(self, flush=True):
        if self.fd is None:
            return
        try:
            if flush:
                self.flush(force=True)
        finally:
            fd, self.fd = self.fd, None
            try:
                os.close(fd)
            finally:
                os.close(self.lock)


class FrameWatch:
    """Explicitly started, single-producer, fail-closed diagnostic worker."""
    def __init__(self, directory, *, trial_id=None, max_duration_s=21600):
        if not finite(max_duration_s) or not 1 <= max_duration_s <= 21600:
            raise ValueError("invalid trial duration")
        self.directory = directory
        self.trial_id = trial_id
        self.max_duration_s = max_duration_s
        self.stop_reason = None
        self.session = uuid.uuid4().hex
        self.q = queue.Queue(maxsize=QUEUE_MAX)
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.thread = None
        self.state = "new"
        self.error = None
        self.seq = self.dropped = self.throttled = 0
        self.last_offer = None
        self.queue_high_water = 0
        self.adapter_errors = self.adapter_skipped = 0
        self.stats = {}

    def start(self):
        if self.thread is not None:
            raise RuntimeError("single-use recorder")
        self.thread = threading.Thread(target=self._run, daemon=True,
                                       name="native-frame-research")
        self.thread.start()

    def offer(self, banks, stamps, context=None, *, mono=None, wall=None):
        """Nonblocking, bounded copying only; stamps use the same monotonic clock."""
        if self.state != "running" or self.stop.is_set():
            return False
        now = time.monotonic() if mono is None else mono
        wall = time.time() if wall is None else wall
        if not finite(now) or not finite(wall):
            return False
        if self.last_offer is not None and 0 <= now-self.last_offer < MIN_PERIOD_S:
            self.throttled += 1
            return False
        self.last_offer = now
        self.seq += 1
        row = {"seq": self.seq, "mono": now, "wall": wall, "valid": False}
        try:
            if not isinstance(banks, dict) or not isinstance(stamps, dict):
                raise ValueError("missing banks")
            if set(banks) != set(BANKS) or set(stamps) != set(BANKS):
                raise ValueError("bank set")
            copied = {}
            for k, n in BANKS.items():
                values = banks[k]
                if not isinstance(values, (tuple, list)) or len(values) != n:
                    raise ValueError("bank length")
                copied[k] = tuple(values)
                if not all(type(v) is int and 0 <= v <= 65535 for v in copied[k]):
                    raise ValueError("word range")
            stamps = {k: stamps[k] for k in BANKS}
            if not all(finite(v) and 0 <= now-v <= MAX_AGE_S for v in stamps.values()):
                raise ValueError("stale bank")
            if max(stamps.values())-min(stamps.values()) > MAX_SKEW_S:
                raise ValueError("bank skew")
            c = {}
            if isinstance(context, dict):
                for k in CONTEXT:
                    v = context.get(k)
                    if type(v) is bool or finite(v) or type(v) is str and len(v) <= 40:
                        c[k] = v
            row.update(valid=True, banks=copied, stamps=stamps, context=c)
        except (ValueError, TypeError, KeyError):
            pass
        try:
            self.q.put_nowait(row)
            self.queue_high_water = max(self.queue_high_water, self.q.qsize())
            return True
        except queue.Full:
            self.dropped += 1
            return False

    def _run(self):
        j = None
        worker_cpu_start = time.thread_time()
        started = last_good = budget_at = time.monotonic()
        budget_cpu = worker_cpu_start
        try:
            j = Journal(self.directory, self.session, self.trial_id)
            core = Core(j.add)
            j.add({"kind": "header", "schema": 1, "session": self.session,
                   "wall": time.time(), "banks": BANKS, "diagnostic_only": True,
                   "write_authorized": False, "pre_s": PRE_S, "post_s": POST_S,
                   "max_duration_s": self.max_duration_s, "trial_id": self.trial_id})
            self.state = "running"
            self.ready.set()
            while not self.stop.is_set() or not self.q.empty():
                try:
                    row = self.q.get(timeout=0.5)
                except queue.Empty:
                    row = None
                if row is not None:
                    accepted_before = core.accepted
                    core.feed(row)
                    if core.accepted > accepted_before:
                        last_good = time.monotonic()
                j.flush()
                now = time.monotonic()
                reason = None
                if now-started >= self.max_duration_s:
                    reason = "trial_duration"
                elif now-last_good > 90:
                    reason = "source_stale"
                elif self.dropped >= 16 or self.adapter_errors >= 16:
                    reason = "producer_overload"
                if now-budget_at >= 60:
                    cpu = time.thread_time()
                    if (cpu-budget_cpu)/(now-budget_at) > 0.03:
                        reason = "worker_cpu_budget"
                    budget_at, budget_cpu = now, cpu
                if reason is not None and not self.stop.is_set():
                    self.stop_reason = reason
                    self.stop.set()
                self.stats = {"accepted": core.accepted, "invalid": core.invalid,
                              "duplicates": core.duplicates, "events": core.events,
                              "gaps": core.gaps, "ring_rows": len(core.ring),
                              "written_bytes": j.written, "flushes": j.flushes,
                              "last_frame_wall": core.previous["wall"] if core.previous else None,
                              "last_frame_mono": core.previous["mono"] if core.previous else None,
                              "active_window": core.active_until is not None,
                              "worker_cpu_s": round(time.thread_time()-worker_cpu_start, 6)}
            j.add({"kind": "end", "wall": time.time(),
                   "window_incomplete": core.active_until is not None,
                   "stop_reason": self.stop_reason or "requested",
                   "stats": self.summary()})
            j.close()
            j = None
            self.state = "complete"
        except FileExistsError as exc:
            self.error = type(exc).__name__
            self.stop_reason = "trial_already_claimed_or_file_exists"
            self.state = "not_started"
        except Exception as exc:
            self.error = type(exc).__name__ + ": " + str(exc)[:160]
            self.state = "failed"
        finally:
            self.stop.set()
            self.ready.set()
            if j is not None:
                try:
                    j.close(flush=False)
                except OSError:
                    pass

    def summary(self):
        last = self.stats.get("last_frame_mono")
        age = time.monotonic()-last if last is not None else None
        return dict(self.stats, state=self.state, error=self.error,
                    session=self.session, dropped=self.dropped,
                    stop_reason=self.stop_reason, adapter_errors=self.adapter_errors,
                    adapter_skipped=self.adapter_skipped,
                    throttled=self.throttled, queue_rows=self.q.qsize(),
                    queue_high_water=self.queue_high_water, last_frame_age_s=age,
                    source_fresh=self.state == "running" and age is not None
                    and 0 <= age <= MAX_AGE_S)

    def close(self, timeout=5):
        """Only call from lifecycle/shutdown path, never a serial callback."""
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout)
        return self.state
