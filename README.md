# ASTRA-X — Autonomous Satellite Intelligence & Operations System

**SIH26209 · Student Innovation · Space Technology (AICTE)**
*From reactive satellite monitoring to predictive, simulation-driven decision support.*

ASTRA-X is a working, modular **hardware-in-the-loop prototype**. It simulates a 6U-class CubeSat, monitors it with a physics-informed AI engine, predicts limit violations before they happen, adapts the downlink, and simulates corrective actions on a digital twin before asking an operator to approve them.

> **Scope:** ASTRA-X is a prototype that shows AI-assisted satellite operations can work. It is not a deployable flight system. All telemetry is simulated, optionally mixed with readings from real ESP32 sensors. Every action runs only in simulation. The model metrics come from synthetic data.

---

## Quick start

```powershell
pip install -r requirements.txt
python backend/main.py            # http://localhost:8000
```

Trained models ship in `backend/models/astra_models.joblib`, so the server is ready in a few seconds. If that file is deleted, the models are retrained in the background (about 1–2 min, including the LSTM). The dashboard shows a progress overlay meanwhile, and `/api/*` returns 503 until it is ready.
Open http://localhost:8000 and click **▶ Run demo scenario**. Set the speed to 5× for a faster demo.

The 3D digital twin loads Three.js from a CDN. With no internet, it switches automatically after 6 s to a built-in canvas renderer (`twin2d.js`) with the same status colours and labels. The whole system therefore runs offline.

Docker:

```powershell
docker build -t astra-x .
docker run -p 8000:8000 astra-x
```

---

## What the demo shows (SIH judging flow)

| Step | What happens | Where to look |
|---|---|---|
| 1 | Nominal operations. The telemetry matches the fault-free digital twin. | Mission Overview |
| 2 | At +20 s the **payload overheating** fault starts and grows over 120 s. | Thermal chart: measured vs twin |
| 3 | The **AI flags the anomaly about 10–20 s after onset**, while the payload is still ~34 °C and far from any limit. The root-cause classifier links the thermal, power and payload residuals to one cause. | AI alert, AI Health Analysis |
| 4 | The **forecast** propagates the twin under the diagnosed fault and predicts when the payload hits 65 °C. | AI Health → Predictive forecast |
| 5 | The **decision engine** simulates each candidate action for 180 s, checks power, thermal and attitude constraints, and ranks them. It recommends *Power down payload*. "Continue monitoring" is shown to break the 65 °C limit. | Decision Centre |
| 6 | At +95 s the **RF link degrades**. Adaptive ModCod steps down (16APSK → 8PSK → QPSK) using the *predicted* C/N0. The fixed 8PSK 2/3 baseline loses most of its frames. | Communication Intel |
| 7 | The operator approves the action. The twin re-simulates and the outcome is checked 60 s later (resolved / improved / not effective). Every step is logged. | Decision log, Mission History, report |

The onboard fixed-threshold alarm trips about **60–80 s later** than the AI in this scenario. That difference is the detection lead time, shown live in *AI Health → Detection lead time*.

---

## Architecture

```
Layer 1  Telemetry & sensors   simulator.py (EPS, thermal, ADCS, RF geometry, ramped faults)
                               + ESP32 node (DS18B20, INA219, MPU6050) via HTTP / MQTT
Layer 2  Processing & comms    engine.py: lock-step digital twin, validation, ingestion, SQLite history
Layer 3  AI intelligence       ai_engine.py: self-calibrating twin -> residuals -> Isolation Forest
                               anomaly score -> Random-Forest root cause + NNLS signature
                               decomposition (concurrent faults) -> severity estimate
                               -> hybrid forecast (physics hypothesis + NumPy LSTM) -> risk & health
                               lstm.py: dependency-free LSTM residual forecaster
                               comms.py: predictive adaptive ModCod / symbol-rate selection
Layer 4  Decision engine       decision.py: playbook -> twin simulation of each action ->
                               constraint check -> ranking -> approval policy -> outcome check
Layer 5  Mission control       FastAPI + WebSocket (2 Hz) -> web dashboard (6 screens, 3D/2D twin)
                               + Flutter operator app (mobile/)
Edge                           EdgeMonitor + ESP32 firmware: fixed thresholds, no ground link needed
```

### Core ideas

* **Physics-informed residuals.** A fault-free twin runs alongside the spacecraft. The AI looks at the *difference* between measured and expected telemetry, normalised by the learned noise. Orbital day and night, eclipse cooling and configuration changes are therefore not mistaken for anomalies. This is why the AI can flag a 2 °C deviation while a fixed threshold must sit above the normal range.
* **Multi-subsystem correlation.** The classifier looks at all residuals and their slopes together. "Temperature up + current up + voltage noisy" is attributed to one cause, payload thermal runaway, and not reported as three separate alarms.
* **Hypothesis-driven prediction.** The diagnosed fault and its estimated severity and growth rate are injected into a twin clone. Forecasts and decision simulations therefore account for the fault getting worse. The severity estimate uses lead compensation (residual + τ·d(residual)/dt), so slow thermal nodes do not hide a growing fault.
* **Risk-aware autonomy.** Actions are ranked by constraint violations first, then by safety, mission impact and data return. In *semi-autonomous* mode, only low-impact actions that cause no violations run automatically. Critical actions always require approval. Pending decisions are re-simulated every 10 s as the estimate improves.
* **Predictive link adaptation.** The C/N0 trend is extrapolated 20 s ahead. The engine picks the fastest ModCod / symbol rate that keeps ≥ 1 dB margin at the predicted channel quality, with hysteresis so it does not keep switching back and forth.
* **Concurrent faults.** Besides the classifier's top pick, the residual vector is decomposed by greedy non-negative least squares onto the learned signature of every fault. Robust weights are used, and channels that saturate are masked, for example the charge rate when the battery is full. A second cause is reported only if it explains a large part of the residual and persists for 4 s. If the classifier is unsure (out of distribution), the decomposition can provide the primary diagnosis. Decisions, forecasts and what-if all use the full set of diagnosed faults.
* **Self-calibrating twin.** A real spacecraft never matches its model exactly. During a commissioning window (600 s, declared healthy by the operator, restarted with *Recalibrate twin*), per-channel recursive least squares learns a bias/gain/lag correction for each channel and its real noise level. The anomaly forest's score baseline is learned again during this window. Afterwards the corrections are **frozen**, so a slowly developing fault cannot be learned away. Only the noise level keeps adapting: slowly, capped at 2× the trained noise, and paused during any anomaly.
* **LSTM residual forecaster.** A one-layer LSTM (32 units, about 14.7 k parameters) is written in NumPy, with analytic gradients checked numerically. It reads the last 30 s of twin residuals and predicts their change 5–120 s ahead. Added to a nominal twin propagation, it gives a purely data-driven forecast that needs no fault hypothesis. It is drawn next to the physics forecast. NumPy was used because PyTorch is blocked on the development machine, and the model is small enough for ground hardware without an ML runtime.
* **Fast, edge-friendly inference.** The trained forests are copied into plain arrays and evaluated in pure Python (about 1 ms instead of about 30 ms per call). The results are checked against scikit-learn at start-up.

---

## Screens

1. **Mission Overview:** health gauge, AI alert card (issue, observations, recommendation), orbit and ground link, subsystem risk, KPIs, thermal and power charts, event feed, hardware node status.
2. **AI Health Analysis:** anomaly score, root-cause probabilities, residual table (measured vs twin, z), four forecast charts with uncertainty bands and time-to-limit, AI vs threshold detection lead time, model card.
3. **Digital Twin:** 3D CubeSat coloured by subsystem status (wobbles with attitude error, dims in eclipse), twin vs spacecraft table, and a **what-if simulator** (any action × any fault hypothesis).
4. **Communication Intelligence:** link class, ModCod, Es/N0, margin, BER, throughput, buffer, ModCod ladder, adaptive vs fixed throughput and frame-error charts, delivered-data comparison.
5. **Decision Centre:** pending decisions with a ranked candidate table (predicted peaks, constraint check, safety, impact, score), approve or reject, candidate trajectory charts, decision log with verified outcomes, manual commands.
6. **Mission History:** persistent SQLite event log across sessions, filters, an HTML mission report and a telemetry CSV export.

The simulation panel on the left (simulator ground truth: fault injection, scenarios) also has **Plant vs twin** (*Matched* / *Model mismatch*) and **Recalibrate twin**, plus a live calibration status (commissioning countdown, or calibrated).

**Flutter app (`mobile/`):** live health, subsystem risk and concurrent diagnoses; pending decisions with ranked candidates and approve/reject (with a confirmation dialog); autonomy level, scenarios, fault injection and twin calibration. See `mobile/README.md` to generate the platform folders and run it.

---

## Hardware-in-the-loop

`firmware/esp32_astra/esp32_astra.ino` reads a DS18B20, an INA219 and an MPU6050 and sends JSON to `/api/ingest`. MQTT is also supported: set `USE_MQTT 1` in the firmware and `ASTRA_MQTT_HOST` on the server. The node runs its own fixed-threshold edge check and blinks the on-board LED when it trips.

The server records a baseline from the first 8 samples. After that, the **sensor's deviation is blended into the OBC temperature and gyro-Z channels**. Warm the DS18B20 with your fingers or rotate the board, and the AI flags a real physical anomaly.

No hardware? Use the emulator:

```powershell
python tools/esp32_emulator.py --heat-after 30
```

Wiring: DS18B20 data → GPIO4 (4.7 kΩ pull-up). INA219 and MPU6050 on I2C, SDA GPIO21 / SCL GPIO22.

---

## Evaluation

```powershell
cd backend
python evaluate.py --runs 3
```

This runs every fault at severities 0.6 and 1.0 over several seeds and orbit phases, plus long nominal runs with random configuration changes. It writes `reports/evaluation.md` and `.json` with:

* detection rate, median time-to-detect and time-to-root-cause for the AI vs fixed thresholds, and the AI lead time;
* how often the first diagnosis was wrong;
* false-alarm rate and number of false-alarm episodes on nominal data, for both monitors;
* **concurrent faults:** 5 fault pairs, with the second injected 30 s after the first. Reports whether both are named, and any spurious extra causes;
* **model mismatch:** the simulated spacecraft differs from the twin's model (noise ×1.5, solar −8 %, load +6 %, battery capacity −10 %, thermal lag +20 %, +2 °C bias). Reports detection and false alarms after self-calibration.

Latest run (`--runs 3`, synthetic):

| Case | Result |
|---|---|
| Single faults (6 types × 2 severities × 3 seeds) | 36/36 detected and root-caused, 0 wrong first diagnoses. Median detection 8–41 s after onset vs 50–270 s (or never) for fixed thresholds |
| Nominal, matched model (4410 steps, random reconfigurations) | AI 0 false-alarm episodes; fixed thresholds 10 |
| Concurrent faults (5 pairs × 3 seeds) | both causes named in 15/15, 0 spurious causes |
| Model mismatch, faults | 18/18 detected and root-caused, 0 wrong first diagnoses, median 17–31 s (solar array 69 s) |
| Model mismatch, nominal | AI **2** false-alarm episodes (2.2 % of steps); fixed thresholds 18. Without reconfigurations the same test gives 0, so the likely cause is that commissioning saw only one payload/TX configuration. Not yet fixed. |

LSTM hold-out (residual change, MAE; "transient" = windows where a fault is developing):

| Channel @ horizon | LSTM | Persistence | LSTM (transient) | Persistence (transient) |
|---|---|---|---|---|
| Payload temp @ 60 s | 1.15 °C | 1.53 °C | 3.50 °C | 7.21 °C |
| Payload temp @ 120 s | 2.70 °C | 2.60 °C | 7.54 °C | 12.52 °C |
| Battery temp @ 60 s | 0.44 °C | 0.61 °C | 1.47 °C | 2.85 °C |
| C/N0 @ 60 s | 0.54 dB | 0.62 dB | 1.73 dB | 2.38 dB |

The LSTM roughly halves the error while a fault is developing. Over all windows at 120 s it is about equal to persistence or slightly worse. This is why the physics hypothesis forecast remains the primary forecast, and the LSTM is a second opinion.

### Real spacecraft telemetry (NASA SMAP / MSL)

```powershell
python tools/validate_smap_msl.py --data datasets/smap_msl --spacecraft SMAP                      # LSTM + dynamic threshold
python tools/validate_smap_msl.py --data datasets/smap_msl --spacecraft MSL --threshold static   # comparison
```

The script runs the ASTRA-X data-driven detector on the public expert-labelled SMAP/MSL anomaly datasets (Hundman et al., KDD 2018; already downloaded to `datasets/smap_msl/`, 173 MB). It uses the NumPy LSTM next-step forecaster and smoothed errors, with a dynamic threshold (default) or a static threshold learned from the nominal training split. Neither uses labels. It reports event-level precision, recall and F1 in `reports/real_telemetry_*.md`. Those datasets have no physical model and anonymised channels, so the digital-twin half of ASTRA-X cannot be tested on them. Results (all 82 channels; labels identical to the official telemanom file; files verified against the mirror's git hashes; no parameter was tuned on the labels):

| Spacecraft | Detector | Threshold | TP | FP | FN | Precision | Recall | F1 |
|---|---|---|---|---|---|---|---|---|
| SMAP (55 ch) | NumPy LSTM | **dynamic (NDT) + pruning** | 47 | 13 | 22 | 0.78 | 0.68 | **0.73** |
| SMAP | NumPy LSTM | static (mean + 4σ) | 42 | 40 | 27 | 0.51 | 0.61 | 0.56 |
| SMAP | robust baseline | dynamic | 48 | 19 | 21 | 0.72 | 0.70 | 0.71 |
| SMAP | robust baseline | static | 35 | 77 | 34 | 0.31 | 0.51 | 0.39 |
| MSL (27 ch) | NumPy LSTM | **dynamic (NDT) + pruning** | 13 | 4 | 23 | 0.76 | 0.36 | **0.49** |
| MSL | NumPy LSTM | static | 18 | 32 | 18 | 0.36 | 0.50 | 0.42 |
| MSL | robust baseline | dynamic | 11 | 1 | 25 | 0.92 | 0.31 | 0.46 |
| MSL | robust baseline | static | 18 | 29 | 18 | 0.38 | 0.50 | 0.43 |

Dynamic thresholding (`--threshold ndt`, the default) uses the method of Hundman et al. with the paper's search range and pruning rule (z 2.5–12, p = 0.13). It cuts false alarms by 3–8× on both spacecraft. On SMAP the LSTM reaches F1 0.73, which approaches the published ≈ 0.8–0.85. On MSL it mostly trades recall for precision and is still well short. Feeding the command channels in each file into the LSTM as well (`--inputs all`, as the published model does) made it **worse**: SMAP F1 0.64 (13 → 38 false alarms) and MSL F1 0.47. With this small model and short training, the extra inputs seem to add noise rather than explain the telemetry. Telemetry-only therefore stays the default. The remaining gap is more likely due to model size and training: 16 units, 6 epochs, at most 4,000 windows per channel. The physics-twin residuals behind the synthetic results above cannot be applied to this anonymised data. Data source: the original S3 link now returns 403, so the files came from the research mirror in `imperial-qore/TranAD` (`data/SMAP_MSL`) and are stored in `datasets/smap_msl/` (git- and docker-ignored).

The fault classifier also reports its accuracy and macro-F1 on runs from seeds held out of training (see the model card).

**Honesty note.** The same simulator generates both training and test data, and the mismatch test only perturbs that simulator. These numbers show that the pipeline works end to end and tolerates a model that does not match exactly. They do *not* show how it would perform on a real spacecraft. Use the SMAP/MSL script above for a real-data figure.

---

## API (selection)

| Method | Path | Purpose |
|---|---|---|
| WS | `/ws` | 2 Hz state stream (backlog on connect) |
| GET | `/api/state`, `/api/meta`, `/api/model` | snapshot, metadata, model card |
| POST | `/api/fault` `{name, severity, ramp}` / `/api/clear` | fault injection (simulation) |
| POST | `/api/scenario/{demo,battery,power,adcs,solar,comms}` | scripted scenarios |
| POST | `/api/control` `{speed, paused, autonomy, adaptive_comms, hil_enabled}` | run control |
| POST | `/api/action` `{action}` | manual simulated command |
| POST | `/api/plant` `{preset: "mismatch" \| "matched"}` or `{params: {...}}` | make the simulated spacecraft differ from its twin |
| POST | `/api/recalibrate` | start a new twin commissioning window |
| GET | `/api/status` | model loading / readiness |
| GET/POST | `/api/decision/{id}`, `/approve`, `/reject`, `/resimulate` | decision workflow |
| POST | `/api/whatif` `{action, fault?, severity?, horizon, use_diagnosis}` | twin what-if |
| POST | `/api/ingest` | ESP32 telemetry |
| GET | `/api/history`, `/api/report`, `/api/telemetry.csv` | history, HTML report, CSV |

Faults: `overheat`, `battery_drain`, `power_spike`, `comm_degradation`, `gyro_drift`, `solar_panel`.

---

## Project layout

```
astra-x/
├── backend/
│   ├── main.py            FastAPI server, WebSocket, REST, report
│   ├── evaluate.py        benchmark: AI vs thresholds, false alarms, dual faults, model mismatch
│   ├── models/            shipped trained models (astra_models.joblib)
│   └── astra/
│       ├── simulator.py   CubeSat plant model + fault library + actions
│       ├── ai_engine.py   residuals, Isolation Forest, RF classifier, forecast, risk
│       ├── lstm.py        NumPy LSTM residual forecaster (gradient-checked)
│       ├── fastforest.py  low-latency tree inference (verified vs sklearn)
│       ├── comms.py       link model, DVB-S2 ModCods, predictive adaptation
│       ├── decision.py    playbook, twin simulation, constraints, approval policy
│       ├── engine.py      orchestration, HIL blending, scenarios, detection timing
│       └── history.py     SQLite event store
├── frontend/              index.html, app.js, charts.js, twin.js (Three.js), twin2d.js (offline), style.css
├── mobile/                Flutter operator app (health, decisions approve/reject, control)
├── firmware/esp32_astra/  ESP32 sensor node
├── tools/esp32_emulator.py, tools/validate_smap_msl.py
├── requirements.txt, Dockerfile
```

## Mapping to the proposal & roadmap

| Proposal item | Status in this build |
|---|---|
| Telemetry simulator with controllable faults | ✅ 6 faults, ramped severity, 6 scenarios |
| ESP32 sensor integration | ✅ firmware + HTTP/MQTT ingest + emulator |
| AI anomaly detection | ✅ self-calibrating twin residuals + Isolation Forest |
| Predictive maintenance / fault classification | ✅ RF root cause + concurrent-fault decomposition, severity & trend, time-to-limit |
| Time-series forecasting | ✅ physics hypothesis forecast + NumPy LSTM residual forecaster |
| Decision engine | ✅ simulate → constrain → rank → approve → verify |
| Communication intelligence | ✅ predictive ModCod/symbol-rate adaptation vs fixed baseline |
| Digital twin | ✅ lock-step, self-calibrating twin, 3D view (offline 2D fallback), what-if |
| Mission control dashboard | ✅ web (six screens) + Flutter operator app (source; not compiled here, as no Flutter SDK was available) |
| Edge deployment | ◐ fixed-threshold edge layer + dependency-free tree inference; full on-device ML is future work |
| Validation on NASA SMAP/MSL | ◐ pipeline ready (`tools/validate_smap_msl.py`); results need the dataset to be downloaded |

Planned extensions: TimescaleDB for long-term telemetry, GNU Radio for the physical layer, publishing SMAP/MSL results, and on-board (ESP32-class) inference of the anomaly model.
