# Native Frame Watch — research prototype v0.1

This branch is **not deployed**. It contains an opt-in diagnostic consumer,
not a new Modbus master, controller, or automatic updater. Production decoder
and Adaptive behavior remain unchanged.

## Tested core

- `research/native_frame_watch.py`: immutable copies of the four cached banks
  (R101/141/201/241, 45 words). Both compressor bytes and both EEV interpretations
  are stored without relabeling historical entities.
- One producer, nonblocking-capacity queue of 64, one worker. Start explicitly;
  no thread or file side effects on import. Do not start/close inside a serial
  callback. The producer must supply a coherent cache copy and the original
  per-bank monotonic timestamps; do not use HTTP retrieval time as a source stamp.
- Maximum offer rate 2/s; actual resolution is limited by real source cadence.
  Age <=5 s and inter-bank skew <=3 s, initial/gap rows are baselines, repeated
  timestamps are not new observations, changed content under an unchanged source
  timestamp is rejected. Queue loss is recorded as a gap on next accepted row;
  total drop counter remains available even if no subsequent row arrives.
- 300 s RAM prehistory (602 rows max), 1200 s following the last event,
  merged overlapping event windows, 30 s heartbeat outside event windows.
  JSONL backfill entries may appear out of chronological order: reconstruct by
  session + seq, not file-line order; gap/window/header/end records are metadata.
- Event reasons include native defrost/heater/pump/CH-DHW, preset, both frequency
  zero edges, A57/A58 rollover, EEV high-byte, FLimit candidate, R144/R155/R156/
  R241/R242/R243 high and A50 candidate changes, optional cached GPIO/demand
  context. The >=35 to 30 Hz precursor and >=34 exploratory rule are labeled
  separately; neither controls the pump.
- Worker-only append and fsync: nominal 60 s or 256 buffered rows. A prehistory
  backfill can cause extra bounded batches. No per-frame fsync. Session quota
  16 MiB, total 64 MiB, at most eight files, exclusive lock. Stops on quota or
  I/O error instead of deleting evidence or running forever; an unflushed batch
  can be lost on abrupt reset/error. Explicit orderly close records incomplete
  event windows. Persistent directory should be dedicated under /var/lib;
  previous /var/lib/haierpi-maintenance-v1 capture is not touched.
- summary(): accepted, invalid, duplicates, event/gap counts, queue losses,
  last sample age, worker CPU time, bytes/flush count, state and error.
  Process-wide RSS/serial CRC/error baseline must be checked via existing
  maintenance telemetry, not inferred from queue limits.

## Validation

Offline tests (13) cover candidate decode patterns from observed raw fields,
prehistory/backfill/deduplication, event extension, ordinary 32→30 modulation,
34-Hz exploratory label, invalid/repeated timestamps, gap/reset handling,
ring bounds, persistent write, exclusive lock and quota.
GitHub Actions:
https://github.com/petec999/hpi/actions/runs/49247170584
completed successfully for commit e5491625334882bf1bfc0cd989a00339fbf25829.
This is software-only validation, not a benchmark or on-device integration test.

## Integration gate

Source inspected on deployment/unified-adaptive-shadow-v03:
`adaptive/live_runtime.py`, Runtime.note(key,regs) updates cached frames under
frames_lock and calls existing DefrostTrace.observe. That is a possible
producer hook. The old DefrostTrace observes existing frames at 5 s intervals,
60 s pre/post, and retains 16 traces. No new bus transaction is necessary.
Installed embedded runtime may differ.

At the read-only check, main SHA256:
a7af93fb618485d5c83d42b05a345bb00813f71263b7a4d3d07f83a1d9d64696
Runtime SHA256:
54a5482827c09882fa1cc459df5b4c023247a774735ea86f4aa240ce27f0a07d
haier.service active, no restart. Baseline report: VmRSS 68,861,952 bytes;
7 threads; CRC 0; serial short frames 0; write_bytes_per_day estimate 30,658,799;
R141/R241 age 0.1/0.3 s; frame gate copy delay 3.302 ms; skew 0.1686 s.
These are one baseline snapshot, not a before/after benchmark.

Before any activation:
1. Inspect actual installed embedded Runtime.note and lifecycle. Use a
   locally executed read-only AST probe, not an unrestricted SSH command.
2. Stage a reviewed minimal adapter using verified source hash and cached
   frame copy; call offer outside frames_lock. Provide only context already
   available without new device I/O. External HA power/weather context can
   be joined afterward with timestamps. Never change current Adaptive labels
   or writers. Keep previous DefrostTrace and evidence intact during trial.
3. Explicit opt-in start; no silent service restart. Establish bounded trial,
   confirm fresh native source stamps, check CPU/RSS/disk/CRC against baseline;
   stop diagnostic worker if limits or telemetry degrade.
4. Only then extend existing allowlisted maintenance readout through a separately
   reviewed change. Current fixed SSH maintenance gateway does not expose
   this new recorder or install action. Do not bypass that restriction.
5. Collect independent natural transitions. Validate EEV B4C width and B48/B49
   semantics, R155 during FLimit override and both edges, A57/A58 reset behavior,
   R156/R241 status, A50/A51/A52/B59 and fan scaling. No forced defrost, cooling,
   contact bridging, controller register writes, or production decode changes.

The prototype does not automatically restart itself after device reboot until
a reviewed lifecycle integration exists. Current production monitor remains
unchanged.
