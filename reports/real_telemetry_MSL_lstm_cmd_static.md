# ASTRA-X on real telemetry: MSL (lstm)

Channels 27 · labelled anomalies 36 · threshold mean + 4.0·std (train split, no labels)

| TP | FP | FN | Precision | Recall | F1 |
|---|---|---|---|---|---|
| 23 | 52 | 13 | 0.307 | 0.639 | 0.414 |

Event-level scoring as in Hundman et al. (KDD 2018). Physics twin not applicable to this anonymised data: this measures the data-driven detector only.
