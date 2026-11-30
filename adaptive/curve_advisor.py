"""Read-only advice for HaierPi's 14 manual heating-curve bands."""
from bisect import bisect_right
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import json
import math
import os
from pathlib import Path
import tempfile


EDGES = (-15, -10, -8, -6, -4, -2, 0, 2, 4, 6, 8, 10, 15)
ROOM_GOAL = 20.0
MAX_AGE = 21 * 86400
MIN_NIGHT_SECONDS = 2 * 3600


def night_id(wall):
    local = datetime.fromtimestamp(wall)
    if local.hour >= 22:
        return local.date().isoformat()
    if local.hour < 7:
        return (local.date() - timedelta(days=1)).isoformat()
    return None


@dataclass
class Night:
    first: float
    last: float
    room_start: float
    room_end: float
    room_min: float
    seconds: float = 0
    room_seconds: float = 0
    outdoor_seconds: float = 0
    kwh: float = 0
    heat_kwh: float = 0
    settled: float = 0
    shortfall: float = 0
    headroom: float = 0

    def usable(self):
        return (self.seconds >= MIN_NIGHT_SECONDS and self.seconds >= .85 * (self.last - self.first)
                and self.kwh >= .05 and self.heat_kwh > 0)

    @property
    def room(self):
        return self.room_seconds / self.seconds


class CurveAdvisor:
    """All calls are serialized by the EnergyMonitor lock."""
    def __init__(self, path, source):
        self.path = Path(path) if path else None
        self.source = source
        self.nights = {}
        self.dirty = False
        self.last_save = None
        self.error = None
        self.run_start = self.last_run_end = self.run_key = None
        if self.path:
            self.load()

    def load(self):
        try:
            if self.path.is_symlink() or self.path.stat().st_size > 512 * 1024:
                raise ValueError("invalid advisor file")
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data["schema"] != 1 or data["source"] != self.source:
                return
            if len(data["nights"]) > 512:
                raise ValueError("too many nights")
            loaded = {}
            for day, band, target, owner, values in data["nights"]:
                datetime.strptime(day, "%Y-%m-%d")
                if not (type(band) is int and 0 <= band < 14 and 0 <= target <= 65
                        and owner in ("auto", "shadow", "legacy", "manual")):
                    raise ValueError("invalid night key")
                row = Night(**values)
                if (not all(type(v) in (int, float) and math.isfinite(v) for v in asdict(row).values())
                        or not 0 < row.seconds <= 36001 or not 0 <= row.shortfall <= row.settled <= row.seconds
                        or not 0 <= row.headroom <= row.settled
                        or not 0 <= row.first < row.last or row.kwh < 0
                        or not 5 <= row.room_min <= min(row.room_start, row.room_end) <= 40):
                    raise ValueError("invalid night evidence")
                loaded[day, band, target, owner] = row
            self.nights = loaded
        except FileNotFoundError:
            pass
        except (KeyError, TypeError, ValueError, OSError, OverflowError) as exc:
            self.error = type(exc).__name__

    def save_if_due(self, now):
        if not self.path or not self.dirty or (self.last_save is not None and now < self.last_save + 900):
            return
        self.last_save = now
        tmp = None
        try:
            if self.path.is_symlink():
                raise ValueError("invalid advisor path")
            rows = [[*k, asdict(v)] for k, v in self.nights.items()]
            with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False,
                                             prefix=".curve-advice-", encoding="utf-8") as fh:
                tmp = fh.name
                json.dump(dict(schema=1, source=self.source, nights=rows), fh, allow_nan=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
            self.dirty = False
            self.error = None
        except (OSError, ValueError) as exc:
            self.error = type(exc).__name__
        finally:
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)

    @staticmethod
    def context(curve, outdoor, indoor, sample, owner, limit_hz):
        if (not curve or curve["mode"] != "manual" or owner not in ("auto","shadow","legacy","manual")
                or outdoor is None or not -60 <= outdoor <= 60
                or indoor is None or not 5 <= indoor <= 40):
            return None
        band = bisect_right(EDGES, outdoor)
        if abs(curve["points"][band] - sample.target) > .01:
            return None
        # The observed ceiling is specific to the current preset and FLimit.
        spare = (limit_hz is not None and 0 < sample.hz < limit_hz - 1
                 and 0 < sample.requested_hz < limit_hz - 1 and abs(sample.hz - sample.requested_hz) <= 3)
        return (band, sample.target, owner, indoor, sample.supply_temp, spare)

    def observe(self, prev, state, row):
        _, group, mode, dt, kwh, _, end, _, net, _ = row
        if (net is None or end is None or not self.source.get("energy")
                or not prev or not state or len(prev) < 8 or len(state) < 8):
            return
        a, b = prev[7], state[7]
        if not a or not b or a[:3] != b[:3]:
            return
        begin = end - dt
        night = night_id(begin)
        if night is None or night_id(end) != night:
            return
        key = (night, *b[:3])
        run_key = (key, mode)
        if group == "co_run":
            if self.run_key != run_key or self.last_run_end is None or abs(begin - self.last_run_end) > 1:
                self.run_start = begin
            self.run_key, self.last_run_end = run_key, end
        else:
            self.run_key = None
        if key not in self.nights:
            self.nights = {k:v for k,v in self.nights.items() if end - MAX_AGE <= v.last <= end}
            if len(self.nights) >= 512:
                del self.nights[min(self.nights, key=lambda k: self.nights[k].last)]
            self.nights[key] = Night(begin, begin, a[3], a[3], a[3])
        r = self.nights[key]
        if begin < r.last - 0.05:  # duplicate interval or clock adjustment
            return
        r.last, r.room_end = end, b[3]
        r.room_min = min(r.room_min, a[3], b[3])
        r.seconds += dt
        r.room_seconds += (a[3] + b[3]) * .5 * dt
        r.outdoor_seconds += (state[4] + prev[4]) * .5 * dt
        r.kwh += kwh
        r.heat_kwh += net
        if group == "co_run" and begin - self.run_start >= 900:
            r.settled += dt
            if a[5] and b[5]:
                r.headroom += dt
            if b[1] - (a[4] + b[4]) * .5 >= 1:
                r.shortfall += dt
        self.dirty = True

    @staticmethod
    def assessment(nights):
        if len(nights) < 2:
            return 0, "Potrzebne dwie zakończone noce z wiarygodnym bilansem."
        if all(n.room >= ROOM_GOAL + .4 and n.room_min >= ROOM_GOAL + .1
               and n.room_end >= n.room_start - .4 for n in nights):
            return -1, "W pokoju utrzymuje się zapas temperatury podczas oddawania ciepła."
        if all(n.room <= ROOM_GOAL - .3 and n.room_end < ROOM_GOAL
               and n.room_end <= n.room_start + .2 for n in nights):
            if all(n.settled >= 1800 and n.shortfall <= .10 * n.settled
                   and n.headroom >= .20 * n.settled for n in nights):
                return 1, "Pokój pozostaje chłodny, a pompa osiąga nastawę wody z zapasem częstotliwości."
            return 0, "Pokój chłodny. Sprawdź dostępną moc, FLimit i osiąganie nastawy wody."
        return 0, "Brak powtarzalnego odchylenia komfortu wymagającego korekty."

    @staticmethod
    def comparable(a, b):
        return (abs(a.outdoor_seconds/a.seconds - b.outdoor_seconds/b.seconds) <= .75
                and abs(a.room_start - b.room_start) <= .4 and abs(a.room_end - b.room_end) <= .4
                and abs((a.heat_kwh/a.seconds)/(b.heat_kwh/b.seconds) - 1) <= .15)

    def summary(self, curve, owner, wall, enabled, prior=None):
        result = dict(goal=ROOM_GOAL, meter=self.source.get("energy"), rows=[], proposal=None,
                      flow_estimated=self.source.get("flow_source") == "manual", storage_error=self.error)
        if not enabled or not result["meter"] or self.source.get("flow_source") == "none":
            result["status"] = "Potrzebny aktywny licznik kWh i przepływ w bilansie energii."
            return result
        if not curve or curve["mode"] != "manual" or owner == "experiment":
            result["status"] = "Obserwacja wymaga ręcznej krzywej i pracy poza eksperymentem."
            return result
        points = curve["points"]
        proposals = []
        today = night_id(wall)
        for idx, target in enumerate(points):
            history = [(k,v) for k,v in self.nights.items() if k[1] == idx and k[3] == owner
                       and wall - MAX_AGE <= v.last <= wall]
            current = [(k,v) for k,v in history if k[2] == target]
            if not current:
                continue
            eligible = sorted((v for k,v in current if k[0] != today and v.usable()), key=lambda n:n.last)
            # Three most recent comparable nights limit the influence of older building conditions.
            recent = eligible[-3:]
            delta, reason = self.assessment(recent)
            # A saved native night spans two local calendar dates. Do not reuse
            # its hourly statistics as additional historical evidence.
            exclude = set()
            if delta and prior:
                for key, _ in current:
                    day = datetime.strptime(key[0], "%Y-%m-%d").date()
                    exclude.update((key[0], (day+timedelta(days=1)).isoformat()))
            history_room = prior(idx, target, exclude) if delta and prior else None
            if delta and history_room:
                weight = history_room["weight"]
                combined = (sum(n.room for n in recent) + weight * history_room["room"]) / (len(recent) + weight)
                if (delta < 0 and combined < ROOM_GOAL + .4) or (delta > 0 and combined > ROOM_GOAL - .3):
                    delta, reason = 0, "Starsze pomiary osłabiają wynik. Potrzebna kolejna zgodna noc."
            if recent and wall - recent[-1].last > 7 * 86400:
                delta, reason = 0, "Potrzebne nowsze obserwacje."
            candidate = target + delta
            if delta and not ((points[idx+1] if idx < 13 else 0) <= candidate <= (points[idx-1] if idx else 65)):
                delta, reason = 0, "Korekta naruszyłaby kolejność sąsiednich nastaw."
            evidence = recent or [v for _,v in current]
            seconds = sum(n.seconds for n in evidence)
            energy = sum(n.kwh for n in evidence)
            heat = sum(n.heat_kwh for n in evidence)
            # Optional veto using a previous, manually tested lower target. Compare actual meter
            # draw per hour at similar heat delivery, outdoor temperature and indoor endpoints.
            if delta < 0:
                previous = [v for k,v in history if k[2] == candidate and k[0] != today and v.usable()]
                # Use each reference night at most once; a single outlier cannot veto two trials.
                more_expensive = 0
                for baseline in recent:
                    matches = [v for v in previous if self.comparable(baseline, v)]
                    if matches:
                        reference = min(matches, key=lambda v: abs(v.outdoor_seconds / v.seconds
                                                                    - baseline.outdoor_seconds / baseline.seconds))
                        previous.remove(reference)
                        if reference.kwh / reference.seconds > 1.05 * baseline.kwh / baseline.seconds:
                            more_expensive += 1
                if more_expensive >= 2:
                    delta, reason = 0, "Niższa nastawa ma wyższy pobór w porównywalnych obserwacjach."
            row = dict(band=idx, low=EDGES[idx-1] if idx else None, high=EDGES[idx] if idx<13 else None,
                       target=target, nights=len(recent), hours=seconds/3600, kwh=energy,
                       heat_kw=3600*heat/seconds, room=sum(n.room_seconds for n in evidence)/seconds,
                       reason=reason)
            result["rows"].append(row)
            if delta:
                proposals.append((delta > 0, len(recent), abs(row["room"]-ROOM_GOAL),
                                  dict(row, proposed=target+delta)))
        if proposals:
            result["proposal"] = max(proposals, key=lambda p:p[:3])[-1]
        result["status"] = "Tylko propozycje. Cel w pokoju 20°C. Noc 22:00–07:00 czasu HaierPi."
        return result
