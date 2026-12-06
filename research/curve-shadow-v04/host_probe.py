#!/usr/bin/env python3
"""Read-only local check: compile a shadow candidate in memory, never execute it."""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import sys

RUNTIME_BLOB = '0f92d6a0c5533aa30f805bae4f8b4eed0473ede9'
OBSERVER_BLOB = 'b1e76c3d3cbc6c3f34a80102c50374e58257c9c0'
TICK = '            self.last_tick=now\n'
VIEW = 'return dict(self.status,capacity_live=capacity_live,'
IMPORTS = (('from adaptive.regulator import','from _hpi_adaptive_policy import'),
           ('from adaptive.energy import','from _hpi_adaptive_energy import'))
MARK = '# ADAPTIVE CURVE 0.4 SHADOW ONLY'


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def blob(data):
    return hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def find_payload(data):
    tree = ast.parse(data.decode('utf-8'), filename='<local main>')
    nodes = []
    for node in tree.body:
        if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
            continue
        e = node.value
        if not isinstance(e.func, ast.Name) or e.func.id != 'exec' or len(e.args) != 2 or e.keywords:
            continue
        c = e.args[0]
        if not (isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == 'compile'
                and len(c.args) == 3 and not c.keywords and isinstance(c.args[1], ast.Constant)
                and c.args[1].value == '_hpi_adaptive_runtime'):
            continue
        p = c.args[0]
        require(isinstance(p, ast.Constant) and isinstance(p.value, str), 'invalid_runtime_literal')
        require(isinstance(c.args[2], ast.Constant) and c.args[2].value == 'exec', 'unexpected_compile_mode')
        require(ast.dump(e.args[1]) == ast.dump(ast.parse('_am_module.__dict__', mode='eval').body),
                'unexpected_runtime_namespace')
        nodes.append(p)
    require(len(nodes) == 1, 'expected_one_embedded_runtime')
    return tree, nodes[0]


def normalized(data):
    tree, node = find_payload(data)
    value = node.value
    node.value = '<Runtime payload normalized>'
    return ast.dump(tree), value


def audit_bytes(main, observer, expected_main):
    require(sha(main) == expected_main, 'local_main_sha256_differs_from_expected')
    require(blob(observer) == OBSERVER_BLOB, 'observer_blob_mismatch')
    compile(main, '<local main>', 'exec')
    _, literal = find_payload(main)
    installed = literal.value
    source = installed
    for a,b in IMPORTS:
        source = source.replace(b,a)
    require(blob(source.encode('utf-8')) == RUNTIME_BLOB, 'installed_runtime_blob_mismatch')
    roundtrip = source
    for a,b in IMPORTS:
        roundtrip = roundtrip.replace(a,b)
    require(roundtrip == installed, 'runtime_import_roundtrip_mismatch')
    require(MARK not in source, 'already_patched')
    cls = [n for n in ast.parse(source).body if isinstance(n,ast.ClassDef) and n.name == 'Runtime']
    require(len(cls)==1,'runtime_class_mismatch')
    methods = {n.name:n for n in cls[0].body if isinstance(n,ast.FunctionDef)}
    require({'tick','view','snapshot','curve_settings','fresh_room_sensor'} <= set(methods), 'required_methods_missing')
    for method, anchor in [('tick',TICK),('view',VIEW)]:
        n = methods[method]
        block = ''.join(source.splitlines(keepends=True)[n.lineno-1:n.end_lineno])
        require(source.count(anchor)==1 and block.count(anchor)==1,'anchor_mismatch_'+method)
    candidate = installed.replace(TICK,TICK+'            _ac03_observe(self,now)\n',1)
    candidate = candidate.replace(VIEW,VIEW+'curve_shadow=_ac03_view(self),',1)
    candidate = candidate.rstrip()+'\n\n'+MARK+'\n'+observer.decode('utf-8').rstrip()+'\n'
    compile(candidate,'<shadow Runtime>','exec')
    # AST offsets are UTF-8 byte offsets, including non-ASCII source elsewhere.
    lines = main.splitlines(keepends=True)
    a = sum(map(len,lines[:literal.lineno-1]))+literal.col_offset
    b = sum(map(len,lines[:literal.end_lineno-1]))+literal.end_col_offset
    require(ast.literal_eval(main[a:b].decode('utf-8'))==installed,'literal_offset_mismatch')
    patched = main[:a]+ascii(candidate).encode('ascii')+main[b:]
    compile(patched,'<shadow main>','exec')
    old_ast,_ = normalized(main)
    new_ast,new_payload = normalized(patched)
    require(old_ast==new_ast and new_payload==candidate,'unexpected_outer_ast_change')
    return {'status':'PASS','baseline_sha256':sha(main),'runtime_blob':RUNTIME_BLOB,
            'observer_blob':OBSERVER_BLOB,'candidate_sha256':sha(patched),
            'python':sys.version.split()[0],'outer_ast_unchanged':True,
            'compiled_only':True,'write_authorized':False}, patched


def read_bounded(path, limit):
    require(path.is_file() and not path.is_symlink(),'expected_regular_file')
    with path.open('rb') as f:
        data=f.read(limit+1)
    require(len(data)<=limit,'file_too_large')
    return data


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--main',type=Path,default=Path('/opt/haier/main.py'))
    p.add_argument('--observer',type=Path,required=True)
    p.add_argument('--expected-main-sha256',required=True)
    args=p.parse_args()
    result={'status':'BLOCKED','write_authorized':False,'compiled_only':True}
    try:
        raw=read_bounded(args.main,16*1024*1024)
        result['actual_main_sha256']=sha(raw)
        result['expected_main_sha256']=args.expected_main_sha256
        observer=read_bounded(args.observer,128*1024)
        report,_=audit_bytes(raw,observer,args.expected_main_sha256)
        require(read_bounded(args.main,16*1024*1024)==raw,'local_main_changed_during_check')
        print(json.dumps(report,sort_keys=True));return 0
    except (ValueError,OSError,SyntaxError,UnicodeError) as e:
        # Never output source, configuration or exception text from file reads.
        result['reason']=str(e) if type(e) is ValueError and str(e).replace('_','').isalnum() and len(str(e))<100 else type(e).__name__
        print(json.dumps(result,sort_keys=True));return 2


if __name__=='__main__':
    sys.exit(main())
