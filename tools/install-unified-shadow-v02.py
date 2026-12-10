#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HaierPi Unified Adaptive Shadow v0.2 — guarded local installation.
Prepared 2026-12-10 for the owner-provided main.py SHA256.
Default dry-run. No configuration edits, network requests or actuator commands.
--apply-when-idle waits at most --wait-seconds, verifies natural idle using
fresh journal evidence, then updates main.py and restarts only haier.service.
Maintains the installation lock used by the existing HaierPi preview installer.
The pinned source contract is from petec999/hpi@b041a9aa7747b93b8fd3073311dddc7417cdf5e2.
The original v0.2 Python module and UI are embedded unchanged.
"""
import argparse
import ast
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time
import sys

ROOT = Path('/opt/haier')
MAIN = ROOT / 'main.py'
PYTHON = ROOT / 'env/bin/python'
LOCK = '/run/lock/haierpi-1454.lock'
EXPECTED = 'f8b7bac6c398f4e175af9651186dc865465e0d56375eca2c340667a427dc2bf0'
RUNTIME_BLOB = 'c415747f85add45247a58f200cd5eabb3f8dc951'
ADVISORS_BLOB = 'aeadb8ca3d0bde21f34655473a6d262f82ce7e6a'
RUNTIME_NAME = '_hpi_adaptive_runtime'
ADVISORS_NAME = '_hpi_diagnostic_advisors'
NEW_NAME = '_hpi_unified_shadow'
HTML_NAME = '_WV_ADAPTIVE_REPORT_HTML'
MODULE = '"""Read-only aggregation of existing HaierPi diagnostic advisor observations.\n\nPrototype against diagnostic advisor report schema at b041a9a. No I/O,\nactuators, regulator writes, configuration, extra polls or durable state.\nAll thresholds are research criteria, not controller settings.\n"""\nfrom collections.abc import Mapping\nfrom math import isfinite\nfrom statistics import median\n\nMAX_ROWS = 2880\nMAX_AGE = 86400\nMAX_GAP = 65.0\nEPS = 1e-6\nROOM_FLOOR = 19.5\n\n\ndef _mapping(x):\n    return x if isinstance(x, Mapping) else {}\n\n\ndef _num(x):\n    return type(x) in (int, float) and isfinite(x)\n\n\ndef _context(r):\n    return tuple(r.get(k) for k in (\'owner\', \'preset\', \'flimit\', \'target\'))\n\n\ndef _active(r):\n    return (r.get(\'valid\') is True and r.get(\'phase\') == \'co_run\'\n            and all(_num(r.get(k)) for k in\n                    (\'mono\', \'at\', \'target\', \'two\', \'twi\', \'tao\', \'fact\', \'fset\'))\n            and min(r[\'fact\'], r[\'fset\']) > 0\n            and r.get(\'owner\') in (\'auto\', \'shadow\')\n            and isinstance(r.get(\'preset\'), str)\n            and (isinstance(r.get(\'flimit\'), bool) or\n                 (type(r.get(\'flimit\')) is int and r[\'flimit\'] in (0, 1))))\n\n\ndef _continuous(a, b):\n    if not all(_num(x.get(k)) for x in (a, b) for k in (\'mono\', \'at\')):\n        return False\n    dt = b[\'mono\'] - a[\'mono\']\n    return 0 < dt <= MAX_GAP and abs(b[\'at\'] - a[\'at\'] - dt) <= 5\n\n\ndef _tail(rows, seconds=300):\n    if not rows:\n        return []\n    i = len(rows) - 1\n    while i > 0 and rows[-1][\'mono\'] - rows[i][\'mono\'] < seconds:\n        if not _continuous(rows[i-1], rows[i]):\n            return []\n        i -= 1\n    return rows[i:] if rows[-1][\'mono\'] - rows[i][\'mono\'] >= seconds else []\n\n\ndef _stable(rows):\n    return (bool(rows) and all(_active(r) and _context(r) == _context(rows[0]) for r in rows)\n            and max(r[\'tao\'] for r in rows) - min(r[\'tao\'] for r in rows) <= 1 + EPS)\n\n\ndef _last_cycle(rows):\n    """Return verified sampled defrost exit and pre-defrost baseline.\n\n    Never bridge a missing frame, restart, other mode, or invalid row.\n    A later interruption invalidates the association with this recovery.\n    """\n    if not rows or not _active(rows[-1]):\n        return None, None, \'not_active_co\'\n    i = len(rows) - 1\n    while i > 0 and _active(rows[i-1]) and _continuous(rows[i-1], rows[i]):\n        i -= 1\n    if i == 0 or rows[i-1].get(\'phase\') != \'defrost\':\n        return None, None, \'no_verified_defrost_exit\'\n    if not (rows[i-1].get(\'valid\') is True and _continuous(rows[i-1], rows[i])):\n        return None, None, \'defrost_exit_gap\'\n    j = i-1\n    while j > 0 and rows[j-1].get(\'phase\') == \'defrost\':\n        if not (rows[j-1].get(\'valid\') is True and _continuous(rows[j-1], rows[j])):\n            return rows[i], None, \'defrost_history_gap\'\n        j -= 1\n    if j == 0 or not _continuous(rows[j-1], rows[j]):\n        return rows[i], None, \'defrost_onset_unknown\'\n    base = _tail(rows[:j])\n    if not _stable(base):\n        return rows[i], None, \'baseline_unavailable\'\n    # Reject comparisons across target, owner, preset, or outdoor changes.\n    # FLimit may legitimately change to restore capacity after defrost.\n    first = base[-1]\n    last = rows[-1]\n    if (any(last[k] != first[k] for k in (\'owner\', \'preset\', \'target\'))\n            or any(r[k] != first[k] for r in rows[i:] for k in (\'owner\', \'preset\', \'target\'))\n            or abs(last[\'tao\'] - median(r[\'tao\'] for r in base)) > 1 + EPS):\n        return rows[i], None, \'baseline_context_changed\'\n    return rows[i], median(r[\'twi\'] for r in base), None\n\n\ndef _review_window(rows, origin, baseline):\n    w = _tail(rows)\n    if not w or w[0][\'mono\'] < origin[\'mono\'] or not _stable(w):\n        return \'no_complete_stable_recovery_window\', []\n    # Each candidate must meet the criterion in the entire sampled window.\n    if any(r[\'two\'] < r[\'target\'] + 1 - EPS for r in w):\n        return \'supply_surplus_not_sustained\', []\n    if min(min(r[\'fact\'], r[\'fset\']) for r in w) < 45:\n        return \'already_at_lower_capacity\', []\n    for key in (\'fact\', \'fset\'):\n        if w[0][key] - w[-1][key] > 3 + EPS:\n            return \'native_modulation_in_progress\', []\n    if any(r.get(\'a4a\') is not False for r in w):\n        return \'auxiliary_heat_request_or_unknown\', []\n    # Missing comfort is not inferred from a historical or cached value.\n    if any(not _num(r.get(\'indoor\')) or r[\'indoor\'] <= ROOM_FLOOR for r in w):\n        return \'comfort_low_or_unconfirmed\', []\n    if any(not isinstance(r.get(\'issues\'), list) or r[\'issues\'] for r in w):\n        return \'window_quality_unconfirmed\', []\n    span = max(r[\'twi\'] for r in w) - min(r[\'twi\'] for r in w)\n    matches = [dict(span_k=s, baseline_tolerance_k=t) for s in (.2, .4)\n               for t in (.3, .5, 1.) if span <= s + EPS\n               and all(r[\'twi\'] >= baseline - t - EPS for r in w)]\n    # A full window of return temperature near its reference is necessary,\n    # but still not proof of causal savings or safe physical reduction.\n    return (\'candidate_for_review\' if matches else \'return_not_recovered_or_stable\'), matches\n\n\ndef build_unified_shadow(report, samples, now):\n    """Pure projection for a future authenticated report endpoint.\n\n    `report` is Runtime.report_view() without this projection; `samples` is\n    an immutable copy of existing DiagnosticAdvisors.rows; `now` is monotonic.\n    Recompute current gates; never convert historic candidate events into commands.\n    """\n    report = _mapping(report)\n    d = _mapping(report.get(\'diagnostic_advisors\'))\n    curve = _mapping(report.get(\'curve_shadow_report\'))\n    heater = _mapping(report.get(\'heater_counter\'))\n    latest = _mapping(d.get(\'latest\'))\n    # Fail closed on malformed samples. Do not repair out-of-order data.\n    out = dict(schema=1, diagnostic_only=True, write_authorized=False,\n               native_control_unchanged=True, power=dict(status=\'hold\', reason=\'diagnostics_unavailable\', variants=[]),\n               curve=dict(status=\'observe_only\', changes={}, active_offset_k=None),\n               frost=dict(status=\'evidence_unavailable\', historical_events=0, automatic_defrost=False),\n               heater=dict(connection=heater.get(\'connection\') if heater.get(\'connection\') in (\'connected\',\'disconnected\') else \'unknown\',\n                           native_a4a=None, automatic_control=False),\n               quality=dict(status=\'unconfirmed\'), validated_sample_count=0)\n    if not (_num(now) and d.get(\'available\') is True and d.get(\'diagnostic_only\') is True\n            and d.get(\'write_authorized\') is False and _num(latest.get(\'mono\'))):\n        return out\n    age = now-latest[\'mono\']\n    out[\'quality\'][\'sample_age_s\'] = round(age, 2)\n    if not 0 <= age <= MAX_GAP:\n        out[\'power\'][\'reason\'] = \'stale_or_future_sample\'\n        return out\n    if not isinstance(samples, (list, tuple)) or not samples or len(samples) > MAX_ROWS:\n        out[\'power\'][\'reason\'] = \'sample_buffer_unavailable\'\n        return out\n    if not all(isinstance(r, Mapping) and _num(r.get(\'mono\')) and _num(r.get(\'at\')) for r in samples):\n        out[\'power\'][\'reason\'] = \'malformed_sample_buffer\'\n        return out\n    if any(b[\'mono\'] <= a[\'mono\'] for a,b in zip(samples,samples[1:])) or samples[-1] != latest:\n        out[\'power\'][\'reason\'] = \'sample_buffer_mismatch\'\n        return out\n    rows = [r for r in samples if 0 <= now-r[\'mono\'] <= MAX_AGE]\n    out[\'validated_sample_count\'] = len(rows)\n    issues = latest.get(\'issues\')\n    if (latest.get(\'valid\') is not True or not isinstance(issues, list) or\n            any(not isinstance(x, str) for x in issues)):\n        out[\'power\'][\'reason\'] = \'invalid_current_frame\'\n        return out\n    out[\'quality\'].update(status=\'qualified\' if not issues else \'limited\', issues=list(issues),\n                          phase=latest.get(\'phase\'))\n    out[\'heater\'][\'native_a4a\'] = latest.get(\'a4a\') if type(latest.get(\'a4a\')) is bool else None\n    if curve.get(\'available\') is True and curve.get(\'diagnostic_only\') is True and curve.get(\'write_authorized\') is False:\n        # Only aggregate counts; no old proposal is treated as today\'s setpoint.\n        ch = _mapping(curve.get(\'changes\'))\n        out[\'curve\'][\'changes\'] = {k: v for k,v in ch.items() if isinstance(k,str) and type(v) is int and v >= 0}\n    frost = _mapping(d.get(\'frost\'))\n    events = frost.get(\'events\')\n    if isinstance(events,list) and frost.get(\'meter_required\') is True:\n        out[\'frost\'].update(status=\'historical_evidence_only\', historical_events=len(events), ice_proven=False)\n    if not _active(latest):\n        out[\'power\'][\'reason\'] = \'not_active_co\'\n        return out\n    if issues:\n        out[\'power\'][\'reason\'] = \'current_quality_limited\'\n        return out\n    if not _num(latest.get(\'indoor\')) or latest[\'indoor\'] <= ROOM_FLOOR:\n        out[\'power\'][\'reason\'] = \'comfort_low_or_unconfirmed\'\n        return out\n    origin, baseline, reason = _last_cycle(rows)\n    if origin is not None:\n        out[\'power\'][\'sampled_defrost_exit_at\'] = origin[\'at\']\n    if reason:\n        out[\'power\'][\'reason\'] = reason\n        return out\n    out[\'power\'][\'baseline_twi_c\'] = baseline\n    out[\'power\'][\'current_twi_c\'] = latest[\'twi\']\n    reason, variants = _review_window(rows, origin, baseline)\n    out[\'power\'].update(reason=reason, variants=variants,\n                        status=\'review_only\' if variants else \'hold\')\n    return out\n'
IMPORT = 'from _hpi_diagnostic_advisors import record as _da_record, report as _da_report'
REPORT = '            data["capacity_effects"]=summarize_capacity_effects(data["capacity_responses"])\n            return data'
REPORT_HOOK = '            try:\n                _unified_history = getattr(self, "_diagnostic_advisors", None)\n                _unified_rows = tuple(_unified_history.rows) if _unified_history is not None else ()\n                data["unified_shadow"] = _unified_build(data, _unified_rows, time.monotonic())\n            except Exception:\n                data["unified_shadow"] = {"schema": 1, "diagnostic_only": True,\n                    "write_authorized": False, "power": {"status": "hold", "reason": "projection_unavailable"}}\n'
JS = 'function usPaint(s){\n const status=document.getElementById("us-status"), details=document.getElementById("us-details");\n if(!status||!details)return;\n details.replaceChildren();\n s=s&&typeof s==="object"?s:{};\n if(s.diagnostic_only!==true||s.write_authorized!==false){status.textContent="Brak potwierdzonego raportu shadow.";return;}\n const p=s.power||{},q=s.quality||{},c=s.curve||{},f=s.frost||{},h=s.heater||{};\n const reasons={candidate_for_review:"Kandydat do dalszego badania – bez polecenia",diagnostics_unavailable:"Brak wiarygodnej diagnostyki",projection_unavailable:"Raport niedostępny",stale_or_future_sample:"Nieaktualna próbka",sample_buffer_unavailable:"Brak bufora",sample_buffer_mismatch:"Niezgodne próbki",malformed_sample_buffer:"Nieprawidłowy bufor",invalid_current_frame:"Nieprawidłowa ramka",current_quality_limited:"Ograniczona jakość danych",not_active_co:"Brak aktywnego CO",comfort_low_or_unconfirmed:"Komfort niski lub niepotwierdzony",no_verified_defrost_exit:"Brak potwierdzonego wyjścia z defrostu",defrost_exit_gap:"Luka po defroście",defrost_history_gap:"Luka w defroście",defrost_onset_unknown:"Nieznany początek defrostu",baseline_unavailable:"Brak stabilnej bazy TWI",baseline_context_changed:"Zmieniona zadana lub warunki",no_complete_stable_recovery_window:"Brak pełnego stabilnego okna",supply_surplus_not_sustained:"Nietrwała nadwyżka TWO",already_at_lower_capacity:"Moc już ograniczona",native_modulation_in_progress:"Trwa natywna modulacja",auxiliary_heat_request_or_unknown:"Żądanie A4A lub brak danych",window_quality_unconfirmed:"Niewiarygodne okno",return_not_recovered_or_stable:"TWI jeszcze nieodbudowane lub niestabilne"};\n const label=Object.prototype.hasOwnProperty.call(reasons,p.reason)?reasons[p.reason]:"Brak kwalifikacji";\n status.textContent=(p.status==="review_only"?"Do oceny: ":"WSTRZYMANE: ")+label;\n const fmt=v=>typeof v==="number"&&Number.isFinite(v)?v.toLocaleString("pl-PL",{maximumFractionDigits:2}):"—";\n function add(k,v){const dt=document.createElement("dt"),dd=document.createElement("dd");dt.textContent=k;dd.textContent=String(v);details.append(dt,dd);}\n add("Jakość danych",q.status||"—");add("Wiek próbki [s]",fmt(q.sample_age_s));\n add("TWI bazowe / teraz [°C]",fmt(p.baseline_twi_c)+" / "+fmt(p.current_twi_c));\n add("Warianty do oceny",Array.isArray(p.variants)?p.variants.length:"—");\n add("Frost: zdarzenia historyczne",fmt(f.historical_events));\n const ch=c.changes||{};add("Krzywa: zmiany natywne / shadow",fmt(ch.native_curve)+" / "+fmt(ch.shadow));\n add("A4A",h.native_a4a===true?"Żądanie":h.native_a4a===false?"Brak żądania":"—");\n add("Wykonywanie poleceń","Wyłączone w tym module");\n}'
CARD = '<article id="unified-shadow"><h2>Unified Adaptive Shadow</h2><p>Obserwacja – bez zmian sterowania.</p><p id="us-status"></p><dl id="us-details"></dl></article>'

class Blocked(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise Blocked(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def blob(data):
    return hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()


def once(s, old, new):
    require(s.count(old)==1, 'Expected exactly one reviewed anchor: '+repr(old[:110]))
    return s.replace(old,new,1)


def dump(node):
    return ast.dump(node, include_attributes=False)


def find_one(nodes, name):
    require(len(nodes)==1, 'Missing or duplicate '+name)
    return nodes[0]


def literal_modules(tree):
    result={}
    for i, n in enumerate(tree.body):
        if not (isinstance(n,ast.Expr) and isinstance(n.value,ast.Call)
                and isinstance(n.value.func,ast.Name) and n.value.func.id=='exec'):
            continue
        a=n.value.args
        if len(a)!=2 or n.value.keywords or not isinstance(a[0],ast.Call):
            continue
        c=a[0]
        if not (isinstance(c.func,ast.Name) and c.func.id=='compile' and len(c.args)==3
                and not c.keywords and all(isinstance(v,ast.Constant) and isinstance(v.value,str) for v in c.args)):
            continue
        code,name,mode=[v.value for v in c.args]
        if not name.startswith('_hpi_'):
            continue
        require(mode=='exec' and dump(a[1])==dump(ast.parse('_am_module.__dict__',mode='eval').body),
                'Unexpected embedded module form: '+name)
        require(name not in result and i>=2,'Duplicate or incomplete module: '+name)
        register=ast.parse(registration(name)).body
        require(dump(tree.body[i-2])==dump(register[0]) and dump(tree.body[i-1])==dump(register[1]),
                'Module registration does not match: '+name)
        require(tree.body[i-2].lineno+1==tree.body[i-1].lineno and tree.body[i-1].lineno+1==n.lineno,
                'Unexpected module registration layout: '+name)
        result[name]=(tree.body[i-2], n, code)
    return result


def registration(name):
    return ('_am_module = _am_types.ModuleType('+repr(name)+')\n'
            '_am_sys.modules['+repr(name)+'] = _am_module\n')


def exec_line(name, code):
    return 'exec(compile('+ascii(code)+', '+repr(name)+', "exec"), _am_module.__dict__)\n'


def reverse_remap(s):
    for old,new in (('_hpi_adaptive_policy','adaptive.regulator'),('_hpi_adaptive_energy','adaptive.energy'),
                    ('_hpi_diagnostic_advisors','adaptive.diagnostic_advisors')):
        s=s.replace('from '+old+' import','from '+new+' import')
    return s


def make_plan(raw, expected=EXPECTED, runtime_blob=RUNTIME_BLOB, advisors_blob=ADVISORS_BLOB):
    require(sha(raw)==expected,'Installed main.py differs from the owner-approved SHA256: '+sha(raw))
    s=raw.decode('utf-8','strict')
    require('\r' not in s and s.endswith('\n'),'Unexpected source line endings; no rewrite')
    tree=ast.parse(s)
    modules=literal_modules(tree)
    require(NEW_NAME not in modules and 'id="unified-shadow"' not in s,
            'Shadow already present or partial installation; do not overwrite')
    require(RUNTIME_NAME in modules and ADVISORS_NAME in modules,'Expected existing Diagnostic Advisors preview not found')
    first,last,runtime=modules[RUNTIME_NAME]
    af,al,advisors=modules[ADVISORS_NAME]
    require(al.lineno<first.lineno,'Unexpected module order')
    rblob=blob(reverse_remap(runtime).encode('utf-8'))
    ablob=blob(advisors.encode('utf-8'))
    print('Embedded runtime Git blob:',rblob,flush=True)
    print('Embedded Diagnostic Advisors Git blob:',ablob,flush=True)
    require(rblob==runtime_blob,'Runtime differs from reviewed baseline; a rebase is required. No files written.')
    require(ablob==advisors_blob,'Diagnostic Advisors differ from reviewed baseline. No files written.')
    require('_da_record(self,now)' in runtime and 'data["diagnostic_advisors"]=_da_report(self)' in runtime,
            'Missing report/capture contract')
    html_node=find_one([n for n in tree.body if isinstance(n,ast.Assign) and len(n.targets)==1
                        and isinstance(n.targets[0],ast.Name) and n.targets[0].id==HTML_NAME],HTML_NAME)
    require(isinstance(html_node.value,ast.Constant) and isinstance(html_node.value.value,str),'Nonliteral report HTML')
    html=html_node.value.value
    require('id="unified-shadow"' not in html and 'usPaint(' not in html,'Existing or partial shadow UI')
    new_html=once(html,'<article id="curve-advice">',CARD+'<article id="curve-advice">')
    new_html=once(new_html,'function paint(d){',JS+'\nfunction paint(d){\nusPaint(d.unified_shadow);')
    new_runtime=once(runtime,IMPORT,IMPORT+'\nfrom _hpi_unified_shadow import build_unified_shadow as _unified_build')
    new_runtime=once(new_runtime,REPORT,REPORT.replace('            return data',REPORT_HOOK+'            return data'))
    # Verify the only runtime edits are the import and reviewed report hook.
    restored=once(new_runtime,IMPORT+'\nfrom _hpi_unified_shadow import build_unified_shadow as _unified_build',IMPORT)
    restored=once(restored,REPORT_HOOK,'')
    require(restored==runtime,'Runtime roundtrip mismatch')
    restored_html=once(new_html,CARD,'')
    restored_html=once(restored_html,JS+'\nfunction paint(d){\nusPaint(d.unified_shadow);','function paint(d){')
    require(restored_html==html,'HTML roundtrip mismatch')
    lines=s.splitlines(keepends=True)
    edits=[(last.lineno-1,last.end_lineno,exec_line(RUNTIME_NAME,new_runtime)),
           (first.lineno-1,first.lineno-1,registration(NEW_NAME)+exec_line(NEW_NAME,MODULE)),
           (html_node.lineno-1,html_node.end_lineno,HTML_NAME+' = '+ascii(new_html)+'\n')]
    for a,b,v in sorted(edits,reverse=True):
        lines[a:b]=[v]
    candidate=''.join(lines).encode('utf-8')
    # Compare every untouched top-level AST statement; no service/control changes.
    nt=ast.parse(candidate)
    nm=literal_modules(nt)
    require(nm[NEW_NAME][2]==MODULE and nm[RUNTIME_NAME][2]==new_runtime,'Embedded candidate check failed')
    require(set(nm)==set(modules)|{NEW_NAME},'Unexpected module set change')
    for name in modules:
        if name!=RUNTIME_NAME:
            require(nm[name][2]==modules[name][2], 'Unrelated module changed: '+name)
    def other_statements(t, m, old=False):
        excluded=set()
        for name in (RUNTIME_NAME,NEW_NAME):
            if name in m:
                x,y,_=m[name]
                excluded.update(range(x.lineno,y.end_lineno+1))
        return [dump(n) for n in t.body if n.lineno not in excluded and not (
                isinstance(n,ast.Assign) and len(n.targets)==1 and isinstance(n.targets[0],ast.Name)
                and n.targets[0].id==HTML_NAME)]
    require(other_statements(tree,modules)==other_statements(nt,nm),'Unrelated top-level code changed')
    compile(MODULE,NEW_NAME,'exec')
    compile(new_runtime,RUNTIME_NAME,'exec')
    compile(candidate,str(MAIN),'exec')
    return candidate,new_runtime


def validate_service_python(candidate, runtime):
    require(PYTHON.is_file(),'Haier service interpreter not found: '+str(PYTHON))
    for content,label in ((candidate,str(MAIN)),(runtime.encode(),RUNTIME_NAME),(MODULE.encode(),NEW_NAME)):
        subprocess.run([str(PYTHON),'-c','import sys; compile(sys.stdin.buffer.read(),sys.argv[1],"exec")',label],
                       input=content,check=True,timeout=40)
    # Execute only the reviewed pure module, never main.py or the service runtime.
    subprocess.run([str(PYTHON),'-c',MODULE+'\nassert build_unified_shadow({},[],0)["write_authorized"] is False\n'],check=True,timeout=15)


def systemctl(*args):
    return subprocess.run(['systemctl',*args],check=True,capture_output=True,text=True,timeout=150).stdout.strip()


def number(x):
    return type(x) in (int,float) and math.isfinite(x)


# Same conservative natural-idle evidence as the pinned preview installer;
# deliberately no manual confirmation bypass, CO-off override, or forced stop.
def idle_evidence(rows, now):
    def series_ok(series,fresh=False):
        if len(series)<3:
            return False
        recent=series[-3:]
        if not all(number(t) for t,_ in recent):
            return False
        times=[t for t,_ in recent]
        if not (0<=now-times[-1]<=35 and times[-1]-times[0]>=55
                and all(0<b-a<=45 for a,b in zip(times,times[1:]))):
            return False
        if fresh:
            stamps=[]
            for t,d in recent:
                stamp=d.get('frame')
                if not (d.get('idle') is True and d.get('co_off') is not True
                        and d.get('fact')==0 and d.get('fset')==0
                        and number(stamp) and 0<=t-stamp<=35):
                    return False
                stamps.append(stamp)
            return all(b>a for a,b in zip(stamps,stamps[1:]))
        for _,d in recent:
            ci=d.get('compinfo')
            if not (isinstance(ci,list) and len(ci)>=2 and all(number(x) and x==0 for x in ci[:2])
                    and d.get('error')==0 and d.get('threeway')=='CH' and d.get('tempzone')=='normal'
                    and all(d.get(k)=='off' for k in ('defrost','dhw_heating','dhw_ondemand','ch_cooling',
                        'antifreeze','antifreeze_custom','heater','service_set_pump','service_set_heater',
                        'anti_legionella_active','dhw_heater_assist_active'))):
                return False
        return True
    snapshots=[(t,d) for t,k,d in rows if k=='snapshot']
    telemetry=[(t,d) for t,k,d in rows if k=='maintenance']
    return series_ok(snapshots) and series_ok(telemetry,True)


def invocation():
    v=systemctl('show','-p','InvocationID','--value','haier.service')
    require(re.fullmatch('[0-9a-f]{32}',v) is not None,'Cannot identify haier.service invocation')
    return v


def require_idle():
    inv=invocation()
    systemctl('is-active','--quiet','haier.service')
    log=subprocess.run(['journalctl','--no-pager','-o','json','--since','-5min','_SYSTEMD_INVOCATION_ID='+inv],
                       check=True,capture_output=True,text=True,timeout=20).stdout
    rows=[]
    for line in log.splitlines():
        try:
            item=json.loads(line);msg=item.get('MESSAGE','')
            if not isinstance(msg,str):
                continue
            for prefix,kind in (('Adaptive maintenance: ','maintenance'),('status_snapshot: ','snapshot')):
                if prefix not in msg:
                    continue
                stamp=int(item['__MONOTONIC_TIMESTAMP'])/1e6
                try: data=json.loads(msg.split(prefix,1)[1])
                except ValueError: data={}
                if not isinstance(data,dict): data={}
                if kind=='maintenance' and (not number(data.get('time')) or not 0<=stamp-data['time']<=5):
                    data={}
                rows.append((stamp,kind,data));break
        except (ValueError,TypeError,KeyError):
            continue
    rows.sort(key=lambda x:x[0])
    require(idle_evidence(rows,time.monotonic()),'Waiting for verified natural idle (FACT/FSET 0, fresh frames, no priority).')
    require(invocation()==inv,'Haier service changed during maintenance check')
    return inv


def check_health(old_inv):
    inv=invocation()
    require(inv!=old_inv,'Service invocation did not change')
    deadline=time.monotonic()+180
    while time.monotonic()<deadline:
        systemctl('is-active','--quiet','haier.service')
        log=subprocess.run(['journalctl','--no-pager','-o','cat','_SYSTEMD_INVOCATION_ID='+inv],
                           check=True,capture_output=True,text=True,timeout=15).stdout
        ready=log.count('Adaptive integration: four complete recent frames')>=2
        for line in log.splitlines():
            if ready and 'status_snapshot: ' in line:
                try:
                    d=json.loads(line.split('status_snapshot: ',1)[1])
                    if (isinstance(d,dict) and isinstance(d.get('twitwo'),list) and len(d['twitwo'])==2
                        and isinstance(d.get('compinfo'),list) and len(d['compinfo'])>=2):
                        return inv
                except (ValueError,TypeError):
                    pass
        time.sleep(5)
    raise RuntimeError('Fresh pump telemetry not confirmed after restart')


def read_main():
    require(ROOT.resolve()==ROOT and not MAIN.is_symlink(),'Unexpected source path or symlink')
    st=MAIN.stat()
    require(stat.S_ISREG(st.st_mode) and st.st_nlink==1,'main.py is not a single regular file')
    return MAIN.read_bytes(),st


def atomic_write(path,data,st):
    fd,name=tempfile.mkstemp(prefix='.unified-shadow-write-',dir=str(path.parent))
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(data);f.flush();os.fchown(f.fileno(),st.st_uid,st.st_gid)
            os.fchmod(f.fileno(),stat.S_IMODE(st.st_mode));os.fsync(f.fileno())
        os.replace(name,str(path))
        dfd=os.open(str(path.parent),os.O_DIRECTORY|os.O_RDONLY)
        try: os.fsync(dfd)
        finally: os.close(dfd)
    finally:
        if os.path.exists(name): os.unlink(name)


def install(raw,candidate,expected_st):
    current,st=read_main()
    require(current==raw and (st.st_dev,st.st_ino,st.st_mode,st.st_uid,st.st_gid)==
            (expected_st.st_dev,expected_st.st_ino,expected_st.st_mode,expected_st.st_uid,expected_st.st_gid),
            'Source changed while waiting; no files written')
    require(not (os.statvfs(MAIN).f_flag & os.ST_RDONLY),'Read-only filesystem; no remount')
    old_inv=require_idle()
    backup=Path(tempfile.mkdtemp(prefix='.before-unified-shadow-v02-',dir=str(ROOT)))
    saved=backup/'main.py'
    shutil.copy2(MAIN,saved)
    os.chmod(saved,0o600)
    require(saved.read_bytes()==raw,'Backup verification failed')
    try:
        require(require_idle()==old_inv,'Service changed before restart')
        require(read_main()[0]==raw,'Source changed before restart')
    except BaseException:
        shutil.rmtree(backup)
        raise
    print('Rollback backup:',saved,flush=True)
    attempted_stop=False; attempted_write=False
    try:
        attempted_stop=True
        systemctl('stop','haier.service')
        require(read_main()[0]==raw,'Source changed during installation')
        attempted_write=True
        atomic_write(MAIN,candidate,st)
        require(read_main()[0]==candidate,'Installed bytes differ from candidate')
        print('Installed SHA256:',sha(candidate),flush=True)
        systemctl('start','haier.service')
        print('Checking service and fresh telemetry...',flush=True)
        new_inv=check_health(old_inv)
    except BaseException as exc:
        # Follow the existing preview recovery procedure. Never overwrite
        # an unexpected concurrent file modification.
        print('Installation/startup failed. Recovery of previous application...',flush=True)
        if attempted_write:
            current=read_main()[0]
            require(current in (raw,candidate),'Concurrent source modification; manual recovery required. Backup: '+str(saved))
            if current==candidate:
                systemctl('stop','haier.service')
                atomic_write(MAIN,raw,st)
                require(read_main()[0]==raw,'Rollback byte verification failed')
        if attempted_stop:
            systemctl('start','haier.service')
            print('Previous file restored; service start requested. Verify live status.',flush=True)
        raise RuntimeError('Installation aborted and recovery attempted: '+str(exc)) from exc
    print('INSTALLED Unified Adaptive Shadow v0.2; fresh pump telemetry confirmed.',flush=True)
    print('Service invocation:',new_inv,flush=True)
    print('Backup:',saved,flush=True)
    print('Verify the authenticated V2 report: unified_shadow / diagnostic_only=true / write_authorized=false.',flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    mode=p.add_mutually_exclusive_group()
    mode.add_argument('--dry-run',action='store_true',help='validate without writing or restarting (default)')
    mode.add_argument('--apply-when-idle',action='store_true',help='install only at verified natural idle')
    p.add_argument('--wait-seconds',type=int,default=1800,help='maximum wait for natural idle; no forced restart')
    a=p.parse_args()
    require(0<=a.wait_seconds<=86400,'wait-seconds outside 0..86400')
    raw,st=read_main()
    candidate,runtime=make_plan(raw)
    validate_service_python(candidate,runtime)
    print('Current SHA256:',sha(raw),flush=True)
    print('Candidate SHA256:',sha(candidate),flush=True)
    print('Scope: main.py only; new pure module, report hook, read-only HTML panel.',flush=True)
    if not a.apply_when_idle:
        print('DRY-RUN OK. No files changed and no service restarted.',flush=True);return 0
    require(os.geteuid()==0,'Apply requires root')
    deadline=time.monotonic()+a.wait_seconds
    while True:
        require(read_main()[0]==raw,'Source changed while waiting; no files written')
        try:
            with open(LOCK,'a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                # No service restart until two successful checks inside install.
                require_idle()
                install(raw,candidate,st)
                return 0
        except BlockingIOError:
            print('Other maintenance holds the installation lock; no action.',flush=True)
        except Blocked as e:
            if not str(e).startswith('Waiting for verified natural idle'):
                raise
            # Only a pre-stop idle deferral may be retried. Once main.py
            # changes or service restarts the strict original pin blocks retry.
            print(str(e),flush=True)
        if time.monotonic()>=deadline:
            print('DEFERRED: no verified natural idle before timeout. No forced restart.',flush=True)
            return 3
        time.sleep(min(20,max(0,deadline-time.monotonic())))


if __name__=='__main__':
    try:
        sys.exit(main())
    except (Exception,KeyboardInterrupt) as e:
        print('STOP:',str(e),file=sys.stderr,flush=True)
        sys.exit(1)
