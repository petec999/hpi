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

## 07:43 CET — first successful native capture

HA Recorder, untruncated: OFF→ON 07:36:46.052611; ON→OFF 07:41:31.399825; duration 285.347214 s. Previous HA onset 06:24:06.622679; onset-to-onset 72 min 39.430 s. Watch first ON 07:36:49.615778 (3.563 s after HA); first OFF 07:41:49.770116 (18.370 s after HA); both edges gap=false. Sampling interval 20 s; do not infer sub-sample ordering. Latest checked 07:43:29.691, 133 JSONL rows, 0 errors, 2 captured edges, status still running; completion not yet confirmed. No new control actions.

| Register | Six pre-edge samples | First ON sample | Later ON | Last sampled OFF |
|---|---|---|---|---|
| R141 | 0x0400 | 0x2400 | 0x2400 | 0x0400 |
| R241 | 0x0600 | 0x0E00 | 0x0E00 | 0x0600 |
| R245 | 0x0000 | 0x0001 | 0x0001 | 0x0000 |
| R150 | 0x0200 | 0x0200 | 0x0300 | 0x0300 |
| R151 | 0x0208 | 0x0208 | 0x0308 | 0x0308 |
| R156 | 0xC60C | 0xC61C | 0xC61C/0xCE1C | 0xC60C |
| R146 | 0xD411 | 0xD411 | 0xD411/0xD401 | 0xD411 |
| R246 | 0x5277 | 0xD677 | 0xD677 | 0x7877 |

- R241 bit 11 (0x0800) and R245 bit 0 (0x0001) track known R141 bit 13 across the captured edge windows. Not proven independent or predictive.
- R150/R151 bit 8 (0x0100): first observed ON at 07:37:09.387; still ON at 07:43:29.691 (118.291 s after HA end). Candidate recovery/other equipment status, not a confirmed semantic mapping. Need a later passive snapshot and additional cycles, compare with known status mapping.
- R156 bit 4 (0x0010) follows both sampled edges; bit 11 (0x0800) first observed set 07:38:29.451, remained set at 07:40:29.580, cleared by 07:40:49.589 before defrost end. Candidate mid-cycle state; semantics unknown.
- R146 bit 4 was set before and early in defrost, clear in late window from 07:39:49.485, set again in first OFF sample; exact falling edge is not established by returned windows.
- R246 high byte 82→214→120, low byte 119 unchanged; consistent with earlier EEV telemetry, not a new binary defrost flag. R244 high byte tracks compressor frequency sequence (65/63→39→30→50→80→67→30); compare low byte with fan telemetry. R101–106 unchanged in observed windows.
- No new advance defrost bit established. Pre-edge compressor reduction is a candidate pattern but is nonspecific and not sufficient to predict defrost.
- Result API exposes only six samples before and up to seven after each edge; raw file contains intervening rows. Preserve capture before relaunching (new run archives old data). No changes to Adaptive until replicated and verified.

## Protocol cross-check — hOn split / PyHaier / YR-E27 ATW service manual

Sources inspected:
- https://api-docs-beta.esphome.io/hon__packet_8h_source (HaierPacketBigData, status fields and sensor units)
- https://esphome.io/components/binary_sensor/haier/
- https://github.com/ktostam/PyHaier/tree/master/PyHaier (source functions GetDefrost, GetCompInfo, GetFanRpm, GetEEVLevel, GetPump, GetHeater, Get3way, GetAntifreeze, GetError, GetLastError, GetPdPs inspected directly)
- https://www.manualslib.com/manual/1591109/Haier-Au082fycra-Hw.html?page=68 (A-series service functions)
- https://www.manualslib.com/manual/1591109/Haier-Au082fycra-Hw.html?page=69 (A/B-series, B42 outdoor defrost)
- https://www.manualslib.com/manual/1591109/Haier-Au082fycra-Hw.html?page=70 (B48/B49 target/actual compressor frequency, B4A/B4B fan 1/2, B4C expansion valve)
- https://manuzoid.com/manuals/1d1Jv-Haier%20AU082FYCRA%28HW%29%20User%20manual (4WV energized during heating, deenergized during cooling/defrost).

hOn uses separate 2-bit status fields for outdoor fan, defrost, compressor, indoor fan, four-way valve, electric heater. It is not the same wire format/register map as YR-E27. Use functional analogy, not copied bit positions.

Exact PyHaier register mappings (zero-based bit indexes, register groups begin 141/241):
- R141 & 0x2000 defrost (GetDefrost; already known); R141 & 0x0400 CH 3-way water valve, & 0x0200 DHW, & 0x0800 antifreeze; R141 low byte current error.
- R144 & 0x0200 circulation pump, & 0x0100 electric heater. Distinct from R150/R151 bit 8.
- R241 low byte last error; R241 bit 11 strongly supported as outdoor defrost counterpart by B42 service function plus sampled matching edges. Exact mask not stated by service manual; still an empirical mapping.
- R243 low byte actual compressor frequency; R244 high byte TARGET frequency (corrects earlier generic "tracks frequency"); R244 low byte fan1 speed x5 rpm; R245 high byte fan2 speed x5 rpm.
- R246 high byte EEV level, low byte target Pd x0.2 per upstream GetPdPs. Thus R246 change is not a novel flag.
- R245 low-byte bit 0 tracks defrost; this byte is not decoded by GetFanRpm. Possible outdoor status/valve flag but not established. R156 bits 4/11 and R150/R151 bit 8 remain unknown; high-byte 2→3 might also be an enumeration rather than a standalone flag.
- R150/R151 remained 0x0300/0x0308 at an additional passive read at 07:45:47.920 CET (256.520 s after HA defrost end). HA reports fan1 95 rpm, compressor 36 Hz, EEV 120, pump ON, heater OFF, water 3-way CH, defrost OFF. Thus no basis to label R150/R151 as circulation pump or electric heater status or confirmed recovery flag. Test whether they clear during stabilized heating and compare against naturally occurring standby/start/cooling (if naturally available).
- R245 bit0 and R156 bit4 correlate with defrost edges and might relate to a valve or internal mode, but four-way valve deenergizes in defrost per service manual; active-high bits would therefore be inverted if representing 4WV coil energization. Do not assign semantics without independent evidence.
- R241 bit11 is a promising redundant outdoor defrost indication, not a precursor.
- Full capture completion confirmed: state complete, 134 rows, zero errors, first ON 07:36:49.615778, first OFF 07:41:49.770116, last 07:43:49.698181, 7 samples after each edge. No restart or rearm performed. Result endpoint bounded; full capture remains on HaierPi.

## Cross-family investigation — Super Aqua Split, HE R32 II, and MRV

Sources reviewed 2026-12-14:
- Haier ATW Split service manual SYJS-2022.A (AW042/062SSCHA, AW082/102SNCHA, HU062/102WAMNA): https://www.manualslib.com/manual/3907191/Haier-Aw082sncha.html?page=117 ; pages 109–112 describe alternative communication protocols and valve controls, pages 117–119 defrost and pressure protection.
- Official Haier Italy HE R32 II Modbus register table, 2025-05-26: https://www.haiercondizionatori.it/media/12146/d-1/t-file/ATW_MODBUS_REGISTER_II_GEN_20250526.pdf . Covers Split/AiO/Monobloc II; confirmed pages 6–7. External Modbus 9600 8N1 with 4xxxx one-based addresses is distinct from YR-E27 native packed register map. E.g. 40139=defrost, 40141=ambient, 40151/152=return/supply, 40157/158=pressures, 40159=compressor frequency, 40160=fan. Never infer identity of native decimal R141 and external 40141 or issue exploratory writes.
- Haier ATW 2021.B monoblock service manual: https://www.haier-ac.pl/wp-content/uploads/materialy/instrukcje/pompy_ciepla/2023_haier_instrukcja_serwisowa_pompa_ciepla_super_aqua_co_cwu.pdf , printed pp120–123 A/B service codes. A57/A58 and B5D/B5E cumulative/continuous runtime; A50 target superheat/subcooling, A51 PMV, B59 Toil. A44 and B42 distinct defrost indications. Service code != Modbus register address.
- Electroda original author lopr_pol post #33 2025-10-08: https://www.elektroda.pl/rtvforum/topic3994059-30.html ; describes 150H/151H as duplicated compressor hours since start. Exact byte interpretation inferred from data. Attachments require login; Bartsz/HaierHeatPumpsControllers dev repository could not be retrieved. No claim to have decoded those unavailable files.
- PyHaier source functions directly inspected: https://github.com/ktostam/PyHaier/tree/master/PyHaier . Also compared repository descriptions https://github.com/d4p/ha_haier and https://github.com/ktostam/HaierPi ; both use the earlier protocol family, not independent evidence for new masks.
- hOn split functional analogy: https://esphome.io/components/climate/haier/ ; MRV-5 defrost flowchart https://content.wasco.nl/wp-content/uploads/2022/03/Haier-MRV-5-Service-Manual.pdf#page=185 (different product family, not a basis for exact native register mapping).

### Corrections to early hypotheses

- R150/R151 high bytes changed 2→3 at 07:37:09 (previous sample 07:36:49). HA diagnostics registered one compressor start at 04:40:57 and 11,412.985 s runtime at 07:51:09 (~3.17 h). The nearly 3 h time since start plus original independent report supports a duplicated hour counter, not a post-defrost flag. Replicate around the next natural hour rollover and natural stop/start; do not force a cycle. Do not equate exact A57/A58/B5D/B5E without display correlation.
- R146 bit4 is part of the upper nibble of packed TWO, not a status: 25.5°C at 07:39:49 yields upper nibble 0, 27.9°C at 07:41:49 yields 1. Threshold 25.6°C in raw encoding explains the transition exactly.
- R144 bit8 (known GetHeater) and R156 bit11 (0x0800) agree in all 26 exposed samples. HA heater state ON 07:38:08.613775–07:40:37.135354 (148.522 s); raw snapshots first show both bits set 07:38:29 and both cleared 07:40:49. This strongly favors a heater-related duplicate status over independent defrost phase. HA heater also ON during second defrost 06:25:10.493367–06:27:58.395547 (167.902 s), OFF throughout first. A reported heater state is not independent proof of electrical energization; compare actual meter power. R144 bit9 pump ON and R141 CH position throughout third cycle.
- R156 bit4 and R245 bit0 follow defrost edges in captured samples; R241 bit11 remains strongest outdoor defrost B42 candidate. 4WV inverse energization, operating mode, or duplicate defrost/relay outputs remain possible; cannot distinguish with a heating-only defrost. Split manual SV1 pressure-protection thresholds do not match the sampled third-defrost Pd/Ps extrema (at most Pd 28.6 bar and at least Ps 4.4 bar in exposed ON samples), but do not extrapolate Split-specific limits to monoblock or rule out brief transient / startup logic.
- R246 is EEV data, not flags. R243 low byte actual compressor frequency and R244 high byte target can differ transiently (07:36:29 actual 30 Hz vs target 39; 07:37:29 actual 80 vs target 50). Separate freshness/asynchronous source blocks matter.
- No new predictive bit established. Third defrost actual 07:36:46.052611–07:41:31.399825. At 07:36:29 the compressor was already at 30 Hz, known defrost bit still OFF. This pattern occurs in the pre-edges of all three HA cycles but can occur for other reasons.
- Split 2022 page 117 combines several runtime, temperature, and output-based branches. Test only the B temperature relation Tdef <= (5*Tao-72)/7 in the 5 min preceding each confirmed HA onset; Recorder untruncated TDEF plus 30-second TAO helper, full 300 s covered each: min TDEF -10.0, -9.3, -9.3°C; TAO ranges [-0.4,0.2], [-0.7,-0.5], [-0.7,-0.4]°C; 0 s satisfying that threshold in each. Therefore this branch alone fails to explain monoblock events; no direct port into Adaptive. Other criteria and different firmware remain possible. Compare 50 min accumulated cold-coil runtime and normalized water delta over larger independent datasets, not simply wall time.

### All 45 captured addresses — source cross-check and observed values

Coverage: 6 pre-edge samples, 13 ON samples from two bounded edge windows, 7 OFF recovery samples (26 total exposed of 134 stored). 24 addresses changed, 21 remained unchanged across these exposed windows. Values hexadecimal; long sequences summarized by first/last unique value, not numerical min/max. Stable here does not mean permanently fixed. Public decoders are a source of mapping, not proof of every field on current firmware. No full local JSONL export available through bounded result endpoint.

| Decimal native R | Pre | ON | Recovery | Cross-check |
|---|---|---|---|---|
| 101 | DD05 | DD05 | DD05 | GetState: low-byte ON/HEAT/COOL/TANK masks; other bits not assigned |
| 102 | 3E1E | 3E1E | 3E1E | GetCHTemp high byte /2; GetTempCompensation low byte (x−30)/2 |
| 103 | 0000 | 0000 | 0000 | Control group; unchanged, no new mapping |
| 104 | DD01 | DD01 | DD01 | Control group; unchanged, no new mapping |
| 105 | DD64 | DD64 | DD64 | Control group; unchanged, no new mapping |
| 106 | 641E | 641E | 641E | GetDHWTemp high byte /2; GetDHWCompensation low byte (x−30)/2 |
| 141 | 0400 | 2400 | 0400 | GetDefrost bit13; CH bit10/DHW bit9, antifreeze bit11; low byte active error |
| 142 | 0000 | 0000 | 0000 | Constant zero, no new mapping |
| 143 | 0050 | 0050 | 0050 | Constant 0x0050, no new mapping |
| 144 | 1A3E | 1A3E, 1B3E | 1A3E | GetPump bit9, GetHeater bit8; heater toggles confirmed |
| 145 | E000 | E000 | E000 | Constant; A50/A51 not established |
| 146 | D411 | D411, D401 | D411 | Low nibbles of TWI/TWO 12-bit values; bit4 is temperature data, not status |
| 147 | 2B52 … 2B4E (6 distinct) | 2B48 … 31E3 (12 distinct) | 3017 … 273A (7 distinct) | GetTwiTwo: high/low bytes of water temperatures |
| 148 | 1153 … 114E (5 distinct) | 1145 … 10C1 (13 distinct) | 1108 … 1130 (7 distinct) | GetThiTho: packed high nibbles and low byte of THI |
| 149 | B300, B000, AE00, B100 | A600 … 2300 (11 distinct) | 7D00 … EE00 (7 distinct) | GetThiTho: high byte of THO; low byte unknown |
| 150 | 0200 | 0200, 0300 | 0300 | High-byte continuous run hour counter candidate, external report + timing |
| 151 | 0208 | 0208, 0308 | 0308 | High-byte duplicate run hour candidate; low byte 8 not assigned |
| 152 | 0600 | 0600 | 0600 | Constant; no new mapping |
| 153 | 0000 | 0000 | 0000 | Constant; no new mapping |
| 154 | 01DC | 01DC, 01DA | 01DA | GetDHWCurTemp /10 |
| 155 | 0006 | 0006 | 0006 | Constant; no new mapping |
| 156 | C60C | C61C, CE1C | C60C | Bit4 tracks defrost; bit11 exactly matches R144 bit8 in all exposed samples |
| 201 | 0002 | 0002 | 0002 | GetMode: 2 turbo, unchanged |
| 241 | 0600 | 0E00 | 0600 | Low byte outdoor error; bit11 outdoor defrost candidate B42 |
| 242 | 2900 | 2900 | 2900 | Constant; no exact mapping |
| 243 | 0041, 003F, 001E | 001E, 0050 | 001E | GetCompInfo low byte actual Hz; high byte unassigned |
| 244 | 411E … 271D (5 distinct) | 1E0A … 4300 (5 distinct) | 1E13 | Target Hz high byte; fan1 low byte ×5 rpm as upstream decoder |
| 245 | 0000 | 0001 | 0000 | Fan2 high byte ×5 rpm; low bit0 defrost-linked, semantics open |
| 246 | 5277 | D677 | 7877 | EEV high byte; target Pd low byte ×0.2 per upstream |
| 247 | 6B11, 6A11, 6711 | 2901 … 8F11 (11 distinct) | 6411 … 5F11 (5 distinct) | Actual Pd high byte ×0.2; low nibbles of saturation Pd temperatures |
| 248 | 9067, 9068, 9064, 9057 | 902A … 90DC (12 distinct) | 904E … 903C (5 distinct) | GetTSatPd target/actual low bytes |
| 249 | 2B17, 2B18 | 2B29 … 2B53 (11 distinct) | 2B29, 2B23, 2B22 | Target/actual Ps high/low bytes ×0.2 |
| 250 | F038 | 0038, F038, 1038 | 0038, F038 | GetTSatPs high nibbles and target low byte |
| 251 | 94F2 … 9AF2 (5 distinct) | 24F2 … 0812 (12 distinct) | 2412 … F502 (5 distinct) | GetTSatPs actual low byte (high byte); GetTdTs shared nibbles (low byte) |
| 252 | 1AA2 … 16A1 (5 distinct) | 15AB … 9121 (13 distinct) | 7F52 … 3D05 (7 distinct) | GetTdTs high/low bytes |
| 253 | FFFC, FFFA | FFF9 … 1037 (11 distinct) | 0041 … 0029 (7 distinct) | GetTao low12; high nibble of TDEF |
| 254 | A90E, A70E, A50E, A60E | AD0E … 9D0E (12 distinct) | FD0E … 040E (7 distinct) | TDEF high byte; low byte unassigned |
| 255 | D4FA | D4FA | D4FA | Module temperature low byte /10 per GetCompInfo; upper byte unassigned |
| 256 | 164C, 164B, 164A, 144D | 024F … 184A (10 distinct) | 144C, 144D, 144E | GetCompInfo compressor current high byte ×0.2 A; voltage low byte ×4 V |
| 257 | 0000 | 0000 | 0000 | Zero; runtime candidate not validated |
| 258 | 0000 | 0000 | 0000 | Zero; runtime candidate not validated |
| 259 | 0806 | 0806 | 0806 | GetFirmware high byte /10; low byte unassigned |
| 260 | 756E | 756E | 756E | GetArchError upstream history fields, compare local implementation |
| 261 | 6FFF | 6FFF | 6FFF | GetArchError high byte; low byte unassigned |
| 262 | 0F00 | 0F00 | 0F00 | Constant 0x0f00; no new mapping |

Additional decoder gaps worth investigating: service A50 target regulating-valve SH/SC, A51 indoor PMV (not B4C outdoor EEV), B59 oil temperature and B5D/B5E runtime; not yet confirmed on wire. Toil candidate packed adjacent R254 low / R255 high is constant in capture and might be an unused sensor/sentinel; no mapping assigned. Upstream PyHaier subtracts 4095 from negative 12-bit encodings (rather than 4096 for conventional two's complement); validate against real panel readings and zero crossing before changing sign decoding. Upstream archive-error fields contain nonzero raw bytes in R260/R261 while local active error remains zero; review local decoder/status separately, never misreport historical bytes as live faults.

Next step: add passive snapshot at natural stabilized heating and hour rollover, retain full capture, collect at least one further independent natural defrost with an extended low-impact recovery window if approved. No forced cooling, defrost, register changes, HA changes or restart.
