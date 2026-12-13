#!/usr/bin/env python3
"""Pinned native upward-decision recheck. Dry run by default.
No installation unless the exact resulting candidate hash is supplied.
Retain all original protections, rollback, and native service health checks.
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

MAINS=frozenset(('964cb53c056de149cc75b786e012d96bdafaac6f0984fdf9b5ed46d84a0e26a5',
                 'a2ea3c5980626016be0119341aa181d4f700a1aa97307d68204f6722845e80a4'))
RUNTIME_BLOB='c415747f85add45247a58f200cd5eabb3f8dc951'
POLICY_BLOB='cad433d6b60acd5366a8f8ce079f1c9418212d58'
MODULE='_hpi_unified_up_recheck'
RUNTIME='_hpi_adaptive_runtime'
PREFLIGHT_PIN='9be06619be9dc9431726e31a4e28176e90c8eb31bf34f4cc51aa5422929fe31d'
BASE_PIN='854294e6368e24e8aa82c30c9dd91f76d1f3c86034f1d77dd4a790fa70c5f347'
GUARD_PIN='58b1415b518ea52ae46b4739f8d775bff5a5824dfbfd31c858314d448d658f07'
IMPORT='from _hpi_unified_history import project as _unified_build, record as _uh_record, report as _uh_report'
ORIGINAL_READ='''            # Re-read immediately, and serialize against legacy set_newframe callers.
            with self.serial_lock:
                try:
                    current,z,actual_target,_=self.snapshot()
'''
NEW_READ='''            # Re-read immediately, and serialize against legacy set_newframe callers.
            with self.serial_lock:
                try:
                    with self.frames_lock:
                        _uur_frames=dict(self.frames)
                    current,z,actual_target,_=self.snapshot(_uur_frames)
'''
ORIGINAL_WRITE='''                issued=time.monotonic()
                self.learning.cancel()
                self.learning_before=(s,outdoor)
'''
NEW_WRITE='''                d=_uur_apply(self,s,d,current,actual_target,_uur_frames)
                decision=d
                if d.proposed==d.current:
                    return
'''+ORIGINAL_WRITE


def need(ok,reason):
    if not ok: raise ValueError(reason)

def sha(raw): return hashlib.sha256(raw).hexdigest()

def load(name,pin):
    path=Path(__file__).resolve().with_name(name)
    need(path.is_file() and not path.is_symlink(),'missing_helper: '+name)
    raw=path.read_bytes();need(sha(raw)==pin,'helper_checksum: '+name)
    m=types.ModuleType(name.replace('-','_').removesuffix('.py'));m.__file__=str(path)
    exec(compile(raw,str(path),'exec'),m.__dict__);return m


def plan(raw,p,guard,*,allowed=MAINS,runtime_blob=RUNTIME_BLOB,policy_blob=POLICY_BLOB):
    need(sha(raw) in allowed,'main_sha_mismatch')
    text=raw.decode('utf-8','strict');need('\r' not in text and text.endswith('\n'),'source_line_endings')
    tree=ast.parse(text);mods=p.embedded(tree)
    need(MODULE not in mods and all(k in mods for k in (RUNTIME,'_hpi_adaptive_policy','_hpi_native_provenance','_hpi_stop_predictor_shadow')),'module_contract')
    original=mods[RUNTIME][2]
    need(p.blob(p.reverse_runtime(original).encode())==runtime_blob,'runtime_needs_rebase')
    need(p.blob(mods['_hpi_adaptive_policy'][2].encode())==policy_blob,'policy_needs_rebase')
    for k in ('_hpi_native_provenance','_hpi_stop_predictor_shadow'):
        need(mods[k][0].lineno<mods[RUNTIME][0].lineno,'module_order')
    runtime=p.once(original,IMPORT,IMPORT+'\nfrom '+MODULE+' import apply as _uur_apply')
    runtime=p.once(runtime,ORIGINAL_READ,NEW_READ)
    runtime=p.once(runtime,ORIGINAL_WRITE,NEW_WRITE)
    reverse=p.once(p.once(p.once(runtime,NEW_WRITE,ORIGINAL_WRITE),NEW_READ,ORIGINAL_READ),IMPORT+'\nfrom '+MODULE+' import apply as _uur_apply',IMPORT)
    need(reverse==original,'runtime_roundtrip_failed')
    start,end,_=mods[RUNTIME]
    lines=text.splitlines(keepends=True)
    lines[end.lineno-1:end.end_lineno]=[p.exec_line(RUNTIME,runtime)]
    lines[start.lineno-1:start.lineno-1]=[p.registration(MODULE)+p.exec_line(MODULE,guard)]
    candidate=''.join(lines).encode('utf-8');nt=ast.parse(candidate);nm=p.embedded(nt)
    need(set(nm)==set(mods)|{MODULE},'module_set_changed')
    for k,v in mods.items():need(nm[k][2]==(runtime if k==RUNTIME else v[2]),'unrelated_module_changed: '+k)
    need(nm[MODULE][2]==guard,'guard_source_mismatch')
    def stripped(t,m):
        exclude=set()
        for k in (RUNTIME,MODULE):
            if k in m:
                a,b,_=m[k];exclude.update(range(a.lineno,b.end_lineno+1))
        return [ast.dump(x,include_attributes=False) for x in t.body if x.lineno not in exclude]
    need(stripped(tree,mods)==stripped(nt,nm),'unrelated_top_level_change')
    compile(guard,MODULE,'exec');compile(runtime,RUNTIME,'exec');compile(candidate,'candidate_main.py','exec')
    return candidate,dict(status='dry_run_pass',original_main_sha256=sha(raw),candidate_main_sha256=sha(candidate),
        original_policy_unchanged=True,original_safety_guards_preserved=True,
        active_policy_change='one_tick_nonurgent_up_deferral',cooldown_seconds=900,
        new_actuator_commands=False,files_written=False,services_changed=False)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    mode=ap.add_mutually_exclusive_group();mode.add_argument('--dry-run',action='store_true');mode.add_argument('--apply-when-idle',action='store_true')
    ap.add_argument('--expected-candidate-sha256');ap.add_argument('--wait-seconds',type=int,default=1800)
    a=ap.parse_args();need(0<=a.wait_seconds<=86400,'wait_limit')
    p=load('preflight-unified-v061-standalone.py',PREFLIGHT_PIN)
    base=load('install-unified-shadow-v02.py',BASE_PIN)
    path=Path(__file__).resolve().with_name('unified_up_recheck.py');need(path.is_file() and not path.is_symlink(),'guard_missing')
    g=path.read_bytes();need(sha(g)==GUARD_PIN,'guard_checksum')
    raw,st=base.read_main();candidate,info=plan(raw,p,g.decode('utf-8'))
    subprocess.run([str(base.PYTHON),'-I','-B','-c','import sys;compile(sys.stdin.buffer.read(),"reviewed_candidate","exec")'],input=candidate,check=True,timeout=40)
    print(json.dumps(info,indent=2),flush=True)
    if not a.apply_when_idle:return 0
    need(os.geteuid()==0,'root_required')
    need(a.expected_candidate_sha256==sha(candidate),'exact_candidate_approval_required')
    with open(base.LOCK,'a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        deadline=time.monotonic()+a.wait_seconds
        while True:
            need(base.read_main()[0]==raw,'source_changed_while_waiting')
            try:base.require_idle();break
            except base.Blocked as exc:
                if not str(exc).startswith('Waiting for verified natural idle'):raise
                if time.monotonic()>=deadline:
                    print('DEFERRED: no verified natural idle; no forced restart.',flush=True);return 3
                time.sleep(min(10,max(0,deadline-time.monotonic())))
        base.install(raw,candidate,st)
    print(json.dumps(dict(status='installed_pending_live_audit',main_sha256=sha(candidate),new_actuator_commands=False)),flush=True)
    return 0

if __name__=='__main__':
    def interrupt(signum,frame):raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupt);signal.signal(signal.SIGHUP,interrupt)
    try:sys.exit(main())
    except (Exception,KeyboardInterrupt) as exc:
        print('STOP:',str(exc)[:240],file=sys.stderr,flush=True);sys.exit(1)
