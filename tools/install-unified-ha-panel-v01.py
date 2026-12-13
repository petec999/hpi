#!/usr/bin/env python3
"""HA analysis display in the existing authenticated Unified WWW page.
Default dry-run, no service changes. Apply only at verified natural idle.
No device commands, native runtime/exports untouched, no key in browser.
"""
import argparse
import ast
import fcntl
import hashlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import types
sys.dont_write_bytecode=True
OLD_MAIN='964cb53c056de149cc75b786e012d96bdafaac6f0984fdf9b5ed46d84a0e26a5'
BASE_PIN='854294e6368e24e8aa82c30c9dd91f76d1f3c86034f1d77dd4a790fa70c5f347'
HTML='_WV_ADAPTIVE_REPORT_HTML'
ANCHOR='try{uhComfortPaint(s);}catch(_comfortError){'
CARD='<p id="uh-comfort-status" role="status">'
SERVER="# BEGIN PASSIVE UNIFIED HA PANEL v0.1\nimport configparser as _uha_config\nimport ipaddress as _uha_ip\nimport json as _uha_json\nimport math as _uha_math\nimport re as _uha_re\nimport socket as _uha_socket\nimport threading as _uha_thread\nimport time as _uha_time\nimport urllib.parse as _uha_url\nimport urllib.request as _uha_http\n\n_uha_lock = _uha_thread.Lock()\n_uha_cache = None\n_uha_cache_mono = 0.0\n\nclass _UhaNoRedirect(_uha_http.HTTPRedirectHandler):\n    def redirect_request(self, *args, **kwargs):\n        return None\n\n\ndef _uha_hold(reason):\n    return dict(version='0.3',diagnostic_only=True,write_authorized=False,\n                intervention_authorized=False,available=False,status='hold',reason=reason)\n\n\ndef _uha_num(v):\n    return type(v) in (float,int) and _uha_math.isfinite(v)\n\n\ndef _uha_origin(address, port, resolver=_uha_socket.getaddrinfo):\n    u=_uha_url.urlsplit(address.strip())\n    if u.scheme not in ('http','https') or not u.hostname or u.username is not None or u.password is not None or u.path not in ('','/') or u.query or u.fragment:\n        raise ValueError('invalid_local_ha_origin')\n    p=int(port) if port else (u.port or (443 if u.scheme=='https' else 80))\n    if not 1<=p<=65535 or (u.port is not None and u.port!=p):\n        raise ValueError('invalid_local_ha_port')\n    try:\n        addresses=[_uha_ip.ip_address(u.hostname)]\n    except ValueError:\n        # For a configured LAN hostname, pin the resolved address. HTTPS\n        # name/certificate validation is never disabled; require literal there.\n        if u.scheme!='http':raise ValueError('https_hostname_requires_pin')\n        addresses=list(dict.fromkeys(_uha_ip.ip_address(x[4][0].split('%')[0]) for x in resolver(u.hostname,p,type=_uha_socket.SOCK_STREAM)))\n    nets=tuple(_uha_ip.ip_network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16','127.0.0.0/8','fc00::/7','::1/128'))\n    if not addresses or not all(any(ip in n for n in nets) for ip in addresses):raise ValueError('ha_origin_not_lan')\n    ip=addresses[0];host='['+str(ip)+']' if ip.version==6 else str(ip)\n    return u.scheme+'://'+host+':'+str(p)\n\n\ndef _uha_validate(data,now):\n    # Only the single named, passive analysis entity is accepted. No config,\n    # credentials, or raw native/Recorder data are forwarded to the browser.\n    if not isinstance(data,dict) or data.get('entity_id')!='sensor.haierpi_unified_analysis':return _uha_hold('ha_entity_unconfirmed')\n    a=data.get('attributes');r=a.get('report') if isinstance(a,dict) else None\n    if not isinstance(r,dict) or r.get('version') not in ('0.7.1','0.7.2') or r.get('diagnostic_only') is not True or r.get('write_authorized') is not False or r.get('intervention_authorized') is not False:\n        return _uha_hold('ha_analysis_contract')\n    t=r.get('as_of');end=r.get('window_end')\n    if not _uha_num(t) or not 0<=now-t<=600:return _uha_hold('ha_analysis_stale')\n    if not _uha_num(end) or not 0<=now-end<=900 or not end<=t:return _uha_hold('ha_window_unconfirmed')\n    if r.get('collector_verified') is not True or r.get('native_verified') is not True:return _uha_hold('ha_join_unconfirmed')\n    def pick(d,keys):return {k:d[k] for k in keys if k in d}\n    def passive(d):return isinstance(d,dict) and d.get('diagnostic_only') is True and d.get('write_authorized') is False\n    def obj(d,keys):return pick(d,keys) if passive(d) else None\n    # The existing uhComfortPaint performs its additional schema, freshness,\n    # and physical range checks. Only reviewed report fields are transported.\n    c=r.get('comfort_curve_shadow');m=r.get('thermal_demand_shadow');j=r.get('comfort_coordination');arc=r.get('thermal_hour_archive')\n    ckeys=('version','diagnostic_only','write_authorized','intervention_authorized','available','status','reason','as_of','window_end','eligible_windows','strict_room_windows','native_curve_c')\n    comfort=obj(c,ckeys)\n    if comfort is not None:\n        comfort['strict']=obj(c.get('strict'),('version','diagnostic_only','write_authorized','status','reason','base_curve_c','candidate_curve_c'))\n        vs=c.get('event_variants');comfort['event_variants']=[obj(v,('diagnostic_only','write_authorized','status','reason','max_report_age_s','hypothetical_curve_c','candidate_curve_c','provisional_windows')) for v in vs] if isinstance(vs,list) and len(vs)<=2 else []\n    thermal=obj(m,('version','diagnostic_only','write_authorized','intervention_authorized','status','reason','as_of','window_end','forecast_scope','accepted_hours','rejected_hours','train_hours','validation_hours','validation_mae_k','persistence_mae_k','holding_heat_kw'))\n    if thermal is not None:\n        # Do not export scenario predictions without complete independent\n        # current-hour confirmation, even if an old fit was valid.\n        thermal['predictions']=[]\n        scenario=m.get('scenario');pred=m.get('predictions')\n        if r.get('supervisor_coverage_confirmed') is True and r.get('active_co_windows')==12 and r.get('strict_room_windows')==12 and r.get('energy_windows')==12 and m.get('status')=='observe_only' and m.get('window_end')==end and isinstance(scenario,dict) and isinstance(pred,list) and len(pred)<=3 and all(isinstance(p,dict) for p in pred):\n            thermal['scenario']=pick(scenario,('assumption','room_c','outdoor_c','delivered_heat_kw'))\n            thermal['predictions']=[pick(p,('minutes','room_c')) for p in pred]\n        else:thermal['holding_heat_kw']=None\n    out=dict(version='0.3',diagnostic_only=True,write_authorized=False,intervention_authorized=False,available=True,status='hold',reason='ha_diagnostic_join',external_shadow_as_of=t,ha_analysis_version=r['version'],window_end=end,collector_verified=True,native_verified=True,supervisor_coverage_confirmed=r.get('supervisor_coverage_confirmed') is True,\n             comfort_curve_shadow=comfort,thermal_demand_shadow=thermal,\n             comfort_coordination=obj(j,('version','diagnostic_only','write_authorized','intervention_authorized','status','reason','candidate_curve_c','hypothetical_curve_c')),\n             thermal_hour_archive=obj(arc,('diagnostic_only','write_authorized','status','reason','stored_hours','accepted_hours','retention_days','last_candidate_end','last_candidate_accepted','last_candidate_reason')))\n    for key in ('native_rows','native_confirmed_rows','active_co_windows','native_target_windows','strict_room_windows','energy_windows','energy_direct_kwh','selected_windows_cop','complete_hour_cop'):\n        value=r.get(key);out[key]=value if _uha_num(value) else None\n    # Enforce a bounded, finite serialization before passing to Flask.\n    try:\n        if len(_uha_json.dumps(out,ensure_ascii=True,allow_nan=False))>20000:return _uha_hold('ha_analysis_size')\n    except (ValueError,TypeError):return _uha_hold('ha_analysis_invalid')\n    return out\n\n\ndef _uha_fetch():\n    cfg=_uha_config.ConfigParser(interpolation=None,strict=False)\n    cfg.read(['/opt/haier/config.ini.repo','/opt/config.ini'],encoding='utf-8')\n    ha=cfg['HOMEASSISTANT'];key=ha.get('KEY','').strip()\n    if not key:return _uha_hold('ha_api_unconfigured')\n    origin=_uha_origin(ha.get('HAADDR',''),ha.get('HAPORT','').strip())\n    opener=_uha_http.build_opener(_uha_http.ProxyHandler({}),_UhaNoRedirect())\n    req=_uha_http.Request(origin+'/api/states/sensor.haierpi_unified_analysis',method='GET',headers={'Authorization':'Bearer '+key,'Accept':'application/json'})\n    with opener.open(req,timeout=3) as res:\n        if res.status!=200 or res.headers.get_content_type()!='application/json':return _uha_hold('ha_api_response')\n        raw=res.read(65537)\n    if len(raw)>65536:return _uha_hold('ha_api_size')\n    return _uha_validate(_uha_json.loads(raw),_uha_time.time())\n\n\ndef _uha_view():\n    global _uha_cache,_uha_cache_mono\n    if not _uha_lock.acquire(blocking=False):return _uha_hold('ha_read_busy')\n    try:\n        now=_uha_time.monotonic()\n        if _uha_cache is not None and 0<=now-_uha_cache_mono<=15:\n            if _uha_cache.get('available') is not True or 0<=_uha_time.time()-_uha_cache.get('external_shadow_as_of',0)<=600:return _uha_cache\n        try:_uha_cache=_uha_fetch()\n        except Exception:_uha_cache=_uha_hold('ha_read_unavailable')\n        _uha_cache_mono=_uha_time.monotonic()\n        return _uha_cache\n    finally:_uha_lock.release()\n\n@app.route('/v2/api/unified-ha-analysis',methods=['GET'])\n@login_required\ndef _wv_unified_ha_analysis_json():\n    return _wv_headers(_wv_jsonify(_uha_view()))\n# END PASSIVE UNIFIED HA PANEL v0.1\n"
JS="let uhHaSeq=0;\nasync function uhHaRefresh(){\n const seq=++uhHaSeq,st=document.getElementById('uh-ha-join-status'),dl=document.getElementById('uh-ha-join-detail');\n if(!st||!dl)return;\n st.textContent='Odczyt analizy HA\u2026';dl.replaceChildren();\n const ctrl=new AbortController(),timer=setTimeout(()=>ctrl.abort(),8000);\n const fail=()=>{if(seq!==uhHaSeq)return;st.textContent='HOLD \u2014 zewn\u0119trzny raport niedost\u0119pny lub niepotwierdzony.';dl.replaceChildren();uhComfortPaint({});};\n try{\n  const res=await fetch('/v2/api/unified-ha-analysis',{cache:'no-store',credentials:'same-origin',signal:ctrl.signal});\n  if(!res.ok||res.redirected)throw Error('response');const d=await res.json();if(seq!==uhHaSeq)return;\n  if(!d||d.version!=='0.3'||d.diagnostic_only!==true||d.write_authorized!==false||d.intervention_authorized!==false||d.available!==true||d.collector_verified!==true||d.native_verified!==true||!Number.isFinite(d.external_shadow_as_of)||Date.now()/1000-d.external_shadow_as_of<0||Date.now()/1000-d.external_shadow_as_of>600){fail();return;}\n  const fmt=v=>v==null?'\u2014':typeof v==='number'&&Number.isFinite(v)?v.toLocaleString('pl-PL',{maximumFractionDigits:3}):String(v);\n  const add=(k,v)=>{const a=document.createElement('dt'),b=document.createElement('dd');a.textContent=k;b.textContent=fmt(v);dl.append(a,b);};\n  st.textContent='HA + Native: potwierdzone \xb7 Supervisor '+(d.supervisor_coverage_confirmed===true?'PASS':'HOLD')+' \xb7 tylko diagnostyka';\n  add('Koniec okna',new Date(d.window_end*1000).toLocaleString('pl-PL'));\n  add('Native Evidence',fmt(d.native_confirmed_rows)+' / '+fmt(d.native_rows));add('Pe\u0142ne aktywne CO',fmt(d.active_co_windows)+' / 12');\n  add('Okna energetyczne',fmt(d.energy_windows)+' / 12');add('COP wybranych okien',d.selected_windows_cop);add('COP ca\u0142ej godziny',d.complete_hour_cop);\n  const a=d.thermal_hour_archive;if(a&&a.diagnostic_only===true&&a.write_authorized===false){add('Archiwum Thermal',a.status==='ok'?fmt(a.stored_hours)+' h zapisanych / '+fmt(a.accepted_hours)+' h dopuszczonych':'HOLD');}\n  uhComfortPaint(d);\n }catch(_err){fail();}finally{clearTimeout(timer);}\n}\n"
CARD_NEW='<p id="uh-ha-join-status" role="status">Oczekiwanie na HA.</p><dl id="uh-ha-join-detail"></dl>'+CARD


def need(ok,reason):
    if not ok:raise ValueError(reason)


def sha(raw):return hashlib.sha256(raw).hexdigest()

def once(s,a,b):
    need(s.count(a)==1,'unique_anchor_missing: '+a[:80]);return s.replace(a,b,1)

def dump(n):return ast.dump(n,include_attributes=False)

def plan(raw,expected=OLD_MAIN):
    need(sha(raw)==expected,'main_sha_mismatch')
    text=raw.decode('utf-8','strict');tree=ast.parse(text)
    hs=[x for x in tree.body if isinstance(x,ast.Assign) and len(x.targets)==1 and isinstance(x.targets[0],ast.Name) and x.targets[0].id==HTML]
    need(len(hs)==1 and isinstance(hs[0].value,ast.Constant) and isinstance(hs[0].value.value,str),'html_literal_missing')
    h=hs[0];html=h.value.value
    need('unified-comfort-shadow' in html and 'uhComfortPaint' in html and 'uhHaRefresh' not in html,'v061_ui_required')
    # The old native paint runs exactly as before. After it returns, start the
    # independent authenticated fetch. The error handler remains unchanged.
    old='function uhComfortPaint(s){'
    new=once(html,old,JS+'\n'+old)
    new=once(new,CARD,CARD_NEW)
    new=once(new,ANCHOR,'try{uhHaRefresh();}catch(_haError){}\n '+ANCHOR)
    routes=[x for x in tree.body if isinstance(x,ast.FunctionDef) and x.name=='_wv_adaptive_report_json']
    need(len(routes)==1,'native_report_route_missing');route=routes[0]
    need(any(isinstance(d,ast.Name) and d.id=='login_required' for d in route.decorator_list),'native_report_login_required')
    need(any(isinstance(d,ast.Call) and isinstance(d.func,ast.Attribute) and d.func.attr=='route' and d.args and isinstance(d.args[0],ast.Constant) and d.args[0].value=='/v2/api/adaptive-report' for d in route.decorator_list),'native_report_route_contract')
    need('_wv_unified_ha_analysis_json' not in text,'already_or_partially_installed')
    # Insert only after existing JSON function. Preserve every original line
    # except the already identified HTML literal.
    lines=text.splitlines(keepends=True)
    edits=[(h.lineno-1,h.end_lineno,HTML+' = '+ascii(new)+'\n'),(route.end_lineno,route.end_lineno,'\n'+SERVER+'\n')]
    for a,z,v in sorted(edits,key=lambda x:(x[0],x[1]),reverse=True):lines[a:z]=[v]
    candidate=''.join(lines).encode('utf-8');nt=ast.parse(candidate)
    server=ast.parse(SERVER);ns=[dump(x) for x in server.body]
    orig=[dump(x) for x in tree.body];newast=[dump(x) for x in nt.body]
    i=tree.body.index(h);orig[i]=dump(ast.parse(HTML+' = '+ascii(new)).body[0])
    j=tree.body.index(route)+1;orig[j:j]=ns
    need(orig==newast,'unrelated_ast_change')
    compile(candidate,'candidate_main.py','exec')
    return candidate,dict(status='dry_run_pass',original_main_sha256=sha(raw),candidate_main_sha256=sha(candidate),native_runtime_unchanged=True,native_report_route_unchanged=True,diagnostic_only=True,write_authorized=False,device_commands=False,files_written=False,services_changed=False)


def load_base():
    path=Path(__file__).resolve().with_name('install-unified-shadow-v02.py')
    need(path.is_file() and not path.is_symlink(),'pinned_maintenance_helper_missing')
    raw=path.read_bytes();need(sha(raw)==BASE_PIN,'maintenance_helper_pin_mismatch')
    b=types.ModuleType('reviewed_maintenance');b.__file__=str(path);exec(compile(raw,str(path),'exec'),b.__dict__);return b


def main():
    ap=argparse.ArgumentParser(description=__doc__);mode=ap.add_mutually_exclusive_group();mode.add_argument('--dry-run',action='store_true');mode.add_argument('--apply-when-idle',action='store_true');ap.add_argument('--wait-seconds',type=int,default=1800);a=ap.parse_args();need(0<=a.wait_seconds<=86400,'wait_limit')
    base=load_base();raw,st=base.read_main();candidate,info=plan(raw)
    subprocess.run([str(base.PYTHON),'-I','-B','-c','import sys;compile(sys.stdin.buffer.read(),"reviewed_candidate","exec")'],input=candidate,check=True,timeout=40)
    import json
    print(json.dumps(info,indent=2),flush=True)
    if not a.apply_when_idle:return 0
    need(os.geteuid()==0,'root_required')
    with open(base.LOCK,'a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        deadline=time.monotonic()+a.wait_seconds
        while True:
            need(base.read_main()[0]==raw,'source_changed_while_waiting')
            try:base.require_idle();break
            except base.Blocked as e:
                if not str(e).startswith('Waiting for verified natural idle'):raise
                if time.monotonic()>=deadline:
                    print('DEFERRED: no verified natural idle; no forced restart.',flush=True);return 3
                time.sleep(min(10,max(0,deadline-time.monotonic())))
        base.install(raw,candidate,st)
    print(json.dumps(dict(status='installed_pending_panel_validation',main_sha256=sha(candidate),native_runtime_unchanged=True,device_commands=False,endpoint='/v2/api/unified-ha-analysis')),flush=True)
    return 0

if __name__=='__main__':
    def interrupt(signum,frame):raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupt);signal.signal(signal.SIGHUP,interrupt)
    try:sys.exit(main())
    except (Exception,KeyboardInterrupt) as e:
        print('STOP:',str(e)[:250],file=sys.stderr,flush=True);sys.exit(1)
