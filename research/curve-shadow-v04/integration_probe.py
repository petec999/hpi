#!/usr/bin/env python3
"""Disposable integration audit. Never imports main.py, applies an installer or touches hardware."""
import argparse
import ast
import hashlib
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile

RUNTIME_BLOB = '0f92d6a0c5533aa30f805bae4f8b4eed0473ede9'
OBSERVER_BLOB = 'b1e76c3d3cbc6c3f34a80102c50374e58257c9c0'
TICK = '            self.last_tick=now\n'
VIEW = 'return dict(self.status,capacity_live=capacity_live,'


def blob(data):
    return hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()


def patch_runtime(data, observer):
    if blob(data) != RUNTIME_BLOB or blob(observer) != OBSERVER_BLOB:
        raise ValueError('Pinned source or observer mismatch')
    src = data.decode('utf-8')
    tree = ast.parse(src)
    runtime = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Runtime']
    if len(runtime) != 1:
        raise ValueError('Runtime class mismatch')
    methods = {n.name:n for n in runtime[0].body if isinstance(n, ast.FunctionDef)}
    for key, anchor in [('tick', TICK), ('view', VIEW)]:
        n = methods[key]
        block = ''.join(src.splitlines(keepends=True)[n.lineno-1:n.end_lineno])
        if src.count(anchor) != 1 or block.count(anchor) != 1:
            raise ValueError('Anchor mismatch: '+key)
    result = src.replace(TICK,TICK+'            _ac03_observe(self,now)\n',1)
    result = result.replace(VIEW,VIEW+'curve_shadow=_ac03_view(self),',1)
    result = result.rstrip()+'\n\n# ADAPTIVE CURVE 0.4 SHADOW ONLY\n'+observer.decode().rstrip()+'\n'
    compile(result, '<research runtime>', 'exec')
    return result


def embedded_runtime(source):
    """Normalize only the actual embedded runtime payload, never other code."""
    tree = ast.parse(source)
    matches = []
    for n in tree.body:
        if not isinstance(n, ast.Expr) or not isinstance(n.value, ast.Call):
            continue
        e = n.value
        if not isinstance(e.func, ast.Name) or e.func.id != 'exec' or len(e.args) != 2:
            continue
        c = e.args[0]
        if (isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == 'compile'
                and len(c.args) == 3 and isinstance(c.args[1], ast.Constant)
                and c.args[1].value == '_hpi_adaptive_runtime'):
            payload = c.args[0]
            if not isinstance(payload, ast.Constant) or not isinstance(payload.value, str):
                raise ValueError('Invalid embedded Runtime')
            matches.append(payload.value)
            c.args[0] = ast.Constant(value='<normalized Runtime payload>')
    if len(matches) != 1:
        raise ValueError('Expected exactly one embedded Runtime')
    return ast.dump(tree), matches[0]


def run_tests(repo, stable, pattern):
    env = dict(os.environ, STABLE_ROOT=str(stable), PYTHONDONTWRITEBYTECODE='1',
               PYTHONNOUSERSITE='1')
    subprocess.run([sys.executable,'-m','unittest','discover','-s','tests','-p',pattern,'-v'],
                   cwd=repo,env=env,check=True,timeout=600)


def make_stage(repo, stable, stage):
    stage.mkdir()
    (stage/'HPi').mkdir()
    shutil.copyfile(stable/'main.py',stage/'main.py')
    shutil.copyfile(repo/'tests/fixtures/HPi/GPIO.py',stage/'HPi/GPIO.py')


def materialize_plan(plan, stage):
    for p,old,new in plan(stage):
        if p.parent != stage and p.parent != stage/'HPi':
            raise ValueError('Plan escaped temporary fixture')
        if p.read_bytes() != old:
            raise ValueError('Plan mutated fixture')
        compile(new,str(p),'exec')
        p.write_bytes(new)
    if plan(stage):
        raise AssertionError('Installer plan not idempotent')


def audit(repo, stable, observer, extra_tests):
    runtime = repo/'adaptive/live_runtime.py'
    original = runtime.read_bytes()
    candidate = patch_runtime(original,observer.read_bytes())
    with tempfile.TemporaryDirectory(prefix='curve-shadow-audit-') as td:
        tmp = Path(td)
        work = tmp/'repo'
        shutil.copytree(repo,work,ignore=shutil.ignore_patterns('.git','__pycache__','.venv','*.pyc'))
        baseline, patched = tmp/'baseline', tmp/'patched'
        for stage in (baseline,patched):
            make_stage(work,stable,stage)
        installer = runpy.run_path(str(work/'tools/install-adaptive-preview.py'))
        plan = installer['plan']
        materialize_plan(plan,baseline)
        print('BASELINE installer staging and idempotence: PASS',flush=True)
        run_tests(work,stable,'test_adaptive_*.py')
        # Only the disposable copy of the Runtime is changed.
        (work/'adaptive/live_runtime.py').write_text(candidate,encoding='utf-8')
        materialize_plan(plan,patched)
        bsrc=(baseline/'main.py').read_text(encoding='utf-8')
        psrc=(patched/'main.py').read_text(encoding='utf-8')
        bnorm,bpayload=embedded_runtime(bsrc)
        pnorm,ppayload=embedded_runtime(psrc)
        expected=candidate.replace('from adaptive.regulator import','from _hpi_adaptive_policy import').replace('from adaptive.energy import','from _hpi_adaptive_energy import')
        if bnorm != pnorm or ppayload != expected or '_ac03_observe' in bpayload:
            raise AssertionError('Unexpected generated application difference')
        if (baseline/'HPi/GPIO.py').read_bytes() != (patched/'HPi/GPIO.py').read_bytes():
            raise AssertionError('GPIO changed')
        # Run the same compile-only probe that will be run on the actual host.
        host = runpy.run_path(str(Path(__file__).with_name('host_probe.py')))
        before = (baseline/'main.py').read_bytes()
        ob = observer.read_bytes()
        report, memory = host['audit_bytes'](before,ob,host['sha'](before))
        if report['status']!='PASS' or report['write_authorized'] is not False:
            raise AssertionError('Host probe rejected the reference baseline')
        if memory!=(patched/'main.py').read_bytes():
            raise AssertionError('Host probe candidate differs from the installer')
        if before!=(baseline/'main.py').read_bytes():
            raise AssertionError('Host probe wrote baseline')
        for bad_main,bad_ob,bad_hash,reason in (
            (before,ob,'0'*64,'local_main_sha256_differs_from_expected'),
            (before,ob+b'\n',host['sha'](before),'observer_blob_mismatch'),
            (memory,ob,host['sha'](memory),'installed_runtime_blob_mismatch'),
            (b'pass\n',ob,host['sha'](b'pass\n'),'expected_one_embedded_runtime'),
        ):
            try:
                host['audit_bytes'](bad_main,bad_ob,bad_hash)
            except ValueError as exc:
                if str(exc)!=reason:
                    raise
            else:
                raise AssertionError('Host probe did not block '+reason)
        import json
        print('HOST_PROBE_REFERENCE '+json.dumps(report,sort_keys=True),flush=True)
        print('HOST PROBE candidate byte equality and four negative cases: PASS',flush=True)
        # Upgrade an already generated baseline in the same disposable fixture.
        materialize_plan(plan,baseline)
        if (baseline/'main.py').read_bytes() != (patched/'main.py').read_bytes():
            raise AssertionError('Migration output differs from fresh staging')
        print('SHADOW installer staging, payload isolation, upgrade, idempotence: PASS',flush=True)
        run_tests(work,stable,'test_adaptive_*.py')
        shutil.copyfile(extra_tests,work/'tests/test_curve_shadow_full_runtime.py')
        run_tests(work,stable,'test_curve_shadow_full_runtime.py')
    if runtime.read_bytes() != original:
        raise AssertionError('Reference checkout changed')
    print('FULL OFFLINE INTEGRATION AUDIT: PASS',flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repo',required=True,type=Path)
    p.add_argument('--stable-root',required=True,type=Path)
    p.add_argument('--observer',type=Path,default=Path(__file__).with_name('curve_band_shadow.py'))
    p.add_argument('--tests',type=Path,default=Path(__file__).with_name('full_runtime_tests.py'))
    a=p.parse_args()
    repo,stable=a.repo.resolve(),a.stable_root.resolve()
    if repo == Path('/opt/haier') or stable == Path('/opt/haier'):
        raise SystemExit('Never point the research audit at the installed host')
    audit(repo,stable,a.observer.resolve(),a.tests.resolve())

if __name__=='__main__':
    main()
