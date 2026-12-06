"""Adaptive Curve 0.4 — read-only research, no actuator or persistence access.

Can be embedded in the reference Runtime by patch_runtime_shadow.py. Never
changes the native hcurve, confirmed R101, configuration or demand.
"""
import bisect as _ac03_bisect
import math as _ac03_math
import time as _ac03_time

_AC03_BOUNDS = (-15, -10, -8, -6, -4, -2, 0, 2, 4, 6, 8, 10, 15)


def _ac03_num(x):
    return type(x) in (float, int) and _ac03_math.isfinite(x)


def _ac03_points(points):
    if not isinstance(points, (tuple, list)) or len(points) != 14:
        raise ValueError('14 manual bands required')
    if any(not _ac03_num(x) or not 0 <= x <= 65 for x in points):
        raise ValueError('invalid manual band')
    return tuple(float(x) for x in points)


def _ac03_raw_band(outside):
    if not _ac03_num(outside) or not -50 <= outside <= 50:
        raise ValueError('invalid outdoor temperature')
    return _ac03_bisect.bisect_right(_AC03_BOUNDS, outside)


class CurveBandShadow:
    """Virtual band selection only. Native target is never altered or acknowledged."""
    def __init__(self, margin=.1, up=120, down=180, max_gap=65, raw_cap=None):
        if not all(_ac03_num(v) for v in (margin, up, down, max_gap)) or not (
                0 <= margin < 1 and up > 0 and down > 0 and max_gap > 0):
            raise ValueError('invalid shadow policy')
        if raw_cap is not None and (not _ac03_num(raw_cap) or raw_cap < max(up, down)):
            raise ValueError('invalid raw persistence cap')
        self.margin, self.up, self.down, self.max_gap = margin, up, down, max_gap
        self.raw_cap = raw_cap
        self.reset()

    def reset(self):
        self.context = self.band = self.last = self.pending = self.since = None
        self.source_since = self.last_source = None
        self.virtual = None
        self.clear_raw_candidate()

    def clear_raw_candidate(self):
        self.raw_pending = self.raw_since = self.raw_source_since = None

    def clear_candidate(self):
        self.pending = self.since = self.source_since = None

    def block(self, reason, *, reseed=False):
        if reseed:
            self.reset()
        else:
            self.clear_candidate()
            self.clear_raw_candidate()
        return {'reason': reason, 'shadow_target': self.virtual, 'candidate': None,
                'write_authorized': False}

    def step(self, now, outside, points, *, source_stamp, context, eligible):
        if not _ac03_num(now) or (self.last is not None and now <= self.last):
            return self.block('invalid_or_duplicate_clock')
        gap = self.last is not None and now-self.last > self.max_gap
        self.last = now
        if eligible is not True:
            return self.block('blocked')
        try:
            points = _ac03_points(points)
            raw_idx = _ac03_raw_band(outside)
        except (ValueError, TypeError):
            return self.block('invalid_curve', reseed=True)
        if not _ac03_num(source_stamp):
            return self.block('invalid_source', reseed=True)
        # Research envelope only; not a manufacturer operating limit.
        if not 30 <= points[raw_idx] <= 35:
            return self.block('outside_research_envelope', reseed=True)
        ctx = (context, points)
        if self.context != ctx or gap or self.band is None:
            self.context, self.band, self.virtual = ctx, raw_idx, points[raw_idx]
            self.last_source = source_stamp
            self.clear_candidate()
            self.clear_raw_candidate()
            return self._result('reseed_after_gap' if gap else 'seed', raw_idx, raw_idx)
        if self.last_source is not None and source_stamp < self.last_source:
            return self.block('source_clock_reversed', reseed=True)
        self.last_source = source_stamp
        # Escape a persistent mismatch even inside the Schmitt deadband.
        # Cap counts only uninterrupted eligible observations of the SAME raw
        # band and requires a newer original outdoor sample (not a cache read).
        if points[raw_idx] == self.virtual:
            self.clear_raw_candidate()
        elif self.raw_pending != raw_idx:
            self.raw_pending, self.raw_since = raw_idx, now
            self.raw_source_since = source_stamp
        dest = self.band
        while dest > 0 and outside < _AC03_BOUNDS[dest-1]-self.margin:
            dest -= 1
        while dest < len(_AC03_BOUNDS) and outside >= _AC03_BOUNDS[dest]+self.margin:
            dest += 1
        want = points[dest]
        if not 30 <= want <= 35:
            return self.block('outside_research_envelope', reseed=True)
        changed = False
        if want == self.virtual:
            self.band = dest
            self.clear_candidate()
            reason = 'hold_band'
        else:
            if dest != self.pending:
                self.pending, self.since, self.source_since = dest, now, source_stamp
            hold = self.up if want > self.virtual else self.down
            # Distinct primary outdoor observation required; elapsed time alone
            # cannot authorize a virtual transition.
            changed = now-self.since >= hold and source_stamp > self.source_since
            reason = 'shadow_band_changed' if changed else 'waiting_for_persistence'
        if (not changed and self.raw_cap is not None and self.raw_pending is not None
                and now-self.raw_since >= self.raw_cap
                and source_stamp > self.raw_source_since):
            dest, want = raw_idx, points[raw_idx]
            changed, reason = True, 'raw_persistence_cap'
        if changed:
            self.band, self.virtual = dest, want
            self.clear_candidate()
            self.clear_raw_candidate()
        return self._result(reason, raw_idx, dest, candidate=want if changed else None)

    def _result(self, reason, raw_idx, dest, candidate=None):
        return {'reason': reason, 'raw_band': raw_idx, 'candidate_band': dest,
                'shadow_band': self.band, 'shadow_target': self.virtual,
                'candidate': candidate, 'write_authorized': False}


def _ac03_observe(runtime, now):
    """Called under Runtime.lock by tick. Does not use any existing writers."""
    try:
        if not hasattr(runtime, '_ac03_shadow'):
            runtime._ac03_shadow = CurveBandShadow(raw_cap=300)
            runtime._ac03_comparators = {
                'time_only': CurveBandShadow(margin=0),
                'hysteresis_unbounded': CurveBandShadow(),
            }
            runtime._ac03_frames = None
        shadow = runtime._ac03_shadow
        comparators = runtime._ac03_comparators
        def publish(result, **meta):
            runtime._ac03_status = dict(result, **meta, observed_at=now,
                                        diagnostic_only=True)
        def stop(reason, reseed=False, **meta):
            variants = {k:v.block(reason, reseed=reseed) for k,v in comparators.items()}
            publish(shadow.block(reason, reseed=reseed), variants=variants, **meta)
        with runtime.frames_lock:
            frames = dict(runtime.frames)
        sample, zone, native, _ = runtime.snapshot(frames)
        stamps = tuple(frames[k][0] for k in ('R101', 'R141', 'R201', 'R241'))
        if runtime._ac03_frames is not None and not all(
                a > b for a,b in zip(stamps, runtime._ac03_frames)):
            stop('no_new_complete_frame_set')
            return
        runtime._ac03_frames = stamps
        if runtime.control != 'auto' or zone != 'normal':
            stop('wrong_owner_or_zone', True)
            return
        cfg = runtime.curve_settings()
        if not isinstance(cfg, dict) or cfg.get('mode') != 'manual' or runtime.g.get('heatingcurve') != 'manual':
            stop('not_manual_curve', True)
            return
        points = _ac03_points(cfg['points'])
        # The native manual calculator indexes hcman, not the editor object.
        # Refuse disagreement with the actual in-memory curve table.
        actual_points = _ac03_points([float(x) for x in runtime.g['hcman']])
        if points != actual_points:
            stop('curve_config_mismatch', True)
            return
        # Copy the primary row before validating it, so a change of source or
        # timestamp with the same temperature cannot mix generations.
        row = dict(runtime.g['_temp_primary']['outtemp'])
        outdoor = runtime.fresh_room_sensor('outtemp', _ac03_time.time())
        if outdoor is None:
            stop('outdoor_stale', True)
            return
        raw = points[_ac03_raw_band(outdoor)]
        meta = {'raw_base': raw, 'native_curve': native, 'confirmed_r101': sample.target,
                'outside': outdoor}
        if (sample.fresh is not True or sample.heating is not True or
                not runtime.flag(runtime.raw('pch')) or not runtime.gpio('heatdemandpin') or
                any(flag is not False for flag in (sample.defrost, sample.dhw, sample.override)) or
                type(sample.error) is not int or sample.error != 0 or
                runtime.pending is not None):
            stop('protected_or_pending', **meta)
            return
        if not all(_ac03_num(x) for x in (sample.hz, sample.requested_hz, native, sample.target)):
            stop('invalid_readback', **meta)
            return
        if min(sample.hz, sample.requested_hz) <= 0:
            stop('not_running', **meta)
            return
        if abs(raw-native) > .11 or abs(native-sample.target) > .11:
            stop('native_target_not_confirmed', **meta)
            return
        # fresh_room_sensor validates original timestamp/status; recheck source
        # and value after snapshot to avoid mixing sensor generations.
        if row.get('src') not in ('ds18b', 'ha', 'tao') or abs(float(row['value'])-outdoor) > .11:
            stop('source_changed_or_unknown', True, **meta)
            return
        stamp = float(row['ts'])
        if (runtime.fresh_room_sensor('outtemp', _ac03_time.time()) != outdoor
                or dict(runtime.g['_temp_primary']['outtemp']) != row):
            stop('source_changed_or_unknown', True, **meta)
            return
        context = (runtime.control, zone, cfg['mode'], row['src'],
                   str(runtime.g.get('outsidetemp', '')), str(runtime.g.get('outsidesensor', '')),
                   cfg['slope'],cfg['shift'],cfg['gain'])
        result = shadow.step(now, outdoor, points, source_stamp=stamp,
                             context=context, eligible=True)
        variants = {k:v.step(now, outdoor, points, source_stamp=stamp,
                            context=context, eligible=True) for k,v in comparators.items()}
        publish(result, variants=variants, policy='hysteresis_0.1K_cap_300s', **meta)
    except Exception:
        # This observer must never stop the existing regulator or serial path.
        try:
            runtime._ac03_shadow.reset()
            for v in getattr(runtime, '_ac03_comparators', {}).values():
                v.reset()
            runtime._ac03_status = {'reason':'observer_unavailable', 'observed_at':now,
                                    'write_authorized':False, 'diagnostic_only':True}
        except Exception:
            pass


def _ac03_view(runtime):
    try:
        value = dict(runtime._ac03_status)
        age = _ac03_time.monotonic()-value['observed_at']
        if not 0 <= age <= 65:
            raise ValueError('stale')
        value['age_s'] = round(age, 1)
        return value
    except Exception:
        return {'reason':'no_recent_observation', 'write_authorized':False,
                'diagnostic_only':True}
