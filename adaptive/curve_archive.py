"""Bounded, local import of Home Assistant hourly recorder statistics."""
from bisect import bisect_right
from datetime import date, datetime, time as clock, timedelta
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import tempfile
import threading
import time
from urllib.parse import urlsplit

from adaptive.curve_advisor import EDGES, ROOM_GOAL


INDOOR = "sensor.haierpi_inside_temperature"
OUTDOOR = "sensor.haierpi_outside_temperature"
TARGET = "sensor.haierpi_heating_curve_value"


def stamp(day):
    return datetime.combine(day, clock.min).astimezone()


def periods(anchor):
    # Fixed pre-install windows. Later native samples can never be counted twice.
    winter = anchor.year if anchor.month >= 3 else anchor.year - 1
    dates = set()
    for first, end in ((anchor - timedelta(days=28), anchor),
                       (date(winter, 1, 1), date(winter, 3, 1))):
        while first < end:
            dates.add(first)
            first += timedelta(days=1)
    batches = []
    for day in sorted(dates, reverse=True):
        if batches and batches[-1][0] == day + timedelta(days=1) and (batches[-1][1]-day).days <= 4:
            batches[-1][0] = day
        else:
            batches.append([day, day + timedelta(days=1)])
    return batches


def triple(row, lo, hi):
    values = [row.get(k) for k in ("min", "mean", "max")]
    if all(type(x) in (int,float) and math.isfinite(x) for x in values):
        if lo <= values[0] <= values[1] + 1e-7 and values[1] <= values[2] + 1e-7 and values[2] <= hi:
            return values
    return None


def summarize(stats, meter, first, end):
    hourly = {}
    for entity in (INDOOR, OUTDOOR, TARGET, meter):
        for entry in stats.get(entity, []):
            start = datetime.fromisoformat(entry["start"].replace("Z", "+00:00"))
            stop = datetime.fromisoformat(entry["end"].replace("Z", "+00:00"))
            t = start.timestamp()
            local = datetime.fromtimestamp(t)
            if (start.utcoffset() is None or stop.utcoffset() is None or local.minute or local.second
                    or local.microsecond or stop.timestamp()-t != 3600 or not first <= local.date() < end):
                continue
            bucket = hourly.setdefault(t, {})
            if entity in bucket:
                raise ValueError("duplicate statistics hour")
            bucket[entity] = entry
    days = {}
    for t, values in sorted(hourly.items()):
        local = datetime.fromtimestamp(t)
        key = local.date().isoformat()
        day = days.setdefault(key, dict(hours=0, kwh=0., weather=0., low=None, high=None,
                                        cold_low=0, cold_high=0, points={}))
        room = triple(values.get(INDOOR, {}), 5, 40)
        weather = triple(values.get(OUTDOOR, {}), -60, 60)
        target = triple(values.get(TARGET, {}), 0, 65)
        energy = values.get(meter, {}).get("change")
        if room and weather and type(energy) in (float,int) and 0 <= energy <= 100:
            day["hours"] += 1
            day["kwh"] += energy
            day["weather"] += weather[1]
            day["low"] = min(day["low"], weather[0]) if day["low"] is not None else weather[0]
            day["high"] = max(day["high"], weather[2]) if day["high"] is not None else weather[2]
            if room[2] < ROOM_GOAL:
                day["cold_low"] += 60
            if room[0] < ROOM_GOAL:
                day["cold_high"] += 60
        if not (room and weather and target and target[0] == target[2]):
            continue
        band = bisect_right(EDGES, weather[0])
        if bisect_right(EDGES, weather[2]) != band:
            continue
        point = day["points"].setdefault("%d:%g" % (band,target[0]), [0,0,0.])
        point[0] += 1
        if local.hour < 7 or local.hour >= 22:
            point[1] += 1
            point[2] += room[1]
    return days


class CurveArchive:
    def __init__(self, g, config_path, cfg):
        self.g, self.base = g, Path(config_path).parent if config_path else None
        self.meter = cfg["energy"] if cfg["source"] == "ha" else ""
        self.path = self.anchor = self.key = None
        self.done, self.days, self.evidence = set(), {}, {}
        self.lock = threading.RLock()
        self.busy, self.next_try, self.status = False, 0, "Oczekiwanie na odczyt historii HA."

    def rebuild(self):
        totals = {}
        for day in self.days.values():
            for point, (_, hours, room_sum) in day["points"].items():
                if hours:
                    counts = totals.setdefault(point, [0,0,0.])
                    counts[0] += 1
                    counts[1] += hours
                    counts[2] += room_sum / hours
        self.evidence = {k: dict(dates=days, hours=hours, room=total/days, weight=.5)
                         for k,(days,hours,total) in totals.items() if days >= 3 and hours >= 6}

    def prior(self, band, target, exclude=()):
        point = "%d:%g" % (band,target)
        with self.lock:
            if not any(day in self.days for day in exclude):
                return self.evidence.get(point)
            samples = [d["points"][point] for key,d in self.days.items()
                       if key not in exclude and point in d["points"] and d["points"][point][1]]
            hours = sum(s[1] for s in samples)
            if len(samples) >= 3 and hours >= 6:
                return dict(dates=len(samples), hours=hours, room=sum(s[2]/s[1] for s in samples)/len(samples), weight=.5)
            return None

    @staticmethod
    def verify_days(days):
        for key, row in days.items():
            date.fromisoformat(key)
            if not (type(row["hours"]) is int and 0 <= row["hours"] <= 25
                    and 0 <= row["cold_low"] <= row["cold_high"] <= 1500
                    and 0 <= row["kwh"] <= 2500 and math.isfinite(row["weather"])
                    and all(v is None or math.isfinite(v) for v in (row["low"],row["high"]))):
                raise ValueError("invalid archive day")
            for key, (hours, night, total) in row["points"].items():
                band,target = key.split(":")
                if not (0 <= int(band) < 14 and 0 <= float(target) <= 65 and
                        0 <= night <= hours <= 25 and 5*night-1e-6 <= total <= 40*night+1e-6):
                    raise ValueError("invalid archive point")

    def schedule(self, now, wall, context):
        if not self.base or not self.meter:
            return
        with self.lock:
            identity = [self.meter, *context[1:]]
            if self.busy or (identity == self.key and now < self.next_try):
                return
            if self.key != identity:
                self.key = identity
                digest = sha256(json.dumps(identity).encode()).hexdigest()[:12]
                self.path = self.base / (".adaptive-curve-archive-" + digest + ".json")
                self.anchor = datetime.fromtimestamp(wall).date()
                self.days, self.done, self.evidence = {}, set(), {}
                try:
                    if self.path.is_symlink() or self.path.stat().st_size > 512*1024:
                        raise ValueError("invalid archive")
                    saved = json.loads(self.path.read_text(encoding="utf-8"))
                    if saved["schema"] != 1 or saved["key"] != identity:
                        raise ValueError("different sources")
                    anchor = date.fromisoformat(saved["anchor"])
                    if len(saved["days"]) > 96 or len(saved["done"]) > 30:
                        raise ValueError("history too large")
                    self.verify_days(saved["days"])
                    self.days, self.done, self.anchor = saved["days"], set(saved["done"]), anchor
                    self.rebuild()
                except FileNotFoundError:
                    pass
                except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
                    self.days, self.done, self.evidence = {}, set(), {}
            batch = next((b for b in periods(self.anchor) if b[0].isoformat() not in self.done), None)
            if not batch:
                self.status = "Wczytano historię HA." if self.days else "Brak statystyk godzinowych HA."
                self.next_try = now + 600
                return
            self.next_try = now + 30
            self.busy = True
            self.status = "Wczytywanie historii HA."
        def run():
            try:
                imported = summarize(self.fetch(*batch), self.meter, *batch)
                with self.lock:
                    self.days.update(imported)
                    self.done.add(batch[0].isoformat())
                    self.rebuild()
                    self.save()
            except Exception as exc:
                with self.lock:
                    status = getattr(getattr(exc, "response", None), "status_code", None)
                    self.status = "Historia HA chwilowo niedostępna (%s)." % (status or type(exc).__name__)
                    self.next_try = now + 900
                    self.done.discard(batch[0].isoformat())
            finally:
                with self.lock:
                    self.busy = False
        try:
            threading.Thread(target=run, name="hpi-curve-history", daemon=True).start()
        except RuntimeError:
            with self.lock:
                self.busy = False

    def fetch(self, first, end):
        base = str(self.g.get("haaddr", "")).rstrip("/")
        url = urlsplit(base)
        if url.scheme not in ("https","http") or not url.hostname or url.username or url.password or url.path or url.query or url.fragment:
            raise ValueError("Invalid HA address")
        port = str(self.g.get("haport",""))
        if port and url.port is None:
            if not port.isdecimal() or not 1 <= int(port) <= 65535:
                raise ValueError("Invalid HA port")
            base += ":" + port
        data = dict(start_time=stamp(first).isoformat(), end_time=stamp(end).isoformat(), period="hour",
                    statistic_ids=[INDOOR,OUTDOOR,TARGET,self.meter], types=["mean","min","max","change"],
                    units=dict(energy="kWh",temperature="°C"))
        with self.g["requests"].post(base+"/api/services/recorder/get_statistics?return_response",
                headers={"Authorization":"Bearer "+str(self.g.get("hakey",""))}, json=data, timeout=(3,15),
                stream=True, allow_redirects=False) as response:
            response.raise_for_status()
            raw = bytearray()
            deadline = time.monotonic() + 25
            for chunk in response.iter_content(8192):
                raw.extend(chunk)
                if time.monotonic() > deadline:
                    raise TimeoutError("HA statistics deadline")
                if len(raw) > 512*1024:
                    raise ValueError("response too large")
        return json.loads(raw)["service_response"]["statistics"]

    def save(self):
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=self.base, delete=False, prefix=".curve-history-") as f:
                tmp = f.name
                json.dump(dict(schema=1, key=self.key, anchor=self.anchor.isoformat(), days=self.days,
                               done=sorted(self.done)), f, allow_nan=False, separators=(",",":"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            tmp = None
        finally:
            if tmp:
                os.unlink(tmp)

    def enrich(self, report, revisions, measured, today=None):
        today = (today or date.today()).isoformat()
        with self.lock:
            report["history_status"] = self.status if self.meter else "Historia wymaga licznika energii HA."
            report["history_points"] = []
            for point, evidence in self.evidence.items():
                index, value = point.split(":")
                band = int(index)
                report["history_points"].append(dict(evidence, band=band, target=float(value),
                    low=EDGES[band-1] if band else None, high=EDGES[band] if band < 13 else None))
            archived = {}
            for key, day in self.days.items():
                d = date.fromisoformat(key)
                hours = (stamp(d+timedelta(days=1)).timestamp()-stamp(d).timestamp())/3600
                if day["hours"] != hours or key in measured:
                    continue
                archived[key] = dict(date=key, hours=hours, kwh=day["kwh"], outside=day["weather"]/hours,
                                     low=day["low"], high=day["high"], cold_low=day["cold_low"],
                                     cold_high=day["cold_high"], source="HA")
            report["days"] = sorted([*report["days"], *archived.values()], key=lambda r:r["date"], reverse=True)[:14]
            for change in report["changes"]:
                change["references"] = []
                used = set()
                after_rev = next(r["id"] for r in revisions if r["at"] == change["at"])
                points = ["%d:%g" % (e["band"],e["old"]) for e in change["edits"]]
                for key, row in sorted(measured.items(), reverse=True):
                    if not (row.revision == after_rev and change["date"] < key < today):
                        continue
                    after = row.result(date.fromisoformat(key))
                    after_hours = sum(row.bands[e["band"]] for e in change["edits"])/3600
                    if (not after["eligible"] or after_hours < 2 or
                            (self.key is not None and row.context[1:] != self.key[1:])):
                        continue
                    options = []
                    for old, before in archived.items():
                        old_hours = sum(self.days[old]["points"].get(p,[0])[0] for p in points)
                        if (old not in used and old < change["date"] and before["hours"] == after["hours"]
                                and old_hours >= 2 and abs(after_hours-old_hours) <= 3
                                and abs(before["outside"]-after["outside"]) <= 1
                                and max(abs(before[k]-after[k]) for k in ("low","high")) <= 2):
                            options.append((abs(before["outside"]-after["outside"]),old))
                    if options:
                        old = min(options)[1]
                        used.add(old)
                        change["references"].append(dict(before=archived[old],after=after))
                    if len(change["references"]) >= 5:
                        break
            return report
