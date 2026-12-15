"""Offline report contract; no live HA registration or file writes."""
import json
import time
from native_frame_v03_events import Events, BANKS

def report(engine):
    s=engine.summary()
    latest=s["latest"]
    return {"schema":3,"diagnostic_only":True,"write_authorized":False,
            "state":s["state"],"completed":s["completed"],"bytes":s.get("written_bytes",s.get("bytes",0)),
            "latest":None if latest is None else {
                k:latest[k] for k in ("bits","duration_s","bank_gaps","samples","pre_changed","on_wall","pre_covered")
            }}

def bit_report(engine):
    # Explicit separate read-only report, not a larger general HA report.
    s=engine.summary()
    return dict(s,write_authorized=False)

if __name__=="__main__":
    e=Events()
    start=time.process_time()
    for t in range(1,21601):
        b={k:[0]*n for k,n in BANKS.items()}
        b["R141"][0]=8192 if 400<=t%3600<670 else 0
        b["R241"][2]=30 if 370<=t%3600<670 else 40
        b["R241"][11]=t%65536
        e.feed(dict(seq=t,mono=float(t),wall=1797245441.+t,
                    stamps={k:float(t) for k in BANKS},banks=b))
    assert e.completed==6
    assert len(e.ring)<=302 and len(e.reports)<=8
    assert len(json.dumps(report(e)))<1024
    assert len(json.dumps(bit_report(e)))<4096
    assert e.used<=e.budget
    print(json.dumps({"test":"PASS","frames":21600,"events":e.completed,
                      "bytes":e.used,"cpu_seconds":time.process_time()-start,
                      "summary":report(e)}))
