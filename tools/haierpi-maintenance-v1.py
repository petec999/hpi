#!/usr/bin/python3 -I
"""Restricted HA-to-HaierPi SSH diagnostic endpoint. No pump writes.
Install locally as root. The SSH entry point accepts exactly five commands.
A single bounded background capture reads the existing authenticated panel.
"""
import collections
import configparser
import fcntl
import json
import os
from pathlib import Path
import ipaddress
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
from http.cookiejar import MozillaCookieJar

SCRIPT=Path('/usr/local/sbin/haierpi-maintenance-v1')
DIR=Path('/var/lib/haierpi-maintenance-v1')
KEY='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIP+eGYR/Y2ufsKG1jHTLQRESj9WdXkV0E8I7x7JiT1H9 haierpi-maintenance-v1'
ENTRY='from="192.168.1.49",restrict,command="/usr/local/sbin/haierpi-maintenance-v1" '+KEY
REGS=list(range(101,107))+list(range(141,157))+[201]+list(range(241,263))
LIMIT=32*1024*1024
STATUS=DIR/'status.json'
DATA=DIR/'capture.jsonl'
LOCK=DIR/'watch.lock'

def need(ok,msg):
    if not ok: raise RuntimeError(msg)

def emit(d):
    print(json.dumps(d,separators=(',',':')),flush=True)

def secure_dir(p):
    p.mkdir(mode=0o700,exist_ok=True)
    s=p.lstat()
    need(stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not s.st_mode&0o077,'unsafe_directory')

def checked_file(p):
    s=p.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and not s.st_mode&0o022 and s.st_nlink==1,'unsafe_file')
    return s

def atomic(p,raw,mode):
    if p.exists() or p.is_symlink():checked_file(p)
    fd,tmp=tempfile.mkstemp(prefix='.'+p.name+'.',dir=p.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            os.fchmod(f.fileno(),mode)
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def status():
    if not STATUS.exists():return dict(state='not_started')
    checked_file(STATUS)
    need(STATUS.stat().st_size<=4096,'invalid_status')
    return json.loads(STATUS.read_text())

def save(s):
    atomic(STATUS,json.dumps(s,separators=(',',':')).encode(),0o600)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):return None

def panel():
    cfg=configparser.ConfigParser(interpolation=None,strict=False)
    cfg.read(['/opt/haier/config.ini.repo','/opt/config.ini'])
    host=cfg.get('MAIN','bindaddress').strip()
    ip=ipaddress.ip_address({'':'127.0.0.1','localhost':'127.0.0.1','0.0.0.0':'127.0.0.1','::':'::1'}.get(host,host))
    with socket.socket(socket.AF_INET6 if ip.version==6 else socket.AF_INET) as s:s.bind((str(ip),0))
    h=f'[{ip}]' if ip.version==6 else str(ip)
    port=cfg.getint('MAIN','bindport')
    need(1<=port<=65535,'invalid_panel_port')
    jar=MozillaCookieJar('/root/.haierpi-adaptive-status/session.cookies')
    jar.load(ignore_discard=True)
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect(),urllib.request.HTTPCookieProcessor(jar))
    return opener,f'http://{h}:{port}'

def sample(p):
    op,origin=p
    with op.open(origin+'/v2/api/registers',timeout=5) as r:
        need(r.headers.get_content_type()=='application/json','panel_content_type')
        raw=r.read(2*1024*1024+1)
    need(len(raw)<=2*1024*1024,'panel_response_limit')
    d=json.loads(raw)
    need(d.get('fresh') is True,'stale_registers')
    rows=d.get('rows')
    need(isinstance(rows,list) and len(rows)==len(REGS),'register_layout')
    m={x['register']:x['value'] for x in rows}
    need(set(m)==set(REGS) and all(type(v) is int and 0<=v<=65535 for v in m.values()),'register_values')
    return dict(at=time.time(),defrost=bool(m[141]&8192),r=[m[n] for n in REGS])

def lockfd():
    return os.open(LOCK,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)

def watch():
    fd=lockfd()
    try:
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        if DATA.exists() or DATA.is_symlink():
            checked_file(DATA)
            need(DATA.stat().st_size==0,'capture_already_exists')
        outfd=os.open(DATA,os.O_CREAT|os.O_WRONLY|os.O_APPEND|os.O_NOFOLLOW,0o600)
        started=time.time()
        s=dict(state='running',started=started,pid=os.getpid(),samples=0,errors=0,first_on=None,first_off=None,last=None)
        save(s)
        p=None
        previous=None
        last_good=None
        end=None
        failures=0
        deadline=time.monotonic()+86400
        try:
            with os.fdopen(outfd,'a',buffering=1) as out:
                while time.monotonic()<deadline and out.tell()<LIMIT-2048:
                    tick=time.monotonic()
                    try:
                        if p is None:p=panel()
                        row=sample(p)
                        row['gap']=last_good is None or tick-last_good>8
                        out.write(json.dumps(row,separators=(',',':'))+'\n')
                        s['samples']+=1
                        s['last']=row['at']
                        if not row['gap']:
                            if previous is False and row['defrost'] is True and s['first_on'] is None:
                                s['first_on']=row['at']
                            if previous is True and row['defrost'] is False and s['first_on'] is not None and s['first_off'] is None:
                                s['first_off']=row['at']
                                end=tick+120
                        previous=row['defrost']
                        last_good=tick
                        failures=0
                    except Exception as exc:
                        s['errors']+=1
                        s['last_error']=type(exc).__name__
                        failures+=1
                        p=None
                        previous=None
                        last_good=None
                    save(s)
                    if failures>=20:
                        s['state']='panel_unavailable'
                        break
                    if end is not None and tick>=end:
                        s['state']='complete'
                        break
                    time.sleep(max(0,2-(time.monotonic()-tick)))
                else:s['state']='limit_reached'
        finally:
            if s['state']=='running':s['state']='interrupted'
            s['finished']=time.time()
            save(s)
    finally:os.close(fd)

def start():
    fd=lockfd()
    try:
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return dict(state='already_running',status=status())
        if DATA.exists() or DATA.is_symlink():
            checked_file(DATA)
            if DATA.stat().st_size:return dict(state='existing_capture',status=status())
        first=sample(panel())
        p=subprocess.Popen([sys.executable,'-I',str(SCRIPT),'--watch'],
             stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
             start_new_session=True,close_fds=True,env={'PATH':'/usr/bin:/bin','LANG':'C'})
    finally:os.close(fd)
    for _ in range(30):
        time.sleep(.1)
        s=status()
        if s.get('pid')==p.pid and s.get('samples',0)>0:
            return dict(state='started',status=s)
        if p.poll() is not None:break
    return dict(state='start_unconfirmed',status=status())

def result():
    s=status()
    if not DATA.exists():return dict(status=s,addresses=REGS,edges=[])
    checked_file(DATA)
    need(DATA.stat().st_size<=LIMIT,'capture_size')
    prev=None
    before=collections.deque(maxlen=6)
    edges=[]
    pending=[]
    count=0
    with DATA.open() as f:
        for line in f:
            if not line.endswith('\n'):break
            x=json.loads(line)
            count+=1
            for e in pending[:]:
                if len(e['after'])<7:e['after'].append(x)
                if len(e['after'])>=7:pending.remove(e)
            if prev is not None and not x.get('gap') and prev['defrost']!=x['defrost'] and len(edges)<4:
                e=dict(at=x['at'],active=x['defrost'],before=list(before),after=[x])
                edges.append(e);pending.append(e)
            before.append(x);prev=x
    return dict(status=s,addresses=REGS,rows_read=count,edges=edges,last=prev)

def install():
    need('SSH_ORIGINAL_COMMAND' not in os.environ,'local_install_only')
    secure_dir(DIR)
    ssh=Path('/root/.ssh')
    secure_dir(ssh)
    parent=SCRIPT.parent.stat()
    need(parent.st_uid==0 and not parent.st_mode&0o022,'unsafe_script_parent')
    raw=Path(__file__).read_bytes()
    compile(raw,str(SCRIPT),'exec')
    if SCRIPT.exists() or SCRIPT.is_symlink():
        checked_file(SCRIPT)
        need(SCRIPT.read_bytes()==raw,'different_installed_script')
    else:atomic(SCRIPT,raw,0o755)
    need(SCRIPT.stat().st_mode&0o100,'script_not_executable')
    ak=ssh/'authorized_keys'
    old=b''
    if ak.exists() or ak.is_symlink():
        checked_file(ak)
        need(ak.stat().st_size<=1024*1024,'authorized_keys_size')
        old=ak.read_bytes()
    entry=ENTRY.encode()
    keydata=KEY.split()[1].encode()
    existing=[l for l in old.splitlines() if keydata in l.split()]
    if existing:
        need(existing==[entry],'key_already_has_other_policy')
    else:
        if ak.exists():
            backup=ssh/'authorized_keys.before-haierpi-maintenance-v1'
            need(not backup.exists() and not backup.is_symlink(),'backup_exists')
            fd=os.open(backup,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
            with os.fdopen(fd,'wb') as f:f.write(old);f.flush();os.fsync(f.fileno())
            need(ak.read_bytes()==old,'authorized_keys_changed')
        atomic(ak,old+(b'\n' if old and not old.endswith(b'\n') else b'')+entry+b'\n',0o600)
    emit(dict(state='installed',source='192.168.1.49',policy='forced_command_only',previous_keys_preserved=True))
    if sys.argv[1:]==['--install','--start-watch']:emit(start())

def main():
    need(os.geteuid()==0,'root_required')
    if sys.argv[1:] in (['--install'],['--install','--start-watch']):install();return
    if sys.argv[1:]==['--watch']:
        need('SSH_ORIGINAL_COMMAND' not in os.environ,'local_worker_only')
        watch();return
    need(len(sys.argv)==1,'unexpected_arguments')
    cmd=os.environ.get('SSH_ORIGINAL_COMMAND','')
    need(cmd in ('ping','registers','watch-start','watch-status','watch-result'),'command_not_allowed')
    secure_dir(DIR)
    if cmd=='ping':emit(dict(state='ok',version=1,policy='forced_command_only'))
    elif cmd=='registers':emit(dict(addresses=REGS,**sample(panel())))
    elif cmd=='watch-start':emit(start())
    elif cmd=='watch-status':emit(status())
    else:emit(result())

if __name__=='__main__':
    try:main()
    except Exception as exc:
        # Never disclose cookie contents, config values or private paths.
        emit(dict(state='error',error=str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__))
        sys.exit(1)
