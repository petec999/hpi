#!/usr/bin/env python3
"""Offline all-720-bit D6 scan of the existing NFW journal.
No hardware, network, controller or journal writes. Source bank timestamps.
A single event and sparse background coverage cannot prove flag semantics.
"""
import collections
import hashlib
import json
import math
import os
from pathlib import Path
import stat
from datetime import datetime, timezone

SESSION = "c9f251d96b1f41dfb840a749fd0c207d"
PATH = Path("/var/lib/haierpi-native-research") / ("capture-"+SESSION+".jsonl")
BANKS = {"R101":6, "R141":16, "R201":1, "R241":22}
LIMIT = 16*1024*1024
EXPECTED_ON = datetime(2026,12,14,12,52,59,tzinfo=timezone.utc).timestamp()
def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def finite(x):
    return type(x) in (int,float) and math.isfinite(x)
def read_capture(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_size<=LIMIT,"unexpected capture")
        raw=f.read(s.st_size)
    # A growing append-only file can end in a partial line: exclude that line.
    end=raw.rfind(b"\n")+1
    need(end>0,"empty capture")
    raw=raw[:end]
    rows={}; header=None; gaps=[]
    for line in raw.splitlines():
        need(len(line)<=8192,"line limit")
        r=json.loads(line)
        kind=r.get("kind")
        if kind=="header":
            need(header is None and r.get("session")==SESSION and r.get("schema")==1
                 and r.get("banks")==BANKS and r.get("diagnostic_only") is True
                 and r.get("write_authorized") is False,"header mismatch")
            header=r
        elif kind=="gap":
            gaps.append({k:r.get(k) for k in ("wall","seq","reason")})
        elif kind in ("frame","backfill"):
            need(header is not None and r.get("valid") is True,"unexpected frame")
            b=r.get("banks"); ts=r.get("stamps")
            need(isinstance(b,dict) and set(b)==set(BANKS) and isinstance(ts,dict)
                 and set(ts)==set(BANKS) and finite(r.get("mono"))
                 and finite(r.get("wall")) and type(r.get("seq")) is int,"frame schema")
            need(all(isinstance(b[k],list) and len(b[k])==n
                     and all(type(v) is int and 0<=v<=65535 for v in b[k])
                     and finite(ts[k]) and 0<=r["mono"]-ts[k]<=5.001
                     for k,n in BANKS.items()),"frame word/stamp")
            old=rows.get(r["seq"])
            if old:
                need(old["banks"]==b and old["stamps"]==ts,"conflicting duplicate")
            else:
                rows[r["seq"]]={k:r[k] for k in ("seq","mono","wall","banks","stamps")}
    need(header and rows,"missing data")
    rows=sorted(rows.values(),key=lambda x:x["seq"])
    return rows,gaps,{"complete_line_bytes":len(raw),"sha256_complete_line_prefix":hashlib.sha256(raw).hexdigest(),
                      "session":SESSION,"unique_stored_rows":len(rows),"header_wall":header["wall"]}

import sys
import unittest
from bisect import bisect_right

MAX_STEP=2.5
PRE=120
POST=90
ON_BAND=1.5
# Named status regions are comparison groups, not exhaustive field definitions.
STATUS_WORDS={101,141,144,155,156,201,241,242,243}
# Known numeric subfields, based on the existing competing decoder evidence.
# Do NOT exclude any bits from the scan because of these labels.
NUMERIC_MASKS={243:0x00ff,244:0xffff,245:0x00ff,246:0xffff,
               253:0xffff,254:0xffff,256:0xffff,
               150:0xffff,151:0xff00}
def bitnames(mask):
    return [b for b in range(16) if mask & (1<<b)]
def popcount(v):return bin(v).count("1")
def hx(v):return f"{v:04x}"
def defrost_word(v):return bool(v&0x2000)
def bank_stream(rows,bank):
    out=[]
    for r in rows:
        t=r["stamps"][bank]
        v=r["banks"][bank]
        if out and t==out[-1][0]:
            need(v==out[-1][1],"same bank timestamp, different words")
            continue
        need(not out or t>out[-1][0],"bank timestamp regression")
        out.append((t,v))
    return out
def window(stream,lo,hi):
    times=[x[0] for x in stream]
    i=max(0,bisect_right(times,lo)-1)
    j=bisect_right(times,hi)
    return stream[i:j+1]
def phase(t,on,off):
    if t<on-ON_BAND:return "pre"
    if t<=on+ON_BAND:return "onset"
    if t<off-ON_BAND:return "active"
    if t<=off+ON_BAND:return "end"
    return "post"
def group(reg,b):
    if NUMERIC_MASKS.get(reg,0)&(1<<b):return "numeric_field"
    if reg in STATUS_WORDS:return "status_or_header"
    return "unclassified_or_packed_telemetry"
def stable_time(s,idx,word,bit,direction):
    # Only continuous observed intervals. No interpolation across sparse gaps.
    k=idx
    v=s[k][1][word]&(1<<bit)
    while 0<=k+direction<len(s):
        p=k+direction
        if abs(s[p][0]-s[k][0])>MAX_STEP or s[p][1][word]&(1<<bit)!=v:
            break
        k=p
    return abs(s[k][0]-s[idx][0])
def scan_bank(stream,base,on,off):
    local=window(stream,on-PRE,off+POST)
    need(len(local)>=2,"missing event bank window")
    lo,hi=on-PRE,off+POST
    phase_names=("pre","onset","active","end","post")
    stats=[]
    candidates=[]
    all_pre_bits=[]
    # Background comparison counts only observed adjacent transitions
    # outside the event/recovery guard. Sparse portions are not negatives.
    background=[collections.Counter() for _ in local[0][1]]
    bg_sec=0.0
    for (a,x),(b,y) in zip(stream,stream[1:]):
        if 0<b-a<=MAX_STEP and (b<on-300 or a>off+1200):
            bg_sec+=b-a
            for k,(u,v) in enumerate(zip(x,y)):
                for bit in bitnames(u^v):
                    background[k][(bit,bool(v&(1<<bit)))]+=1
    gaps=[(round(a-on,3),round(b-on,3)) for (a,_),(b,_) in zip(local,local[1:])
          if b-a>MAX_STEP and b>lo and a<hi]
    for k in range(len(local[0][1])):
        reg=base+k
        counts={p:[0]*16 for p in phase_names}
        edges=[[] for _ in range(16)]
        vals=[x[k] for t,x in local if lo<=t<=hi]
        if not vals:continue
        for i in range(1,len(local)):
            a,x=local[i-1];t,y=local[i]
            if not (lo<=t<=hi and 0<t-a<=MAX_STEP):continue
            p=phase(t,on,off)
            u,v=x[k],y[k]
            for bit in bitnames(u^v):
                counts[p][bit]+=1
                edges[bit].append((i,p,bool(v&(1<<bit))))
        row={"r":reg,"distinct_words":len(set(vals)),
             "range":[hx(min(vals)),hx(max(vals))],
             "masks":{p:hx(sum((1<<b) for b,n in enumerate(counts[p]) if n)) for p in phase_names},
             "pre_bit_edge_counts":{str(b):n for b,n in enumerate(counts["pre"]) if n}}
        stats.append(row)
        for bit,es in enumerate(edges):
            pe=[e for e in es if e[1]=="pre"]
            if not pe:continue
            all_pre_bits.append({"r":reg,"b":bit,"group":group(reg,bit),"pre_edges":len(pe)})
            # Include every rare pre-transition (including short pulses),
            # plus persistent transitions even in more active bits.
            for i,p,v in pe:
                before=stable_time(local,i-1,k,bit,-1)
                after=stable_time(local,i,k,bit,1)
                if len(pe)<=3 or (before>=8 and after>=3):
                    a,x=local[i-1];t,y=local[i]
                    candidates.append({"r":reg,"b":bit,"group":group(reg,bit),
                        "edge_s":round(t-on,3),"uncertainty_s":round(t-a,3),
                        "to":int(v),"word":[hx(x[k]),hx(y[k])],
                        "stable_before_s":round(before,3),"stable_after_s":round(after,3),
                        "pre_edges":len(pe),"event_edges":len(es),
                        "background_same_direction":background[k][(bit,v)],
                        "background_opposite_direction":background[k][(bit,not v)]})
    return stats,candidates,all_pre_bits,{"bank":base,"dense_background_seconds":round(bg_sec,1),
        "event_sample_count":len(local),"event_gap_count":len(gaps),"event_gaps":gaps[:20],
        "window_actual_s":[round(local[0][0]-on,3),round(local[-1][0]-on,3)]}
def scan(rows,gaps,meta):
    streams={k:bank_stream(rows,k) for k in BANKS}
    ref=streams["R141"]
    # Map the known D6 wall time to the recorded bank clock.
    hits=[r for r in rows if abs(r["wall"]-EXPECTED_ON)<90
          and defrost_word(r["banks"]["R141"][0])]
    need(hits,"D6 missing")
    on=hits[0]["stamps"]["R141"]
    idx=next(i for i,(t,_) in enumerate(ref) if t==on)
    need(idx>0 and not defrost_word(ref[idx-1][1][0])
         and on-ref[idx-1][0]<=MAX_STEP,"D6 onset not observed densely")
    off=next((t for t,v in ref[idx+1:] if not defrost_word(v[0])),None)
    need(off is not None,"D6 off missing")
    stats=[]; cand=[]; bits=[]; coverage=[]
    for k,s in streams.items():
        a,b,c,d=scan_bank(s,int(k[1:]),on,off)
        stats+=a;cand+=b;bits+=c;coverage.append(d)
    need(len(stats)==45,"register coverage incomplete")
    # Keep every candidate in the output, including known numerical fields.
    # Ranking is triage only, not a significance test.
    cand.sort(key=lambda c:(c["group"]=="numeric_field",
        c["background_same_direction"],c["event_edges"],-c["stable_before_s"],
        -c["stable_after_s"],c["r"],c["b"],c["edge_s"]))
    unique_pre=len(bits)
    totals={p:sum(popcount(int(r["masks"][p],16)) for r in stats)
            for p in ("pre","onset","active","end","post")}
    constant=sum(16-popcount(
        int(r["masks"]["pre"],16)|int(r["masks"]["onset"],16)|
        int(r["masks"]["active"],16)|int(r["masks"]["end"],16)|
        int(r["masks"]["post"],16)) for r in stats)
    return {"meta":meta,"event":{"on_bank_mono":on,"duration_s":round(off-on,3),
        "onset_uncertainty_s":round(on-ref[idx-1][0],3),
        "pre_s":PRE,"post_s":POST,"onset_band_s":ON_BAND},
        "bits_scanned":720,"pre_changed_bits":unique_pre,
        "observed_no_edges_bits":constant,"phase_changed_bit_counts":totals,
        "coverage":coverage,"registers":stats,"pre_bit_counts":bits,
        "candidates":cand,
        "limitations":["single D6 event; no inferred transitions across >2.5s gaps",
        "onset band is not causal ordering","numeric/status classifications are hypotheses, no bit excluded",
        "background counts only densely observed edges; not population false alarm rates",
        "high-churn pre bits retained in counts and masks; candidate edges are rare or sustained, not exhaustive"]}

class Tests(unittest.TestCase):
    def test_flag_and_numeric_and_gap(self):
        # Bit 3 is a real synthetic precursor; bit 13 changes at onset.
        # A later unknown gap must not manufacture a precursor edge.
        s=[(float(t),[ (8 if -30<=t<80 else 0)|(8192 if 0<=t<50 else 0)])
           for t in range(-130,151)]
        stats,cand,bits,cov=scan_bank(s,141,0,50)
        self.assertEqual(stats[0]["masks"]["pre"],"0008")
        self.assertEqual(stats[0]["masks"]["onset"],"2000")
        self.assertEqual(len([x for x in cand if x["b"]==3]),1)
        self.assertEqual(cand[0]["edge_s"],-30)
        self.assertEqual(cov["event_gap_count"],0)
        s=[(float(t),[8 if t>=-25 else 0]) for t in range(-130,151)
           if not -40<t<-20]
        stats,cand,bits,cov=scan_bank(s,141,0,50)
        self.assertEqual(stats[0]["masks"]["pre"],"0000")
        self.assertEqual(cov["event_gap_count"],1)
    def test_full_scan_and_serialization(self):
        rows=[]
        for t in range(-130,151):
            banks={k:[0]*n for k,n in BANKS.items()}
            if -30<=t<80:
                banks["R141"][0]|=8
            if 0<=t<50:
                banks["R141"][0]|=8192
            rows.append({"wall":EXPECTED_ON+t,"mono":float(t+1000),
                         "stamps":{k:float(t+1000) for k in BANKS},
                         "banks":banks})
        result=scan(rows,[],{})
        self.assertEqual(result["bits_scanned"],720)
        self.assertEqual(result["pre_changed_bits"],1)
        self.assertEqual(result["observed_no_edges_bits"],718)
        self.assertEqual(result["phase_changed_bit_counts"]["onset"],1)
        self.assertEqual(result["phase_changed_bit_counts"]["pre"],1)
        self.assertEqual(len(result["registers"]),45)
        self.assertEqual(json.loads(json.dumps(result,allow_nan=False))["bits_scanned"],720)
    def test_bank_dedup(self):
        a={"stamps":{"R141":1},"banks":{"R141":[0]}}
        b={"stamps":{"R141":2},"banks":{"R141":[1]}}
        self.assertEqual(bank_stream([a,a,b],"R141"),[(1,[0]),(2,[1])])
        with self.assertRaises(RuntimeError):
            bank_stream([b,a],"R141")
if __name__=="__main__":
    if sys.argv[1:]==["--self-test"]:
        unittest.main(argv=[sys.argv[0]],verbosity=2)
    elif not sys.argv[1:]:
        rows,gaps,meta=read_capture(PATH)
        print(json.dumps(scan(rows,gaps,meta),separators=(",",":"),allow_nan=False))
    else:raise SystemExit("use --self-test or no arguments")
