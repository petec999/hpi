"""Read-only bridge from Recorder/Supervisor responses to shadow diagnostics."""
import argparse
from collections import Counter
from datetime import timedelta
import json
import re

from adaptive.recorder_quality import (
    COUNTERS, HISTORY, MEASUREMENTS, STEP, audit, num, timestamp,
)

RESTART = '[supervisor.docker.manager] Restarting homeassistant'
CORE_STATE = re.compile(r"\[supervisor\.homeassistant\.core\] Home Assistant Core state changed to APIState\(core_state='([^']+)'")


def restart_intervals(pages, start, end):
    """Use complete, unfiltered Supervisor pages and a RUNNING anchor.

    Page requests and responses are recorded by the caller. Missing history,
    an unresolved cursor or absent pre-window RUNNING anchor fails closed.
    """
    if not isinstance(pages, list) or not pages:
        raise ValueError('Supervisor pages missing')
    cursor = timestamp(pages[0]['request']['start_time'])
    if cursor > start:
        raise ValueError('Supervisor coverage starts too late')
    requested_end = timestamp(pages[0]['request']['end_time'])
    if requested_end < end:
        raise ValueError('Supervisor coverage ends too early')
    events = set()
    for i, page in enumerate(pages):
        req, res = page['request'], page['response']
        if (req.get('source') != ['supervisor'] or req.get('contains') is not None
                or req.get('level') not in (None, 'debug', 'info')
                or timestamp(req['start_time']) != cursor
                or timestamp(req['end_time']) != requested_end):
            raise ValueError('Invalid Supervisor pagination or filter')
        records = res.get('records')
        if not isinstance(records, list):
            raise ValueError('Supervisor records missing')
        for row in records:
            t, msg = timestamp(row['time']), row['message']
            if row.get('source') != 'supervisor' or not cursor <= t <= requested_end:
                raise ValueError('Record outside Supervisor coverage')
            state = CORE_STATE.search(msg)
            if RESTART in msg:
                events.add((t, 'restart'))
            elif state:
                events.add((t, 'running' if state[1] == 'RUNNING' else 'not_running'))
        nxt = res.get('next_start_time')
        if nxt:
            nxt = timestamp(nxt)
            if not cursor < nxt <= requested_end or i == len(pages)-1:
                raise ValueError('Unresolved Supervisor cursor')
            cursor = nxt
        elif i != len(pages)-1:
            raise ValueError('Unexpected Supervisor page after end')
    open_at, anchored, result = None, False, []
    for t, kind in sorted(events):
        if kind == 'running':
            if t <= start:
                anchored = True
            if open_at is not None and t > open_at:
                result.append(dict(start=open_at.isoformat(), end=t.isoformat()))
                open_at = None
        elif open_at is None:
            open_at = t
    if not anchored:
        raise ValueError('No verified RUNNING anchor before audit')
    if open_at is not None and open_at < end:
        result.append(dict(start=open_at.isoformat(), end=None))
    return result


def combine(responses, field, aliases):
    """Normalize actual call_action response objects, without fabricating data."""
    result = {key: [] for key in aliases}
    for response in responses:
        obj = response.get('response', {}).get(field)
        if not isinstance(obj, dict):
            raise ValueError('Invalid Recorder '+field+' response')
        for key, entity in aliases.items():
            rows = obj.get(entity, [])
            if not isinstance(rows, list):
                raise ValueError('Invalid Recorder series: '+key)
            result[key].extend(rows)
    return result


def assemble(bundle):
    """Translate collected data with two pre-roll windows and one predecessor."""
    start, end, as_of = (timestamp(bundle[k]) for k in ('start', 'end', 'as_of'))
    if end-start != 12*STEP or end > as_of:
        raise ValueError('Exactly 12 closed reporting windows required')
    warm = start-2*STEP
    aliases = bundle['aliases']
    required = COUNTERS+MEASUREMENTS+HISTORY
    if (set(aliases) != set(required) or any(not isinstance(aliases[k], str)
            or not aliases[k] for k in required) or len(set(aliases.values())) != len(required)):
        raise ValueError('Incomplete or ambiguous entity mapping')
    restarts = restart_intervals(bundle['supervisor_pages'], warm, end)
    stats = combine(bundle['statistics_responses'], 'statistics', {k: aliases[k] for k in COUNTERS+MEASUREMENTS})
    history = combine(bundle['history_responses'], 'history', {k: aliases[k] for k in HISTORY})
    # The preceding state is essential to validate the first pre-roll counter.
    # Its absence must not be hidden by the gate's optional predecessor check.
    predecessor = warm-STEP
    for k in COUNTERS[:-1]:
        if not any(timestamp(r['start']) == predecessor and num(r.get('state')) for r in stats[k]):
            raise ValueError('Missing pre-roll counter predecessor: '+k)
    return dict(start=warm.isoformat(), end=end.isoformat(), as_of=as_of.isoformat(),
                core_log_complete=True, core_restarts=restarts, statistics=stats, history=history)


def collect(bundle):
    """Execute the pinned filter and publish only the requested hour."""
    start = timestamp(bundle['start'])
    result = audit(assemble(bundle))
    rows = [r for r in result['rows'] if timestamp(r['start']) >= start]
    if len(rows) != 12:
        raise ValueError('Incomplete reporting hour')
    selected = [r for r in rows if r['cop_eligible']]
    energy = [r['liw_kwh'] for r in rows if r['liw_kwh'] is not None]
    selected_e = sum(r['liw_kwh'] for r in selected)
    cop = sum(r['net_heat_kwh'] for r in selected)/selected_e if selected_e else None
    return dict(diagnostic_only=True, write_authorized=False, rows=rows,
                direct_meter_complete=len(energy)==12,
                direct_meter_kwh=sum(energy) if len(energy)==12 else None,
                partial_direct_meter_kwh=sum(energy) if len(energy)!=12 and energy else None,
                eligible_windows=len(selected), selected_windows_cop=cop,
                complete_cop_period=len(selected)==12, hour_cop=cop if len(selected)==12 else None,
                excluded_reasons=dict(Counter(issue for r in rows for issue in r['issues'])))


def qualify_curve_rows(rows, quality):
    """A veto only: never promote any previously unconfirmed flag."""
    by_end = {}
    if quality.get('diagnostic_only') is True and quality.get('write_authorized') is False:
        for row in quality['rows']:
            end = timestamp(row['end']).timestamp()
            if end in by_end:
                raise ValueError('Duplicate audited window')
            by_end[end] = row
    result = []
    for row in rows:
        copy = dict(row)
        q = by_end.get(row.get('at')) if num(row.get('at')) else None
        copy['energy_confirmed'] = bool(row.get('energy_confirmed') is True and q is not None
                                        and q.get('cop_eligible') is True)
        result.append(copy)
    return result


def evaluate_shadow(bundle, rows, now, upper_limit_c):
    from adaptive.comfort_curve_shadow import evaluate_event_sensitivity
    quality = collect(bundle)
    shadow = evaluate_event_sensitivity(qualify_curve_rows(rows, quality), now, upper_limit_c)
    return dict(audit=quality, shadow=shadow, diagnostic_only=True, write_authorized=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', help='Local JSON bundle; no network calls')
    args = parser.parse_args()
    with open(args.input, encoding='utf-8') as stream:
        bundle = json.load(stream)
    print(json.dumps(collect(bundle), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
