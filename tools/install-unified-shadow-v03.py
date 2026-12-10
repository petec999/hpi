#!/usr/bin/env python3
"""Pinned, additive Unified Shadow v0.3 installer; default dry-run.
Requires the original v0.2 installer beside this file. No device commands.
An explicit apply uses the already reviewed, natural-idle-only transaction.
"""
import argparse
import ast
import fcntl
import hashlib
import os
from pathlib import Path
import sys
import time
import types

EXPECTED = 'bedcbeab79274c6648f79a6cbc10f9f281205988b188e9cd4fb9f01489fb758a'
BASE_SHA = '854294e6368e24e8aa82c30c9dd91f76d1f3c86034f1d77dd4a790fa70c5f347'
HISTORY_NAME = '_hpi_unified_history'
OLD_IMPORT = 'from _hpi_unified_shadow import build_unified_shadow as _unified_build'
NEW_IMPORT = 'from _hpi_unified_history import project as _unified_build, record as _uh_record, report as _uh_report'
TICK_ANCHOR = '            _da_record(self,now)\n'
TICK_HOOK = '            _uh_record(self,now)\n'
REPORT_HOOK = '            data["unified_shadow_history"] = _uh_report(self, time.monotonic())\n'
HTML_ANCHOR = 'usPaint(d.unified_shadow);'
CARD = '''<article id="unified-shadow-history"><h2>Unified Adaptive Shadow — historia v0.3</h2><p>Próbki przed decyzją regulatora, nominalnie co 30 s; 24 h w RAM. Restart zeruje historię. Żadnych poleceń do pompy.</p><p id="uh-status" role="status">Oczekiwanie na dane.</p><button id="uh-csv" type="button" disabled>CSV — pełny bufor</button><div class="scroll"><table><thead><tr><th>Czas</th><th>Faza</th><th>Power — powód</th><th>Curve — powód</th><th>Frost</th><th>FACT</th><th>FSET</th><th>Pokój °C</th><th>A4A</th></tr></thead><tbody id="uh-rows"></tbody></table></div><small>Ostatnie 60 próbek. Flaga Frost dotyczy oszacowanego ciepła w dopasowanym oknie, nie potwierdza lodu. A4A to żądanie, nie pobór grzałki. Liczba próbek nie oznacza liczby niezależnych cykli.</small></article>'''
# HISTORY and JS are inserted by the release build step.
HISTORY = '"""Unified Adaptive Shadow v0.3: passive, bounded tick-time history.\nNo device commands, additional polling, file writes, or changes to the regulator.\nUses the existing diagnostic buffer; sampled observations are not independent cycles.\n"""\nfrom collections import Counter, deque\nfrom collections.abc import Mapping\nfrom math import isfinite\nfrom time import time\n\ntry:\n    from _hpi_unified_shadow import build_unified_shadow\nexcept ModuleNotFoundError as e:\n    if e.name != \'_hpi_unified_shadow\':\n        raise\n    from adaptive.unified_shadow import build_unified_shadow\n\nMAX_ROWS = 2880\nMAX_AGE = 86400\nMAX_GAP = 65\nFROST_INTERVAL = 300\nFROST_LOOKBACK = 3600\nFROST_MAX_AGE = 360\nROOM_FLOOR = 19.5\nEPS = 1e-6\nCOLUMNS = (\'at\', \'phase\', \'quality\', \'power_status\', \'power_reason\', \'variants\',\n           \'defrost_exit_at\', \'baseline_twi_c\', \'two\', \'twi\', \'target\', \'fact\', \'fset\', \'tao\', \'indoor\',\n           \'curve_status\', \'curve_reason\', \'curve_native\', \'curve_shadow\', \'frost_status\',\n           \'frost_evaluated_at\', \'frost_eligible_windows\', \'a4a\', \'issues\')\n\n\ndef number(x):\n    return type(x) in (int, float) and isfinite(x)\n\n\ndef val(x):\n    return x if number(x) else None\n\n\ndef mapping(x):\n    return x if isinstance(x, Mapping) else {}\n\n\ndef label(x, default=\'unknown\'):\n    return x[:100] if isinstance(x, str) else default\n\n\ndef flags(x):\n    return [label(v) for v in x[:32] if isinstance(v, str)] if isinstance(x, list) else []\n\n\ndef inner_dip(rows):\n    """Detect any sampled drop >3 Hz from an earlier value within the full 5 min.\n    Does not claim to observe dips between samples.\n    """\n    if not rows or not number(rows[-1].get(\'mono\')):\n        return False\n    last = rows[-1][\'mono\']\n    window = []\n    for r in reversed(rows):\n        if not number(r.get(\'mono\')):\n            return False\n        window.append(r)\n        if last-r[\'mono\'] >= 300:\n            break\n    if last-window[-1][\'mono\'] < 300:\n        return False\n    for k in (\'fact\', \'fset\'):\n        peak = None\n        for r in reversed(window):\n            v = r.get(k)\n            if not number(v):\n                return False\n            if peak is not None and peak-v > 3+EPS:\n                return True\n            peak = v if peak is None else max(peak, v)\n    return False\n\n\ndef project(report, samples, now):\n    """Same projection for the original V2 report and tick observations."""\n    result = build_unified_shadow(report, samples, now)\n    result[\'algorithm_revision\'] = \'0.3\'\n    p = result[\'power\']\n    if p.get(\'status\') == \'review_only\' and inner_dip(samples):\n        p.update(status=\'hold\', reason=\'native_modulation_in_progress\', variants=[],\n                 within_window_sampled_dip=True)\n    return result\n\n\ndef frost_valid(row):\n    issues=row.get(\'issues\')\n    return (row.get(\'valid\') is True and row.get(\'phase\') == \'co_run\'\n            and isinstance(issues,list) and all(x == \'indoor_unconfirmed\' for x in issues)\n            and all(number(row.get(k)) for k in (\'mono\',\'at\',\'fact\',\'fset\',\'target\',\'tao\',\'evap\',\'two\',\'twi\'))\n            and min(row[\'fact\'],row[\'fset\']) > 0)\n\n\ndef phase_context(row):\n    return tuple(row.get(k) for k in (\'phase\',\'owner\',\'preset\',\'flimit\',\'target\',\'meter_generation\'))\n\n\ndef curve_snapshot(row, sample, now):\n    c = mapping(row)\n    status = \'hold\'\n    reason = \'no_current_curve_sample\'\n    if c.get(\'mono\') == now:\n        reason = label(c.get(\'reason\'))\n        if sample.get(\'valid\') is not True or sample.get(\'phase\') != \'co_run\':\n            reason = \'not_active_co\'\n        elif flags(sample.get(\'issues\')) or not number(sample.get(\'indoor\')) or sample[\'indoor\'] <= ROOM_FLOOR:\n            reason = \'comfort_or_quality_unconfirmed\'\n        elif c.get(\'eligible\') is True and not c.get(\'reseed\') and all(number(c.get(k)) for k in (\'native_curve\',\'raw_base\',\'confirmed_r101\',\'shadow\')):\n            status = \'observe_only\'\n    return dict(status=status, reason=reason,\n                native=val(c.get(\'native_curve\')) if c.get(\'mono\') == now else None,\n                shadow=val(c.get(\'shadow\')) if status == \'observe_only\' else None)\n\n\nclass History:\n    def __init__(self):\n        self.rows = deque(maxlen=MAX_ROWS)\n        self.frost = None\n        self.frost_context = None\n        self.frost_mono = None\n        self.errors = 0\n\n    def add(self, row):\n        now, wall = row.get(\'mono\'), row.get(\'at\')\n        if not number(now) or not number(wall) or (self.rows and now <= self.rows[-1][\'mono\']):\n            return\n        while self.rows and now-self.rows[0][\'mono\'] > MAX_AGE:\n            self.rows.popleft()\n        self.rows.append(dict(row))\n\n    def failure(self, now, wall):\n        self.errors += 1\n        self.frost = self.frost_mono = self.frost_context = None\n        self.add(dict(mono=now, at=wall, phase=\'unknown\', quality=\'unconfirmed\',\n                      power_status=\'hold\', power_reason=\'observer_error\', variants=0,\n                      curve_status=\'hold\', curve_reason=\'observer_error\',\n                      frost_status=\'unavailable\', issues=[\'observer_error\']))\n\n    def frost_snapshot(self, samples, sample, now, wall, meter_source, evaluate):\n        context = phase_context(sample)\n        # Never carry a flag across a STOP, defrost, mode or meter-generation change.\n        if not frost_valid(sample):\n            self.frost = self.frost_mono = self.frost_context = None\n            return dict(status=\'not_qualified\', at=None, windows=None)\n        if (self.frost_context != context or (self.rows and (now-self.rows[-1][\'mono\'] > MAX_GAP\n                or abs(sample[\'at\']-self.rows[-1][\'at\']-(now-self.rows[-1][\'mono\'])) > 5))):\n            self.frost = self.frost_mono = None\n        self.frost_context = context\n        if self.frost_mono is None or now-self.frost_mono >= FROST_INTERVAL:\n            recent = []\n            for r in reversed(samples):\n                if (not frost_valid(r) or phase_context(r)!=context\n                        or not 0 <= now-r[\'mono\'] <= FROST_LOOKBACK):\n                    break\n                if recent:\n                    nxt=recent[-1]; dt=nxt[\'mono\']-r[\'mono\']\n                    if not (0 < dt <= MAX_GAP and abs(nxt[\'at\']-r[\'at\']-dt)<=5):\n                        break\n                recent.append(r)\n            recent.reverse()\n            self.frost_mono = now\n            self.frost = dict(status=\'meter_unconfirmed\', at=wall, windows=None)\n            # meter_source uses a nonblocking lock and already accepted intervals.\n            meter = meter_source(now-FROST_LOOKBACK, sample.get(\'meter_generation\'))\n            if meter is not None:\n                intervals, generation = meter\n                result = mapping(evaluate(recent, intervals, True))\n                windows = result.get(\'windows\')\n                last = mapping(windows[-1]) if isinstance(windows, list) and windows else {}\n                end = last.get(\'mono\')\n                eligible = (bool(recent) and generation == sample.get(\'meter_generation\')\n                            and number(end) and recent[0][\'mono\'] <= end <= now\n                            and 0 <= now-end <= FROST_MAX_AGE and\n                            last.get(\'target\') == sample.get(\'target\') and\n                            all(last.get(k) == sample.get(k) for k in (\'owner\',\'preset\',\'flimit\')))\n                status = \'insufficient_matched_windows\'\n                if eligible:\n                    events = result.get(\'events\')\n                    # Only a flag attached to the latest eligible window counts as current.\n                    event = any(isinstance(e, Mapping) and e.get(\'at\') == last.get(\'at\')\n                                for e in events) if isinstance(events, list) else False\n                    status = \'candidate_recent_window\' if event else \'eligible_no_flag\'\n                n = result.get(\'eligible_windows\')\n                self.frost = dict(status=status, at=wall,\n                                  windows=n if type(n) is int and n >= 0 else None,\n                                  end=end if eligible else None)\n        if self.frost is None or not 0 <= now-self.frost_mono <= FROST_MAX_AGE:\n            return dict(status=\'unavailable\', at=None, windows=None)\n        if self.frost.get(\'end\') is not None and not 0 <= now-self.frost[\'end\'] <= FROST_MAX_AGE:\n            return dict(status=\'window_stale\', at=self.frost[\'at\'], windows=self.frost[\'windows\'])\n        return self.frost\n\n    def capture(self, samples, curve, now, wall, meter_source, evaluate):\n        if self.rows and now <= self.rows[-1][\'mono\']:\n            return\n        sample = mapping(samples[-1]) if samples else {}\n        # A failed/duplicate upstream capture is recorded as a gap, never reuses prior state.\n        if sample.get(\'mono\') != now or not number(sample.get(\'at\')):\n            self.frost = self.frost_context = self.frost_mono = None\n            self.add(dict(mono=now, at=wall, phase=\'unknown\', quality=\'unconfirmed\',\n                          power_status=\'hold\', power_reason=\'no_current_sample\', variants=0,\n                          curve_status=\'hold\', curve_reason=\'no_current_sample\',\n                          frost_status=\'unavailable\', issues=[\'no_current_sample\']))\n            return\n        # Power uses the exact v0.2 sample-buffer contract; no whole report recomputation.\n        p = project({\'diagnostic_advisors\': dict(available=True, diagnostic_only=True,\n                    write_authorized=False, latest=sample)}, samples, now)\n        q = mapping(p.get(\'quality\')); power = mapping(p.get(\'power\'))\n        c = curve_snapshot(curve, sample, now)\n        f = self.frost_snapshot(samples, sample, now, wall, meter_source, evaluate)\n        a4a = sample.get(\'a4a\')\n        row = dict(mono=now, at=sample[\'at\'], phase=label(sample.get(\'phase\')),\n                   quality=label(q.get(\'status\')), power_status=label(power.get(\'status\'),\'hold\'),\n                   power_reason=label(power.get(\'reason\')), variants=len(power.get(\'variants\',[])),\n                   defrost_exit_at=val(power.get(\'sampled_defrost_exit_at\')),\n                   baseline_twi_c=val(power.get(\'baseline_twi_c\')),\n                   curve_status=c[\'status\'], curve_reason=c[\'reason\'],\n                   curve_native=c[\'native\'], curve_shadow=c[\'shadow\'],\n                   frost_status=f[\'status\'], frost_evaluated_at=f[\'at\'], frost_eligible_windows=f[\'windows\'],\n                   a4a=a4a if sample.get(\'valid\') is True and type(a4a) is bool else None,\n                   issues=flags(sample.get(\'issues\')))\n        row.update({k:val(sample.get(k)) if sample.get(\'valid\') is True else None\n                    for k in (\'two\',\'twi\',\'target\',\'fact\',\'fset\',\'tao\',\'indoor\')})\n        self.add(row)\n\n    def summary(self, now):\n        rows = [r for r in self.rows if 0 <= now-r[\'mono\'] <= MAX_AGE]\n        age = now-rows[-1][\'mono\'] if rows else None\n        covered = gaps = 0.0\n        for a,b in zip(rows, rows[1:]):\n            dt = b[\'mono\']-a[\'mono\']\n            if 0 < dt <= MAX_GAP and abs(b[\'at\']-a[\'at\']-dt) <= 5 and not any(\n                    r[\'power_reason\'] in (\'no_current_sample\',\'observer_error\',\'invalid_current_frame\',\n                                          \'sample_buffer_mismatch\',\'malformed_sample_buffer\',\n                                          \'diagnostics_unavailable\') for r in (a,b)):\n                covered += dt\n            else:\n                gaps += max(0,dt)\n        candidates = [r for r in rows if r.get(\'power_status\') == \'review_only\']\n        return dict(version=\'0.3\', diagnostic_only=True, write_authorized=False,\n                    sampling=\'existing_adaptive_tick_pre_control\', retention=\'ram_only\',\n                    retention_hours=24, sample_limit=MAX_ROWS, samples=len(rows),\n                    current_age_s=round(age,1) if age is not None else None,\n                    latest={k:rows[-1].get(k) for k in COLUMNS} if age is not None and age <= MAX_GAP else None,\n                    covered_seconds=round(covered,1), gap_seconds=round(gaps,1), observer_errors=self.errors,\n                    candidate_samples=len(candidates),\n                    candidate_defrost_associations=len({r[\'defrost_exit_at\'] for r in candidates if number(r.get(\'defrost_exit_at\'))}),\n                    independent_cycles_validated=False,\n                    power_reasons=dict(Counter(r[\'power_reason\'] for r in rows)),\n                    columns=list(COLUMNS), timeline=[[r.get(k) for k in COLUMNS] for r in rows])\n\n\ndef record(runtime, now):\n    """Called under the existing runtime lock after _da_record, before regulator.\n    Failure isolation: never let an observational failure escape the tick.\n    """\n    history = None\n    wall = None\n    try:\n        wall = time()\n        history = getattr(runtime, \'_unified_tick_history\', None)\n        if history is None:\n            history = runtime._unified_tick_history = History()\n        d = getattr(runtime, \'_diagnostic_advisors\', None)\n        samples = tuple(d.rows) if d is not None else ()\n        c = getattr(runtime, \'_ac04_history\', None)\n        curve = c.rows[-1] if c is not None and c.rows else None\n        def cached_meter(since, expected_generation):\n            e = runtime.energy\n            if not e.lock.acquire(blocking=False):\n                return None\n            try:\n                if e.generation != expected_generation or not (e.cfg[\'enabled\'] and e.cfg[\'energy\']):\n                    return None\n                intervals = []\n                for r in reversed(e.rows):\n                    if not number(r[0]):\n                        return None\n                    if r[0] <= since:\n                        break\n                    intervals.append(r)\n                intervals.reverse()\n                return intervals,e.generation\n            finally:\n                e.lock.release()\n        def evaluate(rows, intervals, meter):\n            from _hpi_diagnostic_advisors import frost_report\n            return frost_report(rows, intervals, meter)\n        history.capture(samples, curve, now, wall, cached_meter, evaluate)\n    except Exception:\n        try:\n            if history is not None:\n                history.failure(now, wall)\n        except Exception:\n            pass\n\n\ndef report(runtime, now):\n    try:\n        h = getattr(runtime, \'_unified_tick_history\', None)\n        return (h if h is not None else History()).summary(now)\n    except Exception:\n        return dict(version=\'0.3\', diagnostic_only=True, write_authorized=False,\n                    available=False, reason=\'observer_report_unavailable\')\n'
JS = 'function uhPaint(s){\n const status=document.getElementById(\'uh-status\'), body=document.getElementById(\'uh-rows\'), csv=document.getElementById(\'uh-csv\');\n if(!status||!body||!csv)return;\n body.replaceChildren(); csv.disabled=true; csv.onclick=null;\n if(!s||s.version!==\'0.3\'||s.diagnostic_only!==true||s.write_authorized!==false||!Array.isArray(s.timeline)||!Array.isArray(s.columns)){\n  status.textContent=\'Historia obserwacji niedost\u0119pna.\';return;\n }\n const fmt=v=>typeof v===\'number\'&&Number.isFinite(v)?v.toLocaleString(\'pl-PL\',{maximumFractionDigits:2}):v==null?\'\u2014\':String(v);\n status.textContent=\'Pr\xf3bki: \'+fmt(s.samples)+\' / \'+fmt(s.sample_limit)+\' \xb7 wiek ostatniej: \'+fmt(s.current_age_s)+\' s \xb7 pokrycie: \'+fmt(s.covered_seconds/60)+\' min \xb7 luki: \'+fmt(s.gap_seconds/60)+\' min \xb7 kandydaci: \'+fmt(s.candidate_samples)+\' pr\xf3bek / \'+fmt(s.candidate_defrost_associations)+\' powi\u0105za\u0144 z defrostem (nie liczba niezale\u017cnych pr\xf3b).\'+(s.latest?\'\':\' Brak \u015bwie\u017cej pr\xf3bki.\');\n const indices=[\'at\',\'phase\',\'power_reason\',\'curve_reason\',\'frost_status\',\'fact\',\'fset\',\'indoor\',\'a4a\'].map(k=>s.columns.indexOf(k));\n if(indices.some(i=>i<0))return;\n for(const row of s.timeline.slice(-60).reverse()){\n  const tr=document.createElement(\'tr\');\n  indices.forEach((i,j)=>{const td=document.createElement(\'td\');let v=row[i];if(j===0&&typeof v===\'number\')v=new Date(v*1000).toLocaleString(\'pl-PL\');if(j===8)v=v===true?\'ON\':v===false?\'OFF\':null;td.textContent=fmt(v);tr.append(td);});body.append(tr);\n }\n csv.disabled=false;\n csv.onclick=()=>{const quote=v=>\'"\'+String(v==null?\'\':Array.isArray(v)?v.join(\'|\'):v).replaceAll(\'"\',\'""\').replace(/^[=+@]/,"\'$&")+\'"\';const data=[s.columns,...s.timeline].map(r=>r.map(quote).join(\';\')).join(\'\\r\\n\');const u=URL.createObjectURL(new Blob([\'\\ufeff\',data],{type:\'text/csv;charset=utf-8\'}));const a=document.createElement(\'a\');a.href=u;a.download=\'unified-shadow-v03.csv\';a.click();setTimeout(()=>URL.revokeObjectURL(u),1000);};\n}\n'


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def load_base(path=None):
    path = path or Path(__file__).resolve().with_name('install-unified-shadow-v02.py')
    require(path.is_file() and not path.is_symlink(),'Missing pinned v0.2 installer')
    raw=path.read_bytes()
    require(hashlib.sha256(raw).hexdigest()==BASE_SHA,'Original v0.2 installer SHA256 mismatch')
    m=types.ModuleType('unified_v02_installer'); m.__file__=str(path)
    exec(compile(raw,str(path),'exec'),m.__dict__)
    return m


def make_plan(base, raw, expected=EXPECTED):
    # Strict byte pin also protects the user-specific thermostat patch.
    require(base.sha(raw)==expected,'Installed main.py differs from verified v0.2: '+base.sha(raw))
    s=raw.decode('utf-8','strict')
    require('\r' not in s and s.endswith('\n'),'Unexpected source line endings')
    tree=ast.parse(s); modules=base.literal_modules(tree)
    require(base.NEW_NAME in modules and modules[base.NEW_NAME][2]==base.MODULE,
            'v0.2 observer missing or changed')
    require(HISTORY_NAME not in modules,'v0.3 already present')
    require(base.RUNTIME_NAME in modules and base.ADVISORS_NAME in modules,'Missing runtime/advisors')
    first,last,runtime=modules[base.RUNTIME_NAME]
    require(modules[base.NEW_NAME][1].lineno < first.lineno,'Unexpected module order')
    require(base.blob(modules[base.ADVISORS_NAME][2].encode())==base.ADVISORS_BLOB,'Diagnostic Advisors differ')
    # Verify the original v0.2 runtime contract against the pinned Git blob.
    original=base.once(runtime,OLD_IMPORT+'\n','')
    original=base.once(original,base.REPORT_HOOK,'')
    require(base.blob(base.reverse_remap(original).encode())==base.RUNTIME_BLOB,'Runtime needs rebase')
    new=base.once(runtime,OLD_IMPORT,NEW_IMPORT)
    new=base.once(new,TICK_ANCHOR,TICK_ANCHOR+TICK_HOOK)
    new=base.once(new,base.REPORT_HOOK,base.REPORT_HOOK+REPORT_HOOK)
    restored=base.once(new,NEW_IMPORT,OLD_IMPORT)
    restored=base.once(restored,TICK_HOOK,'');restored=base.once(restored,REPORT_HOOK,'')
    require(restored==runtime,'Runtime roundtrip mismatch')
    hn=base.find_one([n for n in tree.body if isinstance(n,ast.Assign) and len(n.targets)==1
                        and isinstance(n.targets[0],ast.Name) and n.targets[0].id==base.HTML_NAME],base.HTML_NAME)
    require(isinstance(hn.value,ast.Constant) and isinstance(hn.value.value,str),'Nonliteral report HTML')
    html=hn.value.value
    require(base.CARD in html and base.JS in html and 'id="unified-shadow-history"' not in html,'Unexpected v0.2 HTML')
    new_html=base.once(html,'<article id="curve-advice">',CARD+'<article id="curve-advice">')
    new_html=base.once(new_html,'function paint(d){',JS+'\nfunction paint(d){')
    new_html=base.once(new_html,HTML_ANCHOR,HTML_ANCHOR+'\nuhPaint(d.unified_shadow_history);')
    restored_html=base.once(new_html,CARD,'');restored_html=base.once(restored_html,JS+'\n','')
    restored_html=base.once(restored_html,'\nuhPaint(d.unified_shadow_history);','')
    require(restored_html==html,'HTML roundtrip mismatch')
    lines=s.splitlines(keepends=True)
    edits=[(last.lineno-1,last.end_lineno,base.exec_line(base.RUNTIME_NAME,new)),
           (first.lineno-1,first.lineno-1,base.registration(HISTORY_NAME)+base.exec_line(HISTORY_NAME,HISTORY)),
           (hn.lineno-1,hn.end_lineno,base.HTML_NAME+' = '+ascii(new_html)+'\n')]
    for a,b,v in sorted(edits,reverse=True):lines[a:b]=[v]
    candidate=''.join(lines).encode('utf-8'); nt=ast.parse(candidate); nm=base.literal_modules(nt)
    require(set(nm)==set(modules)|{HISTORY_NAME} and nm[HISTORY_NAME][2]==HISTORY and nm[base.RUNTIME_NAME][2]==new,'Candidate module mismatch')
    for name in modules:
        if name!=base.RUNTIME_NAME:require(nm[name][2]==modules[name][2],'Unrelated module changed: '+name)
    def unchanged(t,m):
        excluded=set()
        for name in (HISTORY_NAME,base.RUNTIME_NAME):
            if name in m:
                x,y,_=m[name];excluded.update(range(x.lineno,y.end_lineno+1))
        return [base.dump(n) for n in t.body if n.lineno not in excluded and not (
                isinstance(n,ast.Assign) and len(n.targets)==1 and isinstance(n.targets[0],ast.Name)
                and n.targets[0].id==base.HTML_NAME)]
    require(unchanged(tree,modules)==unchanged(nt,nm),'Unrelated top-level code changed')
    for source,name in ((HISTORY,HISTORY_NAME),(new,base.RUNTIME_NAME),(candidate,'main.py')):compile(source,name,'exec')
    return candidate,new


def validate(base,candidate,runtime):
    import subprocess
    base.validate_service_python(candidate,runtime)
    subprocess.run([str(base.PYTHON),'-c','import sys; compile(sys.stdin.buffer.read(),sys.argv[1],"exec")',HISTORY_NAME],input=HISTORY.encode(),check=True,timeout=40)
    # Import the two reviewed pure modules in isolation; never import main.py.
    check='import sys,types\nm=types.ModuleType("_hpi_unified_shadow");sys.modules[m.__name__]=m\nexec(compile('+repr(base.MODULE)+',m.__name__,"exec"),m.__dict__)\n'+HISTORY+'\nassert History().summary(0)["write_authorized"] is False\n'
    subprocess.run([str(base.PYTHON),'-c',check],check=True,timeout=20)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group();g.add_argument('--dry-run',action='store_true');g.add_argument('--apply-when-idle',action='store_true')
    p.add_argument('--wait-seconds',type=int,default=300)
    a=p.parse_args();require(0<=a.wait_seconds<=86400,'Invalid wait limit')
    base=load_base();raw,st=base.read_main();candidate,runtime=make_plan(base,raw);validate(base,candidate,runtime)
    print('Current SHA256:',base.sha(raw),'\nCandidate SHA256:',base.sha(candidate),flush=True)
    print('Scope: main.py only, passive history and report; no control change.',flush=True)
    if not a.apply_when_idle:
        print('DRY-RUN OK. No file or service changes.');return 0
    require(os.geteuid()==0,'Apply requires root');deadline=time.monotonic()+a.wait_seconds
    while True:
        require(base.read_main()[0]==raw,'Source changed while waiting')
        try:
            with open(base.LOCK,'a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                base.require_idle();base.install(raw,candidate,st)
                print('Unified Shadow v0.3 installed; verify report history and current owner.',flush=True);return 0
        except BlockingIOError:
            pass
        except base.Blocked as e:
            if not str(e).startswith('Waiting for verified natural idle'):raise
        if time.monotonic()>=deadline:
            print('DEFERRED: no verified natural idle. Nothing restarted.',flush=True);return 3
        time.sleep(min(5,max(0,deadline-time.monotonic())))

if __name__=='__main__':
    try:sys.exit(main())
    except (Exception,KeyboardInterrupt) as e:
        print('STOP:',str(e),file=sys.stderr,flush=True);sys.exit(1)
