#!/usr/bin/env python3
"""Install the host-validated upward recheck during an attended CO OFF pause."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import types
sys.dont_write_bytecode=True
PIN='1aee4c3c08b07c928c7d58e62c476a6e28fe2920f64504db2789b4bc173f9e2f'
CANDIDATE='929935a6e6dfd57cc2092cb0d3b414fe7fdb02c256cfd716088d11296fcad6d1'
OLD='a2ea3c5980626016be0119341aa181d4f700a1aa97307d68204f6722845e80a4'

def need(ok,message):
    if not ok: raise RuntimeError(message)

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--apply-after-co-off',action='store_true')
    a=ap.parse_args()
    root=Path(__file__).resolve().parent
    p=root/'install-unified-up-recheck-v01.py'
    need(p.is_file() and not p.is_symlink(),'installer_missing')
    data=p.read_bytes()
    need(hashlib.sha256(data).hexdigest()==PIN,'installer_hash_mismatch')
    ui=types.ModuleType('reviewed_up_recheck');ui.__file__=str(p)
    exec(compile(data,str(p),'exec'),ui.__dict__)
    pre=ui.load('preflight-unified-v061-standalone.py',ui.PREFLIGHT_PIN)
    base=ui.load('install-unified-shadow-v02.py',ui.BASE_PIN)
    helper=ui.load('install-unified-shadow-v02-pause.py','552d55fddb48647bd458456ba356b2e2f10cb1af636e96efab01833f0b78a6eb')
    external=ui.load('install-unified-shadow-v02-ha-pause.py','fc708921310bba5cd73e2e7e75ab451ca403fa9aeaad57ec0acf8168db210162')
    g=root/'unified_up_recheck.py'
    need(g.is_file() and not g.is_symlink(),'guard_missing')
    guard=g.read_bytes()
    need(ui.sha(guard)==ui.GUARD_PIN,'guard_hash_mismatch')
    raw,st=base.read_main()
    if ui.sha(raw)==CANDIDATE:
        base.systemctl('is-active','--quiet','haier.service')
        print('Already installed; service active. No restart.',flush=True)
        return
    need(ui.sha(raw)==OLD,'original_main_changed')
    candidate,info=ui.plan(raw,pre,guard.decode('utf-8'))
    need(ui.sha(candidate)==CANDIDATE,'candidate_differs_from_approved_dry_run')
    subprocess.run([str(base.PYTHON),'-I','-B','-c','import sys;compile(sys.stdin.buffer.read(),"reviewed_candidate","exec")'],input=candidate,check=True,timeout=40)
    print(json.dumps(info,indent=2),flush=True)
    if not a.apply_after_co_off:return
    need(os.geteuid()==0,'root_required')
    with open(base.LOCK,'a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        panel=helper.Panel()
        state=panel.read()
        need(helper.fresh_panel(state) and state.get('controls',{}).get('pch')=='off' and state.get('controls',{}).get('pdhw')=='off','manual_CO_OFF_not_confirmed')
        base.require_idle=lambda: external.require_external_off(helper,base,panel)
        deadline=time.monotonic()+240
        print('Checking CO OFF, three fresh zero-frequency frames and priority interlocks...',flush=True)
        while True:
            need(base.read_main()[0]==raw,'source_changed')
            try:
                base.require_idle()
                break
            except base.Blocked as exc:
                need(time.monotonic()<deadline,'CO OFF evidence timeout; no restart')
                print(str(exc),flush=True)
                time.sleep(3)
        base.install(raw,candidate,st)
        need(ui.sha(base.read_main()[0])==CANDIDATE,'installed_hash_mismatch')
        print(json.dumps(dict(status='installed_pending_live_audit',main_sha256=CANDIDATE,new_actuator_commands=False)),flush=True)

if __name__=='__main__':
    def interrupted(signum,frame):raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupted)
    signal.signal(signal.SIGHUP,interrupted)
    try:main()
    except (Exception,KeyboardInterrupt) as exc:
        print('STOP:',str(exc)[:240],file=sys.stderr,flush=True)
        sys.exit(1)
    finally:
        if '--apply-after-co-off' in sys.argv:
            print('CO_RESTORE_REQUIRED: restore CO ON manually in HA after confirming service is active.',flush=True)
