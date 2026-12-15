# Modulation Assist Shadow v0.2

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
  minimum may be marked REVIEW_ONLY: investigate the unresolved native pattern; do not assume an inefficiency
  or use it to drive the Curve Advisor. Never suppress native protections
  or demand a further unavailable FLimit reduction.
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

## Native feedback and oil-return hypothesis

`research/native_modulation_feedback.py` is a separate offline Recorder
interval analysis. Feed chronological blocks of raw response history mappings
such as [{"histories":[{entity_id:[{"start":"ISO with timezone","end":"ISO with timezone","state":"..."}]}]}].
The required entities are defined in the module. Fetch non-truncated adjacent
windows; reject incomplete/overlapping traces, never fill holes. Recorder
states are last-reported intervals, not a proof of native-frame freshness.
The analysis does not infer a physical trigger: FSET band crossings and prior
temperature states are time markers only. Later states are offline brackets
and must not be used by a real-time predictor. Compare both absolute TWO and
TWO minus curve, TWI, delta, cadence and low/high plateau duration. Whole-wave
context is stricter than a local ascent with unchanged context from low-band
entry through high-band arrival. Do not mix the counts.

Haier documents low-frequency oil-recovery operations in some **other**
product families: [split heat pump service manual, §18.10](https://www.rla-klima.at/files/RLA/Haier/Service_Manual_Haier_Split_Warmepumpe.pdf#page=120)
and [duct service manual, §6.2.4](https://haier-ac.pl/wp-content/uploads/materialy/instrukcje/duct/instrukcja-serwisowa-duct-adh-wewnetrzne.pdf#page=212).
The program differs among products. The exact model/firmware's oil-return
schedule and a confirmed status flag have not been established. A recurring
frequency wave is not proof of oil return, nor proof that it is wasteful.
Preserve all native protective functions; no attempt to suppress, delay,
reset, manipulate or learn around them. Do not change control on the basis
of this observer. Compare physical event timing and actual confirmed native
status if available, and review only comfortable/energy-qualified periods
before concluding any benefit.
