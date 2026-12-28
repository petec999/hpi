#!/usr/bin/env python3
"""Local-only maintenance health verification repair; no pump restart or settings."""
import argparse, ast, fcntl, hashlib, json, os, pathlib, stat, tempfile, time
P = pathlib.Path('/usr/local/sbin/haierpi-maintenance-v2')
D = pathlib.Path('/var/lib/haierpi-maintenance-v2')
BASE = '854294e6368e24e8aa82c30c9dd91f76d1f3c86034f1d77dd4a790fa70c5f347'
OLD_CODES = ('''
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
'''.strip(), '''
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
'''.strip())
CODE = '''
def _health_panel_evidence(d, wall):
    import math
    def number(x):
        return type(x) in (int,float) and math.isfinite(x)
    a=d.get('adaptive',{}); v=d.get('values',{}); f=d.get('frames',{})
    c=d.get('controls',{})
    for k,ok in (
        ('control_ready',d.get('control_ready') is True),
        ('adaptive_ready',a.get('ready') is True),
        ('fault',a.get('fault','missing') is None),
        ('activation_blocker',a.get('activation_blocker','missing') is None),
        ('pending',a.get('pending') is False),
        ('co_mode',c.get('pch')=='on' and c.get('pdhw')=='off'),
        ('defrost',v.get('defrost') is False),
        ('numeric_values',all(number(v.get(k)) for k in ('fact','fset','twi','two')))):
        if not ok: return None,k
    mode=a.get('control')
    if mode!='auto' and not (mode=='manual' and a.get('auto_resume_pending') is True
                            and v['fact']==0 and v['fset']==0):
        return None,'ownership'
    for k in ('r141','r241'):
        x=f.get(k,{})
        if not (x.get('fresh') is True and number(x.get('age_s')) and 0<=x['age_s']<=10):
            return None,'panel_frame_'+k
    g=a.get('frame_gate_audit',{}); latest=g.get('latest',{}); ages=latest.get('exact_tick_ages_s',{})
    stamp=latest.get('at'); delay=latest.get('copy_delay_ms')
    if not (g.get('available') is True and number(stamp) and 0<=wall-stamp<=75):
        return None,'audit_stale_or_missing'
    # This verifies communication, not causal eligibility for Adaptive learning.
    # A legitimate native-evidence rejection must not masquerade as a failed serial link.
    if latest.get('reasons') not in (['frame_gate_pass'],['native_evidence_unconfirmed']):
        return None,'audit_rejection'
    if not (number(delay) and 0<=delay<=1000 and set(ages)=={'R101','R141','R201','R241'}):
        return None,'four_bank_incomplete'
    for key,age in ages.items():
        # exact_tick_ages_s is relative to tick; copy is later. Allow <=1ms
        # rounding only, never accept a stale or future-at-copy frame.
        if not (number(age) and -0.001<=age+delay/1000<=10):
            return None,'bank_age_'+key
    return stamp,'ok'

def _health_panel_check(b, old_inv):
    from collections import Counter
    inv=b.invocation()
    need(inv!=old_inv,'Service invocation did not change')
    started=time.time()
    deadline=time.monotonic()+240
    previous=None
    reasons=Counter()
    while time.monotonic()<deadline:
        b.systemctl('is-active','--quiet','haier.service')
        need(b.invocation()==inv,'Service invocation changed during health check')
        try:
            stamp,reason=_health_panel_evidence(panel_get('/v2/api/state',1024*1024),time.time())
        except Exception as exc:
            stamp,reason=None,'panel_read_'+type(exc).__name__
        if stamp is None:
            reasons[reason]+=1
            if reason in ('control_ready','adaptive_ready','fault','activation_blocker','pending',
                          'co_mode','defrost','numeric_values','ownership'):
                previous=None
        elif stamp<started:
            reasons['pre_check_sample']+=1
        elif previous is not None and stamp>previous and stamp-previous<=90:
            need(b.invocation()==inv,'Service invocation changed during health check')
            print('Health: verified two distinct fresh four-bank panel samples',flush=True)
            return inv
        elif previous is None or stamp-previous>90:
            previous=stamp
        time.sleep(5)
    raise RuntimeError('Fresh four-bank panel telemetry not confirmed; blockers='+','.join(
        k+':'+str(n) for k,n in reasons.most_common(8)))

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
         'Expected health hook missing')
    if CODE.strip() in s:
        return raw
    matches=[x for x in OLD_CODES if s.count(x)==1]
    need(len(matches)==1,'Unexpected health body, aborting')
    new=s.replace(matches[0],CODE.strip())
    compile(new,str(P),'exec')
    oldtree=ast.parse(s);newtree=ast.parse(new)
    for tree in (oldtree,newtree):
        tree.body[:]=[n for n in tree.body if not (isinstance(n,ast.FunctionDef) and n.name in ('_health_panel_evidence','_health_panel_check'))]
    need(ast.dump(oldtree)==ast.dump(newtree),'Unrelated gateway change')
    return new.encode()
def selftest():
    e={};exec(CODE,e); f=e['_health_panel_evidence']; import copy
    d={'control_ready':True,'adaptive':{'ready':True,'control':'auto','fault':None,'activation_blocker':None,'pending':False,'frame_gate_audit':{'available':True,'latest':{'at':99,'reasons':['frame_gate_pass'],'copy_delay_ms':4.712,'exact_tick_ages_s':dict.fromkeys(('R101','R141','R201','R241'),.2)}}},'controls':{'pch':'on','pdhw':'off'},'values':{'fact':0,'fset':0,'twi':28,'two':28,'defrost':False},'frames':{k:{'fresh':True,'age_s':.2} for k in ('r141','r241')}}
    assert f(d,100)==(99,'ok')
    for section,k,val in [('adaptive','fault','bad'),('adaptive','pending',True),('adaptive','ready',False),('adaptive','activation_blocker','blocked'),('adaptive','control','shadow'),('values','defrost',True),('values','fact',float('nan')),('controls','pdhw','on'),('controls','pch','off')]:
        x=copy.deepcopy(d); x[section][k]=val; assert f(x,100)[0] is None
    x=copy.deepcopy(d);x['frames']['r141']['age_s']=11;assert f(x,100)[0] is None
    assert f(d,174)[0]==99
    assert f(d,175)[0] is None
    x=copy.deepcopy(d);x['adaptive'].update(control='manual',auto_resume_pending=True)
    assert f(x,100)[0]==99
    for where,k,val in [('adaptive','auto_resume_pending',False),('values','fact',20),('values','fset',20)]:
        y=copy.deepcopy(x);y[where][k]=val;assert f(y,100)[0] is None
    x=copy.deepcopy(d);l=x['adaptive']['frame_gate_audit']['latest']
    l['reasons']=['native_evidence_unconfirmed'];l['exact_tick_ages_s']['R141']=-.0015
    assert f(x,100)[0]==99
    l['exact_tick_ages_s']['R141']=-.1;assert f(x,100)[0] is None
    l['exact_tick_ages_s']['R141']=11;assert f(x,100)[0] is None
    l['exact_tick_ages_s']['R141']=.2; l['reasons']=['pending_or_target_mismatch'];assert f(x,100)[0] is None
    l['reasons']=['frame_gate_pass']; del l['exact_tick_ages_s']['R201'];assert f(x,100)[0] is None
    for old in OLD_CODES:
        orig=(old+'\ndef worker(pid,digest):\n    b.check_health=lambda old_inv:_health_panel_check(b,old_inv)\n').encode()
        out=patch(orig);assert patch(out)==out
    print('23 health-evidence/compatibility tests PASS')
def main():
    parser=argparse.ArgumentParser();parser.add_argument('--apply',action='store_true');parser.add_argument('--self-test',action='store_true');parser.add_argument('--expected-plan');parser.add_argument('--expected-main');args=parser.parse_args()
    selftest()
    if args.self_test: return
    import re
    need(re.fullmatch('[a-f0-9]{32}',args.expected_plan or '') and re.fullmatch('[a-f0-9]{64}',args.expected_main or ''),'Supply the expected failed plan and live main SHA')
    need(os.geteuid()==0,'Run locally as root')
    need('SSH_ORIGINAL_COMMAND' not in os.environ,'Restricted SSH gateway is not a local admin shell')
    with open(D/'lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        plan=json.loads(checked(D/'plan.json')[0])
        need(plan.get('state')=='failed' and plan.get('immutable',{}).get('id')==args.expected_plan,'Expected terminal failed plan missing; no changes')
        need(sha(checked(D/'base.py')[0])==BASE,'Unexpected pinned base; no changes')
        need(sha(checked(pathlib.Path('/opt/haier/main.py'))[0])==args.expected_main,'Live main changed; no changes')
        raw,s=checked(P);new=patch(raw)
        print('gateway before',sha(raw),'after',sha(new))
        if new==raw or not args.apply: return
        backup=P.with_name(P.name+'.before-health-v05-'+sha(raw)[:16])
        with open(backup,'xb') as f:
            os.fchmod(f.fileno(),0o600); f.write(raw); f.flush();os.fsync(f.fileno())
        need(checked(backup)[0]==raw,'Backup mismatch')
        fd,name=tempfile.mkstemp(prefix='.health-v05-',dir=P.parent)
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
