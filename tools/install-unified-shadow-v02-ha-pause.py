#!/usr/bin/env python3
"""Install the pinned Unified Shadow v0.2 with an externally controlled CO pause.
The Home Assistant operator owns CO OFF/ON. No HTTP control writes are used.
"""
import fcntl
import hashlib
import os
from pathlib import Path
import signal
import sys
import time
import types

PAUSE_SHA = '552d55fddb48647bd458456ba356b2e2f10cb1af636e96efab01833f0b78a6eb'


def load_pause(path):
    if path.is_symlink() or not path.is_file():
        raise RuntimeError('Missing original pause helper')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != PAUSE_SHA:
        raise RuntimeError('Pause helper SHA256 mismatch')
    helper = types.ModuleType('unified_external_pause_helper')
    helper.__file__ = str(path)
    exec(compile(raw, str(path), 'exec'), helper.__dict__)
    return helper


def require_external_off(helper, mod, panel):
    inv, rows = helper.journal(mod)
    if not helper.co_off_evidence(mod, rows, time.monotonic()):
        raise mod.Blocked('Waiting for CO OFF and three fresh zero-frequency samples')
    state = panel.read()
    c, v = state.get('controls', {}), state.get('values', {})
    a = state.get('adaptive', {})
    if not (helper.fresh_panel(state) and c.get('pch') == 'off'
            and c.get('pdhw') == 'off' and v.get('defrost') is False
            and all(mod.number(v.get(k)) and v[k] == 0 for k in ('fact', 'fset'))
            and a.get('fault', 'missing') is None and a.get('pending') is False):
        raise mod.Blocked('Waiting for independent CO OFF panel readback')
    helper.need(mod.invocation() == inv, 'Service changed during maintenance check')
    return inv


def run(helper, mod, panel):
    with open(mod.LOCK, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        raw, st = mod.read_main()
        candidate, runtime = mod.make_plan(raw)
        mod.validate_service_python(candidate, runtime)
        if candidate == raw:
            print('Already installed; no pause or restart required.', flush=True)
            return 0
        helper.can_pause(mod, panel)
        mod.require_idle = lambda: require_external_off(helper, mod, panel)
        print('Candidate SHA256:', mod.sha(candidate), flush=True)
        print('READY_FOR_HA_CO_OFF: operator may now turn CO off in HA.', flush=True)
        deadline = time.monotonic() + 240
        try:
            while True:
                helper.need(mod.read_main()[0] == raw, 'Application changed while waiting')
                try:
                    mod.require_idle()
                    break
                except mod.Blocked:
                    if time.monotonic() >= deadline:
                        raise RuntimeError('No verified CO OFF within 240 seconds; no restart')
                    time.sleep(3)
            mod.install(raw, candidate, st)
            return 0
        finally:
            # External operator, not this script, controls the HA switch.
            print('CO_RESTORE_REQUIRED: restore CO ON in Home Assistant and confirm readback.', flush=True)


def main():
    if sys.argv[1:] != ['--apply-after-ha-co-off'] or os.geteuid() != 0:
        raise RuntimeError('Run as root with --apply-after-ha-co-off')
    helper = load_pause(Path(__file__).resolve().with_name('install-unified-shadow-v02-pause.py'))
    mod = helper.load_base()
    return run(helper, mod, helper.Panel())


if __name__ == '__main__':
    def interrupted(signum, frame):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    try:
        sys.exit(main())
    except (Exception, KeyboardInterrupt) as exc:
        print('STOP:', str(exc), file=sys.stderr, flush=True)
        sys.exit(1)
