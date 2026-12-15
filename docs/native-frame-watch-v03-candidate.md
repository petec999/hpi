# Native Frame Watch v0.3 — integrated offline candidate

Status: prepared, integrated and CI-verified on the research branch; **not deployed**. This document does not supersede deployment-live-baseline.json or authorize production changes.

## Reproducible source and evidence

- Source commit: `42ce71b1898c7e3cb822f22e630460c22641d78b`, branch `research/native-frame-watch`.
- [CI run 49466393233](https://github.com/petec999/hpi/actions/runs/49466393233), job 152275777546: completed success, all existing tests plus integrated runtime and pinned gateway projection passed.
- Runtime input SHA-256: `d4f69aa7da4c8cc1cee079edc79627f236f288db38f911a9b13d4199dd2b5251`; output generated in CI: `65a3c12b60a1aeb0bacfb1abd6abbcb4fb92e1d86bff157865cc85d8e0b29168`. Builder: research/build_native_frame_v03.py.
- Gateway input SHA-256: `d94c50d936de2e091f312e88a5faf99a8afa33e18609dec9ef07ecc8035d98c2` reconstructed in CI using pinned original and Unified Audit patch; candidate output SHA-256 `3581b0244887750b80130c086b17d278177f82b1fa4f969e76b22f2521ad92af`. Builder: research/build_native_frame_v03_gateway.py.
- Additional Python 3.8 compatibility job added at commit `05b228e911c571bc6bcf099a417c7ee76e4cb5c7`; [CI run 49466591296](https://github.com/petec999/hpi/actions/runs/49466591296): both offline and Python 3.8 jobs completed success, including embedded worker/adapter tests. No runtime source changed in that workflow-only commit.

## Architecture and tests

The runtime builder preserves the byte-identical prefix before the v0.2 diagnostic suffix and the existing cache, tick and report hooks. The embedded v0.3 observer inherits the validated nonblocking producer API. It does not poll the bus or write hardware. Separate worker runs the compact codec, event engine, bounded report and existing journal safety gates. It retains a rolling 300s/302-row buffer, captures full defrost and 90s recovery, limits event to 1800s/2200 rows, rejects discontinuities and reports incomplete events. Preserves exact 45 words, producer and per-bank timestamps, optional cached context, checkpoints, all five phase masks (720 bits), coverage and counters. Prior v0.2 captures are not deleted or rewritten. Same initial trial duration 6h, existing hard 16MiB session/64MiB total/eight-file limits and one-shot claim. Normal quota termination and terminal marker replace quota exception for ordinary capacity exhaustion; real disk errors still fail closed.

Gateway candidate adds a priority whitelisted v0.3 summary on the existing authenticated read-only adaptive-report route, ahead of the optional large sections. Existing Unified Audit remains. Exact old gateway pin and AST comparison of all unrelated functions required. No new commands, endpoints, permissions or credentials. Tests use synthetic panel responses with large sections and validate 180-hex-character masks, reject malformed masks, exclude unapproved fields, enforce report cap. If budget exceptionally insufficient, details may be omitted and then the whole projection may be omitted; no unconditional promise of report availability.

CI logged codec round-trip 3600 synthetic frames: raw 1,513,526 bytes, compact 529,279 bytes (~65.0% reduction, not measured on HaierPi). Six-hour synthetic replay: 21,600 frames, six defrosts, 303,782 bytes event payload before actual journal framing (not measured real workload). Actual temp-directory journal round-trip and prior-file preservation PASS. Embedded worker/adapter with fake Runtime, nonblocking cache lock, throttle, one-shot claim, gap rejection, normal quota stop PASS. Real device CPU/SD I/O, long-term retention, actual connector response and actual Python version still unverified. Event engine presently captures defrosts, not a separately persisted matched set of normal modulation windows; reports latest completed event, not arbitrary archive downloads or multi-cycle automatic inference.

## Production gates

Last read-only check in this conversation: existing main and all 15 embedded modules match baseline, runtime d4f69aa7…, same invocation, plan applied, service active, Adaptive Auto/ready, fault/pending/blocker clear, fresh native frames. No fresh local gateway checksum measured in this turn. No production changes/restart or new capture. Preserve D6/D7 evidence and original v0.2 baseline. Before any deployment: actual current gateway and main/module byte checks, exact new manifest and main generation, new plan/digest, rollback tests, authorization, no concurrent Adaptive change, verified safe natural idle/CO restore procedure, post-deployment checks. Candidate runtime and gateway hashes are CI-generated outputs, not installed hashes. Do not execute old v0.2 plan or installer for v0.3.

## Release staged on HaierPi (2026-12-15)

Release branch release/native-frame-watch-v03, exact source commit aeeaaa34e81e9249b130495567b0dfbff50a0854. [Release CI 49467399165](https://github.com/petec999/hpi/actions/runs/49467399165) completed success, independently compared packaged module byte-for-byte with the reproducible builder. Manifest SHA-256 72a1ef42075f3d6bdd993ce60bd60501de3d345e38a8e4ea8ada43f439f322fe.

Fresh HA readback: existing main and all 15 modules match live baseline, original invocation unchanged, service active; Auto/ready/fault null/pending false/blocker null, fresh R141/R241, CO ON, CWU OFF, defrost OFF. Existing authorized adaptive-stage action succeeded, followed by independent plan/info readback. Only staged files and plan status changed; production main, gateway, service and controls unchanged.

- Plan ID: 96f86851dcaa6de164023d921ef8799f
- Digest: 98f30514742767a69cd3f819e81d6bc59d8e4bb26e53921e0511e927ead94f8c
- Runtime approval token: APPLY:98f30514742767a6
- Old main SHA-256: 6e71512f82646f64762bb74d055a7751327ee315f5808f5be3ae049dc09e5a67
- Staged new main SHA-256: d41b0b3eb8dcadc15a734ec867b748e815ae5115398bf18128147aa35033eb8c
- Plan state: staged, not applied. Gateway target 3581b0244887750b80130c086b17d278177f82b1fa4f969e76b22f2521ad92af is separate and not staged through adaptive-stage.
- Existing maintenance stores an immutable original/candidate pair and supports adaptive-revert-stage of an applied plan; actual rollback requires its own newly approved plan and safe idle. The current stage expires after 24h; never reuse approval for a different digest or after expiry.

Deployment ordering: verify actual gateway/base helper checksums and prepare a separately tested local attended gateway transaction with exact backup, read-only smoke check and independent rollback. Gateway update must retain existing authentication/command restrictions. Prefer verifying priority projection before starting the six-hour observer. Then recheck runtime staged plan, exact production hashes, no concurrent updates, safe idle/defrost/CO/CWU and restore conditions, and obtain explicit approval before applying. If natural idle unavailable, a new plan-specific attended manual CO pause helper must be prepared and tested; do not reuse the previous v0.2 helper. Stop on mismatch. After installation verify new main/runtime, unchanged other 14 modules, service invocation, Adaptive state, fresh frames, CO restore, bounded v0.3 report and eventual real recorded event. Keep existing D6/D7 files and baseline; update live baseline only from successful readback. Existing automation may still refer to the prior applied plan; distinguish new staged plan from deployed v0.2. No live gateway modification, no application, no restart, no automatic approval.
