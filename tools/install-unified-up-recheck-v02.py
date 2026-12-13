#!/usr/bin/env python3
"""Upgrade only the pinned Up Recheck module to v0.2; attended maintenance.
No device commands. Dry run by default; exact prior application and reviewed
module hashes required. All unrelated application code must remain identical.
"""
import argparse
import ast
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

OLD='929935a6e6dfd57cc2092cb0d3b414fe7fdb02c256cfd716088d11296fcad6d1'
MODULE='_hpi_unified_up_recheck'
OLD_GUARD='58b1415b518ea52ae46b4739f8d775bff5a5824dfbfd31c858314d448d658f07'
NEW_GUARD='f3fbdb2b1cce28f573717cc3c6617ea74be3a4e90c032a811c518377065b6778'
PREFLIGHT_PIN='9be06619be9dc9431726e31a4e28176e90c8eb31bf34f4cc51aa5422929fe31d'
BASE_PIN='854294e6368e24e8aa82c30c9dd91f76d1f3c86034f1d77dd4a790fa70c5f347'
PAUSE_PIN='552d55fddb48647bd458456ba356b2e2f10cb1af636e96efab01833f0b78a6eb'
EXTERNAL_PIN='fc708921310bba5cd73e2e7e75ab451ca403fa9aeaad57ec0acf8168db210162'


def need(ok,reason):
    if not ok: raise ValueError(reason)


def sha(raw): return hashlib.sha256(raw).hexdigest()


def read_pinned(name,pin):
    path=Path(__file__).resolve().with_name(name)
    need(path.is_file() and not path.is_symlink(),'missing_helper: '+name)
    raw=path.read_bytes();need(sha(raw)==pin,'helper_checksum: '+name)
    return path,raw


def load(name,pin):
    path,raw=read_pinned(name,pin)
    m=types.ModuleType(name.replace('-','_').removesuffix('.py'));m.__file__=str(path)
    exec(compile(raw,str(path),'exec'),m.__dict__);return m


def plan(raw,p,guard,*,expected=OLD,old_guard=OLD_GUARD,new_guard=NEW_GUARD):
    need(sha(raw)==expected,'main_sha_mismatch')
    need(sha(guard)==new_guard,'new_guard_checksum')
    source=raw.decode('utf-8','strict');need('\r' not in source and source.endswith('\n'),'source_line_endings')
    tree=ast.parse(source);mods=p.embedded(tree)
    need(MODULE in mods and '_hpi_adaptive_runtime' in mods and '_hpi_adaptive_policy' in mods,'module_contract')
    reg,node,original=mods[MODULE];need(sha(original.encode())==old_guard,'old_guard_checksum')
    runtime=mods['_hpi_adaptive_runtime'][2]
    need(runtime.count('from '+MODULE+' import apply as _uur_apply')==1 and runtime.count('d=_uur_apply(self,s,d,current,actual_target,_uur_frames)')==1,'runtime_hook_contract')
    text=guard.decode('utf-8','strict');compile(text,MODULE,'exec')
    lines=source.splitlines(keepends=True)
    lines[node.lineno-1:node.end_lineno]=[p.exec_line(MODULE,text)]
    candidate=''.join(lines).encode('utf-8');nt=ast.parse(candidate);nm=p.embedded(nt)
    need(set(nm)==set(mods),'module_set_changed')
    for k,v in mods.items():need(nm[k][2]==(text if k==MODULE else v[2]),'unrelated_module_changed: '+k)
    def stripped(t,m):
        n=m[MODULE][1];return [ast.dump(x,include_attributes=False) for x in t.body if not n.lineno<=x.lineno<=n.end_lineno]
    need(stripped(tree,mods)==stripped(nt,nm),'unrelated_top_level_change')
    # Exact reverse edit: all bytes outside the selected embedded module remain.
    reverse=candidate.decode().splitlines(keepends=True);n=nm[MODULE][1]
    reverse[n.lineno-1:n.end_lineno]=source.splitlines(keepends=True)[node.lineno-1:node.end_lineno]
    need(''.join(reverse).encode()==raw,'roundtrip_failed')
    compile(candidate,'candidate_main.py','exec')
    return candidate,dict(status='dry_run_pass',original_main_sha256=sha(raw),candidate_main_sha256=sha(candidate),original_runtime_unchanged=True,original_policy_unchanged=True,original_safety_guards_preserved=True,active_policy_change='one_tick_post_defrost_near_target_recovery',cooldown_seconds=900,new_actuator_commands=False,files_written=False,services_changed=False)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    mode=ap.add_mutually_exclusive_group();mode.add_argument('--dry-run',action='store_true');mode.add_argument('--apply-when-idle',action='store_true');mode.add_argument('--apply-after-co-off',action='store_true')
    ap.add_argument('--expected-candidate-sha256');ap.add_argument('--wait-seconds',type=int,default=1800)
    a=ap.parse_args();need(0<=a.wait_seconds<=86400,'wait_limit')
    p=load('preflight-unified-v061-standalone.py',PREFLIGHT_PIN)
    base=load('install-unified-shadow-v02.py',BASE_PIN)
    _,guard=read_pinned('unified_up_recheck_v02.py',NEW_GUARD)
    raw,st=base.read_main();candidate,info=plan(raw,p,guard)
    subprocess.run([str(base.PYTHON),'-I','-B','-c','import sys;compile(sys.stdin.buffer.read(),"reviewed_candidate","exec")'],input=candidate,check=True,timeout=40)
    print(json.dumps(info,indent=2),flush=True)
    if not (a.apply_when_idle or a.apply_after_co_off):return 0
    need(os.geteuid()==0,'root_required');need(a.expected_candidate_sha256==sha(candidate),'exact_candidate_approval_required')
    with open(base.LOCK,'a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if a.apply_after_co_off:
            helper=load('install-unified-shadow-v02-pause.py',PAUSE_PIN)
            external=load('install-unified-shadow-v02-ha-pause.py',EXTERNAL_PIN)
            panel=helper.Panel();state=panel.read()
            need(helper.fresh_panel(state) and state.get('controls',{}).get('pch')=='off' and state.get('controls',{}).get('pdhw')=='off','manual_CO_OFF_not_confirmed')
            base.require_idle=lambda:external.require_external_off(helper,base,panel)
        deadline=time.monotonic()+(min(240,a.wait_seconds) if a.apply_after_co_off else a.wait_seconds)
        print('Checking verified '+('manual CO OFF' if a.apply_after_co_off else 'natural idle with CO ON')+'...',flush=True)
        while True:
            need(base.read_main()[0]==raw,'source_changed_while_waiting')
            try:base.require_idle();break
            except base.Blocked as exc:
                if not str(exc).startswith('Waiting for'):raise
                if time.monotonic()>=deadline:
                    print('DEFERRED: no verified idle; no forced restart.',flush=True);return 3
                print(str(exc),flush=True);time.sleep(min(10,max(0,deadline-time.monotonic())))
        base.install(raw,candidate,st)
        need(sha(base.read_main()[0])==sha(candidate),'installed_hash_mismatch')
    print(json.dumps(dict(status='installed_pending_live_audit',main_sha256=sha(candidate),new_actuator_commands=False)),flush=True)
    return 0

if __name__=='__main__':
    def interrupted(signum,frame):raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupted);signal.signal(signal.SIGHUP,interrupted)
    try:sys.exit(main())
    except (Exception,KeyboardInterrupt) as exc:
        print('STOP:',str(exc)[:240],file=sys.stderr,flush=True);sys.exit(1)
    finally:
        if '--apply-after-co-off' in sys.argv:
            print('CO_RESTORE_REQUIRED: restore CO ON manually in HA after confirming service is active.',flush=True)
