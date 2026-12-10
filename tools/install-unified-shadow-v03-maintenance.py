#!/usr/bin/env python3
"""Install pinned passive v0.3 at verified idle, or with an attended HA CO pause.
Never writes CO controls; the operator restores CO after a confirmed service restart.
"""
import fcntl
import hashlib
import os
from pathlib import Path
import signal
import sys
import time
import types

PINS = {
    'install-unified-shadow-v03.py': '9fc6a7ac28cbc217b1de170c1c206f9847c59accce2933d1ee3483dd255e5ab7',
    'install-unified-shadow-v02-ha-pause.py': 'fc708921310bba5cd73e2e7e75ab451ca403fa9aeaad57ec0acf8168db210162',
}


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def load(name):
    path = Path(__file__).resolve().with_name(name)
    require(path.is_file() and not path.is_symlink(), 'Missing pinned helper: ' + name)
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == PINS[name], 'Helper SHA256 mismatch: ' + name)
    mod = types.ModuleType(name.replace('-', '_').removesuffix('.py'))
    mod.__file__ = str(path)
    exec(compile(raw, str(path), 'exec'), mod.__dict__)
    return mod


def run(v03, external, base):
    with open(base.LOCK, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        raw, st = base.read_main()
        candidate, runtime = v03.make_plan(base, raw)
        v03.validate(base, candidate, runtime)
        print('Current SHA256:', base.sha(raw), flush=True)
        print('Candidate SHA256:', base.sha(candidate), flush=True)
        if candidate == raw:
            print('Already installed; no restart required.', flush=True)
            return 0
        try:
            base.require_idle()
            base.install(raw, candidate, st)
        except base.Blocked as exc:
            # This exact pre-stop deferral is the only permitted fallback.
            if not str(exc).startswith('Waiting for verified natural idle'):
                raise
        else:
            print('INSTALLED Unified Adaptive Shadow v0.3; verify report history.', flush=True)
            return 0
        require(base.read_main()[0] == raw, 'Source changed during maintenance preparation')
        helper = external.load_pause(Path(__file__).resolve().with_name('install-unified-shadow-v02-pause.py'))
        panel = helper.Panel()
        helper.can_pause(base, panel)
        base.require_idle = lambda: external.require_external_off(helper, base, panel)
        print('READY_FOR_HA_CO_OFF: operator may now turn CO off in HA.', flush=True)
        deadline = time.monotonic() + 240
        try:
            while True:
                require(base.read_main()[0] == raw, 'Application changed while waiting')
                try:
                    base.require_idle()
                    break
                except base.Blocked:
                    require(time.monotonic() < deadline, 'No verified CO OFF within 240 seconds; no restart')
                    time.sleep(3)
            base.install(raw, candidate, st)
            print('INSTALLED Unified Adaptive Shadow v0.3; verify report history.', flush=True)
            return 0
        finally:
            print('CO_RESTORE_REQUIRED: restore CO ON in Home Assistant and confirm readback.', flush=True)


def main():
    require(sys.argv[1:] == ['--apply-with-ha-pause'] and os.geteuid() == 0,
            'Run as root with --apply-with-ha-pause')
    v03 = load('install-unified-shadow-v03.py')
    external = load('install-unified-shadow-v02-ha-pause.py')
    return run(v03, external, v03.load_base())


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
