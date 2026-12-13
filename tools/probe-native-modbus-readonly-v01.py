#!/usr/bin/env python3
"""Attended same-port Modbus read-only experiment. Never writes registers.
CO and DHW must be OFF, verified by the existing maintenance guard.
Stop HaierPi, listen first, abort transmission on any existing bus traffic.
Restore the original service even on failure. Operator restores CO.
"""
import argparse
import configparser
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import struct
import sys
import time
import types

sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent
PORT='/dev/ttyS1'
PINS={
    'install-unified-shadow-v02.py':'854294e6368e24e8aa82c30c9dd91f76d1f3c86034f1d77dd4a790fa70c5f347',
    'install-unified-shadow-v02-pause.py':'552d55fddb48647bd458456ba356b2e2f10cb1af636e96efab01833f0b78a6eb',
    'install-unified-shadow-v02-ha-pause.py':'fc708921310bba5cd73e2e7e75ab451ca403fa9aeaad57ec0acf8168db210162',
}

def need(ok,msg):
    if not ok: raise RuntimeError(msg)

def load(name):
    p=ROOT/name
    need(p.is_file() and not p.is_symlink(),'missing_helper: '+name)
    raw=p.read_bytes()
    need(hashlib.sha256(raw).hexdigest()==PINS[name],'helper_checksum: '+name)
    m=types.ModuleType(name.replace('-','_').removesuffix('.py'))
    m.__file__=str(p)
    exec(compile(raw,str(p),'exec'),m.__dict__)
    return m

def crc(raw):
    c=65535
    for b in raw:
        c^=b
        for _ in range(8):
            c=(c>>1)^0xa001 if c&1 else c>>1
    return c.to_bytes(2,'little')

def request(addr,count):
    need((addr,count) in ((141,16),(126,1),(138,1)),'read_not_allowlisted')
    body=struct.pack('>BBHH',17,3,addr,count)
    return body+crc(body)

def decode(raw,req,count):
    if raw.startswith(req):raw=raw[len(req):]
    if not raw:return dict(status='no_response')
    if len(raw)<5 or raw[0]!=17 or crc(raw[:-2])!=raw[-2:]:
        return dict(status='invalid_or_contended_response',received_bytes=len(raw))
    if raw[1]==0x83 and len(raw)==5:
        return dict(status='modbus_exception',code=raw[2])
    if raw[1]!=3 or raw[2]!=2*count or len(raw)!=5+2*count:
        return dict(status='unexpected_response',received_bytes=len(raw))
    return dict(status='read_ok',values=list(struct.unpack('>'+str(count)+'H',raw[3:-2])))

def owners():
    st=os.stat(PORT)
    need(stat.S_ISCHR(st.st_mode),'not_character_device')
    pids=set()
    for p in Path('/proc').iterdir():
        if not p.name.isdigit() or int(p.name)==os.getpid():continue
        try:
            for fd in (p/'fd').iterdir():
                try:q=fd.stat()
                except FileNotFoundError:continue
                if stat.S_ISCHR(q.st_mode) and q.st_rdev==st.st_rdev:
                    pids.add(int(p.name))
        except (FileNotFoundError,ProcessLookupError):continue
    return pids

def listen(ser,seconds):
    end=time.monotonic()+seconds
    raw=bytearray()
    while time.monotonic()<end:
        raw.extend(ser.read(min(256,4096-len(raw))))
        if len(raw)>=4096:break
    return bytes(raw)

def probe(pin):
    import serial
    root=Path('/sys/class/gpio')
    gpio=root/('gpio'+str(pin))
    need(not gpio.exists(),'direction_gpio_still_owned')
    created=False
    ser=None
    try:
        (root/'export').write_text(str(pin))
        created=True
        for _ in range(20):
            if (gpio/'direction').exists():break
            time.sleep(.02)
        # Match the original HaierPi direction convention: low=receive.
        (gpio/'direction').write_text('low')
        need((gpio/'value').read_text().strip()=='0','receive_direction_unconfirmed')
        ser=serial.Serial(PORT,baudrate=9600,bytesize=8,parity='E',
                          stopbits=1,timeout=.05,write_timeout=.5,exclusive=True)
        passive=listen(ser,8)
        print(json.dumps(dict(stage='passive_listen',bytes=len(passive))),flush=True)
        if passive:
            print(json.dumps(dict(status='external_bus_traffic_detected',
                queries_sent=0,register_writes=0,conclusion='same_port_active_probe_not_safe')),flush=True)
            return
        sent=0
        for addr,count in ((141,16),(126,1),(138,1)):
            if listen(ser,.5) or owners():
                print(json.dumps(dict(status='bus_became_busy',queries_sent=sent)),flush=True)
                break
            req=request(addr,count)
            try:
                (gpio/'value').write_text('1')
                need((gpio/'value').read_text().strip()=='1','transmit_direction_unconfirmed')
                need(ser.write(req)==len(req),'short_query')
                ser.flush()
            finally:
                (gpio/'value').write_text('0')
            sent+=1
            reply=listen(ser,.8)
            out=decode(reply,req,count)
            print(json.dumps(dict(address=addr,count=count,**out)),flush=True)
            if out['status']!='read_ok':break
        print(json.dumps(dict(status='probe_finished',queries_sent=sent,register_writes=0)),flush=True)
    finally:
        if ser is not None:ser.close()
        if created:
            try:(gpio/'value').write_text('0')
            finally:(root/'unexport').write_text(str(pin))

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--run-after-co-off',action='store_true')
    a=ap.parse_args()
    need(a.run_after_co_off and os.geteuid()==0,'explicit_root_run_after_co_off_required')
    base=load('install-unified-shadow-v02.py')
    helper=load('install-unified-shadow-v02-pause.py')
    external=load('install-unified-shadow-v02-ha-pause.py')
    need(Path(sys.executable).absolute()==base.PYTHON,'use_HaierPi_service_python')
    cfg=configparser.ConfigParser(interpolation=None,strict=False)
    cfg.read(['/opt/haier/config.ini.repo','/opt/haier/config.ini','/opt/config.ini'])
    need(cfg.get('MAIN','modbusdev').strip()==PORT,'configured_port_mismatch')
    pin=cfg.get('GPIO','modbus').strip()
    need(re.fullmatch(r'[0-9]{1,5}',pin) is not None,'invalid_direction_gpio')
    need(all(pin!=cfg.get('GPIO',key).strip() for key in ('freqlimit','heatdemand','cooldemand')),'gpio_overlap')
    with open(base.LOCK,'a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        panel=helper.Panel()
        deadline=time.monotonic()+90
        while True:
            try:old_inv=external.require_external_off(helper,base,panel);break
            except base.Blocked as exc:
                need(time.monotonic()<deadline,'CO_OFF_evidence_timeout')
                print(str(exc),flush=True);time.sleep(3)
        pid=int(base.systemctl('show','haier.service','-p','MainPID','--value'))
        need(pid>0 and owners()=={pid},'serial_ownership_unconfirmed')
        need(external.require_external_off(helper,base,panel)==old_inv,'service_changed')
        try:
            base.systemctl('stop','haier.service')
            need(not owners(),'serial_still_owned')
            probe(int(pin))
        finally:
            print('RESTORING HaierPi service',flush=True)
            base.systemctl('start','haier.service')
            if base.invocation()!=old_inv:base.check_health(old_inv)
            else:base.systemctl('is-active','--quiet','haier.service')
            print('SERVICE_RESTORED: fresh telemetry confirmed or original service still active.',flush=True)

if __name__=='__main__':
    def interrupted(signum,frame):raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupted)
    signal.signal(signal.SIGHUP,interrupted)
    try:main()
    except (Exception,KeyboardInterrupt) as exc:
        print('STOP:',str(exc)[:240],file=sys.stderr,flush=True)
        sys.exit(1)
    finally:
        print('CO_RESTORE_REQUIRED: enable CO manually only after service and telemetry confirmed.',flush=True)
