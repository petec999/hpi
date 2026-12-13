#!/usr/bin/env python3
"""Guarded rollout of the host-validated passive Unified v0.6.1 preview.
Default dry-run. Explicit apply: natural idle only; no actuator or config changes.
Main is verified first. Exporter is replaced separately; failure leaves the
verified main in place and restores the old exporter. Never deletes archives.
"""
import argparse
import ast
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import types

sys.dont_write_bytecode = True
OLD_MAIN = '3e8b9267402eaf65e2866944ecdb9c53d547ccc1917a2677741264307d1511e4'
NEW_MAIN = '964cb53c056de149cc75b786e012d96bdafaac6f0984fdf9b5ed46d84a0e26a5'
OLD_EXPORT = 'cf39c497c1b152c47d5b16ec820c98a5675dbf9070ef8a2147e0276d88a0f0e9'
NEW_EXPORT = 'a642bb0d0fb16b2b8b90e6ff0bc60a1d8bbd4d66c40b1c9c58156538c2111eae'
PREFLIGHT_PIN = '9be06619be9dc9431726e31a4e28176e90c8eb31bf34f4cc51aa5422929fe31d'
BASE_PIN = '854294e6368e24e8aa82c30c9dd91f76d1f3c86034f1d77dd4a790fa70c5f347'
EXPORTER = Path('/usr/local/lib/haierpi-shadow-export.py')
STATE = Path('/var/lib/haierpi-shadow-export')
UNIT = 'haierpi-shadow-export.service'


def need(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def load(path, pin, name):
    need(path.is_file() and not path.is_symlink(), 'missing pinned helper: ' + path.name)
    raw = path.read_bytes()
    need(sha(raw) == pin, 'helper SHA256 mismatch: ' + path.name)
    m = types.ModuleType(name)
    m.__file__ = str(path)
    exec(compile(raw, str(path), 'exec'), m.__dict__)
    return m


def signature(st):
    return (st.st_dev, st.st_ino, st.st_mode, st.st_uid, st.st_gid, st.st_nlink)


def read_export():
    need(EXPORTER.parent.resolve() == EXPORTER.parent and not EXPORTER.is_symlink(), 'unexpected exporter path')
    with EXPORTER.open('rb') as f:
        st = os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, 'exporter not a single regular file')
        raw = f.read(2*1024*1024+1)
    need(len(raw) <= 2*1024*1024 and signature(EXPORTER.stat()) == signature(st), 'exporter changed while reading')
    return raw, st


def candidates(p, main, exporter):
    a,b=sha(main),sha(exporter)
    if a == OLD_MAIN and b == OLD_EXPORT:
        report,new,exp=p.plan(main,exporter,OLD_MAIN,'preview')
        need(report['runtime_unchanged'] is True and report['legacy_projection_unchanged'] is True, 'preflight invariant failed')
        stage='both'
    elif a == NEW_MAIN and b == OLD_EXPORT:
        new=main
        payload=p.load_payload()
        exp=p.apply_delta(exporter.decode('utf-8','strict'),payload['exporter']).encode('utf-8')
        stage='exporter_only'
    elif a == NEW_MAIN and b == NEW_EXPORT:
        new,exp,stage=main,exporter,'verify_only'
    else:
        raise RuntimeError('unreviewed installed hashes: main='+a+' exporter='+b)
    need(sha(new)==NEW_MAIN and sha(exp)==NEW_EXPORT,'candidate SHA256 mismatch')
    return stage,new,exp


# Execute the pinned exporter definitions in a clean service interpreter. Only
# the existing authenticated local GET is performed; no archive/MQTT publication.
PROBE = r'''
import json,sys,time,types
sys.dont_write_bytecode=True
try:
    m=types.ModuleType('_reviewed_exporter')
    exec(compile(sys.stdin.buffer.read(),'reviewed_exporter.py','exec'),m.__dict__)
    original=m.validate
    new=sys.argv[1]=='new'
    def inspect(data):
        h=original(data)
        if new:
            raw=data['unified_shadow_history']
            for k in ('native_provenance_v1','stop_history','coordination_history','stop_forecast_audit'):
                s=raw.get(k)
                if not isinstance(s,dict) or s.get('diagnostic_only') is not True or s.get('write_authorized') is not False:
                    raise ValueError('observer_contract_missing')
            if h['observer_errors'] != 0:
                raise ValueError('observer_error')
        return h
    m.validate=inspect
    h=m.fetch_report(m.read_config(defaults=True))
    if not (h['samples']>=1 and m.number(h['current_age_s']) and 0<=h['current_age_s']<=65 and -120<=time.time()-h['timeline'][-1][0]<=180):
        raise ValueError('stale_panel')
    e=h['_native_evidence']
    confirmed=sum(r['evidence'][2]=='confirmed' for r in e['records'])
    if new and not (e['status']=='ok' and confirmed>=1):
        raise ValueError('native_confirmation_missing')
    print(json.dumps(dict(samples=h['samples'],age_s=h['current_age_s'],native_session=e.get('session_id'),confirmed=confirmed)))
except Exception as exc:
    print(json.dumps(dict(error=type(exc).__name__)))
    sys.exit(2)
'''


def probe(base, exp, new):
    r=subprocess.run([str(base.PYTHON),'-I','-B','-c',PROBE,'new' if new else 'old'],
                     input=exp,capture_output=True,timeout=40)
    need(r.returncode==0,'authenticated panel/native validation failed')
    d=json.loads(r.stdout)
    need(isinstance(d,dict) and 'samples' in d,'invalid panel check result')
    return d


def compile_on_service(base,p,new,exp):
    modules=p.embedded(ast.parse(new))
    sources=[new.decode('utf-8'), exp.decode('utf-8')]+[v[2] for v in modules.values()]
    subprocess.run([str(base.PYTHON),'-I','-B','-c',
                    'import sys,json; [compile(s,"reviewed_candidate","exec") for s in json.load(sys.stdin)]'],
                   input=json.dumps(sources).encode(),check=True,timeout=45)


def install_exporter(base, old, st, exp):
    need(sha(base.read_main()[0])==NEW_MAIN,'main changed before exporter replacement')
    current,now_st=read_export()
    need(current==old and signature(now_st)==signature(st),'exporter changed before replacement')
    need(STATE.is_dir() and not STATE.is_symlink() and (STATE.stat().st_mode & 0o077)==0,'archive directory not private')
    need(shutil.disk_usage(STATE).free>=64*1024*1024,'native disk reserve below 64 MiB')
    need(base.systemctl('show','-p','ActiveState','--value',UNIT)=='inactive','exporter service not inactive; retry later')
    backup=Path(tempfile.mkdtemp(prefix='.before-unified-v061-',dir=str(EXPORTER.parent)))/EXPORTER.name
    with backup.open('xb') as f:
        os.fchmod(f.fileno(),0o600);f.write(old);f.flush();os.fsync(f.fileno())
    need(backup.read_bytes()==old,'exporter backup verification failed')
    print('Exporter rollback backup:',backup,flush=True)
    try:
        cur,cur_st=read_export()
        need(cur==old and signature(cur_st)==signature(st) and sha(base.read_main()[0])==NEW_MAIN,'source changed after backup')
        base.atomic_write(EXPORTER,exp,st)
        need(read_export()[0]==exp,'exporter installation byte mismatch')
        # Trigger just the existing diagnostic oneshot, not a device command.
        base.systemctl('start',UNIT)
        need(read_export()[0]==exp,'exporter changed after capture')
    except BaseException:
        cur,_=read_export()
        need(cur in (old,exp),'unexpected exporter modification; use verified backup manually')
        if cur==exp:
            base.atomic_write(EXPORTER,old,st)
            need(read_export()[0]==old,'exporter rollback verification failed')
            print('Previous exporter restored. Main remains validated.',flush=True)
        raise
    return str(backup)


def run(p,base,apply,wait):
    raw,st=base.read_main();old,est=read_export()
    stage,new,exp=candidates(p,raw,old)
    compile_on_service(base,p,new,exp)
    if stage!='verify_only':
        need(STATE.is_dir() and not STATE.is_symlink() and shutil.disk_usage(STATE).free>=64*1024*1024,'native archive disk reserve unavailable')
    result=probe(base,exp,stage!='both')
    print(json.dumps(dict(status='preflight_pass',stage=stage,main_sha256=NEW_MAIN,exporter_sha256=NEW_EXPORT,panel=result)),flush=True)
    if not apply:
        return 0
    if stage=='verify_only':
        print(json.dumps(dict(status='already_installed',panel=result,ha_delivery_verified=False)),flush=True);return 0
    if stage=='both':
        old_idle,old_health=base.require_idle,base.check_health
        def idle():
            need(read_export()[0]==old,'exporter changed during idle checks')
            return old_idle()
        def health(inv):
            nonlocal result
            new_inv=old_health(inv)
            deadline=time.monotonic()+120
            while True:
                try:
                    result=probe(base,exp,True)
                    return new_inv
                except (RuntimeError,ValueError,subprocess.TimeoutExpired):
                    if time.monotonic()>=deadline:
                        raise RuntimeError('new Unified report not validated after restart')
                    time.sleep(5)
        base.require_idle,base.check_health=idle,health
        try:
            deadline=time.monotonic()+wait
            while True:
                need(base.read_main()[0]==raw and read_export()[0]==old,'source changed while waiting')
                try:
                    idle()
                    break
                except base.Blocked as exc:
                    if not str(exc).startswith('Waiting for verified natural idle'):
                        raise
                    if time.monotonic()>=deadline:
                        print('DEFERRED: no verified natural idle; no installed files changed.',flush=True);return 3
                    time.sleep(min(10,max(0,deadline-time.monotonic())))
            # Original reviewed main-only transaction, including backup/rollback.
            base.install(raw,new,st)
        finally:
            base.require_idle,base.check_health=old_idle,old_health
    need(sha(base.read_main()[0])==NEW_MAIN,'main candidate not installed')
    try:
        result=probe(base,exp,True)
        backup=install_exporter(base,old,est,exp)
    except BaseException:
        print(json.dumps(dict(status='partial_main_installed',main_sha256=NEW_MAIN,exporter_sha256=sha(read_export()[0]),ha_delivery_verified=False)),flush=True)
        raise
    print(json.dumps(dict(status='installed_pending_ha_validation',main_sha256=NEW_MAIN,exporter_sha256=NEW_EXPORT,
                          panel=result,exporter_backup=backup,diagnostic_only=True,write_authorized=False,
                          device_commands=False,external_ha_collector_connected=False,ha_delivery_verified=False)),flush=True)
    return 0


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    mode=ap.add_mutually_exclusive_group();mode.add_argument('--dry-run',action='store_true');mode.add_argument('--apply-when-idle',action='store_true')
    ap.add_argument('--wait-seconds',type=int,default=1800)
    a=ap.parse_args();need(0<=a.wait_seconds<=86400,'invalid idle wait')
    here=Path(__file__).resolve().parent
    p=load(here/'preflight-unified-v061-standalone.py',PREFLIGHT_PIN,'reviewed_preflight')
    base=load(here/'install-unified-shadow-v02.py',BASE_PIN,'reviewed_maintenance')
    if not a.apply_when_idle:
        return run(p,base,False,a.wait_seconds)
    need(os.geteuid()==0,'apply requires root')
    with open(base.LOCK,'a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return run(p,base,True,a.wait_seconds)


if __name__=='__main__':
    def interrupt(signum,frame):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupt);signal.signal(signal.SIGHUP,interrupt)
    try:
        sys.exit(main())
    except (Exception,KeyboardInterrupt) as exc:
        print('STOP:',str(exc)[:300],file=sys.stderr,flush=True);sys.exit(1)
