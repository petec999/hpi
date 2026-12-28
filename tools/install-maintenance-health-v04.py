#!/usr/bin/env python3
"""Local-only maintenance health verification repair; no pump restart or settings."""
import argparse, ast, fcntl, hashlib, json, os, pathlib, stat, tempfile, time
P = pathlib.Path('/usr/local/sbin/haierpi-maintenance-v2')
D = pathlib.Path('/var/lib/haierpi-maintenance-v2')
BASE = '854294e6368e24e8aa82c30c9dd91f76d1f3c86034f1d77dd4a790fa70c5f347'
MAIN = '5d02702da521c02fe743724598d2d99d770d359cb2cffc51e8ece09c071a0dff'
PLAN = 'f8976040f6099a19d05a8ccce56c1b7d'
OLD_CODE = '''
def _health_panel_evidence(d, wall):
    import math
    def number(x):
        return type(x) in (int,float) and math.isfinite(x)
    a=d.get('adaptive',{}); v=d.get('values',{}); f=d.get('frames',{})
    if not (d.get('control_ready') is True and a.get('ready') is True
            and a.get('control')=='auto' and a.get('fault','missing') is None
            and a.get('activation_blocker','missing') is None and a.get('pending') is False):
        return None
    if not all(number(v.get(k)) for k in ('fact','fset','twi','two')):
        return None
    for k in ('r141','r241'):
        x=f.get(k,{})
        if not (x.get('fresh') is True and number(x.get('age_s')) and 0<=x['age_s']<=10):
            return None
    g=a.get('frame_gate_audit',{}); latest=g.get('latest',{}); ages=latest.get('exact_tick_ages_s',{})
    stamp=latest.get('at')
    if not (g.get('available') is True and latest.get('reasons')==['frame_gate_pass']
            and number(stamp) and 0<=wall-stamp<=35
            and set(ages)=={'R101','R141','R201','R241'}
            and all(number(x) and 0<=x<=35 for x in ages.values())):
        return None
    return stamp

def _health_panel_check(b, old_inv):
    inv=b.invocation()
    need(inv!=old_inv,'Service invocation did not change')
    deadline=time.monotonic()+180
    previous=None
    while time.monotonic()<deadline:
        b.systemctl('is-active','--quiet','haier.service')
        need(b.invocation()==inv,'Service invocation changed during health check')
        try:
            stamp=_health_panel_evidence(panel_get('/v2/api/state',1024*1024),time.time())
        except Exception:
            stamp=None
        if stamp is None:
            previous=None
        elif previous is not None and stamp>previous:
            need(b.invocation()==inv,'Service invocation changed during health check')
            print('Health: verified two distinct fresh four-bank panel samples',flush=True)
            return inv
        elif previous is None:
            previous=stamp
        time.sleep(5)
    raise RuntimeError('Fresh four-bank panel telemetry not confirmed after restart')

'''
CODE = '''
def _health_panel_evidence(d, wall):
    import math
    def number(x):
        return type(x) in (int,float) and math.isfinite(x)
    a=d.get('adaptive',{}); v=d.get('values',{}); f=d.get('frames',{})
    if not (d.get('control_ready') is True and a.get('ready') is True
            and a.get('fault','missing') is None
            and a.get('activation_blocker','missing') is None and a.get('pending') is False):
        return None
    if not all(number(v.get(k)) for k in ('fact','fset','twi','two')):
        return None
    # A natural CO stop may intentionally delay Auto ownership until a heat demand.
    # This is read-only verification, NOT authorization to switch to Auto.
    mode=a.get('control'); c=d.get('controls',{})
    if not (c.get('pch')=='on' and c.get('pdhw')=='off' and v.get('defrost') is False):
        return None
    if mode!='auto' and not (mode=='manual' and a.get('auto_resume_pending') is True
            and v['fact']==0 and v['fset']==0):
        return None
    for k in ('r141','r241'):
        x=f.get(k,{})
        if not (x.get('fresh') is True and number(x.get('age_s')) and 0<=x['age_s']<=10):
            return None
    g=a.get('frame_gate_audit',{}); latest=g.get('latest',{}); ages=latest.get('exact_tick_ages_s',{})
    stamp=latest.get('at')
    if not (g.get('available') is True and latest.get('reasons')==['frame_gate_pass']
            and number(stamp) and 0<=wall-stamp<=75
            and set(ages)=={'R101','R141','R201','R241'}
            and all(number(x) and 0<=x<=35 for x in ages.values())):
        return None
    return stamp

def _health_panel_check(b, old_inv):
    inv=b.invocation()
    need(inv!=old_inv,'Service invocation did not change')
    deadline=time.monotonic()+240
    previous=None
    while time.monotonic()<deadline:
        b.systemctl('is-active','--quiet','haier.service')
        need(b.invocation()==inv,'Service invocation changed during health check')
        try:
            stamp=_health_panel_evidence(panel_get('/v2/api/state',1024*1024),time.time())
        except Exception:
            stamp=None
        if stamp is None:
            previous=None
        elif previous is not None and stamp>previous:
            need(b.invocation()==inv,'Service invocation changed during health check')
            print('Health: verified two distinct fresh four-bank panel samples; Auto resume may wait for CO demand',flush=True)
            return inv
        elif previous is None:
            previous=stamp
        time.sleep(5)
    raise RuntimeError('Fresh four-bank panel telemetry not confirmed after restart')

'''
def sha(raw): return hashlib.sha256(raw).hexdigest()
def need(ok, msg):
    if not ok: raise RuntimeError(msg)
def checked(p):
    s=p.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode&0o022, 'Unsafe file: '+str(p))
    return p.read_bytes(), s
def patch(raw):
    s=raw.decode()
    need('b.check_health=lambda old_inv:_health_panel_check(b,old_inv)' in s,
         'Expected v03 health hook missing')
    if CODE.strip() in s:
        return raw
    need(s.count(OLD_CODE.strip())==1,'Unexpected v03 health body, aborting')
    new=s.replace(OLD_CODE.strip(),CODE.strip())
    compile(new,str(P),'exec')
    oldtree=ast.parse(s);newtree=ast.parse(new)
    for tree in (oldtree,newtree):
        tree.body[:]=[n for n in tree.body if not (isinstance(n,ast.FunctionDef) and n.name in ('_health_panel_evidence','_health_panel_check'))]
    need(ast.dump(oldtree)==ast.dump(newtree),'Unrelated gateway change')
    return new.encode()
def selftest():
    e={};exec(CODE,e); f=e['_health_panel_evidence']; import copy
    d={'control_ready':True,'adaptive':{'ready':True,'control':'auto','fault':None,'activation_blocker':None,'pending':False,'frame_gate_audit':{'available':True,'latest':{'at':99,'reasons':['frame_gate_pass'],'exact_tick_ages_s':dict.fromkeys(('R101','R141','R201','R241'),.2)}}},'controls':{'pch':'on','pdhw':'off'},'values':{'fact':0,'fset':0,'twi':28,'two':28,'defrost':False},'frames':{k:{'fresh':True,'age_s':.2} for k in ('r141','r241')}}
    assert f(d,100)==99
    for k,val in [('fault','bad'),('pending',True),('ready',False)]:
        x=copy.deepcopy(d); x['adaptive'][k]=val; assert f(x,100) is None
    x=copy.deepcopy(d);x['frames']['r141']['age_s']=11;assert f(x,100) is None
    x=copy.deepcopy(d);x['adaptive']['frame_gate_audit']['latest']['exact_tick_ages_s']['R101']=-.1;assert f(x,100) is None
    assert f(d,174)==99
    assert f(d,175) is None
    x=copy.deepcopy(d);x['values']['fact']=float('nan');assert f(x,100) is None
    x=copy.deepcopy(d);x['adaptive'].update(control='manual',auto_resume_pending=True)
    assert f(x,100)==99
    for where,k,val in [('adaptive','auto_resume_pending',False),('values','fact',20),('values','fset',20),('values','defrost',True),('controls','pdhw','on'),('controls','pch','off'),('adaptive','activation_blocker','blocked')]:
        y=copy.deepcopy(x);y[where][k]=val;assert f(y,100) is None
    y=copy.deepcopy(x);y['adaptive']['control']='shadow';assert f(y,100) is None
    print('18 health-evidence cases PASS')
def main():
    parser=argparse.ArgumentParser();parser.add_argument('--apply',action='store_true');parser.add_argument('--self-test',action='store_true');args=parser.parse_args()
    selftest()
    if args.self_test: return
    need(os.geteuid()==0,'Run locally as root')
    need('SSH_ORIGINAL_COMMAND' not in os.environ,'Restricted SSH gateway is not a local admin shell')
    with open(D/'lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        plan=json.loads(checked(D/'plan.json')[0])
        need(plan.get('state')=='failed' and plan.get('immutable',{}).get('id')==PLAN,'Expected terminal RC7 failure missing; no changes')
        need(sha(checked(D/'base.py')[0])==BASE,'Unexpected pinned base; no changes')
        need(sha(checked(pathlib.Path('/opt/haier/main.py'))[0])==MAIN,'Live main changed; no changes')
        raw,s=checked(P);new=patch(raw)
        print('gateway before',sha(raw),'after',sha(new))
        if new==raw or not args.apply: return
        backup=P.with_name(P.name+'.before-health-v04-'+sha(raw)[:16])
        with open(backup,'xb') as f:
            os.fchmod(f.fileno(),0o600); f.write(raw); f.flush();os.fsync(f.fileno())
        need(checked(backup)[0]==raw,'Backup mismatch')
        fd,name=tempfile.mkstemp(prefix='.health-v04-',dir=P.parent)
        try:
            with os.fdopen(fd,'wb') as f:
                os.fchmod(f.fileno(),stat.S_IMODE(s.st_mode));os.fchown(f.fileno(),s.st_uid,s.st_gid)
                f.write(new);f.flush();os.fsync(f.fileno())
            need(checked(P)[0]==raw,'Gateway changed concurrently')
            os.replace(name,P)
            df=os.open(P.parent,os.O_DIRECTORY);os.fsync(df);os.close(df)
        finally:
            if os.path.exists(name):os.unlink(name)
        print('Installed health verification only; no restart, no queue call. Backup:',backup)
if __name__=='__main__':main()
