"""Additive Unified native evidence v1. No actuator, polling or durable writes.

The caller is the original DiagnosticAdvisors.capture after its existing
frame/target gates. Never recover a clock or owner from Recorder values.
"""
from collections.abc import Mapping
from math import isfinite
from uuid import uuid4

FIELD = 'native_provenance_v1'
FRAMES = ('R101', 'R141', 'R201', 'R241')
COLUMNS = ('at', 'mono', 'status', 'reason', 'owner', 'preset', 'flimit',
           'r101_target_c', 'native_curve_c', 'snapshot_mono',
           'r101_mono', 'r141_mono', 'r201_mono', 'r241_mono')
OWNERS = frozenset(('auto','shadow','legacy','manual','experiment'))
PRESETS = frozenset(('quiet','eco','turbo'))
MAX_AGE = 86400
MAX_ROWS = 2880
MAX_GAP = 65
FRAME_AGE = 60
FRAME_SKEW = 15
CLOCK_TOL = 5
TARGET_TOL = .11
OPTIONAL = frozenset(('indoor_unconfirmed','meter_unconfirmed','refrigerant_unavailable'))
SOURCE = 'DiagnosticAdvisors.capture/Runtime.snapshot/GetCHTemp(R101)'


def number(v):
    return type(v) in (float,int) and isfinite(v)


def new_session():
    # One opaque RAM generation per History object, not an identifier of the host.
    try:
        return uuid4().hex
    except Exception:
        return None


def empty(at, mono, reason='no_native_evidence'):
    return [at, mono, 'unconfirmed', reason] + [None]*(len(COLUMNS)-4)


def valid_fields(e):
    if not isinstance(e, Mapping):
        return False
    times = [e.get(k) for k in ('mono','snapshot_mono') + tuple(k.lower()+'_mono' for k in FRAMES)]
    if not all(number(v) and v >= 0 for v in times):
        return False
    mono, snapshot, *stamps = times
    target, curve = e.get('r101_target_c'), e.get('native_curve_c')
    return (e.get('status') == 'confirmed' and number(e.get('at')) and e['at'] > 0
            and e.get('reason') == 'same_native_frame_set'
            and e.get('owner') in OWNERS and e.get('preset') in PRESETS
            and type(e.get('flimit')) is bool
            and number(target) and number(curve) and 6 <= target <= 65
            and 6 <= curve <= 65 and abs(target-curve) <= TARGET_TOL+1e-8
            and 0 <= snapshot-mono <= CLOCK_TOL
            and all(0 <= mono-t <= FRAME_AGE for t in stamps)
            and all(0 <= snapshot-t <= FRAME_AGE for t in stamps)
            and max(stamps)-min(stamps) <= FRAME_SKEW)


def capture(sample, frames, snapshot, curve):
    """Use exactly the copied frames and snapshot already read by the native tick."""
    try:
        if sample.get('valid') is not True or set(frames) != set(FRAMES):
            return None
        if sample.get('target') != snapshot.target or sample.get('preset') != snapshot.mode:
            return None
        flimit = sample.get('flimit')
        if type(flimit) not in (int,bool) or flimit not in (0,1) or snapshot.relay != flimit:
            return None
        e = dict(at=sample['at'], mono=sample['mono'], status='confirmed',
                 reason='same_native_frame_set', owner=sample['owner'],
                 preset=sample['preset'], flimit=bool(flimit), r101_target_c=snapshot.target,
                 native_curve_c=curve, snapshot_mono=snapshot.now)
        e.update({k.lower()+'_mono': frames[k][0] for k in FRAMES})
        return e if valid_fields(e) else None
    except Exception:
        return None


def for_history(row, sample):
    """Cross-check history/sample identities; don't change the old row or any gate."""
    try:
        e = sample.get(FIELD)
        if (sample.get('valid') is True and valid_fields(e)
                and e['at'] == row.get('at') == sample.get('at')
                and e['mono'] == row.get('mono') == sample.get('mono')
                and e['r101_target_c'] == row.get('target') == sample.get('target')
                and row.get('phase') == sample.get('phase')
                and e['owner'] == sample.get('owner') and e['preset'] == sample.get('preset')
                and e['flimit'] == sample.get('flimit')):
            return [e[k] for k in COLUMNS]
    except Exception:
        pass
    return empty(row.get('at'), row.get('mono'))


def summarize(rows, session_id):
    """A separate, aligned section; legacy columns and data remain unchanged."""
    base = dict(schema=1, diagnostic_only=True, write_authorized=False,
                source=SOURCE, columns=list(COLUMNS))
    try:
        if not isinstance(session_id,str) or len(session_id)!=32 or any(c not in '0123456789abcdef' for c in session_id):
            raise ValueError('session')
        if len(rows)>MAX_ROWS:
            raise ValueError('size')
        timeline=[]
        for r in rows:
            e=r.get(FIELD)
            if not (isinstance(e,list) and len(e)==len(COLUMNS) and e[0]==r.get('at') and e[1]==r.get('mono')):
                e=empty(r.get('at'),r.get('mono'))
            timeline.append(list(e))
        return dict(base, status='available', session_id=session_id,
                    samples=len(timeline), timeline=timeline)
    except Exception:
        return dict(base, status='unavailable', reason='native_provenance_unavailable',
                    session_id=None, samples=0, timeline=[])
