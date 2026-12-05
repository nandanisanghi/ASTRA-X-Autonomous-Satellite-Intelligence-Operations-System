# ASTRA-X evaluation (synthetic data)

Generated 2026-12-03 18:44:55 - 3 seeds x 2 severities (0.6, 1.0) per fault, 90 s fault ramp. Times are seconds after fault onset; 'threshold' is the fixed-limit onboard monitor.

| Fault | AI detected | Root cause found | Threshold detected | Median AI (s) | Median root cause (s) | Median threshold (s) | Median AI lead (s) | First diagnosis wrong |
|---|---|---|---|---|---|---|---|---|
| Payload electronics thermal runaway | 6/6 | 6/6 | 6/6 | 11.5 | 11.5 | 87.0 | 76.5 | 0 |
| Abnormal battery discharge (cell degradation) | 6/6 | 6/6 | 3/6 | 8.0 | 12.0 | 102.0 | 96.0 | 0 |
| Over-current on payload power bus | 6/6 | 6/6 | 0/6 | 10.0 | 11.0 | None | None | 0 |
| RF link degradation (fading / interference) | 6/6 | 6/6 | 6/6 | 30.5 | 30.5 | 80.5 | 50.5 | 0 |
| IMU gyroscope bias drift | 6/6 | 6/6 | 6/6 | 12.0 | 12.0 | 49.5 | 34.0 | 0 |
| Solar array string failure | 6/6 | 6/6 | 1/6 | 40.5 | 41.0 | 270.0 | 265.0 | 0 |

## False alarms on nominal runs

4410 nominal steps with random configuration changes.

| Monitor | Fraction of steps flagged | Separate false-alarm episodes |
|---|---|---|
| AI engine | 0.0000 | 0 |
| Fixed thresholds | 0.0032 | 10 |

## Concurrent (dual) faults

Second fault injected 30 s after the first; a fault counts as named if it is in the diagnosis list for >= 10 s. Both faults named in **15/15** cases; 0 cases also named a fault that was not injected.

| Pair | Both named | Spurious |
|---|---|---|
| overheat + comm_degradation | 3/3 | - |
| overheat + battery_drain | 3/3 | - |
| power_spike + gyro_drift | 3/3 | - |
| solar_panel + comm_degradation | 3/3 | - |
| battery_drain + gyro_drift | 3/3 | - |

## Robustness: spacecraft differs from its digital-twin model

Plant parameters: noise_scale 1.5, solar_scale 0.92, load_scale 1.06, capacity_scale 0.9, tau_scale 1.2, temp_bias 2.0. The twin keeps the nominal model and self-calibrates during a 600 s healthy commissioning window; corrections are then frozen.

Faults detected 18/18, root cause found 18/18, first diagnosis wrong 0. Nominal: 4410 steps, AI flag rate 0.0220, 2 AI false-alarm episodes (fixed thresholds: 18).

| Fault | Median AI (s) | Median root cause (s) |
|---|---|---|
| Payload electronics thermal runaway | 23.0 | 24.0 |
| Abnormal battery discharge (cell degradation) | 28.0 | 31.0 |
| Over-current on payload power bus | 20.0 | 21.0 |
| RF link degradation (fading / interference) | 31.0 | 31.0 |
| IMU gyroscope bias drift | 17.0 | 18.0 |
| Solar array string failure | 69.0 | 75.0 |

Caveat: the simulator generated both the training and the test data, so these figures show that the pipeline works end-to-end, not how it would perform on a real spacecraft. Validate on public telemetry (e.g. NASA SMAP/MSL) before making accuracy claims.
