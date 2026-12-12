# Recorder collector and Comfort Curve Shadow integration

This branch combines the offline Recorder quality gate and Comfort Curve Shadow
v0.2 without modifying the live regulator, HA configuration, dashboard or device
installation scripts. The external read-only collector supplies its observations;
the Python bridge itself has no HA connection, network requests or credentials.

Run: python -m adaptive.recorder_collector bundle.json

Bundle fields:
- start/end: aligned, closed hour; as_of: actual observation time. All timestamps
  offset-aware ISO 8601.
- aliases: one distinct statistic/entity ID for each of liw, integrator, gross,
  taken, net (kWh); power_kw (kW), fact, fset (Hz), two, twi, target (C);
  mode, flimit, defrost, dhw (history).
- statistics_responses: decoded call_action response objects with
  response.statistics keyed by entity ID; provide the 12 requested windows,
  two preceding windows for recovery qualification, and one additional
  predecessor counter row for continuity. Request change/state for energy,
  mean/min/max for measurements.
- history_responses: decoded call_action response objects with response.history
  segments start/end/state, with full pre-roll and hour coverage. Missing and
  overlapping segments fail qualification.
- supervisor_pages: list of objects with request and response. Use source
  ['supervisor'], no content or warning/error filter, fixed end_time at least
  through the hour, and follow next_start_time until no cursor remains. Include
  an actual RUNNING transition before the pre-roll. If no such anchor is
  retained, fail closed; an empty log is not proof of continuous operation.
  Unknown or incomplete coverage prevents COP/Shadow qualification.

The hour excludes pre-roll from the reported totals. It exposes direct meter
energy independently of the quality veto, explicit partial coverage, and
selected-window COP. hour_cop is null unless all 12 windows qualify. The
quality thresholds are research flags, not settings for the regulator.
A qualified energy window alone is not proof of active CO, comfort, absence
of gains, frost, or comparability of cycles.

For Comfort Curve Shadow, use evaluate_shadow(bundle, rows, now, upper_limit_c)
or qualify_curve_rows(rows, quality) before the existing evaluator. The bridge
only vetoes energy_confirmed, matched by exact UTC window end. It never grants
a missing flag, refreshes the room timestamp or authorizes a setpoint. All
existing physical, comfort and event-sensitivity checks remain in force.
If collection fails, hold the shadow and report the specific missing evidence.
Keep private raw data local; do not commit actual household observations.
