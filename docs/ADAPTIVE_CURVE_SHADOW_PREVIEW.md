# Adaptive Curve Shadow preview

Experimental **observation only**, based on the audited Adaptive Curve 0.4 observer.
The existing Auto preset/FLimit policy and native curve writer remain authoritative.
This adds two hooks in Runtime (tick and view) and the exact observer source. It
does not send a new pump command, modify hcurve, change demand, or persist
observer state. It does not enable active curve correction.

Observe the authenticated existing GET `/v2/api/state`, field
`adaptive.curve_shadow`. The current sample, proposal, alternatives and block
reason are available there; no new API route or control is added. Only normal
Auto with the manual curve, fresh complete frames, running CO and matching
native/R101 targets is eligible. The 30–35°C target envelope is a research
restriction, not an equipment safety limit. The bounded policy compares 0.1 K
hysteresis with a 300-second uninterrupted raw-band persistence cap and 120/180 s
directional confirmation against the two alternatives. Gaps, defrost, DHW,
protection and configuration/telemetry changes can block the proposal.
Neither the replay nor the candidate proves energy savings.

Before any installation: run the existing installer in --dry-run mode with the
full immutable release commit SHA. Review the exact list of planned files and
candidate digest against the local compile-only host probe. Stop on any
unexpected difference. No forced restart. Any later deployment must use the
existing verified natural-idle/confirmed-CO-off maintenance path and backup.
After deployment, verify the existing Auto state, RS485 and MQTT independently
and inspect the authenticated shadow field; the current dashboard need not render it.
No household telemetry or credentials are included. No physical deployment
is implied by a successful CI gate.
