# HaierPi Adaptive — experimental integrated preview

Opt-in anti-cycling supervision for existing HaierPi Stable 1.4.5 installations, with authenticated WWW v2, bounded online learning and read-only diagnostics.

**Current functional revision (2026-11-28):** [`1feaf0c7`](https://github.com/petec999/hpi/commit/1feaf0c7900012277917c541531e2f5263adc87c) — [Python 3.9/3.11 and Stable writer audit passed](https://github.com/petec999/hpi/actions/runs/46139881021). This is an experimental preview, not a production release. Physical acceptance of the latest version remains open.

## Install / update

On the HaierPi host, as root, only on a compatible existing installation:

```bash
REF=1feaf0c7900012277917c541531e2f5263adc87c
curl -fsSL "https://raw.githubusercontent.com/petec999/hpi/$REF/install-adaptive-preview.sh" -o /tmp/install-adaptive-preview.sh && bash /tmp/install-adaptive-preview.sh "$REF" --dry-run
```

Repeat with `--apply` after a successful dry-run and when a brief service restart is acceptable. The installer backs up modified files, checks fresh telemetry and attempts rollback on failure. Verify MQTT separately. No automatic remount or replacement of existing schedules and settings.

## WWW v2 (`/v2/`)

| Mode | Behaviour |
| --- | --- |
| Legacy | Original policy |
| Manual | User controls preset and FLimit |
| Shadow | Adaptive proposals only; legacy automation may still act |
| Auto | Experimental supervisor using the six preset/FLimit combinations |
| Experiment | Optional trials during stable heating or confirmed idle; three accepted cycles or six 30-minute windows per configuration |

Auto does not command compressor frequency, demand or water setpoint. It preserves native and priority protections. Saved Auto waits for two distinct fresh sets of frames and eligible normal CO before resuming after restart. Manual/Legacy selection cancels resume. Failed commands or prolonged telemetry loss may disarm to Manual.

The experiment has no calendar deadline. It restores the original combination on completion and selects Manual. Use **Test aktywny – rozpocznij / wznów** after a restart to continue from saved cycles and measurement windows. The experiment waits 15 minutes before collecting windows after a configuration change. A partial window and an in-flight cycle are held in memory.

## Diagnostics and data

- **Hysteresis rejection diagnostics:** current phase, blocker and rejected attempts by reason since service startup, without additional RS485 traffic. Strict cycles still require stable target and configuration. Frame timestamps and decoded values come from the same captured frame set.
- **Native threshold estimation:** empirical START near target −2 K (Twi/Two idle proxy); STOP near target +5 K (Two). Estimates require repeated stable observations; defaults remain when evidence is insufficient. Neither is a manufacturer-confirmed threshold. START/STOP ETA is a linear trend approximation shown only with recent stable samples in the matching context.
- **Last 24 hours:** read-only sampled compressor runtime, starts, CO, DHW, defrost, protection and missing-data coverage over 96 finished UTC quarters. No inference of power or energy. Storage is bounded, separate from the historical CO performance report.
- **Adaptive report:** `/v2/adaptive-report`, authenticated JSON and CSV, weather/target-matched Auto and Legacy groups, frequency-confirmed running time, continuous-operation KPIs, threshold samples and decision history.
- **Manual heating curve advice** is available in the Adaptive report under “Propozycje korekty krzywej”. It proposes one 1°C step for a 20°C room target. It uses the exact manual band, fresh room and outdoor readings, signed water-side heat and the configured cumulative electricity meter. It evaluates up to three completed local nights (22:00–07:00) per target and owner, requiring two nights with at least two sampled hours each. Increasing a target also requires evidence of spare compressor frequency and water reaching target. Advice starts with new observations, keeps the saved experiment, and never issues a curve command.
- **Krzywa przed i po** compares whole local days on either side of an observed manual curve edit. It reports the electricity meter delta and the measured minutes below 20°C at the primary indoor sensor. Pairs use similar outdoor mean (within 1°C), extremes (2°C), changed-band exposure (at least two hours on both days, within three hours), meter and sensor identity, Adaptive owner and day length. The change day and days with less than 98% coverage are excluded. Missing comfort time stays visible.
- When Home Assistant meter statistics are enabled, HaierPi reads the previous 28 days and the most recent completed January–February through the local Recorder API in bounded batches. It uses the HaierPi indoor, outdoor and heating curve statistics and the configured cumulative electricity meter. Historic hourly extrema give a range for minutes below 20°C. They remain labelled in the same report. Historical samples at the exact band and setpoint can contribute at most half a night to advice, after at least three historical dates, six night hours and two eligible native nights. History is stored on the host.
- **Heater A4A:** read-only status, observed starts/runtime and last 128 transitions. The experimental A04 writer and MQTT controls were retired after unsuccessful field switching. No replacement writer is enabled. Existing core service/protection logic remains intact.
- **Register Watch:** passive raw frame comparisons, known signals and candidate changes; last 256 events. No additional RS485 traffic or writes. R101 bit 7 selects TANK, not tank heater output. Independent tank-heater command and native DHW hysteresis parameter remain unresolved.
- **HA:** [dashboard updater](https://github.com/petec999/home-iot-telemetry/tree/main/home_assistant) displays A4A and counters, not a switch.

### Storage

| File in /opt/haier | Bound / dirty save interval |
| --- | --- |
| .adaptive-experiment-v1.json | Original configuration and session start; atomic on selection/completion; no automatic resume |
| .adaptive-curve-advice-v1.json | 21 days, up to 512 night/band/target/owner records, saved every 15 min when dirty |
| .adaptive-owner-v1 | Selected owner; atomic on selection |
| .adaptive-learning-two-v3.json | 1024 contexts, 512 KiB load cap; 30 min |
| .adaptive-hysteresis-v1.json | 128 cycles; 5 min |
| .adaptive-thresholds-v1.json | 24 samples per context, 1 MiB cap; 5 min |
| .adaptive-operation-v1.json | 100 quarter-hour buckets, 128 KiB cap; 30 min |
| .adaptive-report-v1.json | 90 UTC days / 2048 groups, 512 events, 2 MiB cap; 30 min |
| .adaptive-register-watch-v1.json | 256 events, 512 KiB cap; 30 min |
| .adaptive-heater-counter-v1.json | 128 transitions, 32 KiB cap; 30 min |

Data is sampled and bounded. Counters exclude gaps; they are not utility-meter readings. Unsaved observations may be lost on restart. A4A is a controller indication, not independently measured heater power. No raw household logs or historical HA data are uploaded or automatically imported.

## Further work

Hardware verification of Auto/learning and MQTT, evaluation of continuous run lengths versus Legacy, and read-only investigation of DHW. No savings claim or guarantee of continuous operation at minimum capacity.

- [Current handover](docs/ADAPTIVE_HANDOVER.md)
- [Cumulative research findings and empirical evidence (PL)](docs/RESEARCH_FINDINGS.md)
- [Earlier documentation and detailed evolution](https://github.com/petec999/hpi/blob/3d9ae8eda2c7419c241a5933df74716fbebdc50c/README.md)
- [Integrated preview guide (earlier design)](docs/INTEGRATED_ADAPTIVE_PREVIEW.md)
- [Stable and published releases](https://github.com/petec999/hpi#start-here)
- [Android preview](https://github.com/petec999/hpi/tree/feature/android-app/android-app)

Do not publish credentials or raw household telemetry.
