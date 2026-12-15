"""Offline integration candidate. Not installed or registered in HA."""
from native_frame_watch import Journal
from native_frame_v03_events import Events
from native_frame_v03_report import report, bit_report
import json

class Worker:
    """Call only from the existing diagnostic worker, never serial ingress."""
    def __init__(self,directory,session,trial_id):
        self.journal=Journal(directory,session,trial_id)
        self.engine=Events(budget=self.journal.budget)
        self.state="running"
        self.latest=None
        self.journal.add({"kind":"header","schema":3,"session":session,
                          "diagnostic_only":True,"write_authorized":False})
    def feed(self,row):
        if self.state!="running":
            return
        payload=self.engine.feed(row)
        if payload is not None:
            event=json.loads(payload)
            # Store individually bounded lines, not one huge JSON event.
            records=[{"kind":"event_begin","schema":3}]
            records.extend({"kind":"delta","data":x} for x in event["records"])
            records.append({"kind":"event_end","report":event["report"]})
            size=sum(len((json.dumps(x,separators=(",",":"),allow_nan=False)+"\n").encode()) for x in records)
            j=self.journal
            if j.written+j.pending_bytes+size>j.budget:
                self.state="quota_complete"
                return
            for x in records:
                j.add(x)
            j.flush(force=True)
            self.latest=event["report"]
        elif self.engine.state=="quota_complete":
            self.state="quota_complete"
    def summary(self):
        return {"schema":3,"state":self.state,"diagnostic_only":True,
                "write_authorized":False,"written_bytes":self.journal.written,
                "latest":self.latest}
    def close(self):
        self.journal.close()
        if self.state=="running":
            self.state="complete"

if __name__=="__main__":
    import tempfile
    from pathlib import Path
    from native_frame_v03_codec import BANKS,decode
    with tempfile.TemporaryDirectory() as d:
        w=Worker(Path(d)/"capture","test","test-v03")
        for t in range(1,800):
            b={k:[0]*n for k,n in BANKS.items()}
            b["R141"][0]=8192 if 400<=t<670 else 0
            w.feed(dict(seq=t,mono=float(t),wall=1797245441.+t,
                        stamps={k:float(t) for k in BANKS},banks=b))
        assert w.summary()["latest"]["duration_s"]==270
        w.close()
        rows=[json.loads(x) for x in (Path(d)/"capture/capture-test.jsonl").read_text().splitlines()]
        assert rows[-1]["kind"]=="event_end"
        prev=None
        for x in rows:
            if x["kind"]=="delta":
                prev=decode(x["data"],prev)
        assert prev["seq"]==760
        print("worker journal PASS")
