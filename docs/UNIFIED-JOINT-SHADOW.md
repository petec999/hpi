# Unified Joint Shadow v0.1

Research-only additive arbitration over the existing Unified native coordinator and HA Unified Analysis. No controller replacement, device commands, heater enabling, configuration changes or control authorization. An existing native Auto installation continues independently. All outputs have diagnostic_only=true, write_authorized=false, intervention_authorized=false.

## Inputs and result

- Slow native archive: authenticated native history replay validated by the pinned v0.6.1 provenance_export.consume_views, with matching capture/session to the actual HA analysis.
- Existing authorized read-only Maintenance report: active native owner, coordinator/STOP tick, Power, frames, defrost, heater and UP Recheck.
- HA Unified Analysis: energy, independent Supervisor, comfort Curve/coordination, thermal demand, gains, and qualified CO windows.
- Modulation Assist v0.2: native frequency behavior, including unclassified recurrent native excursions. These are not proven oil return; do not suppress them or treat them as a control target.
- Optional bounded fast packet: existing full native RAM history from the same authenticated read as Maintenance. This projects at most 48 unchanged typed rows, verifies provenance and content digest, and keeps its identity separate from the slow archive. The digest is an integrity check, not authentication. No current gateway installation supplies this packet yet; absence must never be replaced with invented live rows.

Joint report preserves individual advisory statuses, source times, blockers and conflicts. Only a single already-qualified Power or strict comfort Curve review can be selected. STOP/defrost/frost/heater/thermal demand/UP Recheck remain advisory context and vetoes as applicable. A candidate is for diagnostic review only, not a command. Missing inputs or conflicting advisors produce HOLD; qualified native watch may give WATCH. Current/slow evidence must not be mixed to make a review possible.

The 65-second fast freshness, 600-second slow context and 900-second post-defrost settling gates are conservative *research* parameters, not manufacturer specifications or validated control settings. Hardcoded missing gains/comfort evidence from the current external analyzer cannot be bypassed. Require independent evidence for qualification.

## Reproduction

The two adaptive provenance files included unchanged from the project package HaierPi_Unified_Native_Evidence_v0.6.1 reproduce the verification logic for the local research branch:
- native_provenance.py SHA-256 ad6d1a0439defa3ce9947599a3d373aa3a2b67c268570be5518d16e21fe73deb
- provenance_export.py SHA-256 21cd1db7a769bf4e36e4883303617335df48fca1690d8ab09816b9aafebeb28e

```sh
PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_unified*.py' -v
PYTHONPATH=. python3 research/unified_joint_shadow.py verified_replay.json actual_ha_analysis.json maintenance.json --now OBSERVATION_EPOCH
```

Add --fast-packet path.json only for a verified projection from the existing authenticated native history read. Never use a later wall clock for retrospective evaluation without stating its basis. Do not send private operational telemetry to the repository.

## Next research iteration

Read-only same-tick fast projection through the existing authenticated gateway (bounded transport budget and replay verification), repair missing independent running-journal evidence and establish actual comfort/gain/defrost qualification. Compare synchronized native modulation and bounded reviews in the full Shadow architecture before proposing any separately approved live experiment.

## v0.2 — compact transport prototype

The existing authenticated Maintenance adaptive-report already reads the native
adaptive-report and current state. `research/build_unified_fast_gateway.py`
builds a candidate **local file only** against exact reviewed v01 and Native
Frame Watch v03 gateway bytes. It changes no other functions, SSH command
routes, service, polling or acquisition. Production gate: obtain exact
installed gateway hash, ensure no pending deployment, validate the candidate
and rollback, and obtain separate approval before any installation.

The producer projects the final <=48 paired rows with explicitly whitelisted
columns, same native session, exact coordinator/STOP tick and current report
clock. It uses zlib+base64 with <=40 kB raw and <=9 kB encoded data, within the
existing 24 kB report budget. A packet is transport evidence, **not** producer
qualification. The consumer checks bounded decompression, digest, typed native
provenance and same report time. A nonmatching/stale/unavailable input remains
a blocker, not a reconstruction; archive and fast sources remain distinct.

To make space only when the full report would exceed the limit and control
is Auto, the existing large `adaptive.experiment.continuous` historical detail
may be omitted and explicitly labelled `fast_budget_omissions`. All other
sections and existing priority diagnostics are preserved. If still too big,
retain the original report with an unavailable marker if it fits. This is a
research compatibility tradeoff, not an installed behavior.

```sh
PYTHONPATH=. python3 research/build_unified_fast_gateway.py reviewed-gateway.py local-candidate.py
PYTHONPATH=. python3 -m unittest discover -s tests -v
```

The two exact source hashes are defined in the builder. Both candidate variants
were compiled and exercised against mocked existing panel GETs (same two
GETs, same baseline report plus packet). In a retrospective transport roundtrip
using 48 real archived rows, the original typed replay rows matched exactly;
the time/session alignment of the test scaffold was simulated explicitly.
It was not a live same-tick capture. Unmatched real later Maintenance was
rejected. No live gateway changes in this iteration.
