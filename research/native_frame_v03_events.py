"""Offline event engine; worker-side only. No HA or device writes."""
from collections import deque
from native_frame_v03_codec import BANKS, encode, decode, flatten
import json

class Events:
    def __init__(self, budget=16*1024*1024):
        self.ring=deque(maxlen=302)
        self.active=None
        self.previous=None
        self.reports=deque(maxlen=8)
        self.budget=budget
        self.used=0
        self.state="running"
        self.completed=0

    def feed(self,row):
        if self.state!="running":
            return None
        flatten(row["banks"])
        old=self.previous
        self.previous=row
        if old and (row["seq"]!=old["seq"]+1 or not 0<row["mono"]-old["mono"]<=2.5):
            self.active=None
            self.ring.clear()
            old=None
        self.ring.append(row)
        on=bool(row["banks"]["R141"][0]&8192)
        was=bool(old and old["banks"]["R141"][0]&8192)
        if old and on and not was and self.active is None:
            self.active={"rows":list(self.ring),"on":row["stamps"]["R141"],"off":None}
            return None
        a=self.active
        if a is None:
            return None
        a["rows"].append(row)
        if was and not on and a["off"] is None:
            a["off"]=row["stamps"]["R141"]
        if row["mono"]-a["on"]>1800:
            self.active=None
            return None
        if a["off"] is None or row["mono"]<a["off"]+90:
            return None
        self.active=None
        records=[]; prev=None
        for x in a["rows"]:
            records.append(encode(x,prev));prev=x
        report=summarize(a)
        payload=json.dumps({"records":records,"report":report},separators=(",",":"),allow_nan=False).encode()+b"\n"
        if self.used+len(payload)>self.budget:
            self.state="quota_complete"
            return None
        self.used+=len(payload)
        self.completed+=1
        self.reports.append(report)
        return payload

    def summary(self):
        return {"schema":3,"diagnostic_only":True,"state":self.state,
                "completed":self.completed,"bytes":self.used,
                "latest":self.reports[-1] if self.reports else None}

def summarize(a):
    rows=a["rows"]; on=a["on"]; off=a["off"]
    masks={p:[0]*45 for p in ("pre","onset","active","end","post")}
    gaps=0
    for x,y in zip(rows,rows[1:]):
        offset=0
        for k,n in BANKS.items():
            t=y["stamps"][k];dt=t-x["stamps"][k]
            if dt==0 and x["banks"][k]==y["banks"][k]:
                offset+=n;continue
            if not 0<dt<=2.5:
                gaps+=1;offset+=n;continue
            p="pre" if t<on-1.5 else "onset" if t<=on+1.5 else "active" if t<off-1.5 else "end" if t<=off+1.5 else "post"
            if t>=on-120:
                for i,(u,v) in enumerate(zip(x["banks"][k],y["banks"][k])):
                    masks[p][offset+i]|=u^v
            offset+=n
    return {"bits":720,"duration_s":off-on,"bank_gaps":gaps,
            "samples":len(rows),"masks":{k:"".join("%04x"%v for v in m) for k,m in masks.items()},
            "pre_changed":sum(bin(v).count("1") for v in masks["pre"])}

if __name__=="__main__":
    def row(t):
        b={k:[0]*n for k,n in BANKS.items()}
        b["R141"][0]=8192 if 400<=t<670 else 0
        b["R241"][2]=40 if t<370 else 30
        return dict(seq=t,mono=float(t),wall=1797245441.+t,stamps={k:float(t) for k in BANKS},banks=b)
    e=Events(); payload=None
    for t in range(1,800):
        p=e.feed(row(t))
        if p:payload=p
    assert e.completed==1 and payload
    data=json.loads(payload)
    prev=None
    for rec in data["records"]:
        prev=decode(rec,prev)
        assert prev==row(prev["seq"])
    assert data["report"]["duration_s"]==270
    assert data["report"]["bank_gaps"]==0
    assert data["report"]["pre_changed"]==4
    q=Events(budget=1)
    for t in range(1,800):q.feed(row(t))
    assert q.state=="quota_complete" and q.used==0
    print("event prototype PASS")
