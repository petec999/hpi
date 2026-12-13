#!/usr/bin/env python3
"""Attended v0.6.1 rollout with a normal CO pause, never a power cut.
Uses pinned maintenance helpers and the host-validated candidate. Restore CO
before requiring native active-circuit evidence or upgrading the exporter.
"""
import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import signal
import sys
import time
import types

sys.dont_write_bytecode = True
PINS = {
    'install-unified-v061.py': 'f00c8290dfbf9c478abf9df9790dc67d23911bd3cfcba7637cde5cff47ca2b55',
    'install-unified-shadow-v02-ha-pause.py': 'fc708921310bba5cd73e2e7e75ab451ca403fa9aeaad57ec0acf8168db210162',
    'install-unified-shadow-v02-pause.py': '552d55fddb48647bd458456ba356b2e2f10cb1af636e96efab01833f0b78a6eb',
}


def need(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def load(here, name):
    path=here/name
    need(path.is_file() and not path.is_symlink(),'missing pinned helper: '+name)
    raw=path.read_bytes()
    need(hashlib.sha256(raw).hexdigest()==PINS[name],'helper SHA256 mismatch: '+name)
    m=types.ModuleType(name.replace('-','_').removesuffix('.py'))
    m.__file__=str(path)
    exec(compile(raw,str(path),'exec'),m.__dict__)
    return m


def run(r,p,base,helper,external,apply):
    raw,st=base.read_main();old,_=r.read_export()
    stage,new,exp=r.candidates(p,raw,old)
    r.run(p,base,False,0)
    if not apply:
        return 0
    if stage!='both':
        # Never restart an already updated main just to retry its exporter.
        return r.run(p,base,True,0)
    panel=helper.Panel()
    helper.can_pause(base,panel)
    page=panel.get('/v2/','text/html').decode('utf-8')
    need(helper.re.search(r'<meta name="wv-csrf" content="([0-9a-f]{64})">',page) is not None,
         'authenticated control unavailable')
    original_idle=base.require_idle
    def idle():
        need(r.read_export()[0]==old,'exporter changed during maintenance')
        return external.require_external_off(helper,base,panel)
    attempted=False
    try:
        need(base.read_main()[0]==raw and r.read_export()[0]==old,'source changed before pause')
        base.require_idle=idle
        print('Requesting normal CO OFF; waiting for fresh zero-frequency evidence.',flush=True)
        attempted=True
        panel.set_co('off','on')
        deadline=time.monotonic()+240
        while True:
            need(base.read_main()[0]==raw and r.read_export()[0]==old,'source changed while waiting')
            try:
                idle();break
            except base.Blocked:
                need(time.monotonic()<deadline,'CO OFF evidence timeout; no restart')
                time.sleep(3)
        # The reviewed v0.2 backup/install/rollback transaction. Its native
        # health check works with CO OFF; no active-circuit observer gate here.
        base.install(raw,new,st)
    finally:
        base.require_idle=original_idle
        if attempted:
            try:
                helper.restore(panel)
            except BaseException:
                print('CO_RESTORE_REQUIRED: enable CO in HA and verify readback.',file=sys.stderr,flush=True)
                raise
    need(r.sha(base.read_main()[0])==r.NEW_MAIN,'main candidate not installed')
    # CO has been restored. Do not restart or roll back main while heating.
    # Fresh active-circuit evidence may be delayed by native restart protection.
    deadline=time.monotonic()+180
    while True:
        try:
            r.probe(base,exp,True);break
        except (RuntimeError,ValueError,r.subprocess.TimeoutExpired):
            if time.monotonic()>=deadline:
                print('PARTIAL: main installed, CO restored; native evidence not yet confirmed. Retry ordinary installer.',flush=True)
                return 3
            time.sleep(5)
    return r.run(p,base,True,0)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--apply-with-co-pause',action='store_true')
    a=ap.parse_args()
    here=Path(__file__).resolve().parent
    r=load(here,'install-unified-v061.py')
    p=r.load(here/'preflight-unified-v061-standalone.py',r.PREFLIGHT_PIN,'reviewed_preflight')
    base=r.load(here/'install-unified-shadow-v02.py',r.BASE_PIN,'reviewed_maintenance')
    helper=load(here,'install-unified-shadow-v02-pause.py')
    external=load(here,'install-unified-shadow-v02-ha-pause.py')
    if not a.apply_with_co_pause:
        return run(r,p,base,helper,external,False)
    need(os.geteuid()==0,'apply requires root')
    with open(base.LOCK,'a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return run(r,p,base,helper,external,True)


if __name__=='__main__':
    def interrupted(signum,frame):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupted)
    signal.signal(signal.SIGHUP,interrupted)
    try:
        sys.exit(main())
    except (Exception,KeyboardInterrupt) as exc:
        print('STOP:',str(exc)[:300],file=sys.stderr,flush=True);sys.exit(1)
