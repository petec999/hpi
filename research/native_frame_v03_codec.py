"""Offline prototype: exact 45-word reconstruction, no device access."""
BANKS = {"R101":6,"R141":16,"R201":1,"R241":22}
def flatten(banks):
    if set(banks)!=set(BANKS):
        raise ValueError("banks")
    out=[]
    for k,n in BANKS.items():
        v=banks[k]
        if len(v)!=n or any(type(x) is not int or not 0<=x<=65535 for x in v):
            raise ValueError("words")
        out.extend(v)
    return out

def encode(row, previous=None):
    words=flatten(row["banks"])
    base=None if previous is None else flatten(previous["banks"])
    full=base is None or row["seq"]%60==0 or row["seq"]!=previous["seq"]+1
    payload=words if full else [[i,v] for i,v in enumerate(words) if v!=base[i]]
    return [row["seq"],row["mono"],row["wall"],[row["stamps"][k] for k in BANKS],int(full),payload]

def decode(record, previous=None):
    seq,mono,wall,stamps,full,payload=record
    if full==1:
        words=list(payload)
    elif full==0 and previous is not None and seq==previous["seq"]+1:
        words=flatten(previous["banks"])
        seen=set()
        for i,v in payload:
            if type(i) is not int or not 0<=i<45 or i in seen:
                raise ValueError("delta index")
            seen.add(i)
            words[i]=v
    else:
        raise ValueError("missing checkpoint")
    if len(words)!=45 or len(stamps)!=4:
        raise ValueError("length")
    banks={}; i=0
    for k,n in BANKS.items():
        banks[k]=words[i:i+n];i+=n
    flatten(banks)
    return dict(seq=seq,mono=mono,wall=wall,stamps=dict(zip(BANKS,stamps)),banks=banks)

def masks(rows):
    out=[0]*45
    for a,b in zip(rows,rows[1:]):
        if b["seq"]!=a["seq"]+1 or not 0<b["mono"]-a["mono"]<=2.5:
            continue
        for i,(x,y) in enumerate(zip(flatten(a["banks"]),flatten(b["banks"]))):
            out[i]|=x^y
    return out

if __name__=="__main__":
    import json,random
    rng=random.Random(3)
    words=[0]*45
    prev=None; restored=None; raw=[]; compact=[]; reconstructed=[]
    for seq in range(1,3601):
        for i in rng.sample(range(45),8):
            words[i]=rng.randrange(65536)
        banks={};i=0
        for k,n in BANKS.items():
            banks[k]=words[i:i+n];i+=n
        row=dict(seq=seq,mono=float(seq),wall=1797245441.+seq,stamps={k:seq-.1 for k in BANKS},banks=banks)
        rec=encode(row,prev)
        restored=decode(rec,restored)
        assert restored==row
        raw.append(row);compact.append(rec);reconstructed.append(restored)
        prev=row
    assert masks(raw)==masks(reconstructed)
    try:
        decode(compact[1])
    except ValueError:
        pass
    else:
        raise AssertionError("missing checkpoint accepted")
    size=lambda rows:sum(len(json.dumps(x,separators=(",",":")))+1 for x in rows)
    print(json.dumps({"test":"PASS","frames":len(raw),"raw_bytes":size(raw),"compact_bytes":size(compact),"bits":720}))
