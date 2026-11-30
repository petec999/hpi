"""Compare midnight-to-midnight electricity and room comfort across manual curve edits."""
from bisect import bisect_right
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time as clock, timedelta
import json
import math
import os
from pathlib import Path
import tempfile

from adaptive.curve_advisor import EDGES, ROOM_GOAL


def midnight(day):
    return datetime.combine(day, clock.min).timestamp()


def mix(a, b, fraction):
    return a + (b - a) * fraction


def below(a, b):
    """Fraction of a linearly interpolated interval strictly below the room goal."""
    if a == b:
        return float(a < ROOM_GOAL)
    return max(0.0, min(1.0, (ROOM_GOAL - min(a, b)) / abs(a - b)))


@dataclass
class Day:
    revision: int
    context: list
    mixed: bool = False
    meter_error: bool = False
    opening: float = None
    closing: float = None
    meter_seconds: float = 0
    covered: float = 0
    cold: float = 0
    weather_sum: float = 0
    low: float = None
    high: float = None
    bands: list = field(default_factory=lambda: [0.0] * 14)

    def result(self, day):
        duration = midnight(day + timedelta(days=1)) - midnight(day)
        metered = (not self.meter_error and self.opening is not None and self.closing is not None
                   and self.closing >= self.opening and self.meter_seconds >= .98 * duration)
        return dict(date=day.isoformat(), hours=duration / 3600,
                    kwh=self.closing - self.opening if metered else None,
                    cold_min=self.cold / 60 if self.covered else None,
                    missing_min=max(0, duration - self.covered) / 60,
                    outside=self.weather_sum / self.covered if self.covered else None,
                    low=self.low, high=self.high,
                    eligible=bool(metered and self.covered >= .98 * duration and not self.mixed
                                  and self.context and self.context[0] in ("legacy", "manual", "auto", "shadow")))


class CurveComparison:
    def __init__(self, path, meter):
        self.path = Path(path) if path else None
        self.meter = meter
        self.revisions = []
        self.days = {}
        self.previous = self.last_meter = self.last_save = None
        self.dirty = False
        self.error = None
        if self.path:
            self.load()

    def load(self):
        try:
            if self.path.is_symlink() or self.path.stat().st_size > 512 * 1024:
                raise ValueError("invalid comparison file")
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if raw["schema"] != 1 or raw["meter"] != self.meter:
                return
            revisions, days = raw["revisions"], raw["days"]
            if len(revisions) > 128 or len(days) > 120:
                raise ValueError("history too large")
            previous_id = 0
            for revision in revisions:
                points = revision["points"]
                if (type(revision["id"]) is not int or revision["id"] <= previous_id
                        or not math.isfinite(revision["at"]) or revision["at"] <= 0
                        or (points is not None and (len(points) != 14 or not all(
                            type(v) in (int, float) and 0 <= v <= 65 for v in points)))):
                    raise ValueError("invalid revision")
                previous_id = revision["id"]
            restored = {}
            for key, values in days.items():
                date.fromisoformat(key)
                row = Day(**values)
                if (not isinstance(row.context, list) or not row.context or len(row.context) > 4
                        or not all(isinstance(v, str) for v in row.context)
                        or type(row.revision) is not int or len(row.bands) != 14
                        or not all(math.isfinite(v) and 0 <= v <= 90001 for v in
                                   [row.covered, row.meter_seconds, *row.bands])
                        or not 0 <= row.cold <= row.covered or not math.isfinite(row.weather_sum)
                        or not all(v is None or math.isfinite(v) for v in
                                   (row.low, row.high, row.opening, row.closing))):
                    raise ValueError("invalid day")
                restored[key] = row
            last_meter = raw.get("last_meter")
            if last_meter is not None:
                if len(last_meter) != 2 or not all(type(v) in (int,float) and math.isfinite(v) and v >= 0 for v in last_meter):
                    raise ValueError("invalid last meter")
            self.days, self.revisions, self.last_meter = restored, revisions, last_meter
        except FileNotFoundError:
            pass
        except (OSError, TypeError, ValueError, KeyError, AttributeError, OverflowError) as exc:
            self.error = type(exc).__name__

    def save(self, now, force=False):
        if not self.path or not self.dirty or (not force and self.last_save is not None and now < self.last_save + 600):
            return
        self.last_save = now
        tmp = None
        try:
            if self.path.is_symlink():
                raise ValueError("invalid comparison path")
            with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False,
                                             prefix=".curve-days-", encoding="utf-8") as f:
                tmp = f.name
                json.dump(dict(schema=1, meter=self.meter, revisions=self.revisions, last_meter=self.last_meter,
                               days={k: asdict(v) for k, v in self.days.items()}), f,
                          allow_nan=False, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            tmp = None
            self.dirty, self.error = False, None
        except (OSError, ValueError) as exc:
            self.error = type(exc).__name__
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def note(self, curve, wall):
        if not self.meter or not curve:
            return False
        points = list(curve["points"]) if curve["mode"] == "manual" else None
        last = self.revisions[-1] if self.revisions else None
        if last and (wall < last["at"] or last["points"] == points):
            return False
        self.revisions.append(dict(id=last["id"] + 1 if last else 1, at=wall, points=points))
        self.revisions = self.revisions[-128:]
        self.dirty = True
        return True

    def day(self, day, revision, context):
        key = day.isoformat()
        if key not in self.days:
            if len(self.days) >= 120:
                oldest = min(self.days)
                if key < oldest:
                    return Day(revision, context, mixed=True)
                del self.days[oldest]
            self.days[key] = Day(revision, context)
        row = self.days[key]
        if revision != row.revision or context != row.context:
            row.mixed = True
        return row

    def observe(self, now, wall, meter, capture, max_gap):
        if not self.meter or not capture:
            self.previous = None
            return
        curve, context, room, outdoor = capture
        if room is not None and not 5 <= room <= 40:
            room = None
        if outdoor is not None and not -60 <= outdoor <= 60:
            outdoor = None
        changed = self.note(curve, wall)
        if not self.revisions or wall < self.revisions[-1]["at"]:
            self.previous = None  # Older asynchronous poll returning after an editor save.
            return
        rev = self.revisions[-1]["id"] if curve and curve["mode"] == "manual" else 0
        today = datetime.fromtimestamp(wall).date()
        current = self.day(today, rev, context)
        old = self.previous
        self.previous = (now, wall, meter, rev, context, room, outdoor)
        if meter is not None:
            if self.last_meter:
                last_wall, last_value = self.last_meter
                if wall < last_wall or not 0 <= meter - last_value <= 100 * (wall-last_wall)/3600 + 1e-6:
                    current.meter_error = True
                    last_day = self.days.get(datetime.fromtimestamp(last_wall).date().isoformat())
                    if last_day:
                        last_day.meter_error = True
            self.last_meter = (wall, meter)
        self.dirty = True
        if old:
            tick, start, prior_meter, prior_rev, prior_context, prior_room, prior_outdoor = old
            elapsed = wall - start
            if elapsed <= 0:
                current.mixed = True
            if 0 < elapsed <= max_gap and abs(elapsed - (now-tick)) <= 5:
                day = datetime.fromtimestamp(start).date()
                boundary = midnight(day + timedelta(days=1))
                segments = [(day, start, min(wall, boundary))]
                if wall > boundary:
                    segments.append((today, boundary, wall))
                for day, begin, end in segments:
                    row = self.day(day, prior_rev, prior_context)
                    if rev != prior_rev or context != prior_context:
                        row.mixed = True
                    seconds = end - begin
                    first, last = (begin-start)/elapsed, (end-start)/elapsed
                    if meter is not None and prior_meter is not None and meter >= prior_meter:
                        row.meter_seconds += seconds
                        if begin == midnight(day):
                            row.opening = mix(prior_meter, meter, first)
                        if end == midnight(day + timedelta(days=1)):
                            row.closing = mix(prior_meter, meter, last)
                    if None not in (prior_room, room, prior_outdoor, outdoor) and context == prior_context:
                        r0, r1 = mix(prior_room,room,first), mix(prior_room,room,last)
                        w0, w1 = mix(prior_outdoor,outdoor,first), mix(prior_outdoor,outdoor,last)
                        mean = (w0+w1)/2
                        row.covered += seconds
                        row.cold += below(r0, r1) * seconds
                        row.weather_sum += mean * seconds
                        row.low = min(w0, w1, row.low if row.low is not None else w0)
                        row.high = max(w0, w1, row.high if row.high is not None else w0)
                        row.bands[bisect_right(EDGES, mean)] += seconds
        self.save(now, force=changed)

    def pairs(self, change_day, before, after, indices, complete):
        candidates = []
        for key, row, view in complete:
            offset = (date.fromisoformat(key) - change_day).days
            if not view["eligible"] or not (row.revision == before and -28 <= offset < 0
                                            or row.revision == after and 0 < offset <= 28):
                continue
            exposure = sum(row.bands[i] for i in indices) / 3600
            if exposure >= 2:
                candidates.append((offset, row.context, view, exposure))
        edges = []
        for offset, ctx, a, hours_a in candidates:
            if offset >= 0:
                continue
            for other, ctx_b, b, hours_b in candidates:
                if other <= 0 or ctx != ctx_b or a["hours"] != b["hours"]:
                    continue
                mean = abs(a["outside"]-b["outside"])
                extremes = max(abs(a["low"]-b["low"]), abs(a["high"]-b["high"]))
                if mean <= 1 and extremes <= 2 and abs(hours_a-hours_b) <= 3:
                    edges.append((mean, extremes, abs(hours_a-hours_b), other-offset, a["date"], b["date"]))
        by_date = {v["date"]: v for _, _, v, _ in candidates}
        used, pairs = set(), []
        for *_, a, b in sorted(edges):
            if a in used or b in used:
                continue
            used.update((a,b))
            pairs.append(dict(before=by_date[a], after=by_date[b]))
        return sorted(pairs, key=lambda p: p["after"]["date"], reverse=True)

    def report(self, wall, enabled):
        today = datetime.fromtimestamp(wall).date()
        complete = [(k, row, row.result(date.fromisoformat(k))) for k, row in sorted(self.days.items())
                    if k < today.isoformat()]
        changes = []
        for old, new in zip(self.revisions, self.revisions[1:]):
            if old["points"] is None or new["points"] is None:
                continue
            edits = [dict(band=i, low=EDGES[i-1] if i else None, high=EDGES[i] if i < 13 else None,
                          old=a, new=b) for i,(a,b) in enumerate(zip(old["points"], new["points"])) if a != b]
            changes.append((old, new, edits))
        comparisons = []
        for old, new, edits in changes[-8:][::-1]:
            day = datetime.fromtimestamp(new["at"]).date()
            pairs = self.pairs(day, old["id"], new["id"], [e["band"] for e in edits], complete)
            averages = {}
            if pairs:
                for side in ("before","after"):
                    averages[side] = {k: sum(p[side][k] for p in pairs)/len(pairs) for k in ("kwh","cold_min")}
            comparisons.append(dict(date=day.isoformat(), at=new["at"], edits=edits, pairs=pairs, averages=averages))
        return dict(enabled=bool(enabled and self.meter), meter=self.meter[1] if self.meter else None,
                    error=self.error, changes=comparisons, days=[v for _,_,v in complete[-14:]][::-1],
                    manual=bool(self.revisions and self.revisions[-1]["points"] is not None))
