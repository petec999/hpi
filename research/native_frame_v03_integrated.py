"""Diagnostic worker only. Inherit the tested v0.2 producer/lifecycle API."""
import queue
import time
from native_frame_watch import FrameWatch, MAX_AGE_S
from native_frame_v03_worker import Worker
from native_frame_v03_report import report, bit_report

class FrameWatchV03(FrameWatch):
    def _run(self):
        store=None
        started=last_good=budget_at=time.monotonic()
        cpu_start=budget_cpu=time.thread_time()
        accepted=invalid=0
        last_wall=last_mono=None
        def publish():
            s=store.summary()
            compact=report(store)
            detailed=bit_report(store)
            self.stats=dict(compact,accepted=accepted,invalid=invalid,
                gaps=s["gaps"],duplicates=s["duplicates"],incomplete=s["incomplete"],
                events=s["completed"],written_bytes=s["written_bytes"],
                ring_rows=len(store.engine.ring),active_window=store.engine.active is not None,
                last_frame_wall=last_wall,last_frame_mono=last_mono,
                worker_cpu_s=round(time.thread_time()-cpu_start,6),
                latest=detailed["latest"])
            # FrameWatch.summary owns the external lifecycle state.
            self.stats.pop("state",None)
        try:
            store=Worker(self.directory,self.session,self.trial_id)
            publish()
            self.state="running"
            self.ready.set()
            while not self.stop.is_set():
                try:
                    row=self.q.get(timeout=0.5)
                except queue.Empty:
                    row=None
                if row is not None:
                    # An item may have become stale while waiting in the bounded queue.
                    now=time.monotonic()
                    if (not row.get("valid",False) or
                        not 0<=now-row["mono"]<=MAX_AGE_S):
                        invalid+=1
                        store.engine.discontinuity()
                    else:
                        old_duplicates=store.engine.duplicates
                        store.feed(row)
                        if (store.engine.previous is row and
                            store.engine.duplicates==old_duplicates):
                            accepted+=1
                            last_good=time.monotonic()
                            last_wall,last_mono=row["wall"],row["mono"]
                store.journal.flush()
                now=time.monotonic()
                reason=None
                if store.state=="quota_complete":
                    reason="capture_quota"
                elif now-started>=self.max_duration_s:
                    reason="trial_duration"
                elif now-last_good>90:
                    reason="source_stale"
                elif self.dropped>=16 or self.adapter_errors>=16:
                    reason="producer_overload"
                if now-budget_at>=60:
                    cpu=time.thread_time()
                    if (cpu-budget_cpu)/(now-budget_at)>0.03 and reason is None:
                        reason="worker_cpu_budget"
                    budget_at,budget_cpu=now,cpu
                publish()
                if reason:
                    self.stop_reason=reason
                    self.stop.set()
            self.stop_reason=self.stop_reason or "requested"
            # Do not keep accepting frames or write a partial cycle after stop.
            store.close(self.stop_reason)
            publish()
            self.state="complete"
        except FileExistsError as exc:
            self.error=type(exc).__name__
            self.stop_reason="trial_already_claimed_or_file_exists"
            self.state="not_started"
        except Exception as exc:
            self.error=type(exc).__name__+": "+str(exc)[:160]
            self.state="failed"
        finally:
            self.stop.set()
            self.ready.set()
            if store is not None and not store.closed:
                try:
                    store.journal.close(flush=False)
                except OSError:
                    pass
