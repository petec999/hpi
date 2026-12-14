#!/usr/bin/env python3
"""Read-only bounded local analysis of D6 in the verified NFW session.
No hardware, network, control, configuration or journal writes.
Raw words are evidence; candidate semantic labels remain hypotheses.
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
                rows[r["seq"]]=r
    need(header and rows,"missing data")
    rows=sorted(rows.values(),key=lambda x:x["seq"])
    return rows,gaps,{"complete_line_bytes":len(raw),"sha256_complete_line_prefix":hashlib.sha256(raw).hexdigest(),
                      "session":SESSION,"unique_stored_rows":len(rows),"header_wall":header["wall"]}
def vals(r):
    a,h,m,o=(r["banks"][k] for k in BANKS)
    return {
        "R101mode":a[0]&0x87, "R141":h[0], "R144hi":h[3]>>8,
        "R149lo_R150hi":((h[8]&255)<<8)|(h[9]>>8),
        "R150lo_R151hi":((h[9]&255)<<8)|(h[10]>>8),
        "R155":h[14], "R156":h[15], "R201":m[0],
        "R241":o[0], "R242":o[1], "R243hi":o[2]>>8,
        "freq_A":o[2]&255, "freq_B":o[3]>>8,
        "fan_raw":o[3]&255, "eev16":((o[4]&255)<<8)|(o[5]>>8),
        "eev8":o[5]>>8, "FLimit_candidate":bool(h[14]&16),
        "TDEF":(((((o[12]>>12)<<8)|(o[13]>>8))+2048)%4096-2048)/10,
    }
def defrost(r):return bool(r["banks"]["R141"][0]&0x2000)
def utc(t):return datetime.fromtimestamp(t,timezone.utc).isoformat(timespec="milliseconds")
def edges(rows,key,base,limit=25):
    result=[]; prev=None
    for r in rows:
        v=vals(r)[key]
        if prev is None or v!=prev:
            result.append([round(r["mono"]-base,3),v])
            prev=v
    return {"changes":max(0,len(result)-1),"values":result if len(result)<=limit else result[:limit//2]+result[-(limit-limit//2):],"truncated":len(result)>limit}
def main():
    rows,gaps,meta=read_capture(PATH)
    onidx=[i for i in range(1,len(rows)) if not defrost(rows[i-1]) and defrost(rows[i])
           and abs(rows[i]["wall"]-EXPECTED_ON)<90]
    need(len(onidx)==1,"D6 onset missing or ambiguous")
    i=onidx[0]
    j=next((k for k in range(i+1,len(rows)) if not defrost(rows[k])),None)
    need(j is not None,"D6 end not present")
    on,off=rows[i],rows[j]; t=on["mono"]; u=off["mono"]
    cycle=[r for r in rows if t-90<=r["mono"]<=u+90]
    high=[r for r in rows if t<=r["mono"]<u]
    around=[r for r in rows if t-300<=r["mono"]<=u+1200]
    intervals=[b["mono"]-a["mono"] for a,b in zip(cycle,cycle[1:])]
    # Use bank timestamps rather than assuming four banks arrived together.
    r141_on=on["stamps"]["R141"]
    signals={}
    field_bank={"R101mode":"R101","R141":"R141","R144hi":"R141","R155":"R141",
        "R156":"R141","R201":"R201","R241":"R241","R242":"R241","R243hi":"R241",
        "freq_A":"R241","freq_B":"R241","fan_raw":"R241","eev16":"R241",
        "eev8":"R241","FLimit_candidate":"R141"}
    for key,bank in field_bank.items():
        prev=None; result=[]
        for r in cycle:
            v=vals(r)[key]
            if prev is None or v!=prev:
                result.append([round(r["stamps"][bank]-r141_on,3),v])
                prev=v
        n=len(result)
        limit=16 if key in ("freq_B","fan_raw","eev16","eev8") else 24
        signals[key]={"changes":max(0,n-1),"values":result if n<=limit else result[:limit//2]+result[-(limit-limit//2):],"truncated":n>limit}
    freq={}
    for key in ("freq_A","freq_B"):
        rises=[r for r in cycle if t<=r["mono"]<u and vals(r)[key]==80]
        pre=[r for r in cycle if t-70<=r["mono"]<t and vals(r)[key]==30]
        end=[r for r in cycle if t+120<=r["mono"]<=u+20 and vals(r)[key]==30]
        freq[key]={"first_30_before_s":round(pre[0]["stamps"]["R241"]-r141_on,3) if pre else None,
                   "first_80_on_s":round(rises[0]["stamps"]["R241"]-r141_on,3) if rises else None,
                   "first_final_30_s":round(end[0]["stamps"]["R241"]-r141_on,3) if end else None}
    snapshots=[]
    for name,target in (("pre60",t-60),("pre31",t-31),("pre1",t-1),("on",t),
                        ("on35",t+35),("on90",t+90),("off30",u-30),("off1",u-1),
                        ("off",u),("post60",u+60)):
        r=min(cycle,key=lambda r:abs(r["mono"]-target))
        snapshots.append({"name":name,"relative_s":round(r["mono"]-t,3),
                         "bank_offsets_s":{k:round(r["stamps"][k]-r141_on,3) for k in BANKS},
                         "banks_hex":{k:" ".join(f"{v:04x}" for v in r["banks"][k]) for k in BANKS}})
    counters={}
    for k in ("R149lo_R150hi","R150lo_R151hi","FLimit_candidate"):
        prev=None; changes=[]
        for r in rows:
            v=vals(r)[k]
            if prev is None or v!=prev:
                changes.append([utc(r["wall"]),v]);prev=v
        counters[k]={"changes":max(0,len(changes)-1),"values":changes[:40],"truncated":len(changes)>40}
    eev=collections.Counter(vals(r)["eev16"] for r in high)
    data={"meta":meta,"native_on_utc":utc(on["wall"]),"native_off_utc":utc(off["wall"]),
          "native_flag_duration_s":round(off["stamps"]["R141"]-r141_on,3),
          "on_uncertainty_previous_R141_s":round(r141_on-rows[i-1]["stamps"]["R141"],3),
          "dense_window_rows":len(cycle),"dense_window_max_gap_s":round(max(intervals,default=0),3),
          "full_event_window_stored_rows":len(around),
          "gaps_near_event":[g for g in gaps if finite(g["wall"]) and on["wall"]-300<=g["wall"]<=off["wall"]+1200],
          "freq_edges_by_native_bank":freq,"eev16_during_counts":eev.most_common(10),
          "signals_by_native_bank":signals,"counter_candidates_all_session":counters,
          "raw_snapshots":snapshots}
    print(json.dumps(data,separators=(",",":"),allow_nan=False))
if __name__=="__main__":
    main()
