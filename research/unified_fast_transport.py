"""Bounded same-report native history transport, no I/O or writer.

The producer projects exact typed rows from the existing authenticated panel
response. Decode and the pinned native provenance validator are mandatory at
the consumer; a digest alone never establishes authentication or qualification.
"""
import base64
import hashlib
import json
import zlib

MAX_RAW=40000
MAX_WIRE=9000

# Standalone producer embedded in the current gateway by an offline builder.
# Imports are local and all output fields are explicitly selected.
def _uj_native_fast_project(d,out):
    import base64, hashlib, json, math, zlib
    def unavailable(reason):
        return dict(schema=1,available=False,diagnostic_only=True,write_authorized=False,
                    intervention_authorized=False,reason=reason)
    def enc(v):
        return json.dumps(v,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')
    def number(x):
        return type(x) in (float,int) and math.isfinite(x) and abs(x)<=1e15
    def atom(x):
        return x is None or type(x) is bool or number(x) or (type(x) is str and len(x)<=256)
    legacy=('at','phase','quality','power_status','power_reason','variants','defrost_exit_at',
        'baseline_twi_c','two','twi','target','fact','fset','tao','indoor','curve_status',
        'curve_reason','curve_native','curve_shadow','frost_status','frost_evaluated_at',
        'frost_eligible_windows','a4a','issues')
    columns=('at','mono','status','reason','owner','preset','flimit','r101_target_c','native_curve_c',
        'snapshot_mono','r101_mono','r141_mono','r201_mono','r241_mono')
    try:
        h=d['unified_shadow_history']; p=h['native_provenance_v1']
        a=out['unified_audit']; now=out['at']; session=p['session_id']
        if not (h.get('version')=='0.3' and h.get('diagnostic_only') is True and h.get('write_authorized') is False
             and p.get('schema')==1 and p.get('status')=='available' and p.get('diagnostic_only') is True
             and p.get('write_authorized') is False and p.get('source')=='DiagnosticAdvisors.capture/Runtime.snapshot/GetCHTemp(R101)'
             and h.get('columns')==list(legacy) and p.get('columns')==list(columns)
             and type(session) is str and len(session)==32 and all(x in '0123456789abcdef' for x in session)
             and a.get('session_id')==session):
            return unavailable('native_contract_or_session')
        xs=h['timeline']; ys=p['timeline']
        if not (type(xs) is list and type(ys) is list and type(p.get('samples')) is int
             and len(xs)==len(ys)==p['samples'] and 1<=len(xs)<=2880):
            return unavailable('native_row_count')
        xs=xs[-48:];ys=ys[-48:]
        for x,y in zip(xs,ys):
            if not (type(x) is list and len(x)==len(legacy) and all(atom(z) for z in x[:-1])
                 and type(x[-1]) is list and len(x[-1])<=24 and all(type(z) is str and len(z)<=120 for z in x[-1])
                 and type(y) is list and len(y)==len(columns) and all(atom(z) for z in y)
                 and number(x[0]) and number(y[0]) and x[0]==y[0] and number(y[1])):
                return unavailable('native_row_shape')
        if not number(now) or not 0<=now-xs[-1][0]<=65:
            return unavailable('native_sample_stale')
        for k in ('coordination_history','stop_history'):
            z=a[k]['latest']['at']
            if not number(z) or abs(z-xs[-1][0])>.01 or a[k].get('available') is not True:
                return unavailable('native_tick_mismatch')
        # No caller-supplied packet, arbitrary report sections or raw frames.
        tail=dict(version='0.3',diagnostic_only=True,write_authorized=False,columns=list(legacy),timeline=xs,
            native_provenance_v1=dict(schema=1,status='available',diagnostic_only=True,write_authorized=False,
               source=p['source'],session_id=session,columns=list(columns),samples=len(ys),timeline=ys))
        body=dict(schema=1,diagnostic_only=True,write_authorized=False,intervention_authorized=False,
                  captured_at=now,session_id=session,history=tail)
        packet=dict(body,packet_sha256=hashlib.sha256(enc(body)).hexdigest())
        raw=enc(packet)
        if len(raw)>40000:return unavailable('native_raw_budget')
        data=base64.b64encode(zlib.compress(raw,6)).decode('ascii')
        if len(data)>9000:return unavailable('native_wire_budget')
        return dict(schema=1,available=True,diagnostic_only=True,write_authorized=False,
                    intervention_authorized=False,encoding='zlib+base64',raw_bytes=len(raw),
                    sha256=hashlib.sha256(raw).hexdigest(),data=data)
    except (AttributeError,KeyError,TypeError,ValueError,IndexError,OverflowError):
        return unavailable('native_projection_unavailable')


def _uj_attach_fast(d,out):
    """Preserve existing report or omit only explicitly labelled long history."""
    import json
    def encoded(x):
        return json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()
    packet=_uj_native_fast_project(d,out)
    candidate=dict(out,native_fast_packet=packet)
    if len(encoded(candidate))<=24000:return candidate
    # The previously installed report already permits experiment omission for
    # budget. Prefer only its long archived continuous detail, never a gate.
    a=out.get('adaptive')
    if (packet.get('available') is True and isinstance(a,dict) and a.get('control')=='auto'
        and isinstance(a.get('experiment'),dict) and 'continuous' in a['experiment']):
        x=dict(a); e=dict(x['experiment']);e.pop('continuous');x['experiment']=e
        candidate=dict(candidate,adaptive=x,fast_budget_omissions=['adaptive.experiment.continuous'])
        if len(encoded(candidate))<=24000:return candidate
    # No destructive truncation. Preserve all original output if necessary.
    candidate=dict(out,native_fast_packet=dict(schema=1,available=False,diagnostic_only=True,
        write_authorized=False,intervention_authorized=False,reason='report_budget'))
    return candidate if len(encoded(candidate))<=24000 else out


def decode_transport(wire):
    """Bound allocation, require the exact unmodified packet and no extra data."""
    if not (isinstance(wire,dict) and wire.get('schema')==1 and wire.get('available') is True
        and wire.get('diagnostic_only') is True and wire.get('write_authorized') is False
        and wire.get('intervention_authorized') is False and wire.get('encoding')=='zlib+base64'
        and type(wire.get('raw_bytes')) is int and 0<wire['raw_bytes']<=MAX_RAW
        and isinstance(wire.get('data'),str) and 0<len(wire['data'])<=MAX_WIRE):
        raise ValueError('fast_transport_contract')
    try:
        comp=base64.b64decode(wire['data'],validate=True)
        dec=zlib.decompressobj()
        raw=dec.decompress(comp,MAX_RAW+1)
        if (len(raw)!=wire['raw_bytes'] or len(raw)>MAX_RAW or not dec.eof
            or dec.unused_data or dec.unconsumed_tail
            or hashlib.sha256(raw).hexdigest()!=wire.get('sha256')):
            raise ValueError('fast_transport_integrity')
        return json.loads(raw.decode('utf-8'))
    except (zlib.error,UnicodeError,TypeError,ValueError) as e:
        raise ValueError('fast_transport_integrity') from e
