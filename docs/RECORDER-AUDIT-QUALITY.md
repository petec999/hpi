# Recorder quality audit (experimental, offline)

Run from the repository root:

    python -m adaptive.recorder_quality snapshot.json
    python -m unittest discover -s tests -p test_recorder_quality.py

This pure diagnostic module neither queries HA nor changes it. It is not imported
by the live regulator, not installed by the deployment scripts, and is not an
automatic learning gate. The caller must collect and verify input first.

Input JSON:
- start, end, as_of: offset-aware ISO timestamps; start/end aligned to five minutes.
  Maximum 24 hours per audit. Only use closed Recorder windows.
- core_log_complete: true only after complete paginated Supervisor logs have been
  checked, including any restart already in progress at the beginning.
- core_restarts: start/end pairs from confirmed restart initiation (or observed
  outage if initiation is unknown) until RUNNING. An open end is null.
- statistics: aliases liw, integrator, gross, taken, net (kWh, rows with start,
  end, state, change), and power_kw, fact, fset, two, twi, target (kW, Hz, C,
  rows with start, end, mean, min, max). Include the preceding counter window
  when available to check state continuity.
- history: aliases mode, flimit, defrost, dhw, each with start/end/state
  segments and full coverage. Binary state strings must be on/off.
  Unknown/unavailable or missing segments are not off.

The selected-window COP is a ratio of sums; it is not the full-period COP
unless complete_cop_period is true. Separate defrost, DHW, recovery and CO
before making comparisons. A phase label active_co_candidate is not proof
of active heat demand or uninterrupted CO. Direct meter completeness concerns
the provided numeric Recorder windows and is not proof of physical meter
calibration or unobserved intra-window resets. Missing energy is not zero.
The three mismatch thresholds and two consecutive coherent windows are
conservative research defaults, not validated device settings. Validate on
longer independent episodes before any production integration.

The room_quality helper labels confirmed physical reports separately from
event-held values. The latter requires explicit source verification and
agreement that retained values may be used. Unconfirmed restoration after a
restart must be rejected; a recent HA timestamp alone cannot verify a physical
report. The 19.5 C comfort threshold is a review guard, never a device command.
Do not pass private telemetry, credentials, or device identifiers into this
repository. Test fixtures are synthetic.
