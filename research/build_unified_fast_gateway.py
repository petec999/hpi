"""Build an offline-only candidate from an exact reviewed Maintenance gateway.
No install, network, root requirement or write to any live path.
"""
import argparse
import ast
from hashlib import sha256
from pathlib import Path
try:
    from . import unified_fast_transport as t
except ImportError:
    import unified_fast_transport as t
import inspect
BASES={
    'd94c50d936de2e091f312e88a5faf99a8afa33e18609dec9ef07ecc8035d98c2',
    '3581b0244887750b80130c086b17d278177f82b1fa4f969e76b22f2521ad92af',
}

def build(raw):
    if sha256(raw).hexdigest() not in BASES:raise ValueError('unreviewed_gateway_baseline')
    s=raw.decode('utf-8')
    anchor='def adaptive_report():\n'
    if s.count(anchor)!=1:raise ValueError('report_anchor')
    before,rest=s.split(anchor);report,tail=rest.split('\ndef dump(n):',1)
    if report.count('    return out\n')!=1 or 'unified_audit_v01' not in report:raise ValueError('report_layout')
    # Preserve exact existing acquisition and reporting steps; attach projection
    # after metadata budgeting, on the same d/out objects. No new read.
    projection='\n'+inspect.getsource(t._uj_native_fast_project)+'\n'+inspect.getsource(t._uj_attach_fast)+'\n'
    candidate=before+projection+anchor+report.replace('    return out\n','    return _uj_attach_fast(d,out)\n')+'\ndef dump(n):'+tail
    names={'adaptive_report','_uj_native_fast_project','_uj_attach_fast'}
    def keep(tree):
        return [ast.dump(x,include_attributes=False) for x in tree.body if not (isinstance(x,ast.FunctionDef) and x.name in names)]
    if keep(ast.parse(candidate))!=keep(ast.parse(s)):raise ValueError('unexpected_unrelated_change')
    compile(candidate,'unified_fast_gateway_candidate','exec')
    return candidate.encode('utf-8')

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('source',type=Path);p.add_argument('candidate',type=Path)
    a=p.parse_args()
    if a.candidate.exists():p.error('candidate must be a new local file')
    candidate=build(a.source.read_bytes());a.candidate.write_bytes(candidate)
    print(sha256(candidate).hexdigest())
if __name__=='__main__':main()
