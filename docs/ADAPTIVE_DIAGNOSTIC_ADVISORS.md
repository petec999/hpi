# Adaptive diagnostic advisors (preview 0.1)

Passive diagnostics, independent of the existing Auto/Manual/Shadow/Legacy regulator. Open the authenticated /v2/adaptive-report#diagnostic-advisors.

- Data Quality: sampled complete-frame age, repeated frames, inter-bank skew (research threshold 15 s), missing temperature and meter, meter rollback, stale comfort and clock gaps. Counter checks inspect successive already-polled values, not the physical meter directly. Counts are sampled flags, not outage duration.
- Defrost Advisor: observed start/end boundaries (30 s sampling, not exact event timestamps), five-minute pre-defrost TWI reference, sustained TWO/TWI recovery, overshoot, six shadow variants (TWI span 0.2/0.4 K and baseline tolerance 0.3/0.5/1 K), observed sustained frequency reduction. Incomplete cycles are censored; no false-positive or causal savings claim. No candidate if baseline is unavailable.
- Frost Advisor: nonoverlapping contiguous sampled windows of at least five minutes, exact join with existing accepted counter/heat intervals, same mode/target and comparable FACT/FSET, TAO and power. Flags falling estimated heat and COP with increasing TAO-minus-evaporation, or two low-COP windows. Does not detect ice directly or predict exact defrost timing. No estimate when counter or paired signed heat is missing. Flow and COP retain the existing EnergyMonitor assumptions.
- Chart covers up to the last 241 samples; CSV includes the displayed bounded chart samples, cycle diagnostics, recent frost windows/events and quality counts. No exports to external servers.

The observer uses cached frame decoding and existing asynchronous energy results. No new actuator routes, GPIO outputs, MQTT subscriptions, HA requests or RS485 requests. All new history is bounded to 24 h/2880 samples in RAM and lost on restart. The UI shares the existing authenticated report endpoint. No new disk writes. All thresholds are research criteria, not controller settings.

The branch is based on the Curve Shadow Report preview. Hardware installation is not confirmed by repository tests. Require CI, decoder/readback verification and existing installer dry-run before any queued idle/CO-off deployment. No household data is committed. 

The pinned shell installer includes the new observer module in its explicit staging manifest; the packaging regression test checks every manifest path. Meter windows use a monotonic interval index and reject unordered intervals.
