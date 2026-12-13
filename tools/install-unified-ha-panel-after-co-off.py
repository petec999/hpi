#!/usr/bin/env python3
"""Install the exact host-validated Unified HA panel with manual CO OFF.
No actuator commands. Operator restores CO in HA after completion or abort.
Use the reviewed maintenance guard, native health check and rollback.
"""
import argparse
import fcntl
import hashlib
from pathlib import Path
import signal
import subprocess
import sys
import time
import types
import json
import os

sys.dont_write_bytecode=True
PINS={
    'install-unified-ha-panel-v01.py':'4c9b071dde0b58bd525a6b46b1b91f8ca2fcd2099a1dbcc994ab7859cfa087ec',
    'install-unified-shadow-v02-pause.py':'552d55fddb48647bd458456ba356b2e2f10cb1af636e96efab01833f0b78a6eb',
    'install-unified-shadow-v02-ha-pause.py':'fc708921310bba5cd73e2e7e75ab451ca403fa9aeaad57ec0acf8168db210162',
}
CANDIDATE='a2ea3c5980626016be0119341aa181d4f700a1aa97307d68204f6722845e80a4'

def need(ok,reason):
    if not ok: raise RuntimeError(reason)

def load(name):
    p=Path(__file__).resolve().with_name(name)
    need(p.is_file() and not p.is_symlink(),'missing pinned helper: '+name)
    raw=p.read_bytes()
    need(hashlib.sha256(raw).hexdigest()==PINS[name],'helper checksum mismatch: '+name)
    m=types.ModuleType(name.replace('-','_').removesuffix('.py'))
    m.__file__=str(p)
    exec(compile(raw,str(p),'exec'),m.__dict__)
    return m

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--apply-after-co-off',action='store_true')
    a=ap.parse_args()
    ui=load('install-unified-ha-panel-v01.py')
    helper=load('install-unified-shadow-v02-pause.py')
    external=load('install-unified-shadow-v02-ha-pause.py')
    base=ui.load_base()
    raw,st=base.read_main()
    candidate,info=ui.plan(raw)
    need(ui.sha(candidate)==CANDIDATE,'candidate differs from approved host dry-run')
    subprocess.run([str(base.PYTHON),'-I','-B','-c','import sys;compile(sys.stdin.buffer.read(),"reviewed_candidate","exec")'],
                   input=candidate,check=True,timeout=40)
    print(json.dumps(info,indent=2),flush=True)
    if not a.apply_after_co_off:return 0
    need(os.geteuid()==0,'root required')
    with open(base.LOCK,'a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        panel=helper.Panel()
        state=panel.read()
        need(helper.fresh_panel(state) and state.get('controls',{}).get('pch')=='off'
             and state.get('controls',{}).get('pdhw')=='off','manual CO OFF and DHW OFF not confirmed')
        original=base.require_idle
        def idle():
            return external.require_external_off(helper,base,panel)
        try:
            base.require_idle=idle
            deadline=time.monotonic()+240
            while True:
                need(base.read_main()[0]==raw,'source changed while waiting')
                try:
                    idle()
                    break
                except base.Blocked:
                    need(time.monotonic()<deadline,'CO OFF evidence timeout; no restart')
                    time.sleep(3)
            base.install(raw,candidate,st)
        finally:
            base.require_idle=original
        need(ui.sha(base.read_main()[0])==CANDIDATE,'installed checksum mismatch')
        # Read only; the user may restore CO regardless of panel HOLD.
        try:
            result=json.loads(panel.get('/v2/api/unified-ha-analysis','application/json'))
            need(isinstance(result,dict) and result.get('diagnostic_only') is True
                 and result.get('write_authorized') is False
                 and result.get('intervention_authorized') is False,'panel contract')
            print(json.dumps(dict(status='installed_panel_response_confirmed',
                main_sha256=CANDIDATE,available=result.get('available'),
                reason=result.get('reason'),supervisor=result.get('supervisor_coverage_confirmed'),
                device_commands=False)),flush=True)
        except Exception as exc:
            print(json.dumps(dict(status='installed_pending_panel_validation',
                main_sha256=CANDIDATE,error=type(exc).__name__,device_commands=False)),flush=True)
    return 0

if __name__=='__main__':
    def interrupted(signum,frame):raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupted)
    signal.signal(signal.SIGHUP,interrupted)
    try:sys.exit(main())
    except (Exception,KeyboardInterrupt) as exc:
        print('STOP:',str(exc)[:240],file=sys.stderr,flush=True)
        sys.exit(1)
    finally:
        if '--apply-after-co-off' in sys.argv:
            print('CO_RESTORE_REQUIRED: restore CO ON manually in HA after service is running.',flush=True)
