# HaierPi — defrost / register capture: checkpoint 2026-12-14

All displayed wall-clock times are CET (UTC+01:00). This is an investigation checkpoint, not a controller change or approval to change Adaptive.

## Objective and safety boundaries

Capture native register transitions around the first complete naturally occurring defrost, identify persistent bits and values, compare with HA Recorder, and separate observed evidence from hypotheses. Use existing authenticated panel GET /v2/api/registers, no direct RS485 polling, controller writes, forced defrost, heating commands, or HA/HaierPi restart. Do not bypass the fixed-command SSH policy.

## Confirmed HA defrosts

Source: HA action recorder.get_history, entity binary_sensor.haierpi_defrost, start 2026-12-13 18:49:09 CET, allow_truncation=false. OFF to ON to OFF edges only. No inference across unavailable gaps.

- 13 Dec 21:48:53–14 Dec 04:32:38: unavailable; additional short gap 04:35:56–04:36:07. User confirmed a reset occurred. Root cause not established.
- 14 Dec 05:20:07.183418–05:24:18.530299: 251.347 s.
- 14 Dec 06:24:06.622679–06:28:53.009189: 286.387 s.
- Total 537.733 s; starts separated by 63 min 59.439 s.
- R141/R241 freshness ON throughout both event windows; active_error and archerror both 0.
- The previous one-shot notification concerned the first event and was reported delivered/disabled in the conversation. Do not assume it monitors a later event.

### Observed thermal/refrigerant behavior

| Metric | First | Second |
|---|---:|---:|
| TDEF near start / end | -9.1 / 39.2 °C | -8.4 / 41.7 °C |
| TWO minimum (30 s history helper) | 20.3 °C | 21.9 °C |
| Compressor maximum during cycle | 80 Hz | 80 Hz |
| EEV predominant opening during cycle | 214 | 214 |
| Fan predominantly during cycle | 0 rpm | 0 rpm |
| Pre-event mean heating power | 5.303 kW | 5.104 kW |
| Mean heating power 10–15 min after | 6.699 kW | 6.434 kW |
| Pre-event mean evaporation saturation temp | -11.174 °C | -10.891 °C |
| Recovery mean evaporation saturation temp | -4.333 °C | -4.422 °C |
| Estimated CO heat extracted in rounded event window | 0.364 kWh | 0.431 kWh |
| Estimated electrical input in rounded event window | 0.071 kWh | 0.080 kWh |

Time-weighted summaries from untruncated Recorder segments using short query windows (5 min pre, rounded defrost, 5 min post, 10–15 min recovery). Some native water/ambient entities were omitted by Recorder; use sensor.haier_history_tao/twi/two for those observations. Heat estimates depend on HA's derived power sensors and reported flow 1.15 m³/h, not independent calorimetry. No claim of measured refrigerant charge or proof of the OEM defrost algorithm.

### Adaptive follow-up candidates (not implemented)

1. TAO contamination: approximately -0.4/-0.7 °C before defrost; peaks +7.6/+7.8 °C in the defrost/recovery windows. Likely local heat influence, not ambient weather change. Compare against independent outdoor temperature and evaluate recovery lag before selecting any hold/filter logic.
2. Diagnostic timer discrepancy: HaierPi reports 210.207 + 240.286 = 450.493 s versus 537.733 s in Recorder (87.240 s low, 16.2%). Likely 30 s sampling/accounting and missing partial intervals; verify source implementation rather than assume. Use Recorder edge timing for this investigation.
3. Both cycles materially improved evaporation temperature and heating output. No observed active error. Do not alter native defrost thresholds based on only two cycles.

## Capture failure and likely load contributors

Old watcher: tools/haierpi-maintenance-v1.py, source ref 1c040a44b86dbcf860411d575d2c7db2bbc19610. Persistent data at /var/lib/haierpi-maintenance-v1/capture.jsonl and status.json. Old last sample 2026-12-13 21:50:00.698 CET; PID 20361; 4531 rows, 5 errors, no defrost edge. Stale status said running. User also checked /tmp/haier-defrost-watch.*/capture.jsonl and found no file (separate temporary capture). No evidence that raw register samples for the two confirmed HA cycles survived.

Old sampling: HTTP GET of 45 registers every 2 s and atomic status fsync after each iteration, theoretically 43,200 status syncs/day. Possible host/I/O load contributor, especially alongside other jobs; causation of the reset is unproven. Panel endpoint internal behavior and host CPU/I/O/OOM/reset logs were not established in this investigation. No direct RS485 action was invoked by the watcher code.

## New low-impact watcher — deployed and checked

Source: tools/haierpi-defrost-watch-safe.py at commit 3eab7fab7785e988edf254be25b1cf16edb593a4.
Local path /opt/haierpi-defrost-watch-safe.py.
User launched locally via nohup; shell job PID reported 4695; actual Python watcher PID 4700 from status.
Started 2026-12-14 06:59:26.644 CET.
Read-only verification via HA shell_command.haierpi_maintenance_watch_status / shell_command.haierpi_maintenance_watch_result:
- Latest checked raw sample 07:00:47.596 CET; rows_read=5, status samples=4 (status flush lag), errors=0, edges=0, latest defrost=false and gap=false.
- Same 45 registers: 101–106, 141–156, 201, 241–262. Known defrost flag R141 & 0x2000 (8192).
- Exclusive shared lock; old watcher cannot hold that lock at the same time. Previous nonempty capture/status are moved to a previous-* archive in the persistent directory by the new script. Archive path contents have not been independently listed.
- Interval 20 s (90% fewer nominal HTTP polls); status fsync nominally every 60 s plus significant events. On errors, back off 60 s, stop after 3 consecutive failures. Maximum 24 h, 32 MiB cap; finish about 120 s after first confirmed complete cycle. Gap handling resets incomplete edge evidence.
- A 4–5 min cycle should yield ~12–15 nominal samples, suitable for sustained bits, not for short transients. Status counters can lag the actual JSONL rows.
- Persistent capture survives normal reboot on disk, but nohup alone does NOT automatically restart the watcher after a reboot. There is no systemd installation or restart policy in this version. Running status alone does not establish process liveness.
- New watcher uses the existing maintenance v1 helpers locally; no SSH command expansion, no controller/Adaptive changes. Do not invoke old watch-start to replace it.

If local restart of capture is needed and the old/new lock is free, the user-approved installation procedure was:
```bash
REF=3eab7fab7785e988edf254be25b1cf16edb593a4
F=/opt/haierpi-defrost-watch-safe.py
curl -fsSL "https://raw.githubusercontent.com/petec999/hpi/$REF/tools/haierpi-defrost-watch-safe.py" -o "$F" &&
nohup python3 -I "$F" >/var/log/haierpi-defrost-watch-safe.log 2>&1 &
```
For a future installation verify source/hash first. Avoid starting another capture before retrieving the completed one.

## Next investigation

- Check watch-result for new samples and OFF→ON→OFF edges; compare timestamp freshness and gaps to Recorder. Retrieve result before starting another run. watch-result returns bounded pre/post edge windows, not the entire file.
- Compare all 45 raw values and XOR bit masks before/during/after. Prioritize stable status-bit changes, distinguish R141 bit 13 (already known) from new candidate flags; verify candidates over independent naturally occurring cycles. No register writes.
- Compare HA and raw timings, TDEF, pressures, fan, EEV, thermal and electrical power, TAO bias. Mark unavailable/reboot segments as missing evidence.
- If fresh samples stop, investigate panel availability and host resource/reboot logs locally. Do not treat stale running status as healthy or repeatedly restart the monitor.
- Consider a separately approved persistent service with bounded writes/backoff if required. Do not change production Adaptive or defrost settings without separate review.
