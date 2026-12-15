"""Worker-side persistence with original journal safety gates."""
from native_frame_watch import Journal
from native_frame_v03_events import Events, BANKS
from native_frame_v03_report import report, bit_report
import json

class Worker:
    """Call only from the existing diagnostic worker, never serial ingress."""
    def __init__(self,directory,session,trial_id):
        self.journal=Journal(directory,session,trial_id)
        self.engine=Events(budget=self.journal.budget)
        self.state="running"
        self.latest=None
        self.committed=0
        self.closed=False
        try:
            self.journal.add({"kind":"header","schema":3,"session":session,
                              "banks":BANKS,"diagnostic_only":True,"write_authorized":False})
        except BaseException:
            self.journal.close(flush=False)
            raise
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
            sizes=[len((json.dumps(x,separators=(",",":"),allow_nan=False)+"\n").encode()) for x in records]
            j=self.journal
            if max(sizes)>8192:
                raise ValueError("record size")
            # Leave room for an explicit normal terminal record.
            if j.written+j.pending_bytes+sum(sizes)+2048>j.budget:
                self.state="quota_complete"
                return
            for x in records:
                j.add(x)
            j.flush(force=True)
            self.latest=event["report"]
            self.committed+=1
        elif self.engine.state=="quota_complete":
            self.state="quota_complete"
    def summary(self):
        return {"schema":3,"state":self.state,"diagnostic_only":True,
                "write_authorized":False,"written_bytes":self.journal.written,
                "completed":self.committed,"incomplete":self.engine.incomplete,
                "gaps":self.engine.gaps,"duplicates":self.engine.duplicates,
                "latest":self.latest}
    def close(self,reason="requested"):
        if self.closed:
            return
        self.closed=True
        if self.engine.active is not None:
            self.engine.incomplete+=1
            self.engine.active=None
        if self.state=="running":
            self.state="complete"
        try:
            j=self.journal
            terminal={"kind":"end","state":self.state,"reason":reason,
                      "completed":self.committed,"incomplete":self.engine.incomplete}
            size=len((json.dumps(terminal,separators=(",",":"),allow_nan=False)+"\n").encode())
            if j.written+j.pending_bytes+size<=j.budget:
                j.add(terminal)
            j.close()
        finally:
            if self.journal.fd is not None:
                self.journal.close(flush=False)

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
        assert rows[-1]["kind"]=="end" and rows[-2]["kind"]=="event_end"
        prev=None
        for x in rows:
            if x["kind"]=="delta":
                prev=decode(x["data"],prev)
        assert prev["seq"]==760
        print("worker journal PASS")
