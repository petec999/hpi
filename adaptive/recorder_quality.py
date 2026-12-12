"""Passive five-minute Recorder quality gate. No HA calls or actuator access."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from math import isfinite

STEP = timedelta(minutes=5)
COUNTERS = ('liw', 'integrator', 'gross', 'taken', 'net')
MEASUREMENTS = ('power_kw', 'fact', 'fset', 'two', 'twi', 'target')
HISTORY = ('mode', 'flimit', 'defrost', 'dhw')


def timestamp(value):
    t = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if t.utcoffset() is None:
        raise ValueError('Offset-aware timestamp required')
    return t.astimezone(timezone.utc)


def num(v):
    return type(v) in (float, int) and isfinite(v)


def index(rows):
    out = {}
    for r in rows:
        a, b = timestamp(r['start']), timestamp(r['end'])
        if b-a != STEP or a.timestamp() % 300 or a in out:
            raise ValueError('Invalid or duplicate statistics window')
        out[a] = r
    return out


def states_for(rows, a, b, allowed=None):
    """Return states only with exactly continuous, valid coverage."""
    spans = sorted((max(a, timestamp(r['start'])), min(b, timestamp(r['end'])), r['state'])
                   for r in rows if timestamp(r['start']) < b and timestamp(r['end']) > a)
    cursor, values = a, set()
    for start, end, state in spans:
        if (start != cursor or end <= start or not isinstance(state, str)
                or state.strip() in ('', 'unknown', 'unavailable')
                or (allowed is not None and state not in allowed)):
            return None
        cursor = end
        values.add(state)
    return values if cursor == b and values else None


def room_quality(value, *, source_verified=False, retained_allowed=False,
                 device_report_verified=False, restored_unconfirmed=False):
    """Keep event-held comfort separate from fresh physical device reports."""
    if (not num(value) or not -10 < value < 45 or source_verified is not True
            or restored_unconfirmed is not False):
        return {'status': 'unconfirmed', 'comfort_allows_review': False}
    status = ('device_report' if device_report_verified is True else
              'event_held' if retained_allowed is True else 'unconfirmed')
    return {'status': status, 'value_c': value,
            'comfort_allows_review': status != 'unconfirmed' and value > 19.5}


def audit(data):
    """Require closed aligned windows and explicit Supervisor log coverage.

    Keys are generic aliases, not installed entity IDs. All units kWh/kW/Hz/C.
    Tolerances are research flags, never controller settings. No imputation.
    """
    a, end = timestamp(data['start']), timestamp(data['end'])
    if a.timestamp() % 300 or end.timestamp() % 300 or not a < end <= a+timedelta(days=1):
        raise ValueError('Use aligned closed windows of at most 24 hours')
    if data.get('core_log_complete') is not True:
        raise ValueError('Supervisor log coverage not confirmed')
    as_of = timestamp(data['as_of'])
    if end > as_of:
        raise ValueError('Open/future windows')
    stats = {k: index(data.get('statistics', {}).get(k, []))
             for k in COUNTERS+MEASUREMENTS}
    history = data.get('history', {})
    restarts = [(timestamp(r['start']), timestamp(r['end']) if r.get('end') else as_of)
                for r in data['core_restarts']]
    if any(b <= a for a, b in restarts):
        raise ValueError('Invalid restart interval')
    rows, streak = [], 0
    while a < end:
        b = a+STEP
        issues = []
        values = {k: stats[k].get(a, {}).get('change') for k in COUNTERS}
        measurements = {k: stats[k].get(a, {}).get('mean') for k in MEASUREMENTS}
        for k, v in values.items():
            state_value = stats[k].get(a, {}).get('state')
            if not num(v) or not num(state_value) or (k != 'net' and (v < 0 or state_value < 0)):
                issues.append('invalid_counter:'+k)
        for k, v in measurements.items():
            r = stats[k].get(a, {})
            lo, hi = r.get('min'), r.get('max')
            if not all(num(x) for x in (v, lo, hi)):
                issues.append('missing_measurement:'+k)
            elif lo > v+1e-6 or v > hi+1e-6:
                issues.append('inconsistent_measurement:'+k)
        # Cross-check monotonic counter state transitions, where available.
        for k in COUNTERS[:-1]:
            prev, curr = stats[k].get(a-STEP, {}), stats[k].get(a, {})
            if num(prev.get('state')) and num(curr.get('state')) and num(values[k]):
                delta = curr['state']-prev['state']
                if delta < -1e-6 or abs(delta-values[k]) > .002:
                    issues.append('counter_discontinuity:'+k)
        if any(s < b and e > a for s, e in restarts):
            issues.append('core_restart')
        state = {k: states_for(history.get(k, []), a, b, None if k == 'mode' else {'on', 'off'})
                 for k in HISTORY}
        for k, v in state.items():
            if v is None:
                issues.append('history_gap:'+k)
        e, p = values['liw'], measurements['power_kw']
        if num(e) and e >= 0:
            if num(values['integrator']) and abs(e-values['integrator']) > max(.005, .05*e):
                issues.append('electric_integrator_mismatch')
            if num(p) and (p < 0 or abs(e-p/12) > max(.010, .10*e)):
                issues.append('derived_power_mismatch')
        net = values['gross']-values['taken'] if all(num(values[k]) for k in ('gross','taken')) else None
        if num(net) and num(values['net']) and abs(net-values['net']) > .002:
            issues.append('heat_net_mismatch')
        if issues:
            streak = 0
        else:
            streak += 1
            if streak < 2:
                issues.append('recovery_confirmation_pending')
        phase = ('unknown' if 'core_restart' in issues or any(v is None for v in state.values()) else
                 'defrost' if 'on' in state['defrost'] else
                 'dhw' if 'on' in state['dhw'] else 'other')
        fact_min, fset_min = (stats[k].get(a, {}).get('min') for k in ('fact','fset'))
        if (phase == 'other' and num(fact_min) and num(fset_min)
                and min(fact_min, fset_min) >= 20):
            phase = 'active_co_candidate'  # not proof of heat demand or uninterrupted CO
        eligible = not issues and num(e) and e > 0 and num(net)
        rows.append(dict(start=a.isoformat(), end=b.isoformat(), issues=issues, phase=phase,
                         liw_kwh=e if num(e) and e >= 0 and not any(x in issues for x in ('counter_discontinuity:liw','invalid_counter:liw')) else None,
                         net_heat_kwh=net, cop_eligible=eligible))
        a = b
    eligible = [r for r in rows if r['cop_eligible']]
    clean_e = sum(r['liw_kwh'] for r in eligible)
    direct = [r['liw_kwh'] for r in rows if r['liw_kwh'] is not None]
    return dict(diagnostic_only=True, write_authorized=False, rows=rows,
                direct_meter_complete=len(direct)==len(rows), direct_meter_kwh=sum(direct) if direct else None,
                eligible_windows=len(eligible), complete_cop_period=len(eligible)==len(rows),
                selected_windows_cop=sum(r['net_heat_kwh'] for r in eligible)/clean_e if clean_e else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', help='Local JSON snapshot, no network access')
    args = parser.parse_args()
    with open(args.input, encoding='utf-8') as stream:
        print(json.dumps(audit(json.load(stream)), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
