# Modulation Assist Shadow v0.1

Goal: help the native Haier inverter achieve sufficient, sustained low modulation
rather than optimizing Hz or preventing every STOP. Detect repeated frequency
oscillations even when the compressor never stops; distinguish them from
successful sustained modulation.

This is an isolated **read-only research module**, not an installed controller.
Do not wire its output to any actuator or call it from the Auto decision path.
There is no setpoint, preset, FLimit, demand or compressor command. The existing
Regulator, CapacityLearning, Unified STOP predictor, UP Recheck and all guards
are unchanged. Quiet+FLimit is the lowest verified available envelope; the
existing hardware cannot be assumed to provide a lower selectable Hz.

## Offline use

Obtain the verified session-scoped replay with the existing Unified native
evidence v0.6.1 `provenance_export.consume_views` (which validates capture
identity, raw legacy digest, native evidence, continuity metadata and summary
completeness). Preserve numeric JSON types. Do not feed recorder-only data,
manually label rows verified, combine sessions or repair missing rows. This
module consumes that verified replay as a trusted upstream contract; its own
input validation is not a replacement for the cryptographic source checks.

```sh
python3 research/modulation_assist_shadow.py /private/path/verified-replay.json
python3 -m unittest discover -s tests -p test_modulation_assist_shadow.py -v
```

Private captures and derived per-user measurements remain local; no exports
are committed. No additional device polling or transport is needed.

## Observational logic

* Split technical CO segments at invalid/missing evidence, target/preset/FLimit/
  owner changes, non-monotonic clocks, wall-clock discrepancy >5 s, or gaps
  >65 s. Defrost, DHW, A4A and unsupported issue flags invalidate the sample.
  Unconfirmed indoor/meter/refrigerant evidence remains technical-only.
* Classify low band as both FACT/FSET positive and <=25 Hz, high as both
  >=35 Hz, requiring FACT/FSET agreement within 2 Hz. Intermediate frequencies
  are transition, not STOP. Report observed elapsed time between same-band
  adjacent samples (lower bound), with no interpolation.
* Detect complete high-low-high waves with at least three low samples spanning
  60 s and adjacent high flanks observed within 10 min. Do not count
  censored bouts as completed waves. Report duration while low, high-to-low
  and low-to-high intervals, supply margins and observed temperature context.
* A candidate for **sustained sufficient low modulation** requires a contiguous
  5-minute low-band window, both frequency ranges <=3 Hz, and observed TWO
  at least target and TWI. This is technical, not proof of room comfort.
* Report HOLD during native down-ramp, sustained low or supply shortage.
  After 900 seconds of continuous context, repeated completed waves at
  minimum may be marked REVIEW_ONLY: investigate native feedback / slower
  Curve Advisor; never demand a further unavailable FLimit reduction.
* Otherwise, consider only a review already raised by the existing power
  advisor, with qualified data, confirmed comfort gate and no active ramp.
  This is review for observational modulation outcome, not a second policy.

Thresholds are exploratory analysis bands, **not firmware limits or proposed
fixed frequency targets**. Low-bout fractions are not duty-cycle estimates if
there are missing samples; no zero imputation. Overlapping rolling captures
must be deduplicated by session and physical episode timestamps when reporting
longitudinal results. Multiple successive waves on one day are not independent
controlled experiments. Compare similar TAO/target/TWI, defrost recovery,
weather and comfort with complete matched energy windows; do not infer savings
from Hz alone. Use actual confirmed command events for evaluation of any active
reduction, and compare follow-up shortfall and STOP. No automatic changes until
field validation and a separate bounded change proposal.
