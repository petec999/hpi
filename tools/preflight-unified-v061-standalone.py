#!/usr/bin/env python3
"""Read-only preflight for existing Unified v0.3 -> diagnostic v0.6.1.
Never writes files, imports installed main.py, contacts a device or restarts services.
The candidate exists only in memory. Full preview does NOT install the external HA
comfort/thermal collector. A live rollout requires a separate reviewed transaction.
"""
import argparse
import ast
import hashlib
import base64
import lzma
import json
from pathlib import Path
import re
import stat
import sys

sys.dont_write_bytecode = True

RUNTIME_BLOB = 'c415747f85add45247a58f200cd5eabb3f8dc951'
ADVISORS = '_hpi_diagnostic_advisors'
HISTORY = '_hpi_unified_history'
PROJECTION = '_hpi_unified_shadow'
RUNTIME = '_hpi_adaptive_runtime'
HTML = '_WV_ADAPTIVE_REPORT_HTML'
NATIVE = '_hpi_native_provenance'
OLD_IMPORT = 'from _hpi_unified_shadow import build_unified_shadow as _unified_build'
NEW_IMPORT = 'from _hpi_unified_history import project as _unified_build, record as _uh_record, report as _uh_report'
TICK_ANCHOR = '            _da_record(self,now)\n'
TICK_HOOK = '            _uh_record(self,now)\n'
REPORT_HOOK = '''            try:
                _unified_history = getattr(self, "_diagnostic_advisors", None)
                _unified_rows = tuple(_unified_history.rows) if _unified_history is not None else ()
                data["unified_shadow"] = _unified_build(data, _unified_rows, time.monotonic())
            except Exception:
                data["unified_shadow"] = {"schema": 1, "diagnostic_only": True,
                    "write_authorized": False, "power": {"status": "hold", "reason": "projection_unavailable"}}
'''
REPORT3_HOOK = '            data["unified_shadow_history"] = _uh_report(self, time.monotonic())\n'
EXTRAS = (('_hpi_stop_predictor_shadow', 'STOP_MODULE'),
          ('_hpi_stop_history', 'STOP_HISTORY_MODULE'),
          ('_hpi_unified_coordinator_shadow', 'COORDINATOR_MODULE'),
          ('_hpi_stop_forecast_audit', 'FORECAST_AUDIT_MODULE'))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def blob(raw):
    return hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()


def once(source, old, new):
    require(source.count(old)==1, 'unique_anchor_missing: '+repr(old[:100]))
    return source.replace(old,new,1)


# Exact, locally verified v0.6.1 source deltas and preview modules.
# Only applied to the reviewed original source. Both scopes produce identical
# candidate bytes to the full release package; no remote code is fetched.
PAYLOAD_SHA256 = '0a9cbdd538126febaec574346de4efc5996485d535be92c44acf5c789a03e2ba'
PAYLOAD = (
    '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'
)


def load_payload():
    raw=base64.b64decode(PAYLOAD,validate=True)
    require(sha(raw)==PAYLOAD_SHA256,'embedded_payload_mismatch')
    return json.loads(lzma.decompress(raw))


def apply_delta(source,ops):
    lines=source.splitlines(keepends=True)
    last=len(lines)
    for first,end,replacement in reversed(ops):
        require(type(first) is int and type(end) is int and 0<=first<=end<=last,
                'invalid_reviewed_delta')
        lines[first:end]=[replacement]
        last=first
    return ''.join(lines)


def dump(node):
    return ast.dump(node,include_attributes=False)


def registration(name):
    return ('_am_module = _am_types.ModuleType('+repr(name)+')\n'
            '_am_sys.modules['+repr(name)+'] = _am_module\n')


def exec_line(name, code):
    return 'exec(compile('+ascii(code)+', '+repr(name)+', "exec"), _am_module.__dict__)\n'


def embedded(tree):
    result={}
    for i,node in enumerate(tree.body):
        if not (isinstance(node,ast.Expr) and isinstance(node.value,ast.Call)
                and isinstance(node.value.func,ast.Name) and node.value.func.id=='exec'):
            continue
        args=node.value.args
        if len(args)!=2 or node.value.keywords or not isinstance(args[0],ast.Call):
            continue
        c=args[0]
        if not (isinstance(c.func,ast.Name) and c.func.id=='compile' and len(c.args)==3
                and not c.keywords and all(isinstance(v,ast.Constant) and isinstance(v.value,str) for v in c.args)):
            continue
        code,name,mode=[v.value for v in c.args]
        if not name.startswith('_hpi_'):
            continue
        require(mode=='exec' and dump(args[1])==dump(ast.parse('_am_module.__dict__',mode='eval').body),'module_exec_contract')
        require(name not in result and i>=2,'duplicate_or_unregistered_module')
        reg=ast.parse(registration(name)).body
        a,b=tree.body[i-2:i]
        require(dump(a)==dump(reg[0]) and dump(b)==dump(reg[1]),'module_registration_contract')
        require(a.lineno+1==b.lineno and b.lineno+1==node.lineno,'module_registration_layout')
        require(a.lineno==a.end_lineno and b.lineno==b.end_lineno,'module_registration_multiline')
        result[name]=(a,node,code)
    return result


def reverse_runtime(s):
    s=once(s,NEW_IMPORT,OLD_IMPORT)
    s=once(s,TICK_ANCHOR+TICK_HOOK,TICK_ANCHOR)
    s=once(s,REPORT_HOOK+REPORT3_HOOK,REPORT_HOOK)
    s=once(s,OLD_IMPORT+'\n','')
    s=once(s,REPORT_HOOK,'')
    for a,b in (('_hpi_adaptive_policy','adaptive.regulator'),('_hpi_adaptive_energy','adaptive.energy'),
                ('_hpi_diagnostic_advisors','adaptive.diagnostic_advisors')):
        s=s.replace('from '+a+' import','from '+b+' import')
    return s


def html_node(tree):
    nodes=[x for x in tree.body if isinstance(x,ast.Assign) and len(x.targets)==1
           and isinstance(x.targets[0],ast.Name) and x.targets[0].id==HTML]
    require(len(nodes)==1 and isinstance(nodes[0].value,ast.Constant)
            and isinstance(nodes[0].value.value,str),'report_html_contract')
    return nodes[0]


def plan(main_raw,export_raw,expected_main,scope='native',*,runtime_blob=RUNTIME_BLOB):
    require(scope in ('native','preview'),'scope_invalid')
    require(re.fullmatch('[a-f0-9]{64}',expected_main or '') is not None,'approved_main_sha256_required')
    require(sha(main_raw)==expected_main,'main_sha256_mismatch')
    data=load_payload()
    require(blob(export_raw)=='a1378d7d5b1b2ef9726fa2723e2523608c045cb6' and
            sha(export_raw)==data['hashes']['exporter'],'Exporter Git blob mismatch')
    exporter=apply_delta(export_raw.decode('utf-8','strict'),data['exporter']).encode('utf-8')
    text=main_raw.decode('utf-8','strict')
    require('\r' not in text and text.endswith('\n'),'source_line_endings')
    tree=ast.parse(text);m=embedded(tree)
    require(all(x in m for x in (ADVISORS,HISTORY,PROJECTION,RUNTIME)),'missing_reviewed_unified_modules')
    require(not any(k in m for k in (NATIVE,*[v[0] for v in EXTRAS])),'partial_or_existing_upgrade')
    require(m[ADVISORS][0].lineno<m[HISTORY][0].lineno<m[RUNTIME][0].lineno and
            m[PROJECTION][0].lineno<m[HISTORY][0].lineno,'unexpected_module_order')
    advisor=m[ADVISORS][2];history=m[HISTORY][2]
    require(blob(advisor.encode())=='aeadb8ca3d0bde21f34655473a6d262f82ce7e6a' and
            sha(advisor.encode())==data['hashes']['advisor'],'advisor_blob_mismatch')
    require(sha(history.encode())==data['hashes']['history'] and
            sha(m[PROJECTION][2].encode())==data['hashes']['projection'],'unified_v03_source_mismatch')
    require(blob(reverse_runtime(m[RUNTIME][2]).encode())==runtime_blob,'runtime_needs_rebase')
    replacements={ADVISORS:apply_delta(advisor,data['advisor']),
                  HISTORY:apply_delta(history,data['native_history'])}
    native=data['modules'][NATIVE]
    added={NATIVE:native}
    hn=html_node(tree);oldhtml=hn.value.value;newhtml=oldhtml
    refjs=data['old_js'];refcard=data['old_card']
    require(oldhtml.count(refjs)==oldhtml.count(refcard)==1 and oldhtml.count('uhPaint(d.unified_shadow_history);')==1,'unified_v03_html_mismatch')
    if scope=='preview':
        replacements[HISTORY]=apply_delta(history,data['history'])
        added.update({name:data['modules'][name] for name,_ in EXTRAS})
        newhtml=once(once(oldhtml,refjs,apply_delta(refjs,data['new_js'])),
                     refcard,apply_delta(refcard,data['new_card']))
    # Replace only the named module literal lines, add exact registration triples
    # before the original dependent module, and optionally replace HTML literal.
    edits=[]
    for name,src in replacements.items():
        _,node,_=m[name];edits.append((node.lineno-1,node.end_lineno,exec_line(name,src)))
    before_a=m[ADVISORS][0].lineno-1
    edits.append((before_a,before_a,registration(NATIVE)+exec_line(NATIVE,native)))
    if scope=='preview':
        before_h=m[HISTORY][0].lineno-1
        edits.append((before_h,before_h,''.join(registration(k)+exec_line(k,added[k]) for k,_ in EXTRAS)))
        edits.append((hn.lineno-1,hn.end_lineno,HTML+' = '+ascii(newhtml)+'\n'))
    lines=text.splitlines(keepends=True)
    for a,z,v in sorted(edits,key=lambda x:(x[0],x[1]),reverse=True):lines[a:z]=[v]
    candidate=''.join(lines).encode('utf-8')
    nt=ast.parse(candidate);nm=embedded(nt)
    require(set(nm)==set(m)|set(added),'module_set_changed')
    for k in m:
        require(nm[k][2]==replacements.get(k,m[k][2]),'module_content_changed: '+k)
    for k,v in added.items():require(nm[k][2]==v,'added_module_content_changed')
    require(html_node(nt).value.value==newhtml,'html_content_changed')
    def unchanged(t,mods):
        excluded=set()
        for k in set(replacements)|set(added):
            if k in mods:
                a,z,_=mods[k];excluded.update(range(a.lineno,z.end_lineno+1))
        return [dump(x) for x in t.body if x.lineno not in excluded and not (
            isinstance(x,ast.Assign) and len(x.targets)==1 and isinstance(x.targets[0],ast.Name) and x.targets[0].id==HTML)]
    require(unchanged(tree,m)==unchanged(nt,nm),'unrelated_top_level_change')
    # Compile only; never run installed main or candidate.
    for k,src in {**replacements,**added}.items():compile(src,k,'exec')
    compile(candidate,'candidate_main.py','exec');compile(exporter,'candidate_exporter.py','exec')
    return dict(status='dry_run_pass',scope=scope,diagnostic_only=True,write_authorized=False,
                original_main_sha256=expected_main,candidate_main_sha256=sha(candidate),
                original_exporter_sha256=sha(export_raw),candidate_exporter_sha256=sha(exporter),
                runtime_git_blob=runtime_blob,runtime_unchanged=True,legacy_projection_unchanged=True,
                changed_embedded_modules=list(replacements),added_embedded_modules=list(added),
                ui_preview_changed=scope=='preview',external_ha_collector_connected=False,
                files_written=False,services_changed=False,device_commands=False,
                apply_available=False),candidate,exporter


def read_regular(path,limit=32*1024*1024):
    require(not path.is_symlink() and path.is_file(),'regular_file_required')
    with path.open('rb') as f:
        require(stat.S_ISREG(__import__('os').fstat(f.fileno()).st_mode),'regular_file_required')
        raw=f.read(limit+1)
    require(len(raw)<=limit,'source_size_limit')
    return raw


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--main',type=Path,default=Path('/opt/haier/main.py'))
    p.add_argument('--exporter',type=Path,default=Path('/usr/local/lib/haierpi-shadow-export.py'))
    p.add_argument('--expected-main-sha256',required=True)
    p.add_argument('--scope',choices=('native','preview'),default='native')
    p.add_argument('--dry-run',action='store_true',help='Only supported operation; also default')
    a=p.parse_args()
    try:
        result,_,_=plan(read_regular(a.main),read_regular(a.exporter),a.expected_main_sha256,a.scope)
        print(json.dumps(result,ensure_ascii=False,indent=2));return 0
    except (ValueError,OSError,SyntaxError,UnicodeError) as e:
        print(json.dumps(dict(status='blocked',reason=str(e)[:250],files_written=False,
                              services_changed=False,write_authorized=False)))
        return 2


if __name__=='__main__':raise SystemExit(main())
