#!/usr/bin/python3 -I
"""Restricted Adaptive maintenance, v2. Retains the v1 diagnostic endpoint.
No arbitrary shell, raw register writes, or forced CO stop. Each deployment
requires a pinned, reviewed manifest and explicit per-job approval via HA v4.
The token is a consistency check, not proof of human approval.
"""
import ast
import contextlib
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import time
import types
import urllib.request

sys.dont_write_bytecode=True
OLD=Path('/usr/local/sbin/haierpi-maintenance-v1')
NEW=Path('/usr/local/sbin/haierpi-maintenance-v2')
GUARD=Path('/usr/local/sbin/haierpi-maintenance-guard')
DIR=Path('/var/lib/haierpi-maintenance-v2')
HELPER=DIR/'base.py'
PLAN=DIR/'plan.json'
LOG=DIR/'apply.log'
MAIN=Path('/opt/haier/main.py')
V1_SHA='4e123eb7acbed0c264f41b6a73b655d195655f8c92517899fa41de875c4bdcb6'
BASE_REF='84ef351ee1c4e87380e7adab410fe321137804a0'
BASE_SHA='854294e6368e24e8aa82c30c9dd91f76d1f3c86034f1d77dd4a790fa70c5f347'
REPO='https://raw.githubusercontent.com/petec999/hpi/'
PREFIX='maintenance/adaptive-updates/'
MAX_MAIN=32*1024*1024
MAX_MODULE=2*1024*1024
MODULES={'_hpi_unified_up_recheck','_hpi_adaptive_runtime','_hpi_adaptive_policy',
         '_hpi_diagnostic_advisors','_hpi_unified_history','_hpi_unified_shadow',
         '_hpi_stop_predictor_shadow','_hpi_stop_history','_hpi_unified_coordinator_shadow',
         '_hpi_stop_forecast_audit','_hpi_native_provenance'}
READ_V1={'ping','registers','watch-start','watch-status','watch-result'}
GUARD_OLD=b'#!/bin/sh\ncase "$SSH_CONNECTION" in\n  "192.168.1.49 "*) ;;\n  *) exit 126 ;;\nesac\nexec /usr/local/sbin/haierpi-maintenance-v1\n'
GUARD_NEW=GUARD_OLD.replace(b'haierpi-maintenance-v1\n',b'haierpi-maintenance-v2\n')

def need(ok,msg):
    if not ok:raise RuntimeError(msg)

def sha(b):return hashlib.sha256(b).hexdigest()

def hexval(v,n):
    return isinstance(v,str) and re.fullmatch('[0-9a-f]{'+str(n)+'}',v) is not None

def encoded(x):return json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()

def emit(x):print(json.dumps(x,separators=(',',':'),ensure_ascii=True),flush=True)

def checked(path,limit):
    s=path.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode&0o022 and s.st_size<=limit,'unsafe_file: '+path.name)
    return path.read_bytes()

def localdir():
    DIR.mkdir(mode=0o700,exist_ok=True)
    s=DIR.lstat()
    need(stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not s.st_mode&0o077,'unsafe_state_dir')

def atomic(path,raw,mode=0o600):
    if path.exists() or path.is_symlink():checked(path,MAX_MAIN)
    fd,tmp=tempfile.mkstemp(prefix='.'+path.name+'.',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            os.fchmod(f.fileno(),mode)
            f.write(raw);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
        fd=os.open(path.parent,os.O_DIRECTORY|os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

@contextlib.contextmanager
def lock(wait=0):
    fd=os.open(DIR/'lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    deadline=time.monotonic()+wait
    try:
        while True:
            try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:
                need(time.monotonic()<deadline,'maintenance_lock_busy')
                time.sleep(.1)
        yield
    finally:os.close(fd)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):return None

def fetch(ref,path,pin,limit):
    need(hexval(ref,40) and hexval(pin,64),'invalid_source_pin')
    need(path=='tools/install-unified-shadow-v02.py' or
         re.fullmatch(r'maintenance/adaptive-updates/(manifest\.json|_hpi_[a-z0-9_]+\.py)',path),'source_path_denied')
    op=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    with op.open(REPO+ref+'/'+path,timeout=15) as r:raw=r.read(limit+1)
    need(len(raw)<=limit and sha(raw)==pin,'download_checksum_or_size')
    return raw

def load(path,pin):
    raw=checked(path,MAX_MAIN)
    need(sha(raw)==pin,'local_helper_checksum: '+path.name)
    m=types.ModuleType('_hpi_maintenance_helper_'+path.name.replace('.','_'))
    m.__file__=str(path)
    exec(compile(raw,str(path),'exec'),m.__dict__)
    return m

def base():return load(HELPER,BASE_SHA)
def v1():return load(OLD,V1_SHA)

def panel_get(path,limit):
    need(path in ('/v2/api/state','/v2/api/adaptive-report'),'panel_path_denied')
    op,origin=v1().panel()
    with op.open(origin+path,timeout=10) as r:
        need(r.headers.get_content_type()=='application/json','panel_content_type')
        raw=r.read(limit+1)
    need(len(raw)<=limit,'panel_response_limit')
    d=json.loads(raw)
    need(isinstance(d,dict),'panel_schema')
    return d

def bounded(x,depth=0):
    if depth>=5:return None
    if isinstance(x,dict):
        return {str(k)[:100]:bounded(v,depth+1) for k,v in list(x.items())[:40]
                if not re.search(r'password|token|secret|credential|cookie|api_key',str(k),re.I)}
    if isinstance(x,list):return [bounded(v,depth+1) for v in x[-6:]]
    if isinstance(x,str):return x[:500]
    if x is None or type(x) in (bool,int,float):return x
    return None

def adaptive_report():
    d=panel_get('/v2/api/adaptive-report',16*1024*1024)
    state=panel_get('/v2/api/state',1024*1024)
    keys=('current_streak','levels','learning','capacity_learning','capacity_effects',
          'diagnostics','energy','curve_advice','curve_shadow_report','diagnostic_advisors',
          'operation_24h','thresholds','defrost_trace','heater_counter',
          'unified_shadow','unified_shadow_history','unified_native_evidence',
          'stop_predictor_shadow','unified_coordinator_shadow','stop_forecast_audit','events')
    out=dict(at=time.time(),adaptive=bounded(state.get('adaptive',{})),
             values=bounded(state.get('values',{})),
             frames=bounded(state.get('frames',{})),sections={})
    for k in keys:
        if k not in d:continue
        v=d[k]
        if isinstance(v,dict):
            v={a:b for a,b in v.items() if a not in ('timeline','rows','history','events','samples')}
        value=bounded(v)
        if len(encoded(out))+len(encoded(value))<=24000:out['sections'][k]=value
    out['available_report_keys']=list(d)[:100]
    out['bounded_summary']=True
    return out

def dump(n):return ast.dump(n,include_attributes=False)

def registration(name):
    return ast.parse('_am_module = _am_types.ModuleType('+repr(name)+')\n_am_sys.modules['+repr(name)+'] = _am_module\n').body

def embedded(tree):
    out={}
    for i,n in enumerate(tree.body):
        if not isinstance(n,ast.Expr) or not isinstance(n.value,ast.Call):continue
        e=n.value
        if not isinstance(e.func,ast.Name) or e.func.id!='exec' or len(e.args)!=2 or e.keywords:continue
        c=e.args[0]
        if not isinstance(c,ast.Call) or not isinstance(c.func,ast.Name) or c.func.id!='compile' or len(c.args)!=3 or c.keywords:continue
        if not all(isinstance(v,ast.Constant) and isinstance(v.value,str) for v in c.args):continue
        code,name,mode=[v.value for v in c.args]
        if not name.startswith('_hpi_'):continue
        need(i>=2 and name not in out and mode=='exec','embedded_contract')
        need(dump(e.args[1])==dump(ast.parse('_am_module.__dict__',mode='eval').body),'exec_contract')
        a,b=tree.body[i-2:i];x,y=registration(name)
        need(dump(a)==dump(x) and dump(b)==dump(y) and a.lineno+1==b.lineno and b.lineno+1==n.lineno,'registration_contract')
        need(a.lineno==a.end_lineno and b.lineno==b.end_lineno and n.lineno==n.end_lineno,'registration_layout')
        out[name]=(n,code)
    return out

def module_patch(raw,changes):
    text=raw.decode('utf-8','strict')
    need('\r' not in text and text.endswith('\n'),'source_line_endings')
    tree=ast.parse(text);mods=embedded(tree);lines=text.splitlines(keepends=True)
    need(bool(changes) and set(changes)<=MODULES and set(changes)<=set(mods),'module_not_allowed_or_missing')
    for name,(old_hash,new_raw) in changes.items():
        n,code=mods[name]
        need(sha(code.encode())==old_hash,'old_module_sha: '+name)
        source=new_raw.decode('utf-8','strict')
        need(len(new_raw)<=MAX_MODULE and '\x00' not in source and new_raw!=code.encode(),'invalid_new_module')
        compile(source,name,'exec')
        lines[n.lineno-1]='exec(compile('+ascii(source)+', '+repr(name)+', "exec"), _am_module.__dict__)\n'
    candidate=''.join(lines).encode()
    nt=ast.parse(candidate);nm=embedded(nt)
    need(set(nm)==set(mods),'module_set_changed')
    for name,(_,code) in mods.items():
        want=changes[name][1].decode() if name in changes else code
        need(nm[name][1]==want,'module_content_mismatch')
    def unpatched(t,m):
        omit={m[n][0].lineno for n in changes}
        return [dump(x) for x in t.body if x.lineno not in omit]
    need(unpatched(tree,mods)==unpatched(nt,nm),'unrelated_ast_change')
    for name in changes:lines[nm[name][0].lineno-1]=text.splitlines(keepends=True)[mods[name][0].lineno-1]
    need(''.join(lines).encode()==raw,'roundtrip_mismatch')
    compile(candidate,'candidate_main.py','exec')
    return candidate

def info():
    raw=checked(MAIN,MAX_MAIN)
    mods=embedded(ast.parse(raw))
    b=base()
    return dict(at=time.time(),main_sha256=sha(raw),bytes=len(raw),
                modules={k:sha(v[1].encode()) for k,v in mods.items()},
                service=b.systemctl('is-active','haier.service'),invocation=b.invocation(),
                supported_modules=sorted(MODULES),version=2)

def plan_status():
    if not PLAN.exists():return dict(state='not_staged')
    p=json.loads(checked(PLAN,32768))
    need(isinstance(p,dict),'plan_schema')
    return p

def store(p):atomic(PLAN,encoded(p))

def plan_files(i):
    pid=i.get('id')
    need(hexval(pid,32),'invalid_plan_id')
    folder=DIR/('plan-'+pid)
    st=folder.lstat()
    need(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o077,'unsafe_plan_dir')
    return folder/'original.py',folder/'candidate.py'

def validate_candidate(raw):
    need(len(raw)<=MAX_MAIN,'candidate_size')
    subprocess.run(['/opt/haier/env/bin/python','-I','-B','-c','import sys;compile(sys.stdin.buffer.read(),"candidate_main.py","exec")'],
                   input=raw,check=True,timeout=40,capture_output=True)

def make_stage(raw,candidate,details):
    current=plan_status()
    need(current.get('state') not in ('queued','running'),'deployment_in_progress')
    validate_candidate(candidate)
    immutable=dict(id=secrets.token_hex(16),created=time.time(),
                   old_main_sha256=sha(raw),new_main_sha256=sha(candidate),**details)
    digest=sha(encoded(immutable))
    p=dict(state='staged',immutable=immutable,digest=digest,approval='APPLY:'+digest[:16])
    # Each staged pair is immutable; an interrupted staging cannot overwrite
    # the previous plan's exact rollback bytes. Bound the total retained pairs.
    need(sum(1 for x in DIR.iterdir() if x.name.startswith('plan-'))<16,'plan_archive_limit')
    (DIR/('plan-'+immutable['id'])).mkdir(mode=0o700)
    original_path,candidate_path=plan_files(immutable)
    atomic(original_path,raw);atomic(candidate_path,candidate);store(p)
    return p

def stage(ref,pin):
    with lock():
        need(plan_status().get('state') not in ('queued','running'),'deployment_in_progress')
        d=json.loads(fetch(ref,PREFIX+'manifest.json',pin,16384))
        need(isinstance(d,dict) and set(d)=={'schema','description','main_sha256','modules'} and d['schema']==1,'manifest_schema')
        need(isinstance(d['description'],str) and 1<=len(d['description'])<=300,'manifest_description')
        raw=checked(MAIN,MAX_MAIN)
        need(hexval(d['main_sha256'],64) and sha(raw)==d['main_sha256'],'installed_main_sha_mismatch')
        need(isinstance(d['modules'],list) and 1<=len(d['modules'])<=3,'module_count')
        changes={};details=[]
        for m in d['modules']:
            need(isinstance(m,dict) and set(m)=={'name','old_sha256','new_sha256'},'module_manifest_schema')
            name=m['name']
            need(name in MODULES and name not in changes and hexval(m['old_sha256'],64) and hexval(m['new_sha256'],64),'module_manifest_value')
            body=fetch(ref,PREFIX+name+'.py',m['new_sha256'],MAX_MODULE)
            changes[name]=(m['old_sha256'],body);details.append(m)
        candidate=module_patch(raw,changes)
        return make_stage(raw,candidate,dict(description=d['description'],commit=ref,manifest_sha256=pin,modules=details))

def revert_stage(pid):
    with lock():
        p=plan_status();i=p.get('immutable',{})
        need(p.get('state')=='applied' and i.get('id')==pid,'applied_plan_required')
        raw=checked(MAIN,MAX_MAIN);original=checked(plan_files(i)[0],MAX_MAIN)
        need(sha(raw)==i['new_main_sha256'] and sha(original)==i['old_main_sha256'],'rollback_source_changed')
        return make_stage(raw,original,dict(description='Revert exact applied plan '+pid,rollback_of=pid,modules=[]))

def safe_idle(b,idle_check=None):
    inv=(idle_check or b.require_idle)()
    d=panel_get('/v2/api/state',1024*1024)
    a=d.get('adaptive',{});c=d.get('controls',{});v=d.get('values',{});f=d.get('frames',{})
    need(d.get('control_ready') is True and a.get('ready') is True and a.get('control')=='auto'
         and a.get('fault','missing') is None and a.get('activation_blocker','missing') is None
         and a.get('pending') is False and c.get('pch')=='on' and c.get('pdhw')=='off'
         and v.get('defrost') is False,'panel_not_safe_idle')
    for k in ('r141','r241'):
        x=f.get(k,{})
        need(x.get('fresh') is True and type(x.get('age_s')) in (int,float) and 0<=x['age_s']<=10,'panel_stale')
    need(b.invocation()==inv,'service_changed')
    return inv

def verify_plan(p,pid,digest,state):
    i=p.get('immutable',{})
    need(p.get('state')==state and i.get('id')==pid and p.get('digest')==digest and sha(encoded(i))==digest,'plan_mismatch_or_replay')
    need(0<=time.time()-i['created']<=86400,'plan_expired')
    original_path,candidate_path=plan_files(i)
    raw=checked(original_path,MAX_MAIN);candidate=checked(candidate_path,MAX_MAIN)
    need(sha(raw)==i['old_main_sha256'] and sha(candidate)==i['new_main_sha256'] and checked(MAIN,MAX_MAIN)==raw,'live_or_staged_bytes_changed')
    return raw,candidate

def launch(pid,digest,token):
    with lock():
        p=plan_status()
        need(token=='APPLY:'+digest[:16],'approval_token_mismatch')
        verify_plan(p,pid,digest,'staged')
        b=base()
        try:safe_idle(b)
        except (b.Blocked,RuntimeError) as e:
            return dict(state='deferred',reason=str(e)[:240],plan_id=pid,files_changed=False)
        p['state']='queued';p['queued_at']=time.time();p.pop('approval',None);store(p)
        try:
            if LOG.exists() or LOG.is_symlink():checked(LOG,1024*1024)
            logfd=os.open(LOG,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)
            with os.fdopen(logfd,'wb') as f:
                child=subprocess.Popen([sys.executable,'-I',str(NEW),'--apply-worker',pid,digest],
                     stdin=subprocess.DEVNULL,stdout=f,stderr=f,start_new_session=True,
                     close_fds=True,env={'PATH':'/usr/bin:/bin:/usr/sbin:/sbin','LANG':'C'})
        except BaseException:
            p['state']='failed_to_launch';store(p);raise
        return dict(state='queued',plan_id=pid,pid=child.pid,digest=digest)

def worker(pid,digest):
    # This entry is local-only; SSH users cannot choose argv or worker paths.
    with lock(15):
        p=plan_status()
        try:
            raw,candidate=verify_plan(p,pid,digest,'queued')
            b=base()
            with open(b.LOCK,'a') as f:
                fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                _,st=b.read_main()
                need(b.read_main()[0]==raw,'main_changed')
                try:safe_idle(b)
                except (b.Blocked,RuntimeError) as e:
                    p['state']='deferred';p['reason']=str(e)[:240];return
                p['state']='running';p['started_at']=time.time();store(p)
                native_idle=b.require_idle
                b.require_idle=lambda:safe_idle(b,native_idle)
                b.install(raw,candidate,st)
                need(checked(MAIN,MAX_MAIN)==candidate,'installed_hash_mismatch')
                p['state']='applied';p['main_sha256']=sha(candidate)
        except BaseException as e:
            p['state']='failed';p['reason']=type(e).__name__+': '+str(e)[:240]
            try:p['observed_main_sha256']=sha(checked(MAIN,MAX_MAIN))
            except Exception:pass
            raise
        finally:
            p['finished_at']=time.time();store(p)

def selftest():
    name='_hpi_unified_up_recheck'
    raw=('_am_module = _am_types.ModuleType('+repr(name)+')\n'
         '_am_sys.modules['+repr(name)+'] = _am_module\n'
         'exec(compile('+repr('x=1\n')+', '+repr(name)+', "exec"), _am_module.__dict__)\n'
         'unchanged = 8\n').encode()
    new=module_patch(raw,{name:(sha(b'x=1\n'),b'x=2\n')})
    need(embedded(ast.parse(new))[name][1]=='x=2\n' and new.endswith(b'unchanged = 8\n'),'selftest_patch')
    for change in ({name:('0'*64,b'x=2\n')},{'_hpi_bad':(sha(b'x=1\n'),b'x=2\n')},{name:(sha(b'x=1\n'),b'if :\n')}):
        try:module_patch(raw,change)
        except (RuntimeError,SyntaxError):pass
        else:raise RuntimeError('selftest_rejection')
    emit(dict(state='selftest_pass',checks=4))

def install():
    need('SSH_ORIGINAL_COMMAND' not in os.environ,'local_install_only')
    selftest();localdir()
    need(sha(checked(OLD,MAX_MAIN))==V1_SHA,'v1_checksum_mismatch')
    st=NEW.parent.stat()
    need(st.st_uid==0 and not st.st_mode&0o022,'unsafe_gateway_parent')
    old=checked(GUARD,4096)
    need(old in (GUARD_OLD,GUARD_NEW),'unexpected_guard_content')
    helper=fetch(BASE_REF,'tools/install-unified-shadow-v02.py',BASE_SHA,MAX_MAIN)
    if HELPER.exists():need(sha(checked(HELPER,MAX_MAIN))==BASE_SHA,'different_base_helper')
    else:atomic(HELPER,helper)
    raw=Path(__file__).read_bytes();compile(raw,str(NEW),'exec')
    if NEW.exists():need(checked(NEW,MAX_MAIN)==raw,'different_v2_gateway')
    else:atomic(NEW,raw,0o755)
    need(NEW.stat().st_mode&0o100,'gateway_not_executable')
    current=info()
    # Smoke-check authenticated panel before changing dispatcher.
    p=panel_get('/v2/api/state',1024*1024)
    need(isinstance(p.get('adaptive'),dict),'panel_state_missing')
    backup=DIR/'guard.before-v2'
    if old==GUARD_OLD:
        if backup.exists():need(checked(backup,4096)==old,'guard_backup_mismatch')
        else:atomic(backup,old)
        need(checked(GUARD,4096)==old,'guard_changed')
        atomic(GUARD,GUARD_NEW,0o755)
    emit(dict(state='installed',version=2,main_sha256=current['main_sha256'],service=current['service'],
              existing_watch_preserved=True,service_restarted=False,policy='fixed_commands_staged_adaptive_only'))

def main():
    need(os.geteuid()==0,'root_required')
    if sys.argv[1:]==['--self-test']:selftest();return
    if sys.argv[1:]==['--install']:install();return
    if len(sys.argv)==4 and sys.argv[1]=='--apply-worker':
        need('SSH_ORIGINAL_COMMAND' not in os.environ,'local_worker_only')
        localdir();worker(sys.argv[2],sys.argv[3]);return
    need(len(sys.argv)==1,'unexpected_arguments')
    src=os.environ.get('SSH_CONNECTION','').split()
    need(len(src)==4 and src[0]=='192.168.1.49','source_denied')
    cmd=os.environ.get('SSH_ORIGINAL_COMMAND','')
    if cmd in READ_V1:os.execv(str(OLD),[str(OLD)])
    localdir()
    if cmd=='adaptive-info':emit(info());return
    if cmd=='adaptive-report':emit(adaptive_report());return
    if cmd=='adaptive-plan':emit(plan_status());return
    args=cmd.split(' ')
    if len(args)==3 and args[0]=='adaptive-stage' and hexval(args[1],40) and hexval(args[2],64):
        emit(stage(args[1],args[2]));return
    if len(args)==2 and args[0]=='adaptive-revert-stage' and hexval(args[1],32):
        emit(revert_stage(args[1]));return
    if len(args)==4 and args[0]=='adaptive-apply' and hexval(args[1],32) and hexval(args[2],64):
        emit(launch(args[1],args[2],args[3]));return
    raise RuntimeError('command_not_allowed')

if __name__=='__main__':
    def interrupted(signum,frame):raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupted)
    try:main()
    except (Exception,KeyboardInterrupt) as e:
        emit(dict(state='error',error=str(e)[:240] if isinstance(e,RuntimeError) else type(e).__name__))
        sys.exit(1)
