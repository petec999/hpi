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

## Deeper external comparison — valve semantics, heater evidence, packed temperatures

Additional sources (Chinese original patents, Russian-language service sources, open code):
- Manufacturer ATW SYJS-2021.B manual: https://www.haier-ac.pl/wp-content/uploads/materialy/instrukcje/pompy_ciepla/2023_haier_instrukcja_serwisowa_pompa_ciepla_super_aqua_co_cwu.pdf ; inspected PDF pages (zero-based) 17,19,76,121–123,134. AU082 piping schematic shows SV1 connecting high/low sides via restrictions and SV2 refrigerant spray/bypass path; 4WV coil powered in heating, not in cooling/defrost. Board diagnostics selector 0/B/0 displays LD2=4WV, LD3=SV1, LD4=SV2 separately; 0/E/0 separately exposes crankcase/base heater outputs. ATW-A01 CN16 is a dry-contact defrost status, distinct from physical 4WV. Do not equate any bit with this contact without independent verification.
- Chinese Haier utility model CN209279435U: https://patents.google.com/patent/CN209279435U/zh (2018 application). Reverse-cycle defrost with wide-open EEV, increased compressor frequency, parallel capillary/control-valve or check-valve path. Supports interpretation of EEV/frequency pattern; not proof of implementation on this hardware. In actual AU082 diagram SV1/SV2 have different plumbing, so do not equate them to patent valve by name.
- Chinese Haier patent CN114459167B: https://patents.google.com/patent/CN114459167B/zh ; explicitly distinguishes cooling vs defrost using previous and current 4WV state. Explains why an outdoor bit tracking defrost in heating-only data could represent reversing mode rather than dedicated defrost. Different patented circuit with compressor cooling bypass does not prove presence on our unit.
- Cross-manufacturer comparison: Gree CN104633836B https://patents.google.com/patent/CN104633836B/zh (20–40 Hz before reversal, 70–95 Hz during defrost), AUX CN105020950B https://patents.google.com/patent/CN105020950B/zh (example 30/80 Hz), Hisense CN110486891B https://patents.google.com/patent/CN110486891B/zh (frequency reduction and pressure-difference-controlled 4WV switching). These are not Haier firmware.
- Haier CN112944514B https://patents.google.com/patent/CN112944514B/en ; combines subcooling and superheat regulation. Haier CN113639485B https://patents.google.com/patent/CN113639485B/zh concerns discharge superheat/refrigerant inventory control, a different variable from suction superheat. Do not conclude our firmware uses these algorithms. A50 explicitly refers to target SH/SC of the indoor regulating valve, not a generic fixed target for outdoor EEV. Haier AHU kit manual https://azzari.requested-info.com/brands/HAI/documents/installSheets/mgmaxknllo2b5exatitu.pdf#page=26 describes mode-dependent indoor target SH/SC concept (not our A2W mapping).
- CoolAutomation MRV-S2/MRV3 gateway: https://manuals.plus/m/8b059fa4847e95d4ec46652434dda489b96cca2260ff6795ab9a43433c91b641 ; separate defrost, 4WV, SV, oil return, compressor time and operating-state fields. Gateway map NOT native YR-E27.
- Russian С.О.К. sources: https://www.c-o-k.ru/library/instructions/haier/teplovye-nasosy/36264/132427.pdf#page=30 (AU082/112/162 controller configuration and hydraulic backup-heater control), https://www.c-o-k.ru/library/kody-oshibok/haier/teplovye-nasosy (newer AW series, distinct reversing-valve fault 35, oil temperature sensor fault 24 and protection 27/36; not exact register mapping). Full Russian PDF could not be opened; indexed excerpts only. Searches of FORUMHOUSE, 4PDA, Gitee, Russian and Chinese terms found no verified native masks for R245/R156.
- hOn: https://api-docs.esphome.io/hon__packet_8h_source and https://github.com/paveldn/HaierProtocol ; separate two-bit actuator states with 0 off, 1 on, 2 unavailable. https://github.com/enapt/haismart-local/blob/main/PROTOCOL.md inspected directly: confirms six two-bit fields in different local protocol, distinguishes unavailable from on. R156 bits10–11 in our observations would change 1→3 if treated as a hOn pair, so direct transplantation of such encoding is not justified.
- https://github.com/moukas/Haier-ATW/blob/master/custom_components/haier_atw_ew11/points.json inspected directly: external 4xxxx register map for newer ATW, separate outdoor defrost and tank heater. Not same address scheme. Chinese mainland cloud project https://github.com/banto6/haier and https://github.com/haier-ha/ha_haier_home are attribute/cloud integrations, not native RS485 decoders. Bartsz project still inaccessible.

### Competing explanations and current evidence

All 26 exposed raw edge samples (6 pre / 13 ON / 7 recovery):
- R156 bit4 (0x0010), R241 bit11 (0x0800), R245 bit0 (0x0001) each agree with known R141 bit13 in 26/26 samples. No disagreement in the observed heating→defrost→heating transition; no evidence distinguishing those three semantics. R241 bit11 remains preferred B42 candidate from A/B block structure. R156 bit4 may be hydraulic-board/ATW defrost output mirror (CN16 analogy) but not established. R245 bit0 may be reverse/cooling-mode indication, inverse 4WV energization, or redundant defrost. A simple SV1 start/stop pulse hypothesis is less consistent with persistence throughout the sampled 285 s event. SV2 high-discharge protection less consistent with activation already at initial low Td. Neither can be conclusively ruled out without state-specific tests. No proof of coil movement from telemetry.
- R144 bit8 and R156 bit11 agree 26/26. Both set in 4 exposed samples during middle defrost and clear otherwise. HA heater reported ON 07:38:08.614–07:40:37.135. This establishes duplicated state correlation, not physical electric heater operation.
- Electrical cross-check (untruncated Recorder, weighted means): 07:37:40–07:38:08, heater reported OFF, 80 Hz, LIW-01 1.497 kW, DTS 0.844 kW, Zamel 0.763 kW. 07:38:09–07:40:37, heater reported ON, 80 Hz, LIW-01 1.209 kW, DTS 0.934 kW, Zamel 0.913 kW. 07:40:38–07:41:30, heater OFF, changing compressor 30–80 Hz, LIW-01 0.999 kW, DTS 1.866 kW, Zamel 1.864 kW. No clear separate kW-scale load step proving resistance heater energization. Meters disagree in transient windows; check circuit coverage, freshness, averaging. Reported bit might be command/request, output without connected load, or other status. Do not convert flag duration into heater kWh. At 07:38:09–07:40:37, Pd 7.6–18.6 bar and Td 44.3–52.0°C.
- Third event physical pattern: 07:36:29 actual 30 Hz, target 39 Hz, defrost OFF, Pd 20.6/Ps 4.8 bar, EEV 82. First ON sample 07:36:49 actual/target 30 Hz, EEV 214, Pd=Ps=8.2 bar, fan1 50 rpm. 07:37:09 fan1 0; 07:37:29 actual 80 Hz and target 50 (asynchronous or differing telemetry); 07:37:49 both 80. Near end 07:41:29 both 30 Hz, TDEF ~41°C. 07:41:49 first OFF, EEV 120, fan1 95 rpm. Consistent with reversal/equalization sequence and patents across brands, not proof of exact valve switching time. 20 s capture cannot resolve fast SV1 pulses or infer sub-sample ordering.
- New structural hypothesis B59: manual B57 TAO / B58 TDEF / B59 Toil / B5A module temp / B5B current / B5C voltage follow the known packed byte sequence. R254 low byte 0x0E and R255 high byte 0xD4 are constant in all 26 rows. Candidate raw12 = ((R254 & 0xF)<<8)|(R255>>8) = 0xED4; standard signed 12-bit decode = -30.0°C (legacy PyHaier convention -29.9°C). R255 low=0xFA, known module temperature 25°C. This is a plausible Toil field by layout, but constant -30 is more likely sentinel/unused than validated live oil temperature. No sensor entity or alarm should be created from it until B59 display independently verified. AU082 schematic does not identify a separate Toil probe. R257/258 both zero are structural B5D/B5E candidates preceding firmware R259; no reliable runtime data there yet.
- A50/A51/A52 search window: unassigned R144 low (0x3E), R145 bytes (0xE0/0x00), R146 high (0xD4) immediately precede the known packed TWI/TWO. All constant across exposed 26 rows and additional 08:01:35 passive snapshot, including EEV 82→214→120→85. Cannot choose A50 scaling or A51 mapping just from plausible values. Compare actual displayed A50/A51/A52 with simultaneously captured bytes in natural operating regimes. Do not confuse indoor PMV with outdoor R246 B4C.
- Snapshot 08:01:35 CET: R150/R151 still 0x0300/0x0308; HA compressor runtime 12013.68 s (3.337 h), one start, compressor 49 Hz, EEV85, pump ON, heater OFF. Supports hour counter hypothesis, not proof; check next rollover without resetting the compressor.

Next high-value tests: independent physical service display observation by qualified technician only, or passive comparison of native frames during naturally occurring defrost, ordinary stop/start, DHW, and seasonally available cooling. No forced cooling in winter, no contact bridging, no new RS485 master, no writes. Before another capture, archive full existing JSONL locally; result API gives bounded edge windows only. No HA or HaierPi operational changes performed during this research.

## Further native-byte-layout investigation — EEV high byte, A51/Tz, runtime words

New evidence from the same completed 134-row passive capture (26 exposed edge-window rows: 6 pre, 13 ON, 7 recovery). No monitor rearm, new bus master, writes, or service changes. Additional read-only snapshot 08:11:29.466 CET: R144=1A3E R145=E000 R146=D411 R149=C400 R150=0300 R151=0308 R152=0600 R153=0000 R245=0000 R246=5377 R254=E30E R255=D4FA R257=0000 R258=0000 R259=0806. No new capture started. Unified Native Evidence export was checked; it contains time/provenance/preset/target metadata, not arbitrary raw register history.

### Important correction: B4C outdoor EEV likely spans two bytes

The earlier R245 bit0 4WV/defrost-status hypothesis is now strongly disfavored. The low byte of R245 immediately precedes the high byte of R246 (known EEV low byte). Treat them as a big-endian unsigned word:

```python
eev_candidate = ((r[245] & 0xFF) << 8) | (r[246] >> 8)
```

| Observed phase | Exposed rows | R245 low | R246 high | Legacy PyHaier | Candidate full word |
|---|---:|---|---|---:|---:|
| Heating before | 6 | 00 | 52 | 82 | 82 |
| Defrost | 13 | 01 | D6 | 214 | 470 |
| Heating recovery | 7 | 00 | 78 | 120 | 120 |

Exact agreement across all 26 exposed rows with this pattern. The old PyHaier GetEEVLevel source reads only the high byte of register 246 (payload index 5). Link: https://github.com/ktostam/PyHaier/blob/master/PyHaier/GetEEVLevel.py . A 16-bit field explains why apparent bit0 in R245 changes at each edge; no need to posit an independent status flag. R245 high remains the known fan2 field. R246 low remains target Pd.

Strong independent corroboration: Haier MRV SII service manual SYJS-08-2017 REV.A, printed p42, section 4.2 explicitly specifies outdoor PMV opening 470 pulses during defrost (PDF page index 43 inspected visually): https://shop.inosens.ch/data/dokumente/00000176/MRV%20S%204_6%20HP.pdf#page=44 . Haier FlexFit service manual page 12 specifies 480-pulse physical range and 470-pulse maximum operating opening: https://www.haierappliances.com/content/downloads/ductless/FlexFit-Multi-Series/Haier_GE_Multi_Service_Manual_4.11.22.pdf#page=12 . Haier ATW SYJS-2021.B p74–75 exposes LEVa1/LEVa2 in pulses; B4C is outdoor EEV opening. Haier MRV oil-return documentation also describes 470 pulses; it is not uniquely a defrost value. Different product family manuals do not by themselves prove our exact field encoding, but the exact 470 result and byte adjacency are substantial converging evidence.

Priority validation: compare native service B4C/LEVa1 reported numeric value against a synchronized raw snapshot in natural defrost or naturally occurring opening above 255. Capture actual raw word and legacy/alternate decoders side by side. Do not write to EEV. Retain R245 low byte as part of B4C candidate, not an asserted 4WV entity. No production decoder changed.

### A51/A52 packed-field hypothesis and unused-sensor sentinels

The manufacturer service codes order A50 target indoor valve SH/SC, A51 indoor PMV opening, A52 freeze sensor Tz, A53/A54 Twi/Two, A55/A56 Thi/Tho. Reference: https://www.haier-ac.pl/wp-content/uploads/materialy/instrukcje/pompy_ciepla/2023_haier_instrukcja_serwisowa_pompa_ciepla_super_aqua_co_cwu.pdf#page=123 (printed p121, inspected screenshot). In the known A53/A54 layout, a shared byte packs the high nibbles of two 12-bit quantities, followed by their low bytes. Apply same construction to immediately preceding bytes R145 high / R145 low / R146 high: E0 00 D4.

```python
shared = r[145] >> 8
a51_candidate = ((shared & 0xF) << 8) | (r[145] & 0xFF)
a52_raw_candidate = ((shared >> 4) << 8) | (r[146] >> 8)
a52_candidate_c = (a52_raw_candidate - 4096 if a52_raw_candidate & 0x800 else a52_raw_candidate) / 10
```

Observed in all 26 exposed rows: A51 candidate 0; A52 candidate raw ED4 = -30.0°C. Independently, the earlier B59 packed candidate yields exactly ED4 = -30.0°C. This matching raw pattern is a stronger structural clue than simply interpreting R146 high D4 as 21.2°C. The AU082FYCRA circuit diagram (printed p16) has only one refrigerant PMV; the sensor table (printed p107) lists TAO, TD, TE1, TS, THI, THO, TWI, TWO, but no dedicated Tz/Toil. That does not prove a specific sentinel definition, but suggests these fields may be placeholders for other members of the platform rather than available live sensors on this unit. Compare actual displayed A51/A52/B59, including whether the display marks unavailable. A50 remains unresolved. R144 low 0x3E is immediately before the proposed A51/A52 packing and could be A50 or another field; do not assume 6.2 K, signed offset, or a status bit without independent display and variation. No new entity created.

Signed 12-bit convention: original Elektroda reverse engineer describes conventional two's complement explicitly: https://www.elektroda.pl/rtvforum/topic3994059-30.html post #31. The HPI stable README already states that negative temperature decoding was corrected; do not reopen as a new confirmed production bug without checking installed source.

### A57/A58 runtime word alignment

A55/A56 finish at R149 high (known THO low byte). Immediately after it, a plausible sequence matching service-code order is:
- A57 candidate unsigned 16-bit word: ((R149 & 255) << 8) | (R150 >> 8)
- A58 candidate unsigned 16-bit word: ((R150 & 255) << 8) | (R151 >> 8)
- A59 candidate version raw R151 low (8)
- A5A candidate version raw R152 high (6)
- A5B–A5D candidate history bytes R152 low, R153 high, R153 low (all 0).
At 08:11 both candidates =3; runtime HA ~12614 s at nearby reading. Possible distinct cumulative/continuous counters that coincide in uninterrupted first run; original forum reverse engineer calls them duplicated compressor hours since start, so actual reset semantics still unresolved. Observe natural next rollover and naturally occurring stop/start, no forced restart. B5D/B5E structural 16-bit candidates R257/R258 remain 0. No reliable total-lifetime runtime established.

### Remaining R156, R241 and other scale checks

R241 bit11 still best outdoor defrost candidate; R156 bit4 remains correlated (ATW status/output candidate) and bit11 remains matched to R144 heater status. Do not relabel R245 bit0 as valve. Separate physical 4WV/SV1/SV2 status may not be exposed in these 45 native words even though service PCB display and other Haier gateways expose it.

Fan scaling is another audit candidate, not a confirmed bug: legacy GetFanRpm uses raw byte ×5. AU082FYCRA manufacturer specification lists motor 160–850 rpm, while some logged heating values are around 120–155 rpm. Alternative ×10/×20 would give plausible speeds but are not justified by these samples alone; board service display provides direct rpm reference. A recent query for long-term statistics of fan sensors was rejected (invalid entity option); no week-wide extrema established. Do not change scaling until independently verified.

Other new source checks: public ArturHome ESP32 AU052FYCRB project https://forum.arturhome.pl/t/pompa-ciepla-haier-au052fycrb-hw-i-esp32/17015 (Nov 2026, 9600 8E1 native bus) found, but linked ZIP could not be retrieved. Bartsz dev repo and protected Elektroda attachments remain inaccessible. Chinese/Russian searches did not yield an independent exact YR-E27 register table. Chinese-authored ducted AC protocol analysis https://github.com/zangxc/HairACController/blob/main/protocol_analysis.md is another proprietary frame family (0x9C40, 8N2); not applicable as direct mapping. The old/new ATW external Modbus maps also differ.

Current status: research only. Preserve existing capture and document hypotheses before deciding the next monitor design, per user instruction. No script, HA configuration, Adaptive, or controller changed.

## Further cross-check 08:22 CET — two fault archives, A-group header, R155

Sources: official YR-E27 Italian manual (https://www.haiercondizionatori.it/media/1357/d-1/t-file/YR-E27_ITA.pdf, visually inspected PDF pages 15–21, zero-based); Russian YR-E27 manual (https://lantavent.ru/sites/default/files/2022-07/haier_yr-e27_manual.pdf, pages 16–21 inspected); manufacturer AU082FYCRA service manual 2019, https://www.manualslib.com/manual/1591109/Haier-Au082fycra-Hw.html?page=68 and https://manualzz.com/doc/56274886/haier-au082fycra-hw---au112fycra-hw--service-manual ; original PyHaier (https://github.com/ktostam/PyHaier/blob/master/PyHaier/GetArchError.py and GetLastError.py).

### B-group archived faults, separate from active codes
08:21:29.480 CET and 08:22:17.852 passive snapshots: R259=0806, R260=756E, R261=6FFF, R262=0F00. The same values were constant in all 26 exposed capture rows. YR-E27 explicitly orders B5F program version, B60 EEPROM version, B61–B63 three outdoor historical faults. The upstream GetArchError function independently reads R260 high/low and R261 high.
- B5F candidate raw 8, B60 raw 6; version display formatting to verify.
- B61 candidate decimal 117, software inverter overcurrent protection.
- B62 candidate decimal 110, hardware IPM overcurrent.
- B63 candidate decimal 111, compressor loss of synchronism / out of control.
- All three are valid codes in this model family's service manual. Date, ordering by age and whether stored by this particular machine rather than firmware defaults are not established. Do not treat them as present faults or diagnose failing hardware on this basis.
- HA active_error=0, last_error=0, archerror=0. Need inspect installed local decoder and entity mapping before claiming defect; A-group history candidate R152 low / R153 high / R153 low = 0/0/0, so a single displayed archive value could legitimately refer to different block or lose other slots.
- B43 is explicitly CURRENT outdoor error, not a historical "last error"; upstream GetLastError reads R241 low byte, which is currently 0. Review labeling separately, not rename live HA entity yet.
- R261 low FF and R262 not assigned. Never clear or write fault history during this investigation.

### A-group header and A50 position
Italian manual calls A49 "Capacità" (English 2019 manual says power), followed by A4A heater, A4B pump, A4C microswitch, A4D flow switch, A4E two-way valve sequence, A4F low-voltage switch, A50 target indoor valve SH/SC. A46–48 count connected/on/requesting indoor controllers.
- R142=0000 and R143=0050 across 26 exposed rows and latest snapshot. Structurally, R142 high/low + R143 high are candidates for A46/47/48 (all 0); R143 low=80 candidate A49 capacity (8.0 kW if x0.1, compatible with assumed 8 kW AU082; not verified scale or model identity). This is a more plausible interpretation than treating all four bytes as unassigned flags.
- R144 high=1A when heater off, 1B when on. Known mask 0x0100 (A4A) and 0x0200 (A4B). Adjacent masks for A4C–A4F are possible, not established by order alone. In particular R144 bit11 and bit12 remain set in observed windows; do NOT label them physical flow switch or valve status without direct comparison to service display/natural flow transitions.
- R144 low 0x3E = 62 is the remaining single byte immediately preceding the structurally plausible A51/A52 pair. Strong address candidate A50 but no scale/offset proof; 6.2 K is only one possible interpretation, not a verified target. Manufacturer calls this the indoor valve target, so relevance to monobloc outdoor EEV remains uncertain. Do not compare directly with suction SH as if same variable.
- R155 changed independently of defrost: 0006 at 08:01:35 and 08:11:29, 0016 at 08:21:29 and 08:22:17. XOR 0x0010 (bit4). All latest snapshots defrost OFF; no compressor stop/start in HA diagnostics (one start since reset). Heater OFF, CH position, pump ON, heat demand ON at 08:22. R155 bit4 not an exclusive defrost bit. Unknown whether a packed status, numeric value, or other field. Add to follow-up discrimination list.
- A57/A58 candidates still both 3 at 08:22; HA cumulative observed compressor runtime 13275 s (~3.69 h), one start. Compatible with hours but no fresh rollover yet. Avoid claiming verified cumulative/continuous distinction.

### Future validation priorities (design only; no monitor changes yet)
Preserve raw bytes; independently label candidates and verified fields. Record naturally occurring events beyond defrost (including compressor stop/start, DHW transitions and ordinary demand changes), hourly counter rollover, R155 changes, current-vs-history error groups, source block freshness. Compare service display values to same-time capture rather than invent scales. No active stimulation, no direct bus access or changes in this research step. The prior 134-row capture remains complete.

## Deep follow-up 08:39 CET — FLimit hardware feedback, frequency semantics, native hour rollover

Scope: read-only native GET snapshots via existing haierpi_maintenance_registers, and untruncated HA recorder.get_history. No monitor, firmware, HA, Adaptive or control changes. All timestamps below CET on 2026-12-14.

### R155 bit 4: candidate ATW-A01 CN23 input feedback (FLimit)

Raw observations aligned against Recorder for binary_sensor.haierpi_flimiton and switch.haierpi_flimit_relay:
| Local time | R155 | FLimit |
|---|---|---|
| 08:01:35 | 0006 | OFF |
| 08:11:29 | 0006 | OFF |
| 08:13:38.929 | not sampled | OFF→ON |
| 08:21:29 | 0016 | ON |
| 08:22:17 | 0016 | ON |
| 08:36:32 | 0016 | ON |
| 08:39:20 | 0016 | ON |

The completed 07:36 defrost capture also had R155=0006 throughout its exposed rows. R155 XOR 0x0010 is a strong candidate for the native frequency-limit request/contact status, not a generic defrost flag. Recorder confirms unchanged Turbo preset, heating demand ON, cooling demand OFF, no defrost after 07:41:31, and curve target 31°C around the FLimit edge. No raw sample at the actual 08:13:38 edge; its timing is bracketed, not exact. Need independent ON→OFF and further naturally occurring OFF→ON observations before assigning semantics. It may be a derived limit-applied state, not literal physical contact feedback. R155 other bits remain unassigned.

Independent references:
- Manufacturer ATW SYJS-2021.B manual, printed p132 (PDF zero-based index 133, screenshot inspected): https://www.haier-ac.pl/wp-content/uploads/materialy/instrukcje/pompy_ciepla/2023_haier_instrukcja_serwisowa_pompa_ciepla_super_aqua_co_cwu.pdf#page=134 . ATW-A01 CN20 cooling, CN21 heating, CN22 DHW, CN23 frequency limitation, CN24 alarm/stop, CN17 reserved makeup water. CN23 asserts a reduction in maximum working frequency by 50%. This does not provide raw-register masks.
- Original independent reverse engineering report lopr_pol post #16 (2023-12-09): https://www.elektroda.pl/rtvforum/topic3994059.html . Reports maximum frequencies for normal 40/80 Hz, quiet 40/65 Hz, turbo 45/90 Hz for 50%/100% settings. Parenthetical fan values not independently calibrated. These are reported observations, not guaranteed model-independent limits.
- Original HaierPi source also hosted at https://gitea.haierpi.pl/haierpi/haierpi ; indexed README identifies AU082/AU162 with ATW-A01 and frequency-limit relay support. Direct Gitea fetch failed. Bartsz repository still 404; no new native masks obtained from that repository.
- Do not infer neighboring R155 masks by pin order. Hypothesis only: R155 low may contain ATW external input/status flags; later natural CH/DHW/cooling/FLimit transitions can discriminate. Do not exercise alarm or safety contacts for experiments.

Frequency after FLimit edge: Recorder actual-labeled fact averaged 60.954 Hz (49–65) in 3 minutes before edge; from 2–10 minutes after, mean 44.993 Hz (43–45). Target-labeled fset mean 60.919→44.989 Hz. This matches the independent Turbo 45-Hz restricted ceiling report. At 08:13:46.769 fact reached 45; fset reached 45 at 08:13:55.008 after successive steps (58,56,54,52,50,48,46,45). No action by investigator.

### High-priority audit: actual vs target frequency may be reversed at native decoder layer

The prior HPI frequency correction was at the MQTT array/index mapping layer, based on the upstream PyHaier semantic labels, not an independent hardware reference. Project source explicitly documents this:
https://github.com/petec999/hpi/blob/feature/adaptive-learning/docs/COMPRESSOR_AND_REFRIGERANT_METRICS.md
The bundled PyHaier GetCompInfo reports array [fset,fact,current,voltage,temp]. Upstream implementation (https://github.com/ktostam/PyHaier/blob/master/PyHaier/GetCompInfo.py) calls R243 low fact and R244 high fset. Prior HPI patch changed MQTT actual to index 1 and target to index 0 and used synthetic tests. d4p uses the same upstream dependency, so its agreement is not independent proof of native semantics. The service manual YR-E27 lists B48 target BEFORE B49 actual (https://www.haiercondizionatori.it/media/1357/d-1/t-file/YR-E27_ITA.pdf#page=19 and #page=20, screenshots inspected); packed byte order thus supports the reversed interpretation, although order alone is not proof.

Untruncated Recorder comparisons, first threshold-reaching times during three independently observed defrosts:
| Event | Stage | HA fact reaches threshold | HA fset reaches threshold | fact leads by s |
|---|---|---|---|---:|
| D1 | 30Hz initial | 05:19:37.751 | 05:19:55.255 | 17.504 |
| D1 | 80Hz | 05:20:41.948 | 05:21:04.607 | 22.659 |
| D1 | 30Hz final | 05:23:48.421 | 05:24:14.166 | 25.745 |
| D2 | 30Hz initial | 06:23:36.853 | 06:23:53.337 | 16.484 |
| D2 | 80Hz | 06:24:40.717 | 06:25:03.387 | 22.670 |
| D2 | 30Hz final | 06:28:23.218 | 06:28:48.984 | 25.766 |
| D3 | 30Hz initial | 07:36:16.259 | 07:36:33.093 | 16.834 |
| D3 | 80Hz | 07:37:19.101 | 07:37:43.139 | 24.038 |
| D3 | 30Hz final | 07:41:01.273 | 07:41:26.702 | 25.429 |

All nine transitions have the same ordering. In raw D3 captures, R243 low jumps to 30/80 while R244 high is still at 39/50, and changes to 30 while R244 high is still 67. These are in one returned R241 block; a simple cross-block asynchronous-publishing explanation is weaker. Additional independent natural FLimit transition also supports command step followed by ramp. Alternative explanations include differing native filtering/semantics and HA transport, which must be ruled out via same-frame raw logging and service display.

Independent natural compressor startup 04:40 (Recorder):
- 04:40:54.461: fact jumps directly 0→40 Hz, stays there through 04:44.
- 04:40:56.527: compressor current first nonzero (3.6 A).
- 04:40:57.563: fset first 5 Hz, then 10,15,20,21,22,...39,40 at 04:41:20.217.
- 04:40:59.615: DTS active power first 200 W (previous 100 W).
- 04:41:29.733: DTS 380 W, 04:41:44.797: 820 W.
- R241 telemetry freshness ON throughout.
This is strong physical evidence that the first field is a command/target and second field a ramping actual-frequency measurement rather than ordinary topic lag. Candidate mapping R243 low=B48 commanded Hz, R244 high=B49 actual Hz. Do not change production mapping yet. Audit all callers including current startup/stop detector, cycle counters, frequency deviation, native protection interpretation and Adaptive, preserve historical label semantics in data; validate against direct B48/B49 service display or physical independent measurement before any migration.

### A57/A58 natural rollover observed

At 08:36:32.155 R150=0300, R151=0308; HA diagnostic runtime ~14116.167 s. At 08:39:20.746 R150=0400, R151=0408; nearby runtime 14296.371 s (3.9712 h) and 1 start, FLimit ON, both frequency fields 45 Hz. No restart or new defrost. This is strong independent evidence that the two shifted 16-bit A57/A58 candidates count hours of operation, not bit8 flags. The 3→4 edge is bracketed by the two samples; native and HA counters have different time bases / sampling, and cannot be required to coincide exactly. Still need natural stop/start to resolve cumulative vs continuous scope.

### Conclusions for later monitor design (not implemented)

Priorities now: native R155 feedback vs commanded FLimit; simultaneous R243/R244 target/actual evidence and current/energy/freshness; 16-bit EEV candidate; native hour rollover and natural stop/start; R156/R241 status semantics. Preserve both raw fields and alternative decoded values without relabeling historical entities. Capture events beyond defrost rather than one event type. Existing capture remains complete; no rearm or new monitor deployed. Fan scaling and R241–243 header configuration fields remain unresolved. The original source packages on our HPI branch are compressed; installed native decoder not directly inspected in this round. The existing MQTT correction documentation is not proof of correct native semantic interpretation.

## Follow-up 08:56 CET — existing FLimit mechanism and reuse of native evidence

User confirms FLimit is already used in production Adaptive. The research target is not a new FLimit actuator, but independent pump-native evidence of an input/limit state. Do not duplicate or change the existing control mechanism.

08:56:16.374 CET single read-only snapshot (existing maintenance registers endpoint):
- R155=0x0016, R156=0xC60C, R141=0x0400, R241=0x0600; defrost OFF.
- HA FLimit relay ON, binary_sensor.haierpi_flimiton ON, Turbo; R243 low and R244 high both 45 Hz; CH active, heat demand ON, cooling demand OFF.
- R150=0x0400 and R151=0x0408; nearby diagnostic runtime 15317.636 s (~4.255 h), one start. Compatible with previous rollover, not a second independent counter reset test.
- R245=0, R246=0x5377 (EEV candidate 83). A51/A52, B59 and fault-history candidate fields unchanged.
- Current snapshot further supports the R155 bit4 correlation during restricted heating; still no native ON→OFF edge. Do not label it confirmed hardware readback yet.

### Important architectural discovery: an existing Adaptive RegisterWatch already exists

Read project source on feature/adaptive-learning:
- https://github.com/petec999/hpi/blob/feature/adaptive-learning/adaptive/live_runtime.py
- https://github.com/petec999/hpi/blob/feature/adaptive-learning/adaptive/regulator.py (RegisterWatch, HeaterCounter)
- https://github.com/petec999/hpi/blob/feature/adaptive-learning/docs/ADAPTIVE_HANDOVER.md

Runtime uses GPIO freqlimitpin and verifies GPIO readback after changing FLimit. That verifies local command/readback, not native pump acceptance. RegisterWatch consumes existing cached frame sets (R101/141/201/241, lengths 6/16/1/22) with source timestamps, rather than issuing a new Modbus request. In inspected source its LIMIT=256 events, MAX_BYTES=512 KiB, SAVE_INTERVAL=1800 s; baseline after interruption, recorded edges of known heater/DHW/3-way flags, DHW candidate samples, and atomic persistence. R141 group indices 9,10,14,15 correspond to R150/151/155/156. The candidate masks include 0x0100,0x0100,0x001F,0xFFFF respectively. However candidate-only capture is gated by dhw_enabled, and known event flags do not include FLimit or defrost (defrost is context only); hence not a general-purpose continuous CO/defrost validation recorder. The branch source is not proof of exactly installed implementation/version.

Existing authorized shell_command.haierpi_maintenance_adaptive_report returned a bounded 22.8 kB summary. It exposes frame and frame-gate diagnostics and heater-counter section, but no raw register_watch events in that result. No attempt to circumvent the bounded endpoint or expand SSH permissions. The old cached-frame observer is a promising source architecture for a future low-impact validation monitor, with a different retention/trigger policy. Reuse rather than duplicate data acquisition if later approved. No monitor redesign or deployment in this step.

### Independent decoder sources and documentation audit

- https://github.com/DieBambusleitung/haier_rs485/blob/main/README.md and coordinator.py: author reports AU082FYCRA(HW), identical decimal 101/141/201 register blocks; uses PyHaier rather than independent byte decoding. Reports water-temperature decoder discrepancy. Cannot count this or d4p as independent confirmation of PyHaier field semantics. This is additional evidence that shared library bugs can propagate to several integrations.
- https://github.com/d4p/ha_haier/blob/main/custom_components/haier_heatpump/modbus_client.py: confirms native 141–156 block, uses same library family. No new validated masks.
- Official Italian YR-E27 manual printed pp18–19 (PDF zero-based pages18,19 visually rechecked): https://www.haiercondizionatori.it/media/1357/d-1/t-file/YR-E27_ITA.pdf . B40 operation mode, B41 outdoor silent mode, B42 defrost, B43 CURRENT outdoor fault, B44 unit type, B45 supply voltage type, B46 supply frequency type, B47 capacity HP, B48 target compressor Hz, B49 current compressor Hz. B4A/B4B fan speed, B4C expansion opening. This supports byte-order reconstruction and frequency hypothesis but does not publish actual register bit positions or scaling. Russian table independently accessible at https://lantavent.ru/sites/default/files/2022-07/haier_yr-e27_manual.pdf#page=19 (translation of same documentation, not independent hardware evidence). No confirmed mapping for R242=0x2900 or R243 high=0. Do not assign specific model/voltage/HP codes based solely on a single constant.
- Additional Russian/Chinese searches for native R155/R156 masks did not provide a verifiable independent decoder. Bartsz repository remains inaccessible (404). No new exact bit assignment claimed.
- Priority remains independent confirmation of target/actual frequency and EEV width, then native FLimit acceptance on natural transitions. Keep A50, R156 and header fields explicitly provisional.

No control operation, HA change, Adaptive change, new watcher, service restart or register write performed. Only documentation updated.

## Follow-up 09:00 CET — physical validation of pressure decoding and measured TAO recovery

Scope: passive native GET snapshots and untruncated Recorder only. No monitor rearm/redesign, no new bus master, controller/HA/Adaptive changes or writes. All local times CET, 2026-12-14.

### Latest natural operating evidence

Recorder check through 08:59:51: no further defrost since 07:41:31; Turbo and FLimit ON since 08:13:38.929; CH valve unchanged, heater OFF, one compressor start since reset. Snapshot 08:59:55.727: R155=0016, R150=0400, R151=0408, R141=0400, R241=0600, R243=002D, R244=2D18, R245=0000, R246=5477. No independent FLimit OFF edge or compressor stop/start yet. At 09:00:46.582 R150/R151 still 0400/0408, reported diagnostic runtime nearby 15587.952 s (4.330 h); R253=F000 (TAO raw 0), R254=C60E. Previous 08:59:55.727 R253=FFFF and R254=C70E; TDEF candidate signed U2 0xFC7=-5.7°C, contemporaneous Recorder TDEF=-5.7; TS from R251=B4F2/R252=18C2 is 0xFC2=-6.2°C, Recorder=-6.2. Supports already corrected signed U2 interpretation; do not treat as newly discovered production sign bug. Direct TAO history not returned, so cannot prove exact zero-crossing correspondence from those snapshots; 30-second history helper used below.

### Manufacturer family and fluid confirmation

Official Haier ATW SYJS-2021.B manual printed page 2 (PDF index 3), model nomenclature explicitly identifies F as MRV-S for AU082FYCRA(HW), C as R32. Printed p9 (PDF index10) confirms AU082 uses R32, 1.15 kg, motor 160–850 rpm. Screenshots inspected:
https://www.haier-ac.pl/wp-content/uploads/materialy/instrukcje/pompy_ciepla/2023_haier_instrukcja_serwisowa_pompa_ciepla_super_aqua_co_cwu.pdf#page=4
https://www.haier-ac.pl/wp-content/uploads/materialy/instrukcje/pompy_ciepla/2023_haier_instrukcja_serwisowa_pompa_ciepla_super_aqua_co_cwu.pdf#page=11
This makes the previously found MRV-S service specification of 470 PMV pulses during defrost a more relevant cross-family clue for B4C width. Shared platform naming is not proof of shared firmware/decoder.

### Physical validation of pressure and saturation-temperature mapping

Source: Arkema Forane Refrigerants Pressure Temperature Chart, R32 PSIG column, PDF page 1 visually inspected:
https://forane.arkema.com/files/live/sites/fluorogases_forane_arkema/files/downloads/literature/forane-refrigerants-pressure-temperature-chart.pdf
Used piecewise linear interpolation in published 5°F samples and conversion 1 psi=0.0689475729 bar. Compare all 26 exposed native rows from completed third-defrost capture, not a new experiment:
- R247 high ×0.2 = Pd actual; R249 low ×0.2 = Ps actual.
- R246 low ×0.2 = Pd target; R249 high ×0.2 = Ps target.
- Saturation temperatures unpacked with standard signed12 U2 using R247/R248 for Pd and R250/R251 for Ps, per existing public decoder field order.
- Compared decoded pressure against R32 saturation pressure inferred from corresponding native saturation temperature, separately as gauge and as absolute (reference 1.01325 bar offset). No fitting parameters.

| Series | Rows | Mean signed error vs R32 gauge, bar | MAE gauge, bar | MAE assuming absolute, bar |
|---|---:|---:|---:|---:|
| Actual Pd | 26 | -0.0109 | 0.0589 | 1.0241 |
| Actual Ps | 26 | +0.0322 | 0.0571 | 0.9810 |
| Target Pd | 26 | +0.0200 | 0.0200 | 0.9933 |
| Target Ps | 26 | -0.0868 | 0.0868 | 1.1001 |

Actual gauge maximum absolute residuals Pd 0.1066 bar, Ps 0.1049 bar. On/off subsets also fit gauge similarly (OFF Pd/Ps MAE 0.0526/0.0526 bar, ON 0.0652/0.0616). Strong evidence of correct pressure scaling and packed saturation field order, and that reported pressures are gauge (barg), not absolute. This does not independently calibrate pressure transducers: the saturation temperatures may be internally derived from those same transducers. Do not count pressure and saturation temperature as independent physical evidence of refrigerant charge/faults.

Example 07:34:49 Pd=21.4 barg, Ps=4.6 barg; physical compression ratio using absolute reference pressure (21.4+1.01325)/(4.6+1.01325)=3.99, not 4.65. Actual atmospheric pressure can replace standard offset when available and justified. Pressure DIFFERENCE is unaffected by common offset. Inspected existing HPI diagnostics/circuit_telemetry.py on feature/adaptive-learning: derives pressure_delta_mpa, not compression_ratio; no current bug found there from this gauge-vs-absolute distinction. Source: https://github.com/petec999/hpi/blob/feature/adaptive-learning/diagnostics/circuit_telemetry.py . If adding ratio later, use absolute pressures and guard invalid/stale samples.

Important mode-context finding: Pd target 23.8 barg / saturation 40.0°C and Ps target 8.6 barg / saturation 5.6°C remained EXACTLY constant in all 26 exposed samples, including all 13 defrost samples while actual Pd moved 7.2→28.6 and Ps 4.4→16.6 barg. Do not interpret instantaneous target error during reverse cycle as failed pressure regulation. These exposed targets may be retained nominal heating targets or inactive in the defrost mode. No firmware control intent inferred. SH/SC and any target comparisons need phase-aware interpretation and source freshness, not automatic fault alarms during reversal.

### TAO recovery quantified on three independent natural defrosts

Source: untruncated recorder.get_history for sensor.haier_history_tao (30 s helper), sensor.haierpi_outside_temperature and sensor.typ_split_ac_outdoor_temperature, 5 min pre to 30 min post of each event. Weighted pre means from full 300 s coverage. Recovery criterion: earliest start of a subsequent continuous 120 s period for which every TAO segment stays within stated tolerance of the pre-event weighted mean; 1 s evaluation grid applied to 30 s source segments (times approximate to sampling resolution). Not a claim of exact physical stabilization.

| Defrost end | TAO pre mean °C | TAO peak °C | 2°C band recovery | 1°C band recovery | 0.5°C band recovery |
|---|---:|---:|---:|---:|---:|
| 05:24:18.530 | -0.079 | 7.6 | 222 s | 312 s | 432 s |
| 06:28:53.009 | -0.584 | 7.8 | 308 s | 428 s | not within 30 min |
| 07:41:31.400 | -0.520 | 6.6 | 299 s | 719 s | not within 30 min |

Mean TAO in first 10 min after respective defrosts: 2.231 / 2.470 / 2.460°C. Separate outside-temperature HA sensor means pre→post10: 0.933→0.936, 0.673→0.791, 0.780→0.877°C. Airwell outdoor sensor also changes only modestly (pre→post10 means 0.500→0.650, 0→0.500, 0→0.964°C). The alternative temperature sensors are useful cross-checks, not established calibrated colocated references. Strong evidence TAO local transient persists well after defrost OFF; threshold recovery depends on baseline offset and naturally changing ambient. A fixed 2 min post-watch window does not capture full TAO recovery; even 5 min is insufficient for 1°C criterion in these three events. For later validation design, retain at least 15 min post context (20–30 min desirable), or separate low-rate recovery summaries; avoid forced fixed-time control holds until validated. No Adaptive filter change authorized or implemented.

Heating recovery examples (TWO at event end / +1min / +5min / +10min, helper): D1 20.3 / 27.8 /29.8 /30.9°C; D2 21.9 /29.3 /29.5 /31.9; D3 24.0 /30.9 /30.8 /32.8. Note 30-second helper sampling may miss minima and events occurring between updates. Water heating output begins recovering before TAO has stabilized.

### Remaining limitations and priority

Original reverse-engineering source https://www.elektroda.pl/rtvforum/topic3994059.html post #1 confirms R241 low current error and three history bytes; continuation https://www.elektroda.pl/rtvforum/topic3994059-30.html posts #31–33 confirms signed U2 and duplicated hour counters. Protected attachments still inaccessible. Continued Russian and Chinese searches did not yield exact independent native masks for R155/R156. No new exact semantics assigned for those bits in this round. Preserve the completed native capture. Further validation must compare EEV full word, actual/target frequency and native FLimit edges to independent physical/service data, and maintain mode-aware pressure and TAO analysis. Monitor not rebuilt yet per user instruction.

## Follow-up 09:22 CET — fourth natural defrost, FLimit bidirectional evidence, phase timing

Scope: read-only recorder.get_history (allow_truncation=false) and existing authenticated maintenance_registers snapshot. No new capture, monitor redesign, control action, register write, restart, or Adaptive change. Local time CET, 2026-12-14.

### FLimit candidate R155 bit 4 now observed in both directions

- 08:11:29 R155=0006, FLimit OFF. HA edge OFF→ON 08:13:38.929. 08:21:29 through 08:59:55 sampled R155=0016, FLimit ON.
- HA FLimit ON throughout fourth defrost 09:08:39.998071–09:13:27.448658 (287.450587 s). Then ON→OFF 09:19:19.512966.
- New native snapshot 09:22:25.086: R155=0006, R156=C60C, R141=0400, R241=0600, R243=0041, R244=411F, R245=0000, R246=5477, R150=0400/R151=0408. Turbo, water valve CH, no heater, one compressor start over Recorder period. Both frequency bytes 65 Hz.
- Bidirectional evidence supports R155 mask 0x0010 as native frequency-limit-related state. Exact register transitions are bracketed by sparse snapshots, not captured at HA edge. Physical CN23 input vs internal request/accepted state still not distinguished. No claim that R155 stayed set through defrost because no new raw capture in that cycle.
- Both frequency channels exceed typical Turbo+FLimit ceiling 45 Hz during D4. Existing labels fact hits 80 at 09:09:15.141; fset reaches 80 at 09:09:37.809 and stays until 09:12:58.705. FLimit remains ON. After defrost both return to 30 then 45, and both reach 65 after natural FLimit OFF (09:20:49.841/09:20:51.884). Strong evidence that normal heating restriction is overridden by native defrost logic in this observed regime; do not treat >45 Hz during defrost as an FLimit failure or repeatedly command it. Whether R155 reflects input request or applied mode during override remains an important discriminator for future capture.
- Manufacturer manual CN23 description: https://www.haier-ac.pl/wp-content/uploads/materialy/instrukcje/pompy_ciepla/2023_haier_instrukcja_serwisowa_pompa_ciepla_super_aqua_co_cwu.pdf#page=134 (printed p132, screenshot inspected). No explicit universal guarantee about behavior during defrost. MRV-S manual separate defrost control (printed p59, screenshot inspected): https://www.haierappliances.com/content/downloads/ductless/MRV-S-Series/Haier-MRV-S-Outdoor-Service-Manual.pdf#page=61 . It specifies 470 pulse EEV and several possible temperature/time termination conditions; do not directly port firmware thresholds between models.

### Fourth defrost and comparison with unrestricted cycles

D4 start-to-start interval from D3: 91 min 53.945 s; previous end-to-start 87 min 8.598 s. FLimit ON approximately 55 min before D4 start; do not attribute longer interval solely to FLimit (uncontrolled weather, heat load, native frost state). Pre-event 5 min TDEF range -6.7…-6.0°C, weighted mean -6.421°C; previous three event minima -10.0, -9.3, -9.3°C. D4 pre TAO mean -0.013°C, separate outside sensor 0.99°C, frequency fact-labeled mean 37.207 Hz. Mean heating power 3.288 kW, metered input 1.008 kW. During rounded 287 s D4 window: mean extracted heat 5.277 kW (~0.421 kWh), electrical input 1.009 kW (~0.080 kWh), TDEF at end 41.7°C, fan stops, legacy EEV predominantly 214, heater reported OFF throughout. Raw full-word EEV for this event not independently captured; legacy 214 is consistent with but cannot prove candidate 470. Recovery 5 min mean heating power 2.086 kW; FLimit remains ON. Do not compare this recovery window directly against previous 10–15 minute stabilization means. D4 contradicts any single fixed TDEF onset threshold around -9°C; mode/time/performance conditions matter.

### Reconstructed four-phase defrost sequence from independent natural events

Use HA recorder transitions in existing frequency label fact (candidate target) and fset (candidate actual). Label convention kept for reproducibility; no production relabel. Timestamp precision is Recorder reporting, not direct control-loop timing. TDEF threshold computed as earliest continuous crossing >=30°C sustained for at least 5 seconds (crossing start, not time at which 5s satisfied), within each ON window.

| Event | First 30 Hz fact | HA defrost ON | First 80 Hz fact | Final 30 Hz fact | HA defrost OFF | TDEF>=30°C crossing |
|---|---|---|---|---|---|---|
| D1 | 05:19:37.751 | 05:20:07.183 | 05:20:41.948 | 05:23:48.421 | 05:24:18.530 | 05:23:47.403 |
| D2 | 06:23:36.853 | 06:24:06.622 | 06:24:40.717 | 06:28:23.218 | 06:28:53.009 | 06:28:23.207 |
| D3 | 07:36:16.259 | 07:36:46.052 | 07:37:19.101 | 07:41:01.273 | 07:41:31.399 | 07:41:01.261 |
| D4 | 09:08:10.245 | 09:08:39.998 | 09:09:15.141 | 09:12:57.678 | 09:13:27.448 | 09:12:56.638 |

| Event | Initial 30 Hz to ON s | ON to 80 Hz s | 80 Hz interval s | Final 30 Hz to OFF s | TDEF crossing to final 30 Hz s |
|---|---:|---:|---:|---:|---:|
| D1 | 29.432 | 34.765 | 186.473 | 30.109 | 1.018 |
| D2 | 29.769 | 34.095 | 222.501 | 29.791 | 0.011 |
| D3 | 29.793 | 33.049 | 222.172 | 30.126 | 0.012 |
| D4 | 29.753 | 35.143 | 222.537 | 29.770 | 1.040 |

Candidate state sequence: pre-defrost request reduction (~30 s before defrost flag), reversal/initialization (~33–35 s after flag), main high-frequency phase (variable length), final ramp (~30 s before flag clear). The three longer cycles had high-frequency command intervals within 0.365 s of each other; D1 shorter by ~36 s. Correlation with TDEF crossing 30°C within 0–1.04 s of final command reduction is much stronger than a simple 40°C exit threshold; D1 never reaches 40°C before OFF. Other co-varying inputs remain possible. MRV-S service manual lists 30°C/5s as one exit condition, but our data show final reduction occurs at or just after threshold crossing, not after confirmed five seconds, and actual OFF is ~30 s later. Do not claim exact firmware equality. TDEF last ON 39.2/41.7/42.2/41.7°C. No cycle sustained >=15°C for 60 s while ON; >=20°C for 30 s satisfied 15–18 s before OFF, >=30°C for 5 s satisfied 25–26 s before OFF; saturation Pd did not reach 54°C. The fixed final 30 s is empirical in 4 events, not guaranteed safety/protection behavior.

Fourth event reinforces reversed-frequency semantic hypothesis: fact reaches final 30 Hz 25.757 s before fset, and 80 Hz 22.668 s before fset. Pre-drop lag only 4.122 s because pre-frequency already 38 Hz rather than 63–65. 12/12 defrost phase transitions across four cycles have same ordering. A pre-warning rule based on downward transition to 30 Hz alone is nonspecific and not validated outside events. A separate tentative defrost preparation recognizer can be tested passively with additional ordinary modulation/stop events; never inhibit native protections.

### Next validation targets (design backlog only)

Highest value next raw capture: natural FLimit ON/OFF plus at least one full defrost while limit is active, extending pre/post context. In particular test R155 bit4 persistence during high-frequency override; capture R156/R241 correlated states and both bytes for EEV/frequency in same source frame. Check false positives of the 30 Hz pre-phase during normal heating, start/stop, or FLimit transitions. Preserve completed original 134-row raw capture; no redesign or deployment yet.

## Follow-up 09:31 CET — retrospective pre-defrost recognition and proposed validation monitor

User asked what to do next. This round is research/design only; do not modify production decoding, controller, Adaptive or monitor yet.

### Retrospective test against ordinary operation, not only positive defrost windows

Source: HA recorder.get_history with allow_truncation=false, queried in contiguous 2–3 h chunks. Fields: sensor.haierpi_compressor_fact (current legacy label, candidate native command), binary_sensor.haierpi_defrost, binary_sensor.haierpi_flimiton, binary_sensor.haierpi_r241_telemetry_fresh. Historical research intentionally extends before the old one-shot watch cutoff; the original watch itself was not changed. Dates/time CET:
- 14 Dec 04:36:08–09:31:20 (4 starts).
- 13 Dec 08:00:00–18:49:09 (3 observed OFF→ON starts).
- 12 Dec 00:00–13 Dec 00:00 (additional retrospective test, 8 observed starts with R241 fresh preceding onset).

Candidate edge: adjacent valid frequency segments, previous >30 Hz, new exactly 30 Hz, defrost OFF and fresh R241. Success if a known OFF→ON onset within 45 s, with continuous fresh telemetry and known defrost state up to onset; require fresh telemetry throughout following 45 s for counted predictions. Negative if continuous OFF through following 45 s. Censor missing/unavailable intervals and insufficient follow-up; no inference across data gaps. Adjacent equal-state segments across query boundaries merged. Report starts rather than assuming every ON interval ended naturally (one 12 Dec ON interval was only 83.5 s, and interruption is possible).

| Period | Observed starts | Any downward edge to 30: TP / FP | Frozen rule prior >=35 Hz: TP / FP |
|---|---:|---|---|
| Dec 14 selected window | 4 | 4 / 0 | 4 / 0 |
| Dec 13 selected window | 3 | 2 / 9 | 2 / 0 |
| Dec 12 full day, retrospective holdout | 8 | 6 / 11 | 5 / 0 |
| Total | 15 | 12 / 20 | 11 / 0 |

Frozen >=35→30 rule (chosen on Dec13/14, then checked Dec12) event coverage 11/15 (73.3%); 0 false positives among 11 predictions in these selected data, not a population-wide guarantee. All 20 counted ordinary false positives for unfiltered rule came from 32→30 Hz. Lowering prior threshold to >=34 retrospectively recovers the 12 Dec 02:58:20 event (34→30 lead 30.454s), giving 12/15 starts and 0 observed false positives on the pooled sample; this is exploratory threshold tuning and needs a fresh independent test. Successful raw legacy-frequency drops have lead 29.073–30.454 s (12 true positives). They remain at 30 for about 59–61 s, spanning both preparation and early ON; do not use that future hold interval as a real-time input. Simple step to 30 cannot provide advance detection when the compressor is already there. Do not equate reported frequency labels with validated physical measurement until B48/B49 audit complete.

### Three low-frequency missed cases (after exploratory >=34 rule)

Untruncated short-window checks of 12 Dec 00:49:11.406 and 23:05:24.018, and 13 Dec 13:01:32.939:
- First and third chronological 12 Dec cases: both frequency fields already 30 Hz over full five-minute pre-window; fan 95 in existing units; legacy EEV stable near 85–88 before ON; Pd ~19 barg or ~18.8, Ps ~5.4–5.6. TDEF at -30 s -4.4 and -5.3°C respectively. EEV changes to legacy 214 only 0.217 and 0.229 s before reported defrost ON. Fan starts dropping ~0.8 s after. This is same-cycle onset evidence, not actionable advance warning. Pressure also changes at onset (no sustained early reversal cue established).
- 13 Dec 13:01:32.939: legacy fact had reached 30 at 12:59:03.308, 149.631 s before onset during ordinary stepwise modulation from 40→38→36→34→32→30. Fan ~95, Pd ~19.2, Ps ~5.4, EEV 88 and TDEF near -5.7°C preceding onset. Legacy EEV 214 appears 0.099 s after flag; no meaningful early cue in these decoded channels. R241/raw unknown fields not captured in these missed cycles.
- Thus new predictor should expose a possible pre-defrost event on >=35→30 (test >=34 separately), then confirm only via known native flags; missing prediction is not absence of defrost. Do not use prior threshold as controller guard or skip/force native defrost.

### Proposed next investigation monitor — specification only

Goal: validate competing native byte interpretations and reconstruct phase sequence, not create another controller. Reuse existing cached-frame observer (Adaptive RegisterWatch architecture already inspected) or an explicitly approved independent read-only path using its existing exported frames. Verify installed version and resource budget before implementation; do not assume branch equals installed source.

1. Capture R101–106, R141–156, R201, R241–262 with immutable raw 16-bit words, source timestamps/sequence per bank, capture wall and monotonic clock, boot/session ID, freshness and gaps. Capture only a newly observed frame, not duplicated HTTP snapshots. No new RS485 polls, no added master, no writes. Preserve original 134-row capture.
2. Keep bounded RAM ring at native update rate (target about one fresh set/sec when naturally available, otherwise actual observed cadence); avoid busy polling. Candidate 5 min pre + 15–20 min post event, burst only on events; quiet-period low-rate heartbeat ~20–30 s and hourly rollups. If actual source slower, report that rather than simulate high-resolution data. 45 words =90 raw bytes/frame; with timestamps/context JSONL budget must be measured, not inferred from 90 bytes alone. Fixed memory/file limits, rotate, batch writes (e.g. at event completion or >=60–300 s), stop/backoff on repeated errors, no per-sample fsync. Persistent files outside /tmp, explicit boot handling, process lock and health checks using fresh source timestamps. Fail closed to observation, never touch pump/Adaptive.
3. Event triggers: confirmed defrost ON/OFF, candidate frequency step to 30, native R155 XOR 0x0010 vs GPIO command edge, natural compressor start/stop, CH/DHW or demand changes, A57/A58 hour rollover, EEV high-byte changes, R156 selected masks, gaps/reboot/freshness changes. Keep full negative/control windows (ordinary modulation) so tests are not biased. Merge overlapping windows and bound simultaneous events.
4. Context from existing data: both legacy frequency channels + raw R243/R244 (no relabel), compressor current/voltage, independently metered power, fan raw and legacy scaling, EEV raw 16-bit candidate and legacy low byte, TDEF/TAO/TWI/TWO and independent outside temp, Pd/Ps and their saturation targets, FLimit GPIO and preset, R155/R156/R241 status, heater status and meter evidence. Include individual acquisition ages; do not infer sub-frame ordering across R141/R241.
5. Predefined acceptance tests: (a) FLimit native bit on/off and during high-frequency defrost override, (b) EEV B4C raw full word vs physical service display (470 candidate), (c) B48/B49 direct service display or physical independent measurement vs raw ramp/command, (d) A57/A58 natural stop/start reset semantics, (e) R156 bit4/11 and R241 bit11 in varied modes, (f) ≥35→30 and exploratory ≥34→30 predictor on subsequent independent data, count TP/FP/missed/censored separately, (g) monitor CPU, RSS, disk writes, frame age/error rates and HA continuity before/after. A50, A51/A52, B59, fan scaling need independent display evidence; do not invent units or decoder changes from correlations.
6. Only after design approval, inspect actual installed cached-frame hook and implement isolated diagnostic prototype/test fixtures, then stage validation. No forced defrost, cooling, stop, FLimit toggles or safety-contact tests. No production changes in this round.


## Native Frame Watch v0.1 — research prototype implemented after user approval

Separate branch: https://github.com/petec999/hpi/tree/research/native-frame-watch/research
Code: research/native_frame_watch.py, tests: research/test_native_frame_watch.py, design/limits: research/NATIVE_FRAME_WATCH.md.
Offline CI success: https://github.com/petec999/hpi/actions/runs/49247170584 ; tested commit e5491625334882bf1bfc0cd989a00339fbf25829. Thirteen tests, including synthetic timing and candidate decoding from observed word patterns, passed. Document added commit 0a21e7b229b2a93c09edc2e8aa8347d5bbad4930.

Implemented: existing cached banks only; single producer bounded nonblocking-capacity queue, one worker; source stamps and gap/deduplication checks; max offer rate 2/s; 5 min RAM before event, 20 min after last event; 30 s idle heartbeat; persistent append-only JSONL with 60 s / 256-row batching, hard session/global quotas 16/64 MiB, lock, bounded buffers, no automatic deletion. Records competing EEV, frequency, FLimit, runtime, R156/R241 and temperature interpretations without changing existing entities. Both >=35→30 precursor and exploratory >=34 rule remain observation-only. No deployment, no code imported into active service, no serial traffic, no register writes.

Read-only installed main SHA a7af93fb618485d5c83d42b05a345bb00813f71263b7a4d3d07f83a1d9d64696, runtime SHA 54a5482827c09882fa1cc459df5b4c023247a774735ea86f4aa240ce27f0a07d, invocation 66c2150309d04e1490a8d1a8de67ec5f unchanged during research. Existing branch source Runtime.note updates frame cache and invokes DefrostTrace under frames_lock. Verify actual installed method before preparing adapter; offer should run after cache lock release. Existing fixed-command gateway does not expose new recorder deployment or full module source; no attempt to bypass it.

Additional discovery: bounded adaptive report confirms existing DefrostTrace contains 16 saved raw traces, no storage error, no unsaved data, with a completed trace for the fourth morning defrost (09:08:43.450–09:14:33.750 CET). Source inspected on deployment/unified-adaptive-shadow-v03: native DefrostTrace samples cached R101/R141/R241 every ~5 s, retains 60 s before/after, 16 traces, writes at most every 300 s. Actual current installed source/schema needs local read-only verification; bounded report shows only summaries, not raw samples. Preserve this existing evidence and analyze it before waiting for a new event. Candidate analysis of R155 bit4 through defrost while FLimit ON and EEV high byte across independent cycles can use these historical traces if raw file is available. Local AST probe and read-only trace extraction are next. No production modification yet.

## Native Frame Watch v0.2 — pinned integration prepared and tested; staging blocked

Exact installed runtime source recovered from commit 349238ef41e4b298e32d635666a2f4fc2fb5e907 and independently SHA-256 verified against live maintenance info (54a5482827c09882fa1cc459df5b4c023247a774735ea86f4aa240ce27f0a07d). Main SHA remains a7af93fb618485d5c83d42b05a345bb00813f71263b7a4d3d07f83a1d9d64696. No silent restart or production change.

Research branch research/native-frame-watch; tested immutable deployment candidate commit 47f6bcc96fc876abd7406e188a469fe1cfc60192. Manifest SHA256 b063c95050da8fbb8f2d9aed4f610695903cfea8465f512737f524f89f5a523b. Candidate runtime SHA256 d4f69aa7da4c8cc1cee079edc79627f236f288db38f911a9b13d4199dd2b5251. CI success https://github.com/petec999/hpi/actions/runs/49249422252: deterministic reconstruction from pinned runtime, compilation, core and isolated embedded adapter tests. This is offline validation, not live service acceptance or a resource benchmark.

Exactly three diagnostic hooks: Runtime.note after existing cache lock released, Runtime.tick once to start trial after approved deployment, report_view adds compact native_frame_watch summary under defrost_trace. No changes to existing control, decoders, register acquisition or existing historical traces. One-second maximum sampling, six-hour maximum one-shot trial, persistent claim preventing repeated automatic sessions after restart, 16 MiB session / 64 MiB total quota, stop on stale source/queue overload/worker CPU >3% over 60 s; ordinary 32→30 transitions captured as short control windows, not predictions. Optional cached context only; HA FLimit GPIO and independent meter history can be joined afterward. Full archive retrieval remains local. One-shot activation occurs only after the new module is actually deployed and its existing tick runs. No new GPIO/RS485 I/O.

Read-only check found existing deployment plan 82b68f0a9c7573741987618cdf1db96b reports failed (systemctl stop returned nonzero) even though live module/main hashes match that plan's expected new code. Queue OFF/current=0. Attempt to stage the new candidate using existing shell_command.haierpi_maintenance_adaptive_stage with commit_sha/artifact_sha returned command_not_allowed; exact live HA template argument names not verified. Reading /config/configuration.yaml via file.read_file was refused by HA path allowlist. Do not change allowlist, spoof forced-command origin, or guess repeated execution parameters. Verify exact shell_command template locally. Post-attempt readback: previous failed plan remains, service active, same main/runtime/invocation. New candidate NOT staged/applied/started; no restart, no other job changed. Next: use verified existing stage interface, show new plan/digest and seek explicit plan-specific approval before queue/apply, especially given previous restart failure.

## Native Frame Watch v0.2 — staging successful, awaiting explicit approval

Located HA installer on home-iot-telemetry branch feature/haierpi-adaptive-access-v01, path home_assistant/haierpi/install-adaptive-access-v01.py (fields commit, manifest_sha256). Existing approved fixed-command stage interface succeeded, returncode 0. Readback confirms staged plan cf053fc13f9cd12f61eac54777530f08; digest 1414cbb71123d8fcbcace23a446429cec3e1a3a00014399ef72dbee51c34a56e; approval token APPLY:1414cbb71123d8fc; candidate commit 47f6bcc96fc876abd7406e188a469fe1cfc60192, manifest b063c95050da8fbb8f2d9aed4f610695903cfea8465f512737f524f89f5a523b. Staged new main SHA256 6e71512f82646f64762bb74d055a7751327ee315f5808f5be3ae049dc09e5a67. Live service active; original main a7af93fb618485d5c83d42b05a345bb00813f71263b7a4d3d07f83a1d9d64696 and invocation 66c2150309d04e1490a8d1a8de67ec5f unchanged. Queue off/current=0. No application, forced idle or restart performed. Await plan-specific user approval for natural-idle deployment through existing queue. Previous deployment had reported stop failure; do not retry failed apply automatically. Trial not yet recording.

## Native Frame Watch v0.2 — approved natural-idle queue running

User explicitly approved plan cf053fc13f9cd12f61eac54777530f08 / APPLY:1414cbb71123d8fc for natural-idle deployment. Invoked existing script.haierpi_maintenance_adaptive_queue with the exact staged plan/digest/token. Service action returned success; post-action readback confirms queue ON/current=1, plan staged, HaierPi service active, both legacy frequency channels 45 Hz, defrost OFF, R241 fresh, FLimit ON; live main/runtime/invocation unchanged. New recorder not yet active. Queue implementation allows up to 360 iterations with 30-second delay (approximately three hours plus service latency); existing gateway checks safe idle, CO on, Auto/ready, fresh frames, no pending operation or defrost before applying. User subsequently suggested turning off before deployment and turning back on afterward; no forced shutdown or CO-off workaround performed because the approved maintenance path requires active CO and natural safe idle. No other plan or device state changed. Created separate hourly read-only verification task (12 checks) for this plan and one-shot recorder health, with no automatic retries/restarts or actuator changes. Expected new main 6e71512f82646f64762bb74d055a7751327ee315f5808f5be3ae049dc09e5a67 and runtime d4f69aa7da4c8cc1cee079edc79627f236f288db38f911a9b13d4199dd2b5251. Do not equate staging or queue startup with installation success.

## Attended CO-pause attempt — stopped at helper integrity check

User ran pinned installer from bad8ebc8b59073f9b8222a422ed42a0bc31d87d7. Installer download SHA256 verified; execution stopped with `helper hash mismatch: nfw_v2` before CO commands or deployment. Expected installed v2 helper SHA256 da9bb576a229c9ca0b43c71e66af56dc89b777d113ad8afa3e063cae780e6184, actual not yet known. Current HA readback: service active, main and runtime unchanged, invocation unchanged, exact NFW plan still staged, HA deployment queue OFF/current=0, both frequency fields 45 Hz, defrost OFF. Request local read-only SHA256 of installed v2 helper and base; compare against independently retrieved reviewed source before changing any pins. Do not ignore mismatch, overwrite gateway, restart service or apply candidate until resolved. This is a preflight failure, not a failed/partially applied NFW deployment.

## Attended installer integrity mismatch resolved

User supplied installed gateway SHA256 d94c50d936de2e091f312e88a5faf99a8afa33e18609dec9ef07ecc8035d98c2 and base SHA256 854294e6368e24e8aa82c30c9dd91f76d1f3c86034f1d77dd4a790fa70c5f347. Recovered prior local Unified Audit report-only patch from commit bc9234adabd8962e3af9574315207c3fa02f3b22, path tools/install-maintenance-v2-audit-report.py (SHA256 46b659247dffcd382f0f18e4b5459b244303e26d750517d50c044784ff76342b). Independently reconstructed its deterministic transformation of the original gateway from cef63f4d2d4f635c54ea7e608586e95773fbca1b. Resulting SHA256 exactly matches installed d94c50d9..., so no integrity relaxation or gateway replacement required. Updated only expected installer pin on research/native-frame-watch commit cfbc127d9a4b33763c075b219baf6d4a525d29d5. Installer SHA256 efec8cf5ee558873cf80b5219973dc71af2674c97085977f01b5d7894337b867. CI success https://github.com/petec999/hpi/actions/runs/49257841204 including mock CO pause/restore tests. On-device preflight/install still pending. Readback before handoff: same live main/invocation, service active, plan cf053fc13f9cd12f61eac54777530f08 staged with original digest, HA queue OFF/current=0, 45 Hz on both channels and defrost OFF. User can execute revised pinned local installer with existing approval. No production changes in this round.

## HTTP 403 resolved by attended external CO operation

Previous local installer passed integrity and preflight, then HTTP CO OFF returned 403. CO ON was independently confirmed; plan cf053fc13f9cd12f61eac54777530f08 failed before installation, install_ok=false, original main and service invocation unchanged, HA queue OFF. Staged the same tested candidate again via existing authorized stage interface; new plan 4a179e9ab541d663660bd7c4fd9f8f26, digest c2b0d8e764d0d89d0b0a674f92078545d828abdee9abc6e7ab7a5ef8cbc5476d. Manual installer research/install_native_frame_watch_manual_pause.py at 37c851ec51f8058603ebad3760387f9d38789f4a SHA256 91fc74a579884798e02e9a94c3667c0172dff31702521f08f8bb56e3175888f0; CI success run 49258864705 including external pause mock tests. Operator explicitly runs with new plan approval and operates normal HA switch.haierpi_pch_control OFF only at READY_FOR_HA_CO_OFF, then ON at CO_RESTORE_REQUIRED even after install error. Installer uses read-only panel and existing pinned CO-OFF evidence and rollback, no HTTP control writes or authorization changes. New plan verified staged; no new install confirmed yet. Do not retry failed plan or restart automatically.

## Manual pause timeout: defrost overlapped the maintenance window

Recorder shows PCH OFF 11:23:20.741 CET, defrost ON 11:24:39.076–11:29:59.899, both legacy frequency fields zero only at 11:30:56.777. PCH was restored at 11:29:55, briefly toggled again, then ON at 11:30:05; there was no confirmed sustained CO OFF + zero interval. Plan 4a179e9ab541d663660bd7c4fd9f8f26 failed on 240 s timeout; install_ok=false, co_restore_confirmed=true, original main and service invocation unchanged. Restaged identical candidate: new plan f288587b2c301ed41057b67127631683, digest f7273d6bb4409f13f95d5f498b0ce0eb0f307675692dc4b60fa6a7eb8b00ac02. Revised manual installer ref 1386c551591d9d88586f4f4ac68667b1c9d19e52 SHA256 27acfcbe6a6f589a63fc8e7836299189e5a46c691267bf15de1d8cffc05e6ae4, 900 s CO-OFF timeout, progress messages, existing verified-off gate unchanged. CI PASS run 49267453521. Operator must keep PCH OFF from READY_FOR_HA_CO_OFF until CO_RESTORE_REQUIRED (even if defrost ends or frequency reaches zero earlier); then restore CO. If manually aborting, restore CO. Automatic HA deployment queue remains OFF; only read-only verification automation updated to new plan. No production deployment or control change in this step.

## Attended deployment confirmed applied

At 11:53:22 CET, HA readback confirmed plan f288587b2c301ed41057b67127631683 applied, install_ok=true, co_restore_confirmed=true. Main SHA256 6e71512f82646f64762bb74d055a7751327ee315f5808f5be3ae049dc09e5a67; service active with new invocation e4bcaacae28a46ec914e701bb71b256c. Adaptive auto/ready=true, fault=null, pending=false, activation_blocker=null; R141 age 0.2s, R241 age 0.1s, CO ON, both frequency fields 0, defrost OFF. The bounded gateway report omitted defrost_trace, hence actual native_frame_watch sampling not yet verified. Do not restart or repeat install. Previous manual attempt timed out at 240s while defrost; CO OFF 11:23:20, defrost OFF 11:29:59, frequencies zero 11:30:56. Adaptive also latched unknown valve/telemetry lost manual hold, requiring ordinary Auto selection before retry. Final installer at 1386c551591d9d88586f4f4ac68667b1c9d19e52 with 900s wait, unchanged safety gates; CI success 49267453521. Future preflight must check actual installed gateway hash, read-only session permission, native defrost status, Adaptive owner/fault, and anticipated ramp-down duration before requesting any CO pause. Existing monitor task should remain read-only.

## Stały rejestr wersji i wdrożeń

Utworzono [deployment-ledger.md](deployment-ledger.md) z obowiązkowym preflight, historią wdrożeń i rozróżnieniem staged / CI passed / applied / function verified oraz [deployment-live-baseline.json](deployment-live-baseline.json) z potwierdzonymi sumami produkcji, wszystkich 15 modułów, źródeł i instalatora. Przed każdą kolejną zmianą należy odczytać bieżące pliki i porównać je ze świeżym odczytem HA. Gateway/base to ostatnie pomiary lokalne, nie nowe pomiary z HA. Dokumentację aktualizować po potwierdzonych zmianach; nie zmieniać bazowych hashy na wartości kandydata przed wdrożeniem. Native Frame Watch installed, sampling still unverified in bounded report.

## Native Frame Watch v0.2 — first verified sampling, 12:12 CET

HA maintenance report at 2026-12-14T11:12:55.215Z (14 Dec 2026), plan f288587b2c301ed41057b67127631683, session c9f251d96b1f41dfb840a749fd0c207d. Live main and all 15 embedded module hashes match deployment-live-baseline.json; invocation e4bcaacae28a46ec914e701bb71b256c, applied/install_ok/co_restore_confirmed true, active, Adaptive Auto/ready and no fault/pending/blocker, CO ON, queue OFF/current=0, R141/R241 fresh. Native Frame Watch is now independently verified running: two reports showed accepted 1279 -> 1288, written_bytes 1765979 -> 1851008, flushes 21 -> 22; events 12, gaps 1, invalid 1, dropped/duplicates/adapter_errors/adapter_skipped/throttled 0, queue_rows 0, queue_high_water 1, source_fresh true, latest frame age 0.088s, worker CPU 5.286s, stop_reason/error null, diagnostic_only true, write_authorized false. No raw frame payloads in bounded summary. Counts are not interpreted as individual RS485 frames or decoded event types without payload evidence.

Resources: VmRSS 62558208 B (baseline 68861952 B, -9.15%), threads 8 (baseline 7), CRC/short_frames/write_failures/write_timeouts 0, serial reconnects 1 (no causal attribution), disk free 124872052736 B. Process write_bytes 2215936 B over 1339 s uptime, extrapolated ~143 MB/day vs baseline 30.66 MB/day; short observation, event-dependent writes, not a measured daily total. Recorder written_bytes ~1.85 MB toward 16 MiB trial cap. CPU ~0.40% of one core averaged over process uptime; not system-wide CPU. HA recorder history after successful deployment: FLimit ON 11:53:43.536 CET; compressor Fact 0 -> 40 Hz 11:55:25.711; FLimit OFF 12:00:49.810; no new defrost or compressor STOP through 12:13 CET, CO continuously ON. These are HA events; cannot yet match them to the recorder's 12 event records. No production changes, no restart. Continue read-only observation until trial stops; do not extend/restart the trial.

### Operator clarification, 12:24 CET — exclude maintenance restart from natural-cycle evidence

Source: operator confirmation in conversation on 14 Dec 2026 at 12:24 CET, and the preceding HA maintenance/Recorder observations above; plan f288587b2c301ed41057b67127631683. The compressor stop was a deliberate manual CO pause for the attended installation. The Fact 0 -> 40 Hz transition at 11:55:25.711 CET followed CO restoration (confirmed ON by 11:53:22); classify it as a post-maintenance restart, not an independent natural compressor STOP/START cycle. Preserve the observed FLimit edges but do not infer their cause or use this maintenance-associated interval as independent natural-cycle validation. Exact boundaries of the second manual pause have not been independently established here. No new defrost confirmed in the earlier observation window. No production changes.

### 13:13 CET — post-maintenance FLimit transition, no natural stop or defrost yet

Plan f288587b2c301ed41057b67127631683. HA Recorder untruncated history 12:12:00–13:12:23 CET: CO continuously ON, defrost continuously OFF, no compressor zero-frequency interval; FLimit OFF→ON at 12:22:32.869 CET, Fact settled to 40 Hz at 12:26:10.163 and stayed there through window end. This is a new post-maintenance observation; FLimit cause and matching native raw bits not verified. Do not count manual installation stop/start as natural evidence. Maintenance info confirms all 15 module hashes, main and invocation match live baseline; plan applied/install_ok/co_restore_confirmed true, active, Adaptive Auto/ready, no fault/pending/blocker, queue OFF/current=0, Fact/Fset 40/40 Hz, R141/R241 fresh. Four bounded maintenance report reads at ~13:12:42–13:13:10 CET omitted defrost_trace, hence no new NFW counters, raw rows or terminal state verified. Last verified recorder running at 12:12:55 remains historical, not proof of current state. At 13:13:10 process RSS 66936832 B (~63.84 MiB, -2.57% vs baseline), threads 9 vs 7 baseline (8 at first capture check; cause not determined), CRC/short_frames/write_failures/write_timeouts 0, reconnects unchanged at 1, cumulative write_bytes 8511488 B over 4954 s uptime (148446640 B/day extrapolation, not actual daily total). No changes to production, recorder, controls or queue. Continue existing read-only verification.

## TAO vs independent outdoor temperature: exploratory approach model, 13:37 CET

Read-only HA Recorder, untruncated, time-weighted 300 s windows. Entities sensor.haierpi_tdef, sensor.haier_history_tao (30 s helper), sensor.haierpi_outside_temperature, sensor.haierpi_compressor_fact. Independent outdoor sensor provenance is as configured/previously identified, not an independently calibrated metrology reference. Five native defrost starts today 05:20:07, 06:24:06, 07:36:46, 09:08:39, 11:24:39 CET, D5 overlapped manual CO OFF. In the five minutes immediately preceding those events, TDEF means -8.95,-8.77,-8.77,-6.42,-5.65 C, native approach 8.87,8.19,8.25,6.41,6.14 K, independent approach 9.88,9.44,9.55,7.41,7.14 K. TAO minus independent outdoor means -1.01,-1.25,-1.30,-1.00,-1.00 K. In 0–5 min after defrost end, TAO minus independent mean +3.04,+3.58,+3.24,+2.95,+4.31 K; TAO peaks 7.6,7.8,6.6,6.1,8.3 C, outdoor ~0.8–1.6 C. At 5–10 min D5 still +2.02 K mean bias; thermal contamination is phase-dependent, not a constant offset. Do not physically relocate native TAO or substitute external temperature into OEM controls.

Pilot selected 13 complete windows: five ending about 5 min before native onset, five ending about 20 min before same onset, three daytime controls ending 12:15,12:45,13:10 with no defrost through 13:37. Five-minute lead independent approach 6.782,8.426,8.753,6.737,6.873 K; native 6.002,7.429,7.587,5.856,5.901 K. Earlier comparison independent 4.245,4.238,4.424,4.482,6.849 K; daytime 4.277,3.572,3.853 K. Post-hoc thresholds independent >=6.5 K and native >=5.5 K (cold running only) both flag 5/5 selected pre-event windows and 1/8 selected comparison windows (D5 already high ~20 min before onset). No proof one threshold improves prediction or any population false alarm rate. Do not use for actuation, countdown or calibrated probabilities. D5 is confounded by manual CO interruption; label separately for future analysis. Current dataset and offline replay: research branch data commit 7520c215e53d3d38a7ec402fd29c3b024a372b29 path research/defrost_delta_pilot_2026-12-14.json; code commit 496d670cdd9a7b8e189920b21d60c7ed3e692558 path research/defrost_delta_pilot.py; CI workflow commit a2543e7bb6167a103a1dabcf29e31b90f2914e38, run 49288333701. Replay is diagnostic only, fails closed on insufficient coverage/invalid data, no hardware or network calls. Next: frozen-threshold prospective evaluation using consecutive 5-minute windows from complete HA history, native actual/target frequency labels uncertain (don't silently swap), stratify frequency/mode, defrost recovery and service/CO/DHW transitions; include slope, cumulative cold-coil duration and measured TAO contamination, report event leads and early alarms rather than fitting on the same samples. No production modification; installed NFW remains unchanged. 

## 14:14 CET — first post-install natural defrost; both frozen thermal thresholds miss

Plan f288587b2c301ed41057b67127631683. HA Recorder untruncated, 13:00–14:00 CET, 12 consecutive complete 300s time-weighted windows, with control/freshness history 12:45–14:12 and event-relative thermal windows through 14:12:30. Native defrost #6 ON 13:52:59.108696, OFF 13:57:30.056182, duration 270.947486 s. First observed natural event after NFW installation; CO ON, DHW OFF, FLimit ON, R141/R241 fresh throughout the 12:45–14:12 check. No compressor zero interval in this span. Previous compressor restart 11:55:25.711 was post-maintenance, not natural. Time from that restart to defrost ~117 min 33 s. Sampled heating curve 30, manual mode, quiet threshold 5, quiet delta 2.8, FLimit delta 1.5, DHW target 50 unchanged 13:00–14:12; no evidence of changes in these monitored settings (not exhaustive audit). FACT/FSET are legacy labels, not independently revalidated native register semantics. FACT 40→38 at 13:51:29.954 (89.155 s before ON), 38→30 at 13:52:28.663 (30.446 s lead), then 80 during defrost despite FLimit HA ON; FSET also reaches 30 then 80. FACT 40 again at 14:01:23.269. Frequency precursor remains nonspecific; no raw native bit evidence.

Frozen model from research commit a2543e7bb6167a103a1dabcf29e31b90f2914e38 (data blob e704d3d85a78e763fb5359dc220bc6173125cbd9, code blob c004258cd2fdc41dcd4d87ff87f434b5a77f8f6e). All 12 windows fully covered on measured thermal/frequency/CO/DHW/defrost/FLimit/freshness channels. First 10 are cold running at FACT/FSET 40, no defrost, two remaining contain defrost/recovery and excluded from clean evaluation. Mean TAO-outside bias -0.801 K over ten clean windows (range -0.880 to -0.695); native approach 3.021–3.191 K, independent approach 3.814–4.043 K. First to last clean mean independent approach 3.870→4.043 K over 45 min (~+0.23 K/h endpoint slope); TDEF -1.680→-1.870 C. Thresholds unchanged native >=5.5 K, independent >=6.5 K. Five-minute next-window onset outcome: both 0 flags, 0 true positives, 0 false positives, 9 no-onset negatives and 1 missed event (13:45–13:50 predictor window, onset in 13:50–13:55); no censored eligible windows in hour. The first few windows overlap selected pilot controls and are not wholly independent; the new missed event is after pilot cutoff. Not a calibrated population estimate. All window data in order (start CET / TDEF / TAO / outside / FACT / FSET / bias / native / independent / defrost seconds):

```
13:00 -1.680 1.400 2.190 40 40 -0.790 3.080 3.870 0
13:05 -1.669 1.370 2.184 40 40 -0.814 3.038 3.853 0
13:10 -1.629 1.490 2.185 40 40 -0.695 3.119 3.814 0
13:15 -1.709 1.390 2.200 40 40 -0.810 3.099 3.909 0
13:20 -1.731 1.290 2.170 40 40 -0.880 3.021 3.901 0
13:25 -1.802 1.350 2.149 40 40 -0.800 3.152 3.952 0
13:30 -1.753 1.320 2.149 40 40 -0.830 3.073 3.902 0
13:35 -1.730 1.390 2.130 40 40 -0.740 3.120 3.860 0
13:40 -1.801 1.390 2.179 40 40 -0.789 3.191 3.979 0
13:45 -1.870 1.310 2.173 40 40 -0.863 3.181 4.043 0
13:50 -0.839 1.330 2.161 49.490 47.310 -0.831 2.169 3.000 120.892
13:55 10.166 4.666 2.185 48.564 49.804 2.480 -5.501 -7.981 150.056
```

Event-relative means rounded to whole-second query bounds with full coverage: lead5 (ending 5 min before onset) TDEF -1.841, TAO 1.35, outside 2.20, native 3.191 K, independent 4.041 K; pre5 TDEF -1.855 (min -2.1), TAO 1.31, outside 2.16, native 3.165 K, independent 4.015 K, FACT/FSET 38.597/38.687. Defrost TDEF max 40.0 C, FACT/FSET max 80. Recovery 0–5 min TDEF max 40.3 C, TAO max 6.8, outdoor 2.1–2.2, mean TAO bias +3.245 K; 5–10 min +0.052 K, 10–15 min -0.628 K (pre-event -0.85 K). This event invalidates the notion that a high thermal approach is a necessary defrost precursor in observed operation. Do not lower frozen thresholds to fit it; examine accumulated cold-coil runtime, wetness/conditions, native defrost rules and independent raw frame evidence. Cannot prove why OEM started this event from temperature alone. Recovery windows not clean prediction examples.

Live HA maintenance plan/info/report 14:12–14:14 CET: applied, install_ok/co_restore_confirmed true, exact digest, expected main and all 15 module hashes, unchanged e4bcaacae28a46ec914e701bb71b256c, service active, Auto/ready, fault/pending/blocker absent, CO ON, queue OFF/current=0, Fact/Fset 40/40, R141/R241 ages 0.2/0.1s, current defrost OFF. Three bounded report reads omitted defrost_trace despite advertised key, so actual NFW counts/state/stop reason and payload for this event remain unverified; last confirmed sampling 12:12:55 CET. 14:14:36 storage diagnostics RSS 67284992 B (64.17 MiB, -2.29% vs 68861952 baseline), threads 8 (baseline 7, previous check 9), CRC/short/write failures/timeouts 0, reconnects unchanged 1, cumulative write_bytes 13172736 B, extrapolation 131724608 B/day (4.30x baseline 30658799), not measured daily writes. Cannot infer recorder termination from thread count or report omission. No changes to production, settings, recorder, queue or thresholds. Preserve the trial and read-only verification.

## Prospective D6 — low temperature approach did not prevent defrost

HA Recorder native flag ON 13:52:59.109–13:57:30.056 CET (270.947 s; separate diagnostics last-cycle counter 240.281 s, definitions not reconciled). Time-weighted 5 min immediately before onset: TDEF -1.855 C (range -2.1 to -1.6), history TAO +1.310 C, independent outdoor +2.160 C, frequency channel FACT 38.597 Hz (30–40). Independent approach 4.015 K; native approach 3.165 K. Both below frozen exploratory 6.5/5.5 K thresholds even immediately before onset. This is a prospective counterexample to treating either temperature approach threshold as a necessary condition for native defrost; the earlier five selected events were not representative of all operating conditions. No threshold adjustment from this observation alone, no control changes. Full consecutive-window evaluation and accumulated cold-coil runtime remain necessary. Current readback 14:19 CET: six starts today, defrost OFF, TDEF -1.3 C, TAO +1.4 C, outdoor +2.0 C, frequency 40 Hz.

## Native Frame Watch confirmed recording D6

HA bounded report at 14:21:17 CET exposed sections.defrost_trace.native_frame_watch: running, session c9f251d96b1f41dfb840a749fd0c207d, accepted=8758 (accepted samples, not necessarily all persisted individually due to heartbeat mode), written_bytes=9129702, events=20, gaps=1, invalid=1, duplicates=0, dropped=0, adapter_errors=0, queue_high_water=1, queue_rows=0, flushes=150, active_window=false, source_fresh=true, last_frame_age_s=0.868, worker_cpu_s=33.388. D6 completed trace listed; exact raw capture coverage not yet verified. Service active, expected main/runtime hashes, same invocation e4bcaacae28a46ec914e701bb71b256c, Adaptive auto/ready/fault null. RAM snapshot RSS 66908160 B, 9 threads; daily write extrapolation 130802405 B from short diagnostic horizon, not actual daily writes. No change or restart.

HA Recorder D6 native flag 13:52:59.108–13:57:30.056 CET. FACT-labelled channel 38→30 Hz at -30.446 s; fan starts down -26.317 s; legacy EEV 83→214 at +0.468 s; fan zero +14.886 s; first frequency channel reaches 80 Hz +33.409 s, second +57.111 s (23.702 s lag). First channel final 30 at +241.513 s, second at +256.974 s. Native FLimit HA relay ON throughout. Mean pre-event TDEF -1.855 C, independent delta 4.015 K; thermal threshold misses D6 but existing >=35→30 precursor triggers about 30 s before. Frequency-label inversion strongly supported but not independently proven. Legacy EEV reading 214 is consistent with packed 470 hypothesis but cannot establish high byte without raw frame. Full native journal expected /var/lib/haierpi-native-research/capture-c9f251d96b1f41dfb840a749fd0c207d.jsonl. Existing authorized gateway exposes summary, not full file. Created bounded read-only local analyzer research/analyze_native_d6_local.py ref 1ad4c424c7d4e77af1926f71f7dd871d713c4185 SHA256 c36f759e9cd740047e4eecaf1ace77ac06354f6810e420fb92cb12cd594b91a0; CI 49296689708 success (reader syntax check, not tested with actual device capture). It deduplicates frame/backfill, validates schema/word ranges, reports bank timestamps, candidate EEV/counter/flag edges and raw snapshots. Operator asked to run once at low priority; no device writes, restart, raw journal publication or access bypass. Raw analysis awaits actual result.

## D6 native payload analyzed — recorder function verified

Operator ran pinned local analyzer successfully (ref 1ad4c424c7d4e77af1926f71f7dd871d713c4185 SHA256 c36f759e9cd740047e4eecaf1ace77ac06354f6810e420fb92cb12cd594b91a0). Session c9f251d96b1f41dfb840a749fd0c207d, complete-line prefix 9,149,951 bytes SHA256 b57ae8c43c530dd393262852f0846bbe77e1c73f8363eec0fd60c9da27358b50 (reported by analyzer, not independently recomputed here; growing full journal remains local), 6314 unique stored rows. D6 native capture wall time 13:53:00.981–13:57:31.932 CET, R141 bank timestamp duration 270.951 s. 438 rows in dense ±90 s event window, maximum gap 1.038 s; 1718 stored rows in -300/+1200 s context, no recorded gaps near event. Onset uncertainty 1.028 s; capture wall timestamp differs from HA state onset by ~1.87 s, so use per-bank monotonic differences for relative ordering. Evidence extract: docs/native-d6-evidence-2026-12-14.json, commit 5fdf09e12e05cef0d9f59ad69c573f782ab2dd42.

- EEV packed candidate ((R245&255)<<8)|(R246>>8) = 470 in all 263 ON rows. R245=0001, R246=D677; legacy reads D6=214. 82→83→470 at R241 bank +0.110 s relative to R141 ON, then 120 at +271.060 s. Independent literature corroborates 470-pulse opening; not physical position proof. This supersedes former R245 bit0 valve hypothesis. Recommend decoder review in shadow only; do not silently relabel production.
- R141 0400→2400→0400 XOR 2000, R241 0600→0e00→0600 XOR 0800 (outdoor defrost counterpart), R156 c60c→c61c→c60c XOR 0010 (defrost-correlated, exact actuator meaning unknown). R156 OFF edge +271.986 s, ~1.035 s after R141 OFF; R241 +271.060 s, timing limited by ~1 s sampling/bank acquisition. No new precursor bit in summarized fields. R144 hi 1a unchanged, heater-reported bit clear, R155=0016, R201=0001, R101 mode=5, CH valve bits remain 0400, R242=2900/R243hi=0. Do not equate reported status with physical actuator energization.
- Frequency A (R243lo) 38→30 at -29.759 s, B (R244hi) reaches 30 at -25.643 s, lag 4.116 s; A reaches 80 +33.062 s, B +56.763 s, lag 23.701 s; A final 30 +241.167 s, B +256.633 s, lag 15.466 s. A final-30 to R141 OFF 29.784 s. A steps ahead of B's ramp within same native block: strong evidence A commanded/B actual, not independent display proof. D6 also contains 80→60 at +219.535 s (~21.6 s before final 30), unlike some earlier simpler cycles. Raw off30 snapshot decodes TDEF 30.5 C, off1 39.8 C, off 40.0 C; consistent with earlier TDEF ~30 C pre-final-drop correlation, not universal end threshold. No changes to FACT/FSET labels, Adaptive behavior, or control.
- FLimit native R155 bit4 edges match HA relay state in 3/3 post-maintenance transitions: ON 11:53:43.536 HA vs 11:53:46.856 capture (3.320 s); OFF 12:00:49.810 vs 12:00:54.061 (4.251 s); ON 12:22:32.869 vs 12:22:36.413 (3.544 s). Offsets include acquisition/reporting clocks and do not establish physical latency. R155=0016 throughout D6 despite both frequency bytes reaching 80 Hz: strongly confirms limit-associated native request/status persists while native defrost overrides normal heating cap, not evidence that limit failed. Do not use as proof of direct CN23 contact or effective cap.
- A57/A58 shifted word candidates both 0 at 11:50:43.107, 1 at 12:54:44.513, 2 at 13:54:35.748 CET. Rollover spacing 3591.235 s. HA first frequency channel start 11:55:25.711; observed running time before first rollover 3558.803 s, second 7150.038 s. Native D6 begins 94.767 s before second rollover, HA observed uninterrupted runtime to onset 7053.398 s (117m33.4s). Confirms approximate hourly counters; cumulative vs continuous/reset semantics unresolved because service/CO maintenance confounds start. Do not assert exact two-hour trigger; investigate cold-coil accumulated runtime alongside temperature approach. D6 low delta (4.015 K independent) defeats frozen thermal threshold; >=35→30 precursor catches it, and HA history after maintenance through 14:25 contains no other >=34→30 edge while defrost OFF. This is one new event, not population accuracy. Need natural already-at-30 events and new independent sessions.

Readback after analysis: expected main and all 15 module hashes, same invocation, service active, plan applied, Auto/ready/no fault. Updated deployment-live-baseline.json status to deployment_and_recorder_function_verified while distinguishing ongoing sampling status from historical verified capture. Latest bounded report omitted native trace, not evidence of failure. No production modification; preserve capture and continue passive analysis. Future decoder changes require independent display evidence, tests and a new approved plan. No additional command required for this completed extraction.

## D6 exhaustive bit scan — snapshot result and dense scan pending

Scanned all 720 bits (45 16-bit words) across all ten user-provided raw D6 snapshots (pre60, pre31, pre1, on, on35, on90, off30, off1, off, post60). 568 bits constant at the sampled instants, 152 changed somewhere, 46 changed among the three pre-event snapshots, 40 changed pre31→pre1, 45 changed pre1→on. Pre-event changes confined in these snapshots to R147/148/149, R243/244/246/247/248, R251/252/253/254/256. No pre-event transition observed in R101 bank, R141, R144, R155/R156, R201, R241/R242 or R243 high byte. Many transitions are consistent with packed numerical data (frequency, fan, EEV, temperatures, pressures/current/voltage); unknown subfields not excluded. Sparse snapshots cannot rule out any short flag pulse, or earlier transition outside sampled instants. D6 full journal remains local. Prepared read-only exhaustive scan research/scan_native_d6_all_bits.py ref e285aed6f2a6497555c98aa2b16c0d79f0ae1010 SHA256 5be0f14391cb60de267314141b4c7f473e804fc45106dec9606de81ad010557f, CI PASS run 49299241500. It scans all bits with per-bank deduplication and timestamps, pre120/onset/active/end/post90 masks, candidate rare and sustained edges, background dense comparisons, and explicit gap handling; synthetic tests only, actual local journal scan pending operator execution. No inference of physical causality from one event, no production changes or restarts.

## Dense D6 scanner — Python compatibility correction

Operator verified original scanner SHA256 and ran on HaierPi, but Python raised AttributeError at int.bit_count() during final aggregation. Journal reading/scan reached aggregation; no results emitted and no production changes. int.bit_count requires Python 3.10; exact installed Python version not yet reported. Replaced both calls with portable bin(v).count('1') and added synthetic full scan/JSON serialization regression across all 45 registers and 720 bits. New commit 1837c01900cf89cb85c2a52b9bb3564413a0dc9c, SHA256 1ab16a727f1fe791eba4102ba31bcfc2457f9dad773ea02fbe9982e901750672, CI PASS run 49301159694. Existing reader/gates and journal remain unchanged; actual dense result still pending. Future local helper tests must exercise end-to-end output and target interpreter compatibility. No restart, no new capture needed.

## D6 all-720-bit dense scan complete — no independent precursor flag observed

Operator ran corrected scanner ref 1837c01900cf89cb85c2a52b9bb3564413a0dc9c SHA256 1ab16a727f1fe791eba4102ba31bcfc2457f9dad773ea02fbe9982e901750672 successfully. Session c9f251d96b1f41dfb840a749fd0c207d, complete-line prefix 9,599,201 bytes SHA256 80df38a3251ea2bb91c666dd2ba43a625f7cb5465fa821b1c132304c16b430dc, 6621 unique stored rows. All four banks have 469 samples and zero >2.5s gaps in event window -120s to OFF+90s; onset uncertainty 1.028s, duration 270.951s, onset band ±1.5s. Observed 559 bits without edges, 87 pre-phase changed, 75 onset, 150 active, 66 end, 106 post (overlapping sets). Complete pre-change masks map 87/87 bits to known or strongly supported numerical telemetry: R147 070f water Twi/Two; R148 007f THI, R149 3f00 THO; R154 007e tank temperature; R243 003e frequency A, R244 3f0f frequency B/fan; R246 0300 EEV low byte, R247 0700 Pd, R248 001f saturation Pd, R249 003f Ps; R251 3f03 saturation Ps/Td/Ts, R252 ff07 Td/Ts, R253 0003 TAO, R254 1f00 TDEF, R256 0107 compressor current/voltage. No other pre-phase bit changes. Public decoder cross-check GetDHWCurTemp/GetTwiTwo/GetThiTho/GetTSatPd/GetTSatPs/GetPdPs/GetTdTs/GetTao/GetCompInfo at https://github.com/ktostam/PyHaier/tree/master/PyHaier . R154 was the additional changed register not visible in ten snapshots: 01bc/01be/01c0 = 44.4/44.6/44.8 C, existing GetDHWCurTemp payload[13]/10. At -109.196s transition 01be→01c0 carries across bits 1–6, not an independent flag. HA tank temperature corroborates 44.6→44.8 at 13:51:09.918 CET, reverts 13:51:14.036; repeats, so not event-specific. R148 1140→113f near -5s is packed THI changing 32.0→31.9 C and toggling several bits via binary borrow, not several distinct commands. R248 9051→904e near -25.643s is saturation Pd numerical change. Entire candidate list was truncated by pasted output, but all 45 register masks and 87 bit counts were visible and mapped. Evidence appended to docs/native-d6-evidence-2026-12-14.json commit 45a9f2b280cf595b029f374a6cd5542b278d8ec2. No independent preparation bit observed in these 45 words for D6. Known R141/13, R156/4, R241/11 occur within onset band only. R243 low byte command-like 38→30 at -29.759s remains leading signal; not a new binary flag. At 1Hz cannot exclude sub-second pulse, earlier latched flag, other unobserved bank/communication, or different cycles. Dense background ~4896s per bank is useful but not continuous whole-session coverage. Do not invent a bit, expand bus polling, or change controls based on negative result. Next natural defrost particularly valuable if frequency already 30 Hz; reuse recorded data without another deployment. No production modification.


## 15:13 CET — consecutive-window D6 recovery/control evaluation (14:00–15:00)

Plan f288587b2c301ed41057b67127631683, read-only HA Recorder queries, 2026-12-14 CET. Eight requested entities (TDEF, historical TAO, independent outside, both legacy frequency channels, defrost, PCH, PDHW) returned full time coverage for all twelve fixed 5-minute windows in 14:00–15:00, in four 15-minute requests with allow_truncation=false. Additional complete follow-up through 15:10 in two 5-minute requests. No defrost, CO interruption, CWU or zero frequency observed in these intervals. D6 end 13:57:30.056. Conservative evaluation decision: exclude any window intersecting first 15 minutes after that end, including entire 14:10–14:15 window; no assumption that this is a universal physical recovery time. Both frequency channels stay exactly 40 Hz throughout nine eligible windows. Time-weighted means, slopes below are endpoint change / 5 min, not fitted slopes. Frozen thresholds remain 6.5/5.5 K, no optimization on these data.

| End CET | TDEF C | TAO C | Independent C | Independent-TDEF K | TAO-TDEF K | TAO-independent K | TDEF endpoint trend K/min | mean FACT/FSET Hz | Context |
|---|---:|---:|---:|---:|---:|---:|---:|---|---|
|14:05|0.235|3.484|2.136|1.901|3.249|1.348|-0.100|37.682/37.610|recovery|
|14:10|-1.165|1.681|2.108|3.273|2.846|-0.427|-0.240|40/40|recovery|
|14:15|-1.361|1.330|2.020|3.381|2.691|-0.690|0|40/40|recovery overlap|
|14:20|-1.465|1.310|1.990|3.455|2.775|-0.680|-0.020|40/40|cold running|
|14:25|-1.474|1.310|1.978|3.452|2.784|-0.668|0.040|40/40|cold running|
|14:30|-1.493|1.360|2.035|3.528|2.853|-0.675|-0.020|40/40|cold running|
|14:35|-1.473|1.310|2.090|3.563|2.783|-0.780|0.040|40/40|cold running|
|14:40|-1.473|1.340|2.123|3.596|2.813|-0.783|-0.040|40/40|cold running|
|14:45|-1.447|1.400|2.160|3.607|2.847|-0.760|0.040|40/40|cold running|
|14:50|-1.448|1.410|2.180|3.628|2.858|-0.770|-0.020|40/40|cold running|
|14:55|-1.549|1.350|2.200|3.749|2.899|-0.850|-0.020|40/40|cold running|
|15:00|-1.581|1.330|2.208|3.789|2.911|-0.878|0|40/40|cold running|

Both thresholds silent in 9/9 eligible windows; next two complete windows (10-min descriptive follow-up chosen here, not a validated horizon) free of defrost for all nine, including 15:00 endpoint. No new hit, false alarm, or missed event in these windows. Follow-up beyond 15:10 censored; no inference of general specificity. Cold running TDEF<=0 observed 3376.678 s in 14:00–15:00 and 3976.678 s through 15:10; this is a lower bound since last defrost, not exact firmware accumulated timer. TDEF stayed <=0 throughout 14:15–15:10. Independent approach slowly increased while frequency fixed, 3.455 to 3.789 K from 14:20 to 15:00; at 15:10 3.798 K, native 2.878 K and bias -0.920 K. TAO bias changes sign after defrost then gradually returns negative; no fixed offset fits recovery. Separate manual installation interval excluded in prior notes. No decoder or control change.

Maintenance plan/info/report read 15:12–15:13: applied/install_ok/co_restore_confirmed true, identical main and all 15 embedded module hashes versus docs/deployment-live-baseline.json, same invocation e4bcaacae28a46ec914e701bb71b256c, service active; CO ON, CWU OFF, both frequency channels 40, defrost OFF, six starts today, queue intentionally OFF/current=0, R141/R241 age 0.2 s, Adaptive auto/ready true, fault/pending/blocker absent. Bounded report twice omitted defrost_trace despite advertised availability: current recorder counters, stop status, full frames and current CRC/short-frame counts not independently exposed in these reads; earlier operator-provided D6 capture and exhaustive scan remain historical verification, not proof trial still running. Diagnostics stability sample (not instantaneous process read): latest RSS 67948544 B (64.80 MiB vs baseline 65.67 MiB), latest threads 9 vs 7, daily write extrapolation 122709178 B vs 30658799 B baseline, 14 samples/11850 s, incomplete coverage with max gap 919 s. No diagnostic warnings. No production, code, actuator, queue, permission, restart or baseline change.

## 16:13 CET — prospective D7 onset, second low-approach defrost

Plan f288587b2c301ed41057b67127631683. Sources: HA Recorder untruncated ten-minute chunks 15:00–16:10 CET plus 16:10–16:13 and exact five-minute pre-onset interval, HA maintenance plan/info/report and state template at 16:13:02–08 CET. No missing entities, 100% recorded time coverage in all complete windows below. Time-weighted means; TDEF endpoint change / 5 min, not fitted slope. CO ON, CWU OFF, defrost OFF, FLimit ON, both frequency channels 40 Hz throughout these 14 closed windows. No maintenance stop observed; prior manual installation remains excluded. Frozen thresholds unchanged.

| End CET | TDEF C | TAO C | Independent C | Independent-TDEF K | TAO-TDEF K | TAO-independent K | TDEF endpoint trend K/min | FACT/FSET Hz |
|---|---:|---:|---:|---:|---:|---:|---:|---|
|15:05|-1.601|1.300|2.202|3.803|2.901|-0.902|0.020|40/40|
|15:10|-1.598|1.280|2.200|3.798|2.878|-0.920|-0.060|40/40|
|15:15|-1.654|1.210|2.155|3.809|2.864|-0.945|0.020|40/40|
|15:20|-1.677|1.250|2.130|3.807|2.927|-0.880|-0.020|40/40|
|15:25|-1.675|1.190|2.100|3.775|2.866|-0.910|0.020|40/40|
|15:30|-1.670|1.270|2.099|3.769|2.940|-0.829|-0.020|40/40|
|15:35|-1.713|1.170|2.069|3.782|2.883|-0.899|0|40/40|
|15:40|-1.706|1.190|2.072|3.778|2.896|-0.882|0|40/40|
|15:45|-1.714|1.160|2.040|3.754|2.874|-0.881|0|40/40|
|15:50|-1.683|1.230|2.061|3.744|2.913|-0.831|0|40/40|
|15:55|-1.729|1.160|2.085|3.814|2.889|-0.925|0|40/40|
|16:00|-1.770|1.160|2.036|3.806|2.929|-0.876|-0.040|40/40|
|16:05|-1.841|1.110|2.051|3.892|2.951|-0.940|0.020|40/40|
|16:10|-1.923|1.130|1.989|3.912|3.053|-0.859|-0.080|40/40|

D7 native onset 16:11:39.610282 CET; still ON at 16:13:08, end/recovery censored. D6 onset-to-D7 onset 138 min 40.501 s; since D6 end 134 min 9.554 s. Observed lower bound of cold-running time since 14:00: 3376.678 s prior hour plus 4200 s through 16:10 = 7576.678 s (126.28 min); exact firmware timer unknown. Five-minute pre-D7 mean TDEF -1.939 C (range -2.2 to -1.6), TAO 1.077 C, independent 1.999 C, independent approach 3.938 K, native 3.016 K, bias -0.922 K, FACT/FSET mean 38.617/38.702 Hz. Both thresholds silent in all 12 hourly windows and two follow-up windows. All 12 hourly endpoints have no onset in the next 10 min; for 16:05 and 16:10 endpoints an onset is already observed within the descriptive 10-min horizon (one unique missed event for both rules; remaining follow-up/recovery censored). No new alarm, no false alarm in observed interval, not a population specificity estimate. D6 and D7 are two independent natural low-approach counterexamples at 40 Hz operating regime, not proof of a fixed runtime trigger.

HA frequency channel FACT 40→38 at 16:10:11.121083, 38→30 at 16:11:09.851075, 29.759 s before D7 onset. FSET first reaches 30 at 16:11:14.992164, 24.618 s before onset. FACT reaches 80 at 16:12:13.698, FSET at 16:12:37.407; FLimit remained ON. Same ~30 s lead as D6 in FACT channel, no label reassignment or proof of OEM command without raw/display confirmation. No changes to thresholds.

Live plan applied/install_ok/co_restore_confirmed true, digest matches, main and 15 embedded module hashes match baseline, invocation e4bcaacae28a46ec914e701bb71b256c unchanged, service active. CO ON/CWU OFF, queue OFF/current=0, 80/80 Hz during D7, R141/R241 age 0.2/0.1 s, Adaptive auto, fault=null, pending=false, ready=false with explicit blocker 'Trwa odszranianie' (expected during native defrost). Bounded report twice omitted defrost_trace despite advertised availability: current NFW counters, raw D7 frames, current CRC/short-frame counts and trial end not independently available. Historical local D6 evidence remains valid. Stability diagnostics latest sample RSS 69455872 B (66.24 MiB vs baseline 65.67 MiB), threads 9 vs 7, extrapolated writes 115558694 B/day vs 30658799 baseline (3.77x), 18 samples over 15505 s, max gap 919 s, incomplete coverage, no diagnostic warnings. Not an instantaneous resource read or measured daily write total. No production/code/control/restart/queue/baseline changes.


## 17:13 CET — D7 completed; recovery and prospective continuation

Plan f288587b2c301ed41057b67127631683. Sources: HA Recorder untruncated 10-minute chunks 16:00–17:10 CET, eight entities defined above; HA maintenance plan/info/report and entity template at 17:12–17:13 CET. Full recorded coverage in all windows; time-weighted means, TDEF endpoint trend. Prior 16:05/16:10 windows repeated only to make the hourly series complete; no double counting D7 as a new miss. Exclude windows intersecting defrost or first 15 minutes after its end (conservative observational recovery guard, not a proposed controller setting).

| End CET | TDEF C | TAO C | Independent C | Independent-TDEF K | TAO-TDEF K | TAO-independent K | TDEF trend K/min | FACT/FSET Hz | Context |
|---|---:|---:|---:|---:|---:|---:|---:|---|---|
|16:05|-1.841|1.110|2.051|3.892|2.951|-0.941|0.02|40/40|heating|
|16:10|-1.923|1.130|1.989|3.912|3.053|-0.859|-0.08|40/40|heating|
|16:15|0.418|1.329|1.970|1.552|0.911|-0.641|1.90|60.029/57.847|defrost|
|16:20|9.889|5.328|2.066|-7.823|-4.561|3.262|-1.36|34.267/35.480|defrost/recovery|
|16:25|0.337|2.903|2.020|1.683|2.566|0.883|-0.18|38.644/38.596|recovery|
|16:30|-1.220|1.430|1.911|3.131|2.650|-0.481|-0.20|40/40|recovery|
|16:35|-1.366|1.120|1.890|3.256|2.486|-0.770|0.02|40/40|recovery overlap|
|16:40|-1.413|1.020|1.810|3.223|2.433|-0.790|-0.04|40/40|heating|
|16:45|-1.453|1.020|1.838|3.291|2.473|-0.818|0|40/40|heating|
|16:50|-1.469|1.070|1.860|3.329|2.539|-0.790|0|40/40|heating|
|16:55|-1.502|1.060|1.900|3.402|2.562|-0.840|-0.02|40/40|heating|
|17:00|-1.487|1.100|1.911|3.398|2.587|-0.811|0.02|40/40|heating|
|17:05|-1.517|1.060|1.890|3.407|2.577|-0.830|0|40/40|heating, censored|
|17:10|-1.539|1.170|1.900|3.439|2.709|-0.730|0|40/40|heating, censored|

D7 ON 16:11:39.610282, OFF 16:16:15.333431 CET, duration 275.723149 s. FACT 80→60 at 16:15:21.167386, 60→30 at 16:15:45.894085 (29.439346 s before OFF); FSET reaches 30 at 16:16:01.359710 (13.973721 s before OFF). Repeated approximately 30 s terminal phase in FACT, comparable to raw D6 terminal lead 29.784 s, not exact equality or independent physical channel validation. Both channels return to 40 by 16:20:51.132. No subsequent onset through 17:10. CO ON/CWU OFF throughout; after D7 end, observed running 53.744 min and cold-running 45.800 min through 17:10 (includes cold portions of recovery, not an OEM timer). TAO-independent bias before D7 -0.922 K; event-relative 0–5, 5–10, 10–15 min after OFF +3.434, +0.286, -0.587 K respectively; TAO peaks 6.7 C in first interval while independent outside 2.0–2.1 C. Reinforces transient contamination observed at D6. Neither frozen flag fired in eligible windows. Two pre-D7 endpoints 16:05/16:10 predict no event despite D7 within next 10 min (same one unique missed event already counted); five eligible 16:40–17:00 endpoints have no onset within observed next 10 min, no alarm or false alarm; 17:05/17:10 horizons censored. Do not infer population accuracy or tune thresholds.

Live plan applied/install_ok/co_restore_confirmed true, digest matches, main and 15 module hashes match baseline, invocation unchanged e4bcaacae28a46ec914e701bb71b256c, service active. CO ON, CWU OFF, both frequency channels 40, defrost OFF, queue OFF/current=0, Auto/ready, fault/pending/blocker clear, R141/R241 age 0.1/0.3 s. Instantaneous storage diagnostics RSS 70234112 B (66.98 MiB vs baseline 65.67 MiB), threads 7 (back to baseline from 8–9), CRC/short_frames/write_failures/write_timeouts 0, reconnects 1, write_bytes 26677248 B over 19342 s, extrapolated 119166116 B/day (~3.89x baseline), not measured daily consumption or recorder-only bytes. Two bounded reports omit defrost_trace again. Return to baseline thread count is compatible with worker completion but is not proof; state/stop_reason, current counters, 6 h/16 MiB trial completion and D7 raw frames remain unverified. Historical D6 local evidence remains valid. No production, code, actuator, queue, permissions, restart or baseline changes.

## D7 — second post-install natural defrost; recorder quota reached later

HA Recorder untruncated: D7 flag ON 16:11:39.610–16:16:15.333 CET, 275.723 s. Continuous nonzero first frequency channel between D6 OFF and D7 ON 8049.554 s (134m09.554s), CO ON, DHW OFF throughout. Five-minute pre-event mean TDEF -1.939 C (range -2.2…-1.6), history TAO +1.077 C, independent outdoor +1.999 C, native approach 3.016 K, independent approach 3.938 K, first frequency channel 38.617 Hz. Again both frozen thermal thresholds miss; no evidence of exact 120-minute compulsory defrost. Legacy FACT 40→38 at -88.489s, 38→30 at -29.759s, second channel reaches 30 at -24.618s; fan first drops at -27.691s, zero +14.529s; legacy EEV 82→214 at +0.107s then 120 at +276.183s. First channel 80 at +34.088s, second +57.796s (23.708s lag). First channel 80→60 at +221.557s, then 30 at +246.284s, second reaches final 30 +261.749s, final first-channel 30 to OFF 29.439s. FLimit HA ON throughout. Strong replication of D6 frequency preparation and ramp sequence; this is decoded HA history, not D7 raw proof. 

HA bounded native_frame_watch report ~17:30 CET: same session c9f251d96b1f41dfb840a749fd0c207d, accepted 18264, events 27, written_bytes 16700424, flushes 314, dropped=duplicates=adapter_errors=0, gaps=invalid=1, queue_high_water=1, state failed, error OSError: research capture quota reached, stop_reason null, last accepted frame wall 17:05:07.118 CET (after D7 OFF by ~49m). Cap 16 MiB worked; error state reflects quota handling, not a confirmed hardware or service fault. Active_window true when quota reached (not proof of active defrost). Service telemetry fresh R141/R241, Adaptive auto/ready/fault null. D7 is inside the recorded session timeline, but dense D7 payload coverage not yet verified; extract locally using previously tested pinned 720-bit scanner with EXPECTED_ON set to 2026-12-14 15:11:39 UTC in its scan function globals, compact output. No rearm, restart, deletion or new production code. Preserve complete capture for offline analysis; any future recorder revision needs new preflight and approval.

## D7 dense scan complete — repeatable approximately 90-second preparation sequence

Operator ran corrected pinned scanner 1837c01900cf89cb85c2a52b9bb3564413a0dc9c SHA256 1ab16a727f1fe791eba4102ba31bcfc2457f9dad773ea02fbe9982e901750672 against D7 using in-memory EXPECTED_ON override. Complete-line capture prefix 16,775,806 bytes SHA256 458149d21d68c8eb9f1cfb3770dbf54bdba53341f93078daced44f89fb36e7b7; 11550 unique stored rows, session c9f251d96b1f41dfb840a749fd0c207d. Native duration 276.081 s, onset uncertainty 1.032 s; all four banks 474 samples each and zero >2.5s gaps. All 45 register masks transcribed and popcount totals independently reconciled in docs/native-d7-evidence-2026-12-14.json (commit eff62315c24e6ff809b69ab8b35f6f4510e95056). D7: 84 pre, 51 onset, 144 active, 81 end, 102 post changed bits, 565 with no observed edges. Same 15 numerical registers change pre-phase as D6: 78 common bits, 9 D6-only, 6 D7-only, union 93. Extra D7 bits are R147 1810, R247 0800, R252 0008 and R253 0004, all numerical fields. No observed independent pre-defrost flag in either 120s window. R141 bit13, R156 bit4, R241 bit11 same onset/end masks. R155=0016 throughout, R150=0400/R151=0408 unchanged, supports hours/FLimit hypotheses but no independent reset/actuator proof. R245=0000/0001 and R246 max d677, onset/end masks consistent with packed EEV, but compact scan lacks paired value edges: no claim of 470 in every D7 ON sample. D7 output intentionally omitted candidate edges and counts, retains all masks. File prefix is only 1410 bytes below 16MiB cap. Quota reached after D7; preserve full local file; no rearm or restart.

New retrospective discovery in HA FACT-labelled history, no change to decoder: D6 40→38 at -89.154s, held 58.708s, then 30 at -30.446s; D7 40→38 at -88.489s, held 58.730s, then 30 at -29.759s. D2/D3 today 65→63 at -89.501/-89.199s, held 59.732/59.406s, then 30. Dec12 four further events have 40→38 at -88.817…-89.143s then 30 about -29…-30s. Earlier step may be part of native preparation rather than independent flag. Dec13 10:32 event includes 40→38→39→38 near -93…-90s; not counted in the following replay. D1/D4/D5 and some older events do not show this exact early step. Exploratory real-time-compatible rule: defrost OFF and fresh, previous >=35 Hz drops exactly 2 Hz to >30 Hz, remains there 40 observed seconds; issue candidate at +40s, expect ON within following 60s. Untruncated HA Recorder Dec12 entire day and Dec14 04:36–11:40 + 11:50–17:30, contiguous frequency intervals, fresh R241 and OFF coverage; 8/15 starts caught, 15 false alarms, 1 censored, true lead 48.489–49.501s. Dec12 4 hits/8 false/1 censored across 8 starts; Dec14 4 hits/7 false across 7 starts. No reliable standalone early predictor. 40→38 also occurs in normal modulation, including a 414s dwell, and 65→63 may be ordinary. Exact sequence reproducible but full 59s dwell is only known retrospectively, cannot use as earlier signal. Preserve the earlier >=35→30 detector as diagnostic; optional earlier phase only shadow hypothesis pending independent validation. No changes to production, settings, thresholds, or recorder.


## 18:14 CET — post-trial readback and independent cold-coil continuation

Plan f288587b2c301ed41057b67127631683. HA maintenance plan/info/report read 18:12–18:14 CET: applied, install_ok/co_restore_confirmed true, identical main and all 15 module hashes versus live baseline, same invocation e4bcaacae28a46ec914e701bb71b256c, service active. CO ON, CWU OFF, both frequency labels 40 Hz, defrost OFF, queue intentionally OFF/current=0, Adaptive auto/ready and no fault/pending/blocker. R141/R241 age 0/0.3s at 18:13:54.343. Fresh bounded report included NFW, confirming the previously documented quota termination, not a new failure: same session, accepted/events/bytes/flushes unchanged, last frame 17:05:07.118, age 4126.2s, source_fresh=false for stopped recorder only, worker CPU 68.792206s, stop_reason=null, state failed with quota OSError. No raw payload in HA report; operator's D6/D7 local scans remain evidence. At 18:14:05.997 resource snapshot RSS 70504448 B vs baseline 68861952 (+2.39%), threads 8 vs 7, CRC/short_frames zero, uptime 23010s, process write_bytes 27541504, lifetime extrapolation 103417133 B/day vs 30658799 baseline; includes earlier recording, not steady post-trial write rate. Do not rearm.

HA Recorder 17:00–18:10 CET, 14 separate untruncated 5-minute queries, all eight requested entities 100% coverage; 12 main windows and 2 follow-up windows. CO on/CWU off/defrost off throughout, both frequency labels 40 Hz, TDEF always <=0. Frozen 6.5/5.5 K thresholds silent in all 12 windows; no event in next two completed windows for any of the 12 (descriptive 10-minute horizon, subsequent follow-up censored). No new hit, missed event or false alarm. TDEF mean -1.517 at 17:05, -1.946 at 18:00, -2.391 at 18:10; independent approach 3.407 -> 3.846 -> 4.281 K, native 2.577 -> 2.976 -> 3.411 K, TAO bias -0.830 -> -0.870 -> -0.870 K. Last window endpoint trend TDEF -0.08 K/min. This is a gradual approach increase at unchanged frequency labels, not proof of ice or an OEM timer; at least 70 min cold running in this queried interval, not exact cumulative time since D7. No new defrost; no production/threshold changes or recorder restart.


## 19:16 CET — D8, two non-defrost ramps to 20 Hz and third prospective temperature miss

Plan f288587b2c301ed41057b67127631683. HA Recorder 18:00–19:10 CET, 14 separate five-minute queries without truncation, all eight required entities 100% time coverage. Twelve main windows plus two follow-ups. CO ON, CWU OFF throughout, no zero-frequency interval; FLimit GPIO and reported flag ON throughout separately queried 18:20–18:56. No direct observation of ice or verified internal OEM timer. Legacy FACT/FSET labels retained without assuming independent physical identification.

| End CET | TDEF C | TAO C | Independent C | Independent-TDEF K | TAO-TDEF K | TAO-independent K | TDEF endpoint trend K/min | FACT/FSET mean Hz |
|---|---:|---:|---:|---:|---:|---:|---:|---|
|18:05|-2.131|1.030|1.911|4.042|3.161|-0.881|-0.06|40/40|
|18:10|-2.391|1.020|1.890|4.281|3.411|-0.870|-0.08|40/40|
|18:15|-2.884|0.960|1.921|4.805|3.844|-0.961|-0.10|40/40|
|18:20|-3.481|1.000|1.947|5.428|4.481|-0.947|-0.12|40/40|
|18:25|-3.442|0.810|1.945|5.387|4.252|-1.135|0.42|30.901/31.067|
|18:30|-1.719|1.010|2.046|3.764|2.728|-1.036|0.30|33.412/33.358|
|18:35|-3.787|1.080|2.100|5.887|4.868|-1.020|-0.88|39.904/39.898|
|18:40|-3.727|0.850|2.090|5.817|4.577|-1.240|0.58|27.990/28.137|
|18:45|-2.554|1.000|2.129|4.683|3.554|-1.129|-0.50|34.919/34.954|
|18:50|6.112|2.207|2.190|-3.922|-3.905|0.017|8.82|68.635/67.593|
|18:55|4.073|5.540|2.226|-1.847|1.467|3.314|-7.88|32.484/32.439|
|19:00|-0.014|2.242|2.194|2.208|2.256|0.048|-0.34|40/40|
|19:05|-1.080|1.520|2.126|3.206|2.601|-0.605|0|40/40|
|19:10|-1.147|1.350|2.088|3.235|2.497|-0.738|0|40/40|

D8 HA Recorder exact edges 2026-12-14T17:45:00.930784Z to 17:50:03.114774Z (18:45:00.931–18:50:03.115 CET, 302.184 s). Onset-to-onset ~153m22s since D7. Continuous cold running lower bound 104m50.7s during 17:00–18:45 (9.272s TDEF>0); not a firmware timer, not all time since D7. Both frozen pilot thresholds silent in nine eligible cold-running mean windows through 18:45; maxima 5.887/4.868 K. In descriptive next-two-complete-window (10 min) evaluation, seven negative windows with no event, two negative windows followed by the same D8 onset, no positive alerts, one unique missed event per threshold (D6/D7/D8 prospective 0/3 detected). Do not count the two windows as separate events. Defrost and recovery windows excluded, including 19:10 which overlaps the end of the chosen 15-min descriptive recovery boundary by ~3 s. Subsequent outcomes censored. Exact five minutes pre-onset: TDEF -2.562, TAO 1.001, independent 2.129, differences 4.691/3.563 K, bias -1.128 K; mean FACT/FSET 34.950/34.985 Hz. Frequency modulation is a confounder, not evidence that a temperature threshold has been met.

New negative controls: FACT 40→38→36→34→32→30→28→26→24→22→20, first 30 at 18:22:32.705, 20 at 18:24:11.590 held to 18:26:02.164, back to 40 at 18:27:05.309; second descending ramp first 30 at 18:36:50.077, 20 at 18:38:29.986 held to 18:40:30.546, back to 40 at 18:41:33.335. No defrost during either ramp. D8 onset preceded by direct FACT 40→30 at 18:44:31.520 (29.411 s lead), FSET reaches 30 at 18:44:36.662. Both reach 80 during defrost despite FLimit ON; FACT reaches 30 at 18:49:32.237 (30.878 s before OFF), returns 40 at 18:54:00.429. Strict direct >=35→30 candidate hits D8; ordinary gradual 32→30 crossings do not qualify. A generic downward crossing of 30 is not specific: first ramp 22m28s before D8, second 8m11s before D8, neither followed by onset in 60s. Keep definitions and horizons separate, no threshold fitting. Possible pressure/temperature control or other causes of modulation not established.

Exact event-relative TAO bias pre -1.128 K, post 0–5 +3.291, 5–10 +0.032, 10–15 -0.607 K; post first-five-minute TAO max 6.6 C, TDEF max 40.7 C. Confirms transient local warming, not fixed calibration offset.

Maintenance plan/info/report read 19:12–19:16 CET: applied/install_ok/co_restore_confirmed true; exact main and all 15 module hashes match current baseline, unchanged invocation e4bcaacae28a46ec914e701bb71b256c, service active. CO ON/CWU OFF, queue OFF/current=0, both frequency labels 40, defrost OFF, Adaptive auto/ready and no fault/pending/blocker, latest R141/R241 age 0.1/0 s. Two bounded report reads omit defrost_trace; no fresh NFW counters, raw D8 frames or CRC/short-frame snapshot from these reports. Prior confirmed quota stop 17:05 remains historical evidence; D8 occurred after stop. Diagnostic stability latest sample RSS 71073792 B (~67.78 MiB vs baseline 65.67), threads 8 vs 7, daily write extrapolation 93584500 B vs 30658799 baseline; incomplete 30 samples/26475 s, max gap 927 s, includes earlier trial. No diagnostic warnings. No production/code/actuator/queue/permission/restart/baseline changes.


## 21:13 CET — five additional ramps to 20 Hz without defrost

Plan f288587b2c301ed41057b67127631683. Sources: HA Recorder seven untruncated ten-minute chunks 20:00–21:10 CET, eight required entities; separate untruncated history of FLimit GPIO/reported flag, preset, preset/FLimit/curve modes, heating curve value and FLimit threshold. All eight primary entities have 100% time coverage. CO ON, CWU OFF, defrost OFF, no compressor zero, FLimit ON, preset quiet, preset/FLimit/curve modes manual, curve 30.0 C, FLimit threshold -1.0 C throughout observed interval. No observed changes to these settings; not a claim that every possible input was unchanged. First two endpoints overlap previous run's follow-up; evaluate only once when aggregating. Legacy channel labels retained.

| End CET | TDEF C | TAO C | Independent C | Independent-TDEF K | TAO-TDEF K | TAO-independent K | TDEF endpoint trend K/min | FACT/FSET mean Hz |
|---|---:|---:|---:|---:|---:|---:|---:|---|
|20:05|-2.066|1.330|2.159|4.225|3.396|-0.829|-0.12|40/40|
|20:10|-2.694|1.370|2.200|4.894|4.064|-0.830|-0.12|40/40|
|20:15|-3.260|1.310|2.210|5.470|4.570|-0.900|0.08|35.486/35.627|
|20:20|-1.778|1.350|2.292|4.070|3.128|-0.942|0.38|29.461/29.427|
|20:25|-2.105|1.520|2.390|4.495|3.625|-0.870|-0.54|39.670/39.684|
|20:30|-3.426|1.360|2.420|5.846|4.786|-1.060|0.08|35.911/36.021|
|20:35|-1.790|1.460|2.461|4.251|3.250|-1.001|0.42|29.322/29.277|
|20:40|-2.318|1.620|2.482|4.800|3.938|-0.862|-0.54|40/40|
|20:45|-3.163|1.450|2.540|5.703|4.613|-1.090|0.48|30.181/30.332|
|20:50|-1.411|1.600|2.580|3.991|3.011|-0.980|0.10|33.923/33.855|
|20:55|-3.506|1.610|2.610|6.116|5.116|-1.000|-0.66|38.740/38.804|
|21:00|-1.977|1.510|2.663|4.640|3.487|-1.153|0.36|24.501/24.517|
|21:05|-2.386|1.800|2.724|5.110|4.186|-0.924|-0.34|40/40|
|21:10|-3.405|1.770|2.805|6.210|5.175|-1.035|0.54|29.884/30.028|

All 12 main windows qualify by mean TDEF<=0 and compressor running, neither frozen threshold fires, no onset within next two completed windows for any of the 12; 21:05/21:10 follow-ups themselves censored. No new hit/miss/false alarm for temperature thresholds; prospective unique event detection D6–D8 remains 0/3 for each. Running observed 70 min, cold running 68.936 min (not a firmware timer). New negative controls: FACT reaches 20 Hz at 20:15:25.128, 20:30:42.855, 20:44:01.564, 20:56:39.786 and 21:08:58.066. First four return to 40 at 20:18:12.014, 20:33:16.325, 20:47:02.882 and 20:59:53.437; fifth return not covered by closed windows, live 40/40 at 21:12:51. No defrost through 21:10; descending exact 32→30 crossings at 20:13:46.234, 20:42:21.657, 20:54:59.818 and 21:07:18.169 all have full subsequent 60s OFF coverage, while second ramp skips 30 in FACT (31→29). No direct >=35→30 event in this interval. Ramp to 20 repeats roughly every 12–15 min after first occurrence, with temporary coil warming and approach reduction; increasingly large peak approach despite rising independent temperature. Repeated ramps are not sufficient predictors of defrost and cannot be attributed to a specific OEM pressure/temperature control without independent evidence. Do not tune thresholds.

Live HA plan/info/report at ~21:12 CET: exact plan/digest applied, install_ok/co_restore_confirmed true, main and all 15 module hashes match baseline, invocation unchanged e4bcaacae28a46ec914e701bb71b256c, service active. CO ON/CWU OFF, queue OFF, 40/40, defrost OFF, Auto/ready and fault/pending/blocker clear, R141/R241 age 0.1/0.3s. RSS 72863744 B (69.49 MiB, +5.81% versus baseline 68861952 B), threads 9 vs 7, serial CRC/short_frames/write_failures/write_timeouts 0, reconnects 1, uptime 33736s, write_bytes 30760960 B, lifetime extrapolation 78781635 B/day including earlier trial, not steady post-trial consumption. Diagnostic warnings empty. Bounded report again omits defrost_trace; no fresh NFW counters or new raw frames. Prior quota termination remains confirmed historically; no rearm. No changes to production, settings, code, queue, permissions, baseline or schedule.

## 21:28 CET — five matched 40→20 Hz modulation windows

Read-only HA Recorder 20:00–21:28 CET, untruncated; five identified descending ramps start 20:12:38.616, 20:27:38.499, 20:41:13.650, 20:53:49.769, 21:06:00.899. First channel reaches 20 Hz at 20:15:25.128, 20:30:42.855, 20:44:01.564, 20:56:39.786, 21:08:58.066; return to 40 Hz at 20:18:12.014, 20:33:16.325, 20:47:02.882, 20:59:53.437, 21:12:28.206. Heating curve 30.0 C, FLimit ON, preset quiet throughout 20:00–21:28. No new defrost since D8. Compare time-weighted 60s immediately before 40→38 edge versus first 60s after reaching 20 Hz (all five entities have 100% coverage in these windows; 30s water history helpers are held values, not independent 1Hz samples).

| Ramp CET | TWI pre→low C | TWO pre→low C | Pd pre→low barg | Ps pre→low barg | TDEF pre→low C |
|---|---|---|---|---|---|
|20:12:38|30.60→30.84|33.55→32.35|20.81→19.64|5.96→6.51|-3.31→-1.51|
|20:27:38|30.34→30.47|33.25→32.03|20.65→19.40|5.91→6.55|-3.49→-1.31|
|20:41:13|30.15→30.25|33.00→31.94|20.55→19.27|5.80→6.49|-3.69→-1.72|
|20:53:49|30.03→30.17|32.75→31.72|20.39→19.19|5.80→6.44|-3.94→-1.87|
|21:06:00|29.90→30.00|32.60→31.56|20.33→19.09|5.79→6.43|-4.10→-1.93|

Across these five matched windows mean TWO 33.03→31.92 C, TDEF -3.706→-1.668 C (+2.038K), Pd 20.546→19.318 barg, Ps 5.852→6.484 barg. All five show coil warming, falling discharge pressure and rising suction pressure during lower frequency, with return-water temperature near 30 C and supply above curve before ramp. Supports ordinary modulation in response to thermal demand as a plausible explanation; does not establish trigger, intent to prevent frost, or a fixed TWO setpoint threshold (pre-ramp TWO falls 33.55→32.60 over five events). Check complete control context and matched no-ramp windows in future; no changes to controls or frozen predictors.

Live 21:28:06 CET: 8 defrost starts/completed, D8 OFF 18:50:03, defrost OFF, CO ON, FLimit ON, TDEF -4.5 C, TAO +2.1 C, independent +3.2 C (instantaneous approach 7.7K, not a five-minute warning), first/second frequency channels 32/32 Hz. HA maintenance plan applied, service active, all 15 module hashes and main match baseline, invocation unchanged, Adaptive auto/ready/fault null/pending false/blocker null, fresh R141/R241 age 0.1/0.3s. Bounded report omitted recorder summary again. Previous verified quota termination at 17:05, preserved D6/D7 journal, no raw D8 or later. Recommend targeted event-only capture redesign before another approved trial, retaining existing data. No production modification, restart, or change of thresholds.

## 2026-12-16 10:27 CET — Native Frame Watch v0.3 waiting for natural idle

The 15 December plan 96f86851 expired after 24 hours. HA maintenance staged the same [release](https://github.com/petec999/hpi/commit/aeeaaa34e81e9249b130495567b0dfbff50a0854) under plan b69437f0 at 10:23:54 CET. The independently recomputed plan digest matched the Pi readback. Only the creation time and plan ID changed within the immutable payload. The manifest and runtime SHA-256 values match the [tested release](native-frame-watch-v03-candidate.md). Only the diagnostic suffix differs from the v0.2 runtime.

HA Recorder shows both compressor channels at zero from 09:30:59 to 10:23:13 CET. The operator-approved HA queue started at 10:25:06 CET, after heating resumed. From 08:30 to 10:27 CET, CO stayed on, CWU and defrost stayed off. At 10:27 the queue had one active run, the plan was still `staged` and both channels read 40 Hz. Service active, invocation unchanged, main and all 15 embedded modules matched the v0.2 baseline. Adaptive was ready in Auto with no fault, pending command or activation blocker. R141/R241 were fresh.

The gateway returned the top-level `native_frame_watch` schema 3 field with `available=false` and `no_v03_summary`. Unified Audit was available. This confirms the new report format. The gateway file hash was not measured again. The nested v0.2 summary remained at 18,264 accepted frames and 16,700,424 bytes after quota exhaustion. The v0.3 trial had not started. Verify the service invocation, the installed module and increasing counters in one new session before reporting capture. Keep D6/D7 and the verified deployment baseline intact.

## 2026-12-16 10:55 CET — warm-coil negative control and idle TAO bias

HA Recorder 09:00–10:10 CET, seven 10-minute queries with allow_truncation=false; all eight required entities cover each of 14 five-minute windows completely. Main hour 09:00–10:00, next two closed windows through 10:10. CO ON, CWU OFF, defrost OFF throughout. First six windows continuously running (20–40 Hz), seventh includes the natural stop, last five main windows idle. TDEF never <=0 C (minimum 3.3 C); no qualifying cold-running windows, no temperature flags, and no new defrost event or evaluable event-level hit/miss/false alarm. Do not count warm or idle windows as valid negative controls for cold-running threshold performance. FACT/FSET remain channel labels, not independently verified semantics.

| End CET | TDEF C | TAO C | Independent C | TAO−outside K | outside−TDEF K | TAO−TDEF K | FACT/FSET Hz |
|---|---:|---:|---:|---:|---:|---:|---:|
|09:05|4.212|6.860|7.610|-0.750|3.398|2.648|33.857/33.850|
|09:10|4.818|6.830|7.634|-0.804|2.816|2.012|23.139/23.210|
|09:15|4.084|6.910|7.629|-0.719|3.545|2.826|35.858/35.909|
|09:20|4.884|6.900|7.659|-0.759|2.775|2.016|25.881/25.875|
|09:25|4.070|6.870|7.720|-0.850|3.650|2.800|32.256/32.391|
|09:30|4.627|6.960|7.751|-0.791|3.124|2.333|29.800/29.746|
|09:35|6.501|7.070|7.741|-0.671|1.240|0.569|7.558/7.703|
|09:40|7.801|8.279|7.776|0.503|-0.025|0.478|0/0|
|09:45|8.156|8.940|7.820|1.119|-0.336|0.783|0/0|
|09:50|8.139|9.270|7.820|1.449|-0.318|1.131|0/0|
|09:55|8.207|9.360|7.861|1.499|-0.346|1.153|0/0|
|10:00|8.187|9.410|7.851|1.559|-0.337|1.223|0/0|
|10:05|8.120|9.430|7.859|1.571|-0.261|1.310|0/0|
|10:10|8.025|9.340|7.900|1.440|-0.125|1.315|0/0|

TAO bias changed sign without any defrost: -0.791 K in the last fully running window, +0.503 K by 09:40, +1.571 K by 10:05. Independent temperature changed only +0.108 K between 09:30 and 10:05 window means, while TAO rose 2.47 K. Idle/airflow-related local thermal effects are a plausible confounder in addition to post-defrost warming; not a causal demonstration or justification for a fixed offset. Frozen thresholds unchanged.

Readback 10:55:30 CET: plan b69437f0c456f90eb5e327da8b4c1159 remains staged, digest matches, HA queue ON/current=1, CO ON, CWU/defrost OFF, 40/40 Hz. Service active, v0.2 main/invocation and all 15 embedded module hashes match pinned baseline a2194c3c9951917282e064fa6374d40a2d6367db, Auto/ready, fault/pending/blocker clear, R141/R241 age 0.2/0.1 s, unified_audit present. Top-level NFW schema 3 unavailable/no_v03_summary; v0.2 nested summary 18264 accepted, 16700424 written bytes, failed (historical quota). v0.3 not installed or recording. No new raw frames. Diagnostics retained 24h series last RSS 83775488 B vs old baseline 68861952 B (not an instantaneous OS measurement), 8 threads vs 7; 24h RSS growth 905216 B, write rate 22612603 B/day vs baseline 30658799; warnings empty, no new independent CRC/short-frame read. Do not attribute historical RAM increase to v0.3. No production, queue, controls, baseline or schedule changes.


## 2026-12-16 11:54 CET — v0.3 deployment verified; trial terminated prematurely with zero accepted frames

Read-only HA maintenance plan/info/report and entity template: plan b69437f0c456f90eb5e327da8b4c1159, digest matches approved immutable payload, queued 11:14:06.720, started 11:14:09.236, applied 11:16:53.436 CET. Actual main SHA-256 d41b0b3eb8dcadc15a734ec867b748e815ae5115398bf18128147aa35033eb8c, runtime 65a3c12b60a1aeb0bacfb1abd6abbcb4fb92e1d86bff157865cc85d8e0b29168; all other 14 module hashes match pinned baseline a2194c3c9951917282e064fa6374d40a2d6367db and current baseline blob e114ddccf3c85b6bf2cecd0555e258d0a61bcf70. Current ledger still describes v0.2 (historical), not the newly observed v0.3 production. New invocation bdb12ace7fa048fc82ddf688d61d79d1, service active. At 11:54:17 queue OFF/current=0, CO ON, CWU/defrost OFF, both channels 0 Hz; Auto/ready, no fault/pending/blocker, Unified Audit available. R141/R241 age 0.1/0.3 s then 0.1/0 s, fresh. No new gateway file checksum. Recorder independently shows natural stop FACT 11:12:23.260 and FSET 11:12:24.293, then maintenance-related unavailable interval and CO OFF at 11:14:11.079, CO restored ON at 11:15:43.291; no inference of continuous availability during restart.

Top-level native_frame_watch on both reports (11:54:26.230 and 11:54:37.952 CET) identical: schema 3, available true, diagnostic_only true, write_authorized false, session 448034d81c7c4e1c800bad2816c3c961, state complete, stop_reason source_stale, source_fresh false, accepted/dropped/invalid/duplicates/gaps/adapter_errors/completed/incomplete/queue_high_water all 0, written_bytes 257, active_window false. This is terminal early stop, NOT normal trial_duration and NOT evidence of successful capture. Cannot demonstrate running counter growth or any captured defrost, latest/pre_covered/bank_gaps/five phase masks absent; bounded response contains no full raw frames. Native telemetry is fresh now despite terminal recorder source_fresh false; startup timing is a hypothesis, actual trigger time and mechanism unverified. No rearm or restart. Storage diagnostic second report RSS 61661184 B (~58.8 MiB vs baseline 65.67), 7 threads vs 7, serial CRC/short_frames/write_failures/write_timeouts 0, reconnects 2, valid 27064; write_bytes 643072 over 2423 s (~22930838 B/day extrapolation, short uptime, not six-hour workload). RAM-only stability history reset by restart. Deployment verified; recorder function failed verification. Historical v0.2 baseline preserved, not overwritten with candidate or incomplete functional status.

HA Recorder 10:00–11:10 CET seven ten-minute queries allow_truncation=false, 100% time coverage for all eight required entities. Main 12 windows and two closed follow-ups; CO ON, CWU/defrost OFF throughout. Natural start FACT 10:23:13.929, FSET 10:23:17.023; warm coil throughout (minimum 1.8 C). No eligible cold-running window, no event or evaluable hit/miss/false alarm, thresholds unchanged. Channel labels retained. Endpoints 10:05/10:10 overlap earlier follow-up, do not double count.

| End CET | TDEF C | TAO C | Independent C | TAO−outside K | outside−TDEF K | TAO−TDEF K | TDEF endpoint trend K/min | FACT/FSET mean Hz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
|10:05|8.120|9.430|7.859|1.571|-0.261|1.310|-0.04|0/0|
|10:10|8.025|9.340|7.900|1.440|-0.125|1.315|0|0/0|
|10:15|8.028|9.350|7.900|1.450|-0.128|1.322|0.02|0/0|
|10:20|8.050|9.350|7.900|1.450|-0.150|1.300|0|0/0|
|10:25|7.276|9.310|7.920|1.390|0.644|2.034|-0.88|14.143/12.622|
|10:30|3.397|8.112|7.971|0.141|4.574|4.715|-0.34|40/40|
|10:35|3.636|7.260|7.961|-0.701|4.325|3.624|0.38|39.893/39.910|
|10:40|4.013|7.200|7.921|-0.721|3.908|3.187|0.12|33.506/33.505|
|10:45|4.965|7.240|7.944|-0.704|2.979|2.275|-0.16|24.319/24.288|
|10:50|3.880|7.280|7.969|-0.689|4.089|3.400|0.22|34.204/34.339|
|10:55|4.517|7.350|8.018|-0.668|3.501|2.833|-0.20|30.035/29.983|
|11:00|4.460|7.370|8.090|-0.720|3.630|2.910|0.32|28.749/28.889|
|11:05|4.487|7.450|8.125|-0.675|3.638|2.963|-0.28|34.031/33.985|
|11:10|4.729|7.430|8.129|-0.699|3.400|2.701|0.20|24.555/24.636|

Bias returned from +1.45 K during idle to -0.70 K after about 12 min from natural startup, independent outside change only 0.061 K between 10:20 and 10:35 means. Supports state-dependent bias without defrost; airflow causal mechanism unproven. No production, code, actuator, queue, permissions, baseline, threshold or schedule changes in this audit.


## 2026-12-16 12:55 CET — v0.3 early-stop code path and maintenance gap

Plan b69437f0c456f90eb5e327da8b4c1159. Read-only HA plan/info/report and entity template: applied unchanged; exact v0.3 main and runtime and all other 14 module hashes independently compared with pinned baseline a2194c3c9951917282e064fa6374d40a2d6367db (current and pinned baseline blob both e114ddccf3c85b6bf2cecd0555e258d0a61bcf70). Ledger remains historical v0.2. Invocation unchanged bdb12ace7fa048fc82ddf688d61d79d1, service active; queue OFF/current=0, CO ON, CWU/defrost OFF, FACT/FSET 40/40 at 12:54:41.937. At 12:55:54.447 Auto/ready, fault/pending/blocker clear, R141/R241 age 0.2/0.1s, unified_audit available. Top-level and nested NFW summaries agree with previous terminal session 448034d81c7c4e1c800bad2816c3c961: state complete, source_stale, accepted/invalid/dropped/duplicates/gaps/adapter_errors/completed/incomplete/queue_high_water=0, written_bytes=257. Newly observed nested counters adapter_skipped/throttled/queue_rows/ring_rows=0, last_frame_mono/wall/age=null, latest=null, worker_cpu_s=0.11775. No raw frames or event masks; not a successful 6h trial.

Read-only source review of the exact release aeeaaa34e81e9249b130495567b0dfbff50a0854: [integrated worker](https://github.com/petec999/hpi/blob/aeeaaa34e81e9249b130495567b0dfbff50a0854/research/native_frame_v03_integrated.py) initializes started=last_good=time.monotonic() before constructing Worker, stops with source_stale when now-last_good>90, and only refreshes last_good after accepting a row. There is no separate wait-for-first-valid-source phase. [Adapter](https://github.com/petec999/hpi/blob/aeeaaa34e81e9249b130495567b0dfbff50a0854/research/native_frame_adapter.py) starts once from the ordinary Adaptive tick; offers depend on cached Runtime.note path and running state. [Inherited producer](https://github.com/petec999/hpi/blob/aeeaaa34e81e9249b130495567b0dfbff50a0854/research/native_frame_watch.py) normally submits even invalid bank rows (valid=false); invalid and queue/adapter counters all zero and no last frame favor absence of processed offers over a sustained stream rejected as stale. Exact worker start, actual hook behavior and trigger time remain unobserved, so not proof of cause. At 12:55:54 report uptime 6100s implies process start about 11:14:14.447; HA FACT first available again 11:15:43.627, about 89.2s later (not a native-cache timestamp). This is close to the 90s source watchdog and supports startup race as a hypothesis. Proposed offline test only: startup with no cached frames followed by delayed valid bank offers, distinguish first-source waiting from loss after acquisition; retain bounded startup timeout, existing one-shot and resource guards. No patch/rearm/restart authorized here.

HA Recorder 11:00–12:10 CET, 7 ten-minute queries allow_truncation=false (max returned segments per entity/query 370), twelve main windows plus two closed follow-ups. Two maintenance windows deliberately excluded: 11:10–11:15 TDEF coverage 243.852s/300, FACT 243.853s, TAO 270.285s; 11:15–11:20 TDEF 256.375s, FACT 256.373s, TAO 239.714s. FACT/defrost unavailable ~99.8s from 11:14:03.85 to 11:15:43.63; no fill. Remaining 12 of 14 windows have >=99.93% coverage for all eight channels (11:50–11:55 TAO 299.817s); 10 of 12 main windows outside maintenance. TDEF min observed 3.3 C, no cold-running eligible windows, no evaluable threshold outcomes. No defrost observed where available, unknown within maintenance gap. Natural stop 11:12:23.260 FACT / 11:12:24.292 FSET, idle through 12:10 outside gap; start after 12:10 not covered by this analysis. CO/CWU context unchanged outside maintenance. 11:05 and 11:10 repeat earlier follow-up, not double counted.

| End CET | TDEF C | TAO C | Independent C | TAO−outside K | outside−TDEF K | TAO−TDEF K | TDEF trend K/min | FACT/FSET Hz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
|11:05|4.487|7.450|8.125|-0.675|3.638|2.963|-0.28|34.031/33.985|
|11:10|4.729|7.430|8.129|-0.699|3.400|2.701|0.20|24.555/24.636|
|11:15|excluded|excluded|excluded|—|—|—|—|—|
|11:20|excluded|excluded|excluded|—|—|—|—|—|
|11:25|7.853|8.979|8.200|0.779|0.347|1.126|0.02|0/0|
|11:30|7.947|9.300|8.210|1.090|0.263|1.353|0|0/0|
|11:35|7.838|9.220|8.212|1.008|0.374|1.382|-0.02|0/0|
|11:40|7.844|9.360|8.259|1.101|0.415|1.516|0|0/0|
|11:45|7.810|9.340|8.200|1.140|0.390|1.530|0|0/0|
|11:50|7.744|9.340|8.229|1.111|0.485|1.596|-0.02|0/0|
|11:55|7.733|9.430|8.229|1.201|0.496|1.697|0|0/0|
|12:00|7.779|9.500|8.260|1.240|0.481|1.721|0|0/0|
|12:05|7.673|9.300|8.270|1.030|0.597|1.627|-0.02|0/0|
|12:10|7.659|9.290|8.290|1.000|0.631|1.631|0.02|0/0|

Idle bias again increases from -0.699 K before stop to +1.240 K at 12:00, independent temperature +0.131 K; maintenance complicates this replication. No tuning. Channel labels retained. Resource check 12:55:54: RSS 63037440 B (~60.12 MiB) vs baseline 68861952 B; 8 threads vs 7; CRC/short_frames/write_failures/write_timeouts 0; lifetime write extrapolation 18043665 B/day vs 30658799, not a recorder workload comparison. No changes to HA/Pi, code, controls, queue, permissions, thresholds, baseline or schedule.


## 2026-12-16 13:55 CET — independent warm-coil restart replication

HA read-only plan/info/report and entity template: applied plan and digest unchanged; v0.3 main/runtime exact expected SHA-256, 14 other module hashes match pinned baseline a2194c3c9951917282e064fa6374d40a2d6367db (current and pinned baseline blob e114ddccf3c85b6bf2cecd0555e258d0a61bcf70); ledger still v0.2 historical. Invocation unchanged bdb12ace7fa048fc82ddf688d61d79d1, service active. At 13:54:12 queue OFF/current=0, CO ON, CWU and defrost OFF, FACT/FSET 0/0. At 13:55:15 Auto/ready, fault/pending/blocker clear, R141/R241 age 0.1/0s, unified_audit available. Two reports separated by ~54s confirm unchanged terminal NFW v0.3 session 448034d81c7c4e1c800bad2816c3c961, diagnostic only, complete/source_stale, source_fresh=false, accepted/completed/incomplete/dropped/invalid/duplicates/gaps/adapter_errors=0, written_bytes=257; no full frames, no latest or masks. Not a successful six-hour capture. RSS 64520192 B (61.53 MiB) vs baseline 68861952 B; 6 threads vs 7; CRC/short_frames/write_failures/write_timeouts 0; reconnects 2; 21906481 B/day extrapolated vs baseline 30658799, not representative of active recorder workload.

Recorder 12:00–13:10 CET seven ten-minute queries allow_truncation=false (max returned segments per entity/query 382); 100% time coverage all eight required entities. Twelve complete main windows plus two closed follow-ups. CO ON, CWU/defrost OFF throughout; natural start FACT 12:17:05.053, FSET 12:17:07.118, FACT observed running 2574.947 s in main hour (42 min 54.947 s), FSET 2572.882 s. Continuous running through 13:10. No cold-running eligible window (minimum instantaneous TDEF +1.0 C); no evaluable threshold hits, misses or false alarms; no defrost or defrost recovery. Startup mixed window excluded from stable-heating interpretation. 12:05 and 12:10 overlap earlier follow-up, not double counted.

| End CET | TDEF C | TAO C | Independent C | TAO−outside K | outside−TDEF K | TAO−TDEF K | TDEF trend K/min | FACT/FSET Hz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
|12:05|7.673|9.300|8.270|1.030|0.597|1.627|-0.02|0/0|
|12:10|7.659|9.290|8.290|1.000|0.631|1.631|0.02|0/0|
|12:15|7.625|9.250|8.365|0.885|0.740|1.625|-0.04|0/0|
|12:20|6.165|9.260|8.400|0.860|2.235|3.095|-0.64|23.326/21.924|
|12:25|2.885|8.051|8.390|-0.339|5.505|5.166|-0.30|40/40|
|12:30|3.735|7.550|8.390|-0.840|4.655|3.815|0.20|39.376/39.428|
|12:35|4.356|7.560|8.400|-0.840|4.044|3.205|0.04|27.270/27.287|
|12:40|3.885|7.650|8.400|-0.750|4.515|3.765|0.10|35.682/35.816|
|12:45|4.459|7.720|8.420|-0.700|3.961|3.261|-0.20|29.685/29.643|
|12:50|4.154|7.610|8.410|-0.800|4.256|3.456|0.28|29.827/29.958|
|12:55|4.258|7.710|8.410|-0.700|4.152|3.452|-0.22|33.034/32.969|
|13:00|4.563|7.680|8.410|-0.730|3.847|3.117|0.26|25.158/25.290|
|13:05|3.943|7.670|8.400|-0.730|4.457|3.727|-0.16|36.541/36.557|
|13:10|4.848|7.650|8.400|-0.750|3.552|2.802|-0.10|25.168/25.172|

Independent sensor nearly steady (12:15 to 12:30 means +0.025 K), whereas TAO bias changes +0.885 to -0.840 K within about 13 minutes after startup, a second warm-coil natural-start replication after 10:23. During subsequent running bias stays -0.70 to -0.84 K despite mean frequency channels 25–39 Hz; approach varies with modulation, no independent frequency-causality or label verification. Supports operating-state-dependent TAO offset, not proof of cause or frost. No forecast flags or censored flagged outcomes; thresholds frozen at independent >=6.5 K, native >=5.5 K under cold-running qualification. No production, queue, actuator, baseline, threshold or schedule changes. Prior terminal recorder failure unchanged.


## 2026-12-16 14:55 CET — warm-coil stop and TAO relaxation

Read-only HA plan/info/report and entity template: applied plan and digest unchanged; v0.3 main/runtime expected SHA-256, all other 14 modules match pinned baseline a2194c3c9951917282e064fa6374d40a2d6367db, current baseline same blob as pinned (e114ddccf3c85b6bf2cecd0555e258d0a61bcf70); ledger remains historical v0.2. Invocation unchanged bdb12ace7fa048fc82ddf688d61d79d1, service active. At 14:54:14 queue OFF/current=0, CO ON, CWU/defrost OFF, FACT/FSET 28/30. At 14:55:17 Auto/ready, fault/pending/blocker clear, R141/R241 age 0.1/0.2s, unified_audit available. Two reports ~53s apart agree: NFW schema 3, available, diagnostic-only/no write authorization, same terminal session 448034d81c7c4e1c800bad2816c3c961, complete/source_stale, source_fresh=false, accepted/dropped/invalid/duplicates/gaps/adapter_errors/completed/incomplete=0, written_bytes=257, latest=null, no full frames or masks. Not trial_duration. RSS 65515520 B (~62.48 MiB) vs baseline 68861952 B; 6 threads vs 7; CRC/short_frames/write_failures/write_timeouts 0; reconnects 2; 21560763 B/day extrapolated vs baseline 30658799, not active recorder workload. SSH reported non-post-quantum key exchange warning, return codes zero.

HA Recorder 13:00–14:10 CET seven ten-minute queries allow_truncation=false (max 385 segments per entity/query); twelve main closed windows and two follow-ups. All eight entities fully covered except brief unavailable/unknown interval at 13:38:56–58; worst window coverage 298.524/300 s (defrost), no gap filling. CO on/CWU and defrost off where observed, unknown in gap. FACT/FSET stop both 13:20:39.409; 1239.409 s running in main hour; observed cycle from previous natural start 12:17:05.053 (FACT) lasts 63 min 34.356 s. No restart observed through 14:10 outside gap; the current live reading at 14:54 is running, intervening start time not yet analyzed. Minimum observed TDEF +3.2 C; no cold-running eligible windows, no evaluable threshold hits/misses/false alarms or flags pending/censored. No observed defrost, no recovery from defrost. 13:05 and 13:10 duplicate previous follow-up and are not double counted.

| End CET | TDEF C | TAO C | Independent C | TAO−outside K | outside−TDEF K | TAO−TDEF K | TDEF trend K/min | FACT/FSET Hz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
|13:05|3.943|7.670|8.400|-0.730|4.457|3.727|-0.16|36.541/36.557|
|13:10|4.848|7.650|8.400|-0.750|3.552|2.802|-0.10|25.168/25.172|
|13:15|3.961|7.690|8.410|-0.720|4.449|3.730|0.18|34.249/34.383|
|13:20|4.616|7.720|8.420|-0.700|3.805|3.104|-0.26|28.727/28.672|
|13:25|6.768|7.820|8.410|-0.590|1.643|1.052|0.84|5.255/5.255|
|13:30|7.773|8.689|8.528|0.162|0.755|0.917|0.04|0/0|
|13:35|7.845|9.150|8.600|0.550|0.755|1.304|0.02|0/0|
|13:40*|7.783|9.171|8.600|0.571|0.817|1.388|-0.04|0/0|
|13:45|7.693|9.100|8.656|0.444|0.963|1.407|-0.04|0/0|
|13:50|7.601|9.110|8.700|0.410|1.099|1.509|0|0/0|
|13:55|7.613|9.190|8.734|0.456|1.121|1.577|0.04|0/0|
|14:00|7.552|9.120|8.749|0.371|1.198|1.568|-0.04|0/0|
|14:05|7.526|9.110|8.760|0.351|1.233|1.584|-0.02|0/0|
|14:10|7.355|8.840|8.668|0.172|1.314|1.485|-0.02|0/0|

* Partial observed coverage, excluded from clean context comparison. Natural stop transition window 13:20–25 excluded from stable heating comparison. Bias changes from -0.700 K at 13:20 to +0.550 K at 13:35, independent sensor +0.180 K, a 1.25 K bias shift within ~14 min after stop. Later idle bias declines as independent outside warms. During stable running bias -0.70 to -0.75 K across mean channel frequencies 25–37 Hz; no independent label or causal validation. This extends evidence of state-dependent offset without defrost and shows idle offset is not constant. Frozen thresholds unchanged. No production, queue, actuator, baseline, threshold or schedule changes.


## 2026-12-16 15:55 CET — third natural-start TAO replication

Read-only HA plan/info/report and template: expected plan applied, digest and v0.3 main/runtime hashes match, 14 other embedded modules independently compared against a2194c3c9951917282e064fa6374d40a2d6367db and all match. Current baseline same blob as pinned (e114ddccf3c85b6bf2cecd0555e258d0a61bcf70), ledger remains historical v0.2. Service active, invocation bdb12ace7fa048fc82ddf688d61d79d1 unchanged from prior check and different from v0.2. 15:54:20 queue off/current=0, CO on, CWU/defrost off, FACT/FSET 22/21. Reports 15:54:30 and 15:55:11 CET: Auto/ready, fault/pending/blocker clear, R141/R241 fresh (last 0/0.3 s), unified_audit available. Primary NFW schema 3 available, diagnostic-only/no writes, same session 448034d81c7c4e1c800bad2816c3c961, complete/source_stale, source_fresh=false; accepted/dropped/invalid/duplicates/gaps/adapter_errors/completed/incomplete all 0, written_bytes=257. Nested detail explicitly latest=null, events=0, no full frames, no masks or pre-coverage to assess; no valid six-hour trial. RSS 66396160 B (~63.32 MiB), 6 threads (7 at first read), CRC/short_frames/write_failures/write_timeouts 0, reconnects=2, 21560998 B/day extrapolated vs baseline 30658799; not active-recorder workload. SSH non-PQ warning unchanged; successful return codes.

HA Recorder 14:00–15:10 CET, seven 10-min queries allow_truncation=false (max 377 returned segments/entity/query), 12 main closed five-minute windows and two follow-up windows. All eight entities 300 s valid coverage per window. CO on, CWU/defrost off throughout. Natural FACT start 14:32:17.716, FSET becomes positive 14:32:20.805; preceding observed stop 13:20:39.409, idle ~71 min 38.3 s. Main hour FACT positive 1662.284 s, still running through 15:10, no defrost start/end or recovery observed. Minimum observed TDEF +0.6 C; zero cold-running eligible windows, no evaluable threshold hits/misses/false alarms or flagged censored outcomes. 14:05 and 14:10 overlap earlier follow-up, not double counted. Current report also identifies target_changed 28→29 C around 14:53:06 and context change around 14:57:13; do not treat affected windows as unchanged-control comparisons. No full historical setting audit performed; causal inference limited.

| End CET | TDEF C | TAO C | Independent C | TAO−outside K | outside−TDEF K | TAO−TDEF K | TDEF trend K/min | FACT/FSET Hz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
|14:05|7.526|9.110|8.760|0.351|1.233|1.584|-0.02|0/0|
|14:10|7.355|8.840|8.668|0.172|1.314|1.485|-0.02|0/0|
|14:15|7.348|8.850|8.630|0.220|1.282|1.502|0.02|0/0|
|14:20|7.368|8.860|8.590|0.270|1.222|1.492|0.02|0/0|
|14:25|7.381|8.810|8.560|0.250|1.178|1.429|-0.02|0/0|
|14:30|7.392|8.850|8.493|0.357|1.101|1.458|-0.02|0/0|
|14:35|6.049|8.670|8.434|0.236|2.385|2.622|-0.70|21.638/20.161|
|14:40|2.580|7.660|8.345|-0.685|5.765|5.080|-0.32|40/40|
|14:45|3.364|7.140|8.152|-1.012|4.788|3.777|0.24|39.500/39.551|
|14:50|3.845|7.120|8.100|-0.980|4.255|3.275|-0.04|29.555/29.565|
|14:55*|3.413|6.990|8.007|-1.017|4.595|3.577|0.12|34.965/35.092|
|15:00*|3.487|6.840|7.890|-1.050|4.403|3.353|-0.02|35.248/34.821|
|15:05|3.683|6.820|7.802|-0.982|4.119|3.137|-0.06|30.933/30.884|
|15:10|3.693|6.750|7.707|-0.957|4.014|3.057|0.22|29.455/29.600|

* Setting/context transition; startup window 14:30–35 and subsequent warm-up also not stable-control samples. Bias shifts +0.357 K at 14:30 to -1.012 K at 14:45, independent sensor -0.341 K, net bias change -1.369 K about 13 min after start. Third observed warm-coil start with negative shift, supporting state dependence rather than a fixed calibration offset. At constant 40 Hz in window ending 14:40 approach reaches 5.765 K independent / 5.080 K native, then declines as TDEF recovers; warm TDEF excludes both flags. Later bias near -1 K at mean frequency channels ~29–35 Hz, no independently verified frequency labels or causal frequency effect. Frozen pilot thresholds unchanged. No production, queue, actuator, baseline, threshold or schedule changes.


## 2026-12-16 16:55 CET — warm-coil stop and frequency comparison

Read-only HA maintenance plan/info/report and template confirm plan applied, same expected digest and main/runtime hashes, other 14 modules match pinned baseline a2194c3c9951917282e064fa6374d40a2d6367db. Current baseline blob e114ddccf3c85b6bf2cecd0555e258d0a61bcf70 unchanged; ledger still documents historical function-verified v0.2. v0.3 is installed but its recording function remains unverified/failed trial. Same new invocation as previous checks, service active; queue off/current=0, CO on, CWU/defrost off, FACT/FSET 0/0 at 16:54:14. Reports at 16:54:23 and 16:55:13 CET show Auto/ready, fault/pending/blocker clear, R141/R241 fresh (0.1/0.3 s), unified_audit available. Primary watch schema 3 available, diagnostic-only/no writes, same session, complete/source_stale, source_fresh=false; accepted/dropped/invalid/duplicates/gaps/adapter_errors/completed/incomplete all 0, written_bytes=257; nested events=0 and latest=null, no full frames, no masks or pre-coverage to assess. This is not trial_duration. RSS 67006464 B (63.90 MiB; -1855488 B vs previous baseline), 7 threads, CRC/short_frames/write_failures/write_timeouts 0, reconnects=2, 21431947 B/day extrapolated vs baseline 30658799 (~30.1% lower); not active-recorder workload. SSH non-PQ warning persists; successful return codes.

HA Recorder 15:00–16:10 CET, 10-minute ranges with allow_truncation=false (shorter fallback on limit), 12 main and two follow-up closed 5-min windows, all 8 entities full 300 s coverage. CO on, CWU/defrost off throughout. FACT positive 3448.010 s in main hour, falls to zero 15:57:28.010, FSET zero 15:57:29.039; prior observed FACT start 14:32:17.716, cycle ~85 min 10 s if uninterrupted as observed in consecutive windows. No defrost or defrost recovery. Minimum TDEF +1.9 C; zero cold-running eligible windows, no evaluable threshold hits/misses/false alarms or flagged censored outcomes; 15:05 and 15:10 repeat preceding follow-up, not double counted in cumulative evaluation. No full audit of historical settings; context change at 14:57:13 before this hour, no claim of unchanged controls. Trend is last minus first TDEF divided by five minutes.

| End CET | TDEF C | TAO C | Independent C | TAO−outside K | outside−TDEF K | TAO−TDEF K | TDEF trend K/min | FACT/FSET Hz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
|15:05|3.683|6.820|7.802|-0.982|4.119|3.137|-0.060|30.933/30.884|
|15:10|3.693|6.750|7.707|-0.957|4.014|3.057|0.220|29.455/29.600|
|15:15|3.564|6.770|7.610|-0.840|4.046|3.206|-0.260|34.439/34.395|
|15:20|3.976|6.700|7.546|-0.846|3.570|2.724|0.280|24.883/24.969|
|15:25|3.209|6.620|7.449|-0.829|4.240|3.411|-0.240|37.106/37.160|
|15:30|4.012|6.610|7.428|-0.818|3.416|2.598|-0.140|26.165/26.150|
|15:35|3.065|6.480|7.359|-0.879|4.294|3.415|0.240|33.246/33.397|
|15:40|3.502|6.380|7.260|-0.880|3.758|2.878|-0.240|30.724/30.648|
|15:45|3.436|6.310|7.190|-0.880|3.754|2.874|0.320|27.869/28.023|
|15:50|3.115|6.270|7.112|-0.842|3.997|3.155|-0.300|34.569/34.544|
|15:55|3.677|6.130|7.063|-0.933|3.386|2.453|0.200|24.084/24.144|
|16:00|4.209|6.190|6.954|-0.764|2.745|1.981|0.500|19.492/19.604|
|16:05|6.543|6.830|6.900|-0.070|0.357|0.287|0.080|0.000/0.000|
|16:10|6.832|7.680|6.880|0.800|0.048|0.848|0.040|0.000/0.000|

Second stop replication today: bias −0.933 K at 15:55 to +0.800 K at 16:10, +1.733 K around 12.5 min after stop; independent temperature −0.183 K, TAO +1.55 K. Distinguish this ordinary post-stop relaxation from post-defrost warm-up. Across 11 continuously running main windows before stop (including two previously reported follow-up windows, not additional independent samples), mean FACT 24.084–37.106 Hz, bias −0.982 to −0.818 K, independent approach 3.386–4.294 K, native approach 2.453–3.415 K. Descriptive Pearson r of mean FACT vs independent approach 0.873, native approach 0.918, bias 0.243; small serially dependent sample, changing weather, unverified frequency labels, and no causal inference. Approach varies with reported frequency even on warm coil, while bias is comparatively stable before stop. Frozen thresholds unchanged. No production, queue, actuator, baseline, threshold or schedule changes.


## 2026-12-16 17:55 CET — long idle TAO bias and natural restart

Read-only HA plan/info/report and entity template: applied plan and digest match expected, main and runtime match candidate, other 14/15 modules match pinned historical v0.2 baseline a2194c3c9951917282e064fa6374d40a2d6367db. Current baseline JSON blob e114ddccf3c85b6bf2cecd0555e258d0a61bcf70 and ledger blob 1b1ea2af8d3708c94fe129297b0e198f6bec4f0f still describe v0.2; retain this function-verified reference, v0.3 installation verified but recording failed. Invocation unchanged from previous post-install checks, service active. Template at 17:54:11 CET: queue off/current=0, CO on, CWU/defrost off, FACT/FSET 26/26. Auto/ready, fault/pending/blocker clear, fresh R141/R241 and preserved unified audit. Reports at 17:54:21 and 17:55:20 CET: primary watch available/schema 3, diagnostic only/no writes, same session complete/source_stale, source_fresh=false, accepted/dropped/invalid/duplicates/gaps/adapter_errors/completed/incomplete all zero, written_bytes=257; nested events=0 and latest=null, no accepted full frames or masks/pre-coverage/bank gaps to assess. Not trial_duration; zero captured events not evidence of no physical defrost by itself. Latest storage RSS 67624960 B (64.49 MiB, -1236992 B vs baseline), 6 threads, CRC/short_frames/write_failures/write_timeouts 0, reconnects=2, extrapolated writes 21469442 B/day (30.0% below baseline); inactive recorder, not active recording workload. SSH non-PQ warning persists, successful reads.

Recorder 16:00–17:10 CET, 14 separate closed 5-min queries, allow_truncation=false; 12 main and two follow-up windows, all eight required entities with full 300 s coverage. CO on, CWU/defrost off throughout. Natural FACT start at 16:58:41.669 CET; main-hour positive FACT 78.331 s; preceding stop 15:57:28.010, idle duration ~61 min 14 s. Minimum TDEF main hour +2.1 C, including follow-up +0.6 C. No cold-running eligible windows, no evaluable threshold hits/misses/false alarms or flagged censored outcomes. First two main rows repeat previous follow-up; do not double count. No full historical setpoint audit; startup and stabilization are not stable-control samples; reported current target 30 C and last target change at 17:22:18 (outside analyzed range). Trend last minus first TDEF divided by 5 min.

| End CET | TDEF C | TAO C | Independent C | TAO−outside K | outside−TDEF K | TAO−TDEF K | TDEF trend K/min | FACT/FSET Hz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
|16:05|6.543|6.830|6.900|-0.070|0.357|0.286|0.080|0/0|
|16:10|6.832|7.680|6.880|0.800|0.048|0.848|0.040|0/0|
|16:15|6.801|7.880|6.890|0.990|0.089|1.079|0.000|0/0|
|16:20|6.806|7.930|6.848|1.082|0.043|1.124|-0.020|0/0|
|16:25|6.794|7.950|6.861|1.089|0.066|1.156|0.000|0/0|
|16:30|6.813|8.060|6.820|1.240|0.007|1.247|0.000|0/0|
|16:35|6.830|8.150|6.741|1.409|-0.089|1.320|0.000|0/0|
|16:40|6.840|8.150|6.622|1.528|-0.218|1.310|0.020|0/0|
|16:45|6.762|8.090|6.580|1.510|-0.182|1.328|-0.020|0/0|
|16:50|6.729|7.950|6.520|1.431|-0.210|1.221|-0.020|0/0|
|16:55|6.665|7.870|6.440|1.430|-0.224|1.205|-0.020|0/0|
|17:00|6.174|7.830|6.387|1.443|0.213|1.656|-0.900|10.444/9.005|
|17:05|1.940|6.581|6.248|0.333|4.308|4.641|-0.240|40/40|
|17:10|1.689|5.320|6.169|-0.849|4.480|3.631|0.240|40/40|

Long idle extends previous observation: TAO bias peaks at +1.528 K in window ending 16:40 (~42.5 min after stop), rather than stabilizing at the earlier +0.800 K. At 16:40 independent temperature 6.622 C and TDEF 6.840 C, whereas TAO 8.150 C. Ordinary off-state relaxation/weather dependence, not post-defrost warm-up. Fourth warm-coil restart: bias +1.430 K in last fully idle window (16:55) to -0.849 K at 17:10 (~11 min after start), change -2.279 K; independent temperature -0.271 K, TAO -2.550 K. Constant reported 40/40 in both follow-up windows: independent approach rises 4.308→4.480 K while native falls 4.641→3.631 K, due to bias transition. Thus even same reported frequency can exhibit divergent approaches during startup; no independent label validation, causal mechanism or threshold retuning. No production, queue, actuator, baseline, threshold or schedule changes, no extra RS485 reads.


## 2026-12-16 18:55 CET — TAO / modulation after restart

Read-only HA plan/info/report and entity readback 18:54–18:55 CET: applied expected plan and digest, expected main/runtime SHA, 14 other embedded modules identical to pinned historical baseline; current baseline blob is still the identical historical v0.2 baseline (e114ddcc…), ledger still historical v0.2. Service active, invocation unchanged since v0.3 install, queue off/current=0, CO on, CWU/defrost off, indicated FACT/FSET 40/40, Auto/ready, no fault/pending/blocker, fresh R141/R241, unified audit available. Both reports show same v0.3 session, complete/source_stale, accepted=0, written_bytes=257, source_fresh=false, zero invalid/gaps/duplicates/dropped/adapter_errors/completed/incomplete. No full frame available from v0.3; nested latest=null, events=0, not evidence that real defrost never occurred. No mask/precoverage evidence. This is a prematurely stopped recorder, not a successful six-hour trial. RSS 68694016 B (65.51 MiB), threads 6 (7 in preceding read), CRC=0, short_frames=0, write failures/timeouts=0, extrapolated 21534306 B/day (~29.8% below historical base), uptime 27658 s. Recorder inactive; cannot infer active capture cost. No new recorder fault.

Recorder 17:00–18:00 CET, 12 consecutive closed 5-min windows plus 18:00–18:10 follow-up; seven ten-minute queries, allow_truncation=false, all eight entity series 300 s valid coverage per window. CO on, CWU and defrost off and indicated compressor running throughout 70 min. Min TDEF +0.6 C across main and follow-up, so neither frozen pilot rule eligible: no hits/early/misses/false alarms assessable, no defrost or defrost recovery. No new thresholds or training. First two windows ending 17:05 and 17:10 already tabulated in previous entry and not repeated here. Trend (last minus first TDEF)/5 min. The preceding start at 16:58:41 makes initial windows startup; reported hysteresis rejection target_changed 29→30 C at 17:22:18, therefore later modulation cannot be interpreted as a constant-setting controlled experiment. Full historical setpoint/service audit and independent FACT/FSET identification not performed.

| End CET | TDEF C | TAO C | Independent C | TAO−outside K | outside−TDEF K | TAO−TDEF K | TDEF trend K/min | FACT Hz | FSET Hz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|17:15|1.987|5.170|6.100|-0.930|4.113|3.183|-0.060|38.928|38.962|
|17:20|2.001|5.030|6.011|-0.981|4.010|3.029|0.040|33.109|33.161|
|17:25|2.329|5.040|5.912|-0.872|3.582|2.711|0.060|28.193|28.206|
|17:30|2.353|5.000|5.890|-0.890|3.536|2.646|0.020|28.000|28.000|
|17:35|2.319|5.130|5.835|-0.705|3.517|2.811|-0.020|28.000|28.000|
|17:40|2.281|4.940|5.790|-0.850|3.509|2.659|0.000|28.409|28.410|
|17:45|1.905|4.960|5.758|-0.798|3.853|3.055|-0.100|35.488|35.358|
|17:50|1.898|4.750|5.689|-0.939|3.791|2.852|0.080|31.631|31.648|
|17:55|2.281|4.820|5.630|-0.810|3.349|2.539|0.020|26.995|27.023|
|18:00|1.939|4.840|5.602|-0.762|3.663|2.901|-0.120|35.051|35.034|
|18:05|2.399|4.760|5.588|-0.828|3.189|2.361|0.080|26.342|26.365|
|18:10|1.746|4.700|5.560|-0.859|3.814|2.954|0.020|35.407|35.527|

Across ten main windows ending 17:15–18:00, bias ranged -0.981 to -0.705 K (mean -0.854 K), despite reported FACT means 26.995–38.928 Hz. At the two exact 28/28-Hz windows ending 17:30 and 17:35, bias -0.890 and -0.705 K; independent approaches 3.536 and 3.517 K, native 2.646 and 2.811 K. This supports an approximately negative running-state offset after startup in this interval, not a universal fixed correction. Exploratory Pearson r across these ten windows, FACT mean vs outside−TDEF 0.871, TAO−TDEF 0.927, bias -0.243; descriptive only, autocorrelation, setting-change confounding and unverified labels. No claim of independent frequency effect. No production, queue, actuator, baseline, threshold or schedule changes, no extra RS485 reads.


## 2026-12-16 19:55 CET — continuing warm-coil modulation, two Recorder gaps

Read-only HA plan/info/report and entity template at 19:54–19:55 CET: expected plan applied and digest match; expected main/runtime hashes, other 14 modules equal pinned a2194c3c9951917282e064fa6374d40a2d6367db. Current baseline SHA e114ddccf3c85b6bf2cecd0555e258d0a61bcf70 equals pinned; ledger SHA 1b1ea2af8d3708c94fe129297b0e198f6bec4f0f still historical function-verified v0.2. Service active, same new invocation bdb12ace7fa048fc82ddf688d61d79d1, queue off/current=0, CO on, CWU/defrost off, FACT/FSET 40/40, Auto/ready and fault/pending/blocker clear, fresh R141/R241 (0.2/0 s), unified audit available. Reports 19:54:25 and 19:55:07 show unchanged primary schema 3 available/diagnostic-only/no writes, same session 448034d81c7c4e1c800bad2816c3c961, complete/source_stale, source_fresh=false, accepted/dropped/invalid/duplicates/gaps/adapter_errors/completed/incomplete=0, written_bytes=257; nested events=0 and latest=null. No full frame captured or mask/precoverage evidence; premature failure, not trial_duration. RSS 69300224 B (66.090 MiB, +438272 B versus historical reference), 7 threads, CRC/short_frames/write_failures/write_timeouts 0, reconnects=2, extrapolated writes 21560401 B/day (29.676% below historical base), uptime 31252 s. Recorder inactive; active capture overhead unverified, RSS change alone does not establish a leak. SSH non-PQ warning on successful maintenance reads.

Recorder 18:00–19:10 CET, seven ten-minute queries allow_truncation=false (max 378 segments/entity/query), 12 main and two subsequent closed five-minute windows. No observed CO off, CWU on, defrost on or actual compressor zero; indicated FACT positive for 3597.778 s of main hour; unobserved 2.222 s not imputed. Brief unavailable intervals around 18:29:32 and 18:59:24; minima per-entity coverage 99.498% and 99.476% respectively. Means are weighted by each entity's valid duration, not common-overlap means; marked rows excluded from clean correlation comparison. Min observed TDEF +1.2 C main / +1.1 C with follow-up. Zero eligible cold-running windows, no evaluable threshold hits/early flags/misses/false alarms or flagged censored outcomes; cannot assert what happened in gaps. No recorded defrost or defrost recovery. No complete historical settings/service audit; FACT/FSET identities remain independently unverified. First two main rows already in prior entry, not repeated below; included in descriptive within-hour statistics only.

| End CET | TDEF C | TAO C | Independent C | TAO−outside K | outside−TDEF K | TAO−TDEF K | TDEF trend K/min | FACT/FSET Hz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
|18:15|2.128|4.610|5.468|-0.858|3.340|2.482|-0.120|30.776/30.717|
|18:20|1.986|4.610|5.400|-0.790|3.414|2.624|0.260|30.449/30.590|
|18:25|2.313|4.760|5.413|-0.653|3.101|2.447|-0.220|33.879/33.811|
|18:30*|2.453|4.790|5.448|-0.658|2.996|2.337|0.300|26.002/26.143|
|18:35|2.662|4.850|5.499|-0.649|2.837|2.188|-0.300|37.323/37.255|
|18:40|1.798|4.760|5.540|-0.780|3.742|2.962|0.000|38.690/38.752|
|18:45|2.449|4.760|5.480|-0.720|3.031|2.311|-0.020|28.053/28.060|
|18:50|1.865|4.710|5.482|-0.772|3.618|2.845|0.140|35.028/35.159|
|18:55|2.614|4.710|5.471|-0.761|2.857|2.096|0.140|29.171/29.120|
|19:00*|2.090|4.713|5.420|-0.708|3.330|2.622|-0.320|40.000/40.000|
|19:05|2.204|4.493|5.365|-0.872|3.162|2.290|0.260|25.884/26.035|
|19:10|2.280|4.360|5.226|-0.866|2.946|2.080|-0.240|38.618/38.566|

* Partial Recorder coverage; no gap filling. Trend is (last minus first valid TDEF)/5 min. Ten full-coverage main windows: TAO bias -0.859 to -0.649 K, mean -0.767 K. Descriptive Pearson r of reported FACT vs independent approach 0.426, native approach 0.544, bias 0.256. Compared with prior hours, approach-frequency association is not consistently strong; counterexample at 18:35 (37.323 Hz, independent approach 2.837 K) vs 18:10 (35.407 Hz, 3.814 K). Not independent samples; no causal claim or threshold retuning. No production, queue, actuator, baseline, threshold or schedule changes, no extra RS485 reads.


## 2026-12-16 20:55 CET — warm-coil continuation and RSS trend

Read-only HA plan/info/report and template 20:54–20:55 CET: expected plan applied, digest and candidate main/runtime hashes match, 14 other embedded modules unchanged against pinned a2194c3c9951917282e064fa6374d40a2d6367db (machine-compared). Current baseline blob e114ddccf3c85b6bf2cecd0555e258d0a61bcf70 equals pinned v0.2; ledger blob 1b1ea2af8d3708c94fe129297b0e198f6bec4f0f still historical function-verified v0.2. Service active, same new invocation as previous checks, queue off/current=0, CO on, CWU/defrost off, FACT/FSET 0/0 (idle at readback). Auto/ready, fault/pending/blocker clear, R141/R241 fresh (0.3/0.2 s), unified audit available, observer errors=0. Two reports at 20:54:30 and 20:55:06: primary watch available/schema 3, diagnostic only/no writes, same session complete/source_stale, source_fresh=false, accepted/dropped/invalid/duplicates/gaps/adapter_errors/completed/incomplete=0, written_bytes=257; nested events=0 and latest=null. No full frame captured or mask/precoverage/bank gap evidence; premature failure, not trial_duration. RSS 70086656 B (66.84 MiB, +1224704 B vs historical baseline, +786432 B vs preceding check), 7 threads, CRC/short_frames/write_failures/write_timeouts=0, reconnects=2, extrapolated writes 22309066 B/day (27.2% below historical base), uptime 34852 s. Recorder inactive; active capture overhead unverified, RSS rise alone does not establish a leak. SSH non-PQ warning persists on successful reads.

Recorder 19:00–20:10 CET, seven ten-minute queries allow_truncation=false (max 388 returned segments per entity/query), 12 main and two following closed five-minute windows. Indicated FACT positive for 3598.647 s in main hour; unobserved 1.353 s not imputed. CO on, CWU/defrost off whenever observed, no observed stop/start during the analyzed 70 min. Brief unavailable/unknown interval around 19:30:08, minimum coverage 298.491/300 s (99.497%) for defrost sensor; partial means weighted by each entity valid duration, not common-overlap means, excluded from clean correlation. Min TDEF +1.0 C, including follow-up; no cold-running eligible windows, no evaluable threshold hits/early flags/misses/false alarms or flagged censored outcomes; no observed defrost or defrost recovery. No complete historical settings/service audit; current report target 29 C with context change 20:40:34 outside analyzed interval, and idle at readback; not evidence of unchanged controls. FACT/FSET labels independently unverified. First two main rows already in previous note and not repeated; included in within-hour descriptive statistics only. Trend (last minus first valid TDEF)/5 min.

| End CET | TDEF C | TAO C | Independent C | TAO−outside K | outside−TDEF K | TAO−TDEF K | TDEF trend K/min | FACT Hz | FSET Hz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|19:15|1.581|4.350|5.190|-0.840|3.609|2.769|0.020|39.022|39.083|
|19:20|2.443|4.390|5.179|-0.789|2.736|1.947|-0.020|26.078|26.100|
|19:25|2.259|4.559|5.171|-0.611|2.912|2.301|0.040|40.000|40.000|
|19:30|1.860|4.610|5.230|-0.620|3.371|2.750|0.100|36.355|36.478|
|19:35*|2.632|4.712|5.279|-0.567|2.647|2.081|0.100|28.150|28.116|
|19:40|2.449|4.780|5.377|-0.597|2.928|2.331|-0.140|40.000|40.000|
|19:45|2.098|4.870|5.416|-0.546|3.317|2.771|-0.060|38.035|37.926|
|19:50|2.602|4.920|5.514|-0.594|2.913|2.318|0.300|26.608|26.766|
|19:55|2.832|4.960|5.590|-0.630|2.758|2.128|-0.260|37.167|37.126|
|20:00|2.012|4.860|5.580|-0.720|3.568|2.848|0.080|36.660|36.760|
|20:05|2.838|4.900|5.590|-0.690|2.752|2.062|0.160|28.178|28.146|
|20:10|2.585|4.850|5.610|-0.760|3.025|2.265|-0.220|39.828|39.835|

* Partial coverage, not imputed. Eleven complete main windows: TAO bias -0.872 to -0.546 K, mean -0.699 K. Descriptive Pearson r of reported FACT vs independent approach 0.279, native approach 0.381, bias 0.280. The running negative bias persists; two windows at exactly 40 Hz ending 19:25 and 19:40 show independent approach 2.912 and 2.928 K, native approach 2.301 and 2.331 K; no unique frequency-only correction. Small autocorrelated sample, not causal, not a threshold validation. No threshold retuning, production, queue, actuator, baseline or schedule changes, no extra RS485 reads.


## 2026-12-16 21:55 CET — final v0.3 trial verdict, stop-related TAO bias

Read-only HA plan/info/report and entity template at 21:54 CET, confirmed report/info at 21:55:35 CET. Expected plan applied, digest matches, finished 11:16:53 CET; live main d41b0b3e… and runtime 65a3c12b… match approved candidate, machine comparison against pinned baseline a2194c3c9951917282e064fa6374d40a2d6367db shows only runtime changed among all 15 embedded modules. Current baseline blob e114ddccf3c85b6bf2cecd0555e258d0a61bcf70 equals pinned v0.2, ledger blob 1b1ea2af8d3708c94fe129297b0e198f6bec4f0f remains historical v0.2. Neither changed. Service active, invocation bdb12ace7fa048fc82ddf688d61d79d1 distinct from pre-install, queue off/current=0, CO on, CWU and defrost off, FACT/FSET 40/40 at first readback; Auto/ready, fault/pending/blocker clear, fresh R141/R241 (0.2/0.1 s), unified audit available.

Final verdict: deployment verified; six-hour recording trial FAILED. Two reports separated by >60 s show same session 448034d81c7c4e1c800bad2816c3c961, primary available/schema 3/diagnostic-only/no writes, complete/source_stale, source_fresh=false, accepted/dropped/invalid/duplicates/gaps/adapter_errors/completed/incomplete=0, written_bytes=257. Nested detail events=0, latest=null, last frame timestamps null. No full frame captured, no event or five-mask/pre_covered/bank_gaps evidence; zero error counters are not evidence of healthy recording with zero samples. Not trial_duration nor size limit. Fresh ordinary telemetry does not establish freshness of the capture adapter source. No cause established by these reads. No restart/retry. RSS 70795264 B (67.52 MiB, +1933312 B / 2.81% versus historical baseline), HWM 74833920 B, 7 threads, CRC/short_frames/write_failures/write_timeouts=0, reconnects=2, extrapolated writes 22071878 B/day (28.0% below base), uptime 38481 s. RSS continued increasing since earlier checks, not proof of leak; inactive capture means active recording overhead unverified. Successful shell calls include persistent SSH non-PQ warning.

Recorder 20:00–21:10 CET: fourteen five-minute queries, allow_truncation=false; 12 main and two following complete windows, all 8 entities valid for 300 s per window. CO on, CWU/defrost off throughout. Indicated FACT positive for 2525.822 s in main hour, then zero from 20:42:05.822 CET (stop), 1074.178 s observed idle to 21:00; still idle through 21:10. Full preceding running duration and stop cause not established; adaptive context changed at approximately 20:40:34 per report, so do not treat as controlled constant-settings test. TDEF min +1.4 C; no cold-running eligible windows, no observed defrost or defrost recovery, no threshold flags or evaluable hits/early/misses/false alarms, no flagged censored outcomes. No retuning. FACT/FSET labels independently unverified. First two main rows already recorded in previous entry and not repeated; used in descriptive statistics. Trend = (last minus first valid TDEF)/5 min.

| End CET | TDEF C | TAO C | Independent C | TAO−outside K | outside−TDEF K | TAO−TDEF K | TDEF trend K/min | FACT/FSET Hz | Context |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
|20:15|2.770|4.830|5.600|-0.770|2.830|2.060|0.240|25.409/25.543|run|
|20:20|2.548|4.730|5.562|-0.832|3.014|2.182|-0.280|38.806/38.779|run|
|20:25|2.010|4.660|5.464|-0.804|3.454|2.650|0.180|35.437/35.571|run|
|20:30|3.214|5.040|5.501|-0.461|2.287|1.826|0.220|28.580/28.542|run|
|20:35|3.034|5.350|5.719|-0.369|2.686|2.316|-0.240|39.139/39.180|run|
|20:40|3.415|5.480|5.886|-0.406|2.472|2.065|0.300|25.037/25.150|run|
|20:45|4.707|5.870|6.093|-0.223|1.385|1.162|0.420|15.553/15.635|transition|
|20:50|6.754|6.940|6.240|0.699|-0.514|0.185|0.120|0/0|idle|
|20:55|7.169|7.910|6.379|1.530|-0.790|0.741|0.060|0/0|idle|
|21:00|7.277|8.350|6.468|1.882|-0.809|1.073|0.000|0/0|idle|
|21:05|7.271|8.620|6.567|2.053|-0.705|1.349|0.060|0/0|idle|
|21:10|7.356|8.780|6.600|2.180|-0.756|1.424|-0.020|0/0|idle|

Eight fully running windows: mean TAO bias -0.637 K, range -0.832 to -0.369 K; descriptive Pearson r of indicated FACT versus independent approach 0.534, native approach 0.600, bias -0.243 (small autocorrelated sample). Bias rises from -0.406 K in the last fully running window ending 20:40 to +2.180 K in the idle window ending 21:10 (~25 min after stop at window midpoint), difference +2.586 K, independent temperature increases 0.714 K across those windows. Further evidence against static TAO correction, not proof of mechanism. Keep running/idle/transition distinct and collect future cold-running evidence rather than fit thresholds to warm windows. No production, control, queue, threshold, baseline, ledger, or schedule changes, no extra RS485 reads.
