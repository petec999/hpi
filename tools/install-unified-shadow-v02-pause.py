#!/usr/bin/env python3
"""Attended Unified Shadow v0.2 installation with a controlled CO pause.
Uses the existing authenticated local V2 controls, never raw relay/register writes.
The original reviewed installer remains unchanged and is verified before import.
"""
import configparser
import fcntl
import hashlib
from http.cookiejar import MozillaCookieJar
import importlib.util
import ipaddress
import json
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.request

BASE_SHA = '854294e6368e24e8aa82c30c9dd91f76d1f3c86034f1d77dd4a790fa70c5f347'
BASE = Path(__file__).resolve().with_name('install-unified-shadow-v02.py')
PRIORITIES = ('defrost','dhw_heating','dhw_ondemand','ch_cooling','antifreeze',
              'antifreeze_custom','heater','service_set_pump','service_set_heater',
              'anti_legionella_active','dhw_heater_assist_active')


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def load_base():
    need(not BASE.is_symlink() and BASE.is_file(), 'Original installer missing')
    raw = BASE.read_bytes()
    need(hashlib.sha256(raw).hexdigest() == BASE_SHA, 'Original installer SHA256 mismatch')
    spec = importlib.util.spec_from_file_location('unified_base', BASE)
    mod = importlib.util.module_from_spec(spec)
    # Execute exactly the checked bytes, not a second file read or cached pyc.
    exec(compile(raw, str(BASE), 'exec'), mod.__dict__)
    return mod


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Panel:
    def __init__(self):
        cfg = configparser.ConfigParser(interpolation=None, strict=False)
        cfg.read(['/opt/haier/config.ini.repo','/opt/config.ini'])
        host = cfg.get('MAIN','bindaddress').strip()
        ip = ipaddress.ip_address({'':'127.0.0.1','localhost':'127.0.0.1',
                                   '0.0.0.0':'127.0.0.1','::':'::1'}.get(host,host))
        # Same local-origin constraint as the existing preview maintenance reader.
        with socket.socket(socket.AF_INET6 if ip.version == 6 else socket.AF_INET) as sock:
            sock.bind((str(ip),0))
        host = f'[{ip}]' if ip.version == 6 else str(ip)
        self.origin = f'http://{host}:{cfg.getint("MAIN","bindport")}'
        jar = MozillaCookieJar('/root/.haierpi-adaptive-status/session.cookies')
        jar.load(ignore_discard=True)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                         NoRedirect(), urllib.request.HTTPCookieProcessor(jar))

    def get(self,path,kind,body=None,headers=None):
        req=urllib.request.Request(self.origin+path,data=body,headers=headers or {})
        with self.opener.open(req,timeout=10) as res:
            need(res.headers.get_content_type()==kind,'Local panel session unavailable')
            raw=res.read(1024*1024+1)
        need(len(raw)<=1024*1024,'Unexpected local response size')
        return raw

    def read(self):
        return json.loads(self.get('/v2/api/state','application/json'))

    def set_co(self,value,expected):
        page=self.get('/v2/','text/html').decode('utf-8')
        token=re.search(r'<meta name="wv-csrf" content="([0-9a-f]{64})">',page)
        need(token is not None,'No authenticated panel CSRF token')
        payload=json.dumps({'key':'pch','value':value,'expected':expected}).encode()
        result=json.loads(self.get('/v2/api/control','application/json',payload,
             {'Content-Type':'application/json','Origin':self.origin,'X-HaierPi-CSRF':token.group(1)}))
        need(result.get('accepted') is True,'CO command rejected')


def fresh_panel(state):
    if state.get('control_ready') is not True:
        return False
    for k in ('r141','r241'):
        f=state.get('frames',{}).get(k,{})
        age=f.get('age_s')
        if f.get('fresh') is not True or type(age) not in (int,float) or not 0<=age<=15:
            return False
    return True


def journal(mod):
    inv=mod.invocation()
    mod.systemctl('is-active','--quiet','haier.service')
    log=subprocess.run(['journalctl','--no-pager','-o','json','--since','-5min',
                        '_SYSTEMD_INVOCATION_ID='+inv],check=True,capture_output=True,
                        text=True,timeout=20).stdout
    rows=[]
    for line in log.splitlines():
        try:
            item=json.loads(line); msg=item.get('MESSAGE','')
            if not isinstance(msg,str): continue
            for prefix,kind in (('Adaptive maintenance: ','maintenance'),('status_snapshot: ','snapshot')):
                if prefix not in msg: continue
                stamp=int(item['__MONOTONIC_TIMESTAMP'])/1e6
                try: data=json.loads(msg.split(prefix,1)[1])
                except ValueError: data={}
                if not isinstance(data,dict): data={}
                if kind=='maintenance' and (not mod.number(data.get('time')) or not 0<=stamp-data['time']<=5): data={}
                rows.append((stamp,kind,data)); break
        except (ValueError,TypeError,KeyError): continue
    rows.sort(key=lambda x:x[0])
    need(mod.invocation()==inv,'Service changed during journal check')
    return inv,rows


def co_off_evidence(mod,rows,now):
    # Explicit fresh CO-OFF branch of the pinned preview guard; no legacy
    # missing-frame fallback. Three distinct snapshots AND maintenance frames.
    def series(kind):
        recent=[(t,d) for t,k,d in rows if k==kind][-3:]
        if len(recent)!=3 or not all(mod.number(t) and isinstance(d,dict) for t,d in recent): return []
        times=[t for t,_ in recent]
        return recent if (0<=now-times[-1]<=35 and times[-1]-times[0]>=55 and
                          all(0<b-a<=45 for a,b in zip(times,times[1:]))) else []
    ss,mm=series('snapshot'),series('maintenance')
    if not ss or not mm: return False
    for _,d in ss:
        ci=d.get('compinfo')
        if not (isinstance(ci,list) and len(ci)>=2 and all(mod.number(x) and x==0 for x in ci[:2])
                and mod.number(d.get('error')) and d['error']==0 and d.get('tempzone')=='normal'
                and ('threeway' not in d or d['threeway'] in ('','CH'))
                and all(d.get(k)=='off' for k in ('pch','pdhw','ch_heating')+PRIORITIES)):
            return False
    stamps=[]
    for t,d in mm:
        f=d.get('frame')
        if not (d.get('co_off') is True and d.get('idle') is True
                and all(mod.number(d.get(k)) and d[k]==0 for k in ('fact','fset'))
                and mod.number(f) and 0<=t-f<=35): return False
        stamps.append(f)
    return all(b>a for a,b in zip(stamps,stamps[1:]))


def can_pause(mod,panel):
    state=panel.read(); c=state.get('controls',{}); a=state.get('adaptive',{}); v=state.get('values',{})
    need(fresh_panel(state) and c.get('pch')=='on' and c.get('pdhw')=='off'
         and a.get('control')=='auto' and a.get('ready') is True and a.get('fault','missing') is None
         and a.get('pending') is False and a.get('activation_blocker','missing') is None
         and v.get('defrost') is False,'CO pause not eligible: check Auto, fresh frames, DHW/defrost')
    _,rows=journal(mod)
    ss=[(t,d) for t,k,d in rows if k=='snapshot']
    need(bool(ss),'No fresh status snapshot')
    t,d=ss[-1]
    need(0<=time.monotonic()-t<=35 and d.get('pch')=='on' and d.get('pdhw')=='off'
         and d.get('threeway')=='CH' and d.get('tempzone')=='normal' and d.get('error')==0
         and all(d.get(k)=='off' for k in PRIORITIES),'Native priority/protection active or state unconfirmed')


def restore(panel):
    # Re-read after the service restart. One normal control request, no blind retries.
    deadline=time.monotonic()+60
    while time.monotonic()<deadline:
        try: state=panel.read()
        except (OSError,ValueError,RuntimeError): state={}
        if fresh_panel(state):
            pch=state.get('controls',{}).get('pch')
            if pch=='on': print('CO ON confirmed.',flush=True); return
            if pch=='off': break
        time.sleep(3)
    else: raise RuntimeError('Cannot confirm local panel readiness for CO restoration')
    panel.set_co('on','off')
    deadline=time.monotonic()+60
    while time.monotonic()<deadline:
        try: state=panel.read()
        except (OSError,ValueError,RuntimeError): state={}
        if fresh_panel(state) and state.get('controls',{}).get('pch')=='on':
            print('CO ON confirmed; native start protections remain active.',flush=True); return
        time.sleep(3)
    raise RuntimeError('CO ON command not confirmed')


def main():
    mod=load_base()
    need(len(sys.argv)==2 and sys.argv[1]=='--apply-with-co-pause','Explicit --apply-with-co-pause required')
    need(__import__('os').geteuid()==0,'Run as root')
    with open(mod.LOCK,'a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        raw,st=mod.read_main(); candidate,runtime=mod.make_plan(raw)
        mod.validate_service_python(candidate,runtime)
        print('Candidate SHA256:',mod.sha(candidate),flush=True)
        panel=Panel(); can_pause(mod,panel)
        # Check that the ordinary authenticated control page is reachable before stopping CO.
        page=panel.get('/v2/','text/html').decode('utf-8')
        need(re.search(r'<meta name="wv-csrf" content="[0-9a-f]{64}">',page),'Local authenticated control unavailable')
        def require_off():
            inv,rows=journal(mod)
            if not co_off_evidence(mod,rows,time.monotonic()):
                raise mod.Blocked('Waiting for verified CO OFF, FACT/FSET 0 and fresh frames')
            state=panel.read(); controls=state.get('controls',{}); values=state.get('values',{})
            need(fresh_panel(state) and controls.get('pch')=='off' and controls.get('pdhw')=='off'
                 and values.get('defrost') is False and all(mod.number(values.get(k)) and values[k]==0 for k in ('fact','fset')),
                 'CO OFF panel readback not confirmed')
            need(mod.invocation()==inv,'Service changed before restart')
            return inv
        mod.require_idle=require_off
        attempted=False
        try:
            print('Requesting normal CO OFF (not power cut)...',flush=True)
            attempted=True; panel.set_co('off','on')
            deadline=time.monotonic()+240
            while True:
                need(mod.read_main()[0]==raw,'Application changed while waiting')
                try: require_off(); break
                except mod.Blocked:
                    need(time.monotonic()<deadline,'CO OFF evidence timeout; aborting update')
                    time.sleep(5)
            mod.install(raw,candidate,st)
        finally:
            if attempted:
                try: restore(panel)
                except Exception as exc:
                    print('ATTENTION: CO restoration not confirmed. Enable CO in HA and verify: '+str(exc),file=sys.stderr,flush=True)
                    raise
    return 0


if __name__=='__main__':
    def interrupt(signum,frame): raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupt)
    signal.signal(signal.SIGHUP,interrupt)
    try: sys.exit(main())
    except (Exception,KeyboardInterrupt) as exc:
        print('STOP:',str(exc),file=sys.stderr,flush=True); sys.exit(1)
