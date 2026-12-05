"""ASTRA-X AI intelligence engine.

Pipeline (runs every simulated second):

1. Physics-informed residuals - every telemetry channel is compared with the
   fault-free digital twin running in lock-step.  Residuals are normalised by
   the noise level learned during training (z-scores).
2. Isolation Forest - unsupervised anomaly detection on the joint residual
   vector (catches multi-channel patterns a per-channel threshold misses).
3. Random-Forest fault classifier - trained on labelled synthetic fault runs,
   it correlates residual patterns across subsystems to a probable root cause.
4. Severity estimation - projects residuals onto learned fault signatures.
5. Hybrid forecast - propagates a twin clone carrying the diagnosed fault
   hypothesis to predict trajectories and time-to-limit.
6. Subsystem risk scoring, health score and plain-language explanation.

All models are trained at start-up on simulator data (a few seconds).  Results
on synthetic data are NOT evidence of real-spacecraft accuracy.
"""
from __future__ import annotations

import math
import random
import time
from collections import deque

import numpy as np
from scipy.optimize import nnls
from sklearn.ensemble import IsolationForest, RandomForestClassifier
from sklearn.metrics import accuracy_score, classification_report, f1_score

from .lstm import HORIZONS, WINDOW, LSTMForecaster
from .fastforest import FastForestClassifier, FastIsolationForest, verify
from .simulator import FAULT_LIBRARY, ORBIT_PERIOD_S, Satellite, propagate

CHANNELS = [
    "temp_payload", "temp_battery", "temp_obc", "battery_voltage", "bus_current",
    "solar_power", "soc_rate", "gyro_z", "att_error", "cn0",
]
CH_META = {
    "temp_payload": ("Payload temperature", "°C"),
    "temp_battery": ("Battery temperature", "°C"),
    "temp_obc": ("OBC temperature", "°C"),
    "battery_voltage": ("Battery voltage", "V"),
    "bus_current": ("Bus current", "A"),
    "solar_power": ("Solar array power", "W"),
    "soc_rate": ("Battery charge rate", "%/min"),
    "gyro_z": ("Gyro Z rate", "°/s"),
    "att_error": ("Attitude error", "°"),
    "cn0": ("Downlink C/N0", "dB-Hz"),
    "soc": ("Battery state of charge", "%"),
}
STD_FLOOR = np.array([0.3, 0.3, 0.3, 0.02, 0.05, 0.8, 0.03, 0.03, 0.05, 0.5])

SUBSYSTEMS = {
    "power": ["battery_voltage", "bus_current", "solar_power", "soc_rate"],
    "thermal": ["temp_payload", "temp_battery", "temp_obc"],
    "adcs": ["gyro_z", "att_error"],
    "comms": ["cn0"],
    "payload": ["temp_payload", "bus_current"],
}
SUB_LABEL = {"power": "Power (EPS)", "thermal": "Thermal", "adcs": "Attitude (ADCS)",
             "comms": "Communications", "payload": "Payload"}

# Operational limits: warning / critical, direction, affected subsystems
LIMITS = {
    "temp_payload": {"warn": 50.0, "crit": 65.0, "dir": "high", "subs": ["thermal", "payload"]},
    "temp_battery": {"warn": 32.0, "crit": 40.0, "dir": "high", "subs": ["thermal", "power"]},
    "temp_obc": {"warn": 45.0, "crit": 55.0, "dir": "high", "subs": ["thermal"]},
    "soc": {"warn": 40.0, "crit": 25.0, "dir": "low", "subs": ["power"]},
    "battery_voltage": {"warn": 7.0, "crit": 6.8, "dir": "low", "subs": ["power"]},
    "bus_current": {"warn": 7.5, "crit": 8.5, "dir": "high", "subs": ["power", "payload"]},
    "att_error": {"warn": 2.0, "crit": 4.0, "dir": "high", "subs": ["adcs"]},
}
FORECAST_KEYS = ("temp_payload", "temp_battery", "soc", "battery_voltage", "bus_current", "att_error", "cn0")
FORECAST_HORIZON = 120
MODEL_VERSION = "astra-x-2.0"
# thermal / attitude time constants (s) used to lead-compensate lagging residuals
LEAD_TAU = np.array([25.0, 40.0, 30.0, 0, 0, 0, 0, 0, 15.0, 0])


def slog(x):
    return np.sign(x) * np.log1p(np.abs(x))


def breached(value: float, limit: float, direction: str) -> bool:
    return value >= limit if direction == "high" else value <= limit


class FeatureBuilder:
    """Turns (measured, expected) pairs into smoothed residual features."""

    def __init__(self, std: np.ndarray, alpha: float = 0.4):
        self.std = std
        self.alpha = alpha
        self.zs = None
        self.rs = None
        self.hist = deque(maxlen=11)
        self.rhist = deque(maxlen=6)

    def lead_residual(self):
        """Residual + tau * d(residual)/dt: estimates the steady-state offset early."""
        if len(self.rhist) < 2:
            return self.rs
        d = (self.rhist[-1] - self.rhist[0]) / (len(self.rhist) - 1)
        return self.rs + LEAD_TAU * d

    def push(self, meas: dict, exp: dict):
        r = np.array([float(meas[c]) - float(exp[c]) for c in CHANNELS])
        z = r / self.std
        if self.zs is None:
            self.zs, self.rs = z, r
        else:
            self.zs = self.alpha * z + (1 - self.alpha) * self.zs
            self.rs = self.alpha * r + (1 - self.alpha) * self.rs
        self.hist.append(self.zs.copy())
        self.rhist.append(self.rs.copy())
        slope = (self.zs - self.hist[0]) / max(1, len(self.hist) - 1)
        feat = np.concatenate([slog(self.zs), slog(slope * 10.0)])
        return r, z, feat


def _simulate(seed: int, steps: int, fault: str | None = None, sev: float = 1.0,
              inject_at: int = 100, ramp: float = 60.0, config_changes: bool = True):
    """Generate one labelled run: list of (measured, expected, true_severity)."""
    rng = random.Random(seed + 9001)
    sim, twin = Satellite(seed=seed), Satellite(noise=False)
    offset = rng.uniform(0, ORBIT_PERIOD_S)
    sim.t = twin.t = offset
    rows = []
    for i in range(steps):
        if config_changes and i > 0 and i % 150 == 0:
            a = rng.choice(["payload_on", "payload_on", "payload_off", "tx_low", "tx_normal", "tx_high"])
            sim.apply_action(a)
            twin.apply_action(a)
        if fault and i == inject_at:
            sim.inject(fault, sev, ramp)
        twin.soc = sim.soc
        m = sim.step(1.0)
        e = twin.step(1.0)
        rows.append((m, e, sim.fault_sev(fault) if fault else 0.0))
    return rows


class TwinCalibrator:
    """Self-calibrating digital twin (per-channel recursive least squares).

    Real plants never match their model exactly (sensor bias, panel efficiency,
    battery capacity, thermal lags).  For each channel the residual is modelled
    as  a + b*expected + c*d(expected)/dt  and fitted online with exponential
    forgetting during an operator-declared commissioning window (or after
    'recalibrate'); afterwards the corrections are held fixed, so a developing
    fault is never learned away.  It also tracks the
    residual noise level so a noisier-than-modelled sensor does not raise
    false alarms.
    """

    def __init__(self, std: np.ndarray, lam: float = 0.999, commissioning_s: float = 600.0):
        self.base_std = std.copy()
        self.lam = lam
        self.commissioning_s = commissioning_s
        self.center = np.zeros(len(CHANNELS))
        self.scale = np.ones(len(CHANNELS))
        self.reset(None)

    def set_scales(self, center, scale):
        self.center, self.scale = np.asarray(center, float), np.maximum(np.asarray(scale, float), 1e-6)

    def reset(self, t: float | None = None):
        n = len(CHANNELS)
        self.theta = np.zeros((n, 3))
        self.P = np.stack([np.eye(3) * (3 * s) ** 2 for s in self.base_std])
        self.var = self.base_std ** 2
        self.prev_e = None
        self.if_scores: list = []
        self.if_scale = None  # (p50, p99.9) of Isolation-Forest scores re-baselined during commissioning
        # None: no commissioning (twin trusted as-is); "start": begin a window at the next update
        self.calib_until = None if t is None else "start"
        self.updates = 0

    def regressors(self, e: np.ndarray) -> np.ndarray:
        de = np.zeros_like(e) if self.prev_e is None else e - self.prev_e
        return np.stack([np.ones_like(e), (e - self.center) / self.scale, de / self.scale * 10.0], axis=1)

    def correction(self, X: np.ndarray) -> np.ndarray:
        return np.einsum("ij,ij->i", X, self.theta)

    def update(self, X, r_raw, t, anomaly):
        if self.calib_until == "start":
            self.calib_until = t + self.commissioning_s
        commissioning = self.calib_until is not None and t < self.calib_until
        # Bias/gain/lag are learned ONLY in the operator-declared healthy commissioning window, so a
        # slowly developing fault can never be absorbed afterwards.  Outside it only the noise level
        # is tracked (slowly, capped at 2x the trained noise, and frozen on any anomaly).
        frozen = (not commissioning) and anomaly >= 10.0
        if not commissioning:
            if not frozen:
                resid = r_raw - self.correction(X)
                self.var = 0.999 * self.var + 0.001 * np.minimum(resid ** 2, 4 * self.base_std ** 2)
            return not frozen, False
        for i in range(len(r_raw)):
            x, P = X[i], self.P[i]
            Px = P @ x
            k = Px / (self.lam + x @ Px)
            self.theta[i] += k * (r_raw[i] - x @ self.theta[i])
            P = (P - np.outer(k, Px)) / self.lam
            tr = np.trace(P); cap = 3 * (3 * self.base_std[i]) ** 2
            self.P[i] = P * (cap / tr) if tr > cap else P
        resid = r_raw - self.correction(X)
        self.var = 0.995 * self.var + 0.005 * np.minimum(resid ** 2, 25 * self.var)
        self.updates += 1
        return True, True

    def in_commissioning(self, t: float) -> bool:
        return self.calib_until not in (None, "start") and t < self.calib_until

    def observe_if(self, score: float, t: float):
        """Collect anomaly-forest scores during commissioning; fix a new baseline when it ends."""
        if self.calib_until in (None, "start"):
            return
        if t < self.calib_until:
            self.if_scores.append(score)
        elif self.if_scores and self.if_scale is None:
            sc = np.array(self.if_scores[len(self.if_scores) // 2:])  # second half: calibration converged
            self.if_scale = (float(np.percentile(sc, 50)), float(np.percentile(sc, 99.9)))

    def std(self) -> np.ndarray:
        return np.maximum(self.base_std, np.sqrt(self.var))


def _simulate_multi(seed: int, steps: int, faults: list):
    """Like _simulate but with several faults: [(name, inject_step, severity, ramp)]."""
    rng = random.Random(seed + 9001)
    sim, twin = Satellite(seed=seed), Satellite(noise=False)
    sim.t = twin.t = rng.uniform(0, ORBIT_PERIOD_S)
    rows = []
    for i in range(steps):
        for name, at, sev, ramp in faults:
            if i == at:
                sim.inject(name, sev, ramp)
        twin.soc = sim.soc
        rows.append((sim.step(1.0), twin.step(1.0), 0.0))
    return rows


class AIEngine:
    def __init__(self):
        self.std = STD_FLOOR.copy()
        self.iforest: IsolationForest | None = None
        self.clf: RandomForestClassifier | None = None
        self.classes: list[str] = []
        self.signatures: dict[str, np.ndarray] = {}
        self.if_p50 = 0.4
        self.if_p995 = 0.55
        self.model_card: dict = {}
        self.lstm: LSTMForecaster | None = None
        self.reset_runtime()

    # ================================================================ training
    def train(self, log=print) -> dict:
        t0 = time.time()
        # 1. nominal runs -> residual noise model
        nominal_runs = [_simulate(s, 700) for s in range(1, 7)]
        R = np.array([[m[c] - e[c] for c in CHANNELS] for run in nominal_runs for m, e, _ in run])
        self.std = np.maximum(R.std(axis=0), STD_FLOOR)

        def features(run):
            fb = FeatureBuilder(self.std)
            out = []
            for m, e, s in run:
                r, z, f = fb.push(m, e)
                out.append((fb.zs.copy(), fb.rs.copy(), f, s))
            return out

        # 2. Isolation Forest on nominal smoothed residuals
        nom_feats = [x for run in nominal_runs for x in features(run)[15:]]
        Xn = slog(np.array([x[0] for x in nom_feats]))
        self.iforest = IsolationForest(n_estimators=100, random_state=0, contamination="auto", n_jobs=-1).fit(Xn)
        sc = -self.iforest.score_samples(Xn)
        self.if_p50, self.if_p995 = float(np.percentile(sc, 50)), float(np.percentile(sc, 99.9))

        # 3. labelled fault runs for classifier + signatures
        X, y, groups = [], [], []
        for x in nom_feats:
            X.append(x[2]); y.append("nominal"); groups.append(len(X) % 4)
        sig_acc = {f: [] for f in FAULT_LIBRARY}
        seqs = [(np.array([x[1] for x in features(run)]), k % 4) for k, run in enumerate(nominal_runs)]
        rng = random.Random(42)
        for fault in FAULT_LIBRARY:
            for sev in (0.4, 0.7, 1.0):
                for seed in range(4):
                    ramp = rng.uniform(40, 100)
                    run = _simulate(100 + seed * 13 + int(sev * 10), 380, fault, sev, 100, ramp,
                                    config_changes=False)
                    feats = features(run)
                    seqs.append((np.array([x[1] for x in feats]), seed))
                    for i, (zs, rs, f, s) in enumerate(feats):
                        if i < 15 or (0 < s < 0.2 * sev):
                            continue
                        X.append(f); y.append(fault if s > 0 else "nominal"); groups.append(seed)
                        if sev == 1.0 and s >= 0.999 and i > 100 + ramp + 80:
                            sig_acc[fault].append(rs)
        X, y, groups = np.array(X), np.array(y), np.array(groups)
        test = groups == 3
        self.clf = RandomForestClassifier(n_estimators=80, max_depth=14, class_weight="balanced",
                                          random_state=0, n_jobs=-1)
        self.clf.fit(X[~test], y[~test])
        pred = self.clf.predict(X[test])
        acc = accuracy_score(y[test], pred)
        f1 = f1_score(y[test], pred, average="macro")
        report = classification_report(y[test], pred, output_dict=True, zero_division=0)
        self.classes = list(self.clf.classes_)
        self.signatures = {f: np.mean(v, axis=0) for f, v in sig_acc.items() if v}

        self.model_card = {
            "trained_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "train_seconds": round(time.time() - t0, 2),
            "data": "Synthetic telemetry from the ASTRA-X simulator (not real spacecraft data)",
            "residual_noise_std": {c: round(float(s), 4) for c, s in zip(CHANNELS, self.std)},
            "isolation_forest": {"trees": 100, "nominal_samples": int(len(Xn)),
                                 "score_p50": round(self.if_p50, 4), "score_p99_9": round(self.if_p995, 4)},
            "fault_classifier": {
                "model": "RandomForest (80 trees, depth 14, balanced)",
                "samples": int(len(y)),
                "holdout_accuracy": round(float(acc), 4),
                "holdout_macro_f1": round(float(f1), 4),
                "per_class_f1": {k: round(v["f1-score"], 3) for k, v in report.items()
                                 if isinstance(v, dict) and k in self.classes},
                "note": "Held-out seeds of the same simulator; optimistic vs. real data.",
            },
            "forecaster": "Physics-informed: digital-twin propagation with diagnosed-fault hypothesis",
        }
        # 4. LSTM residual forecaster (also sees a few concurrent-fault runs)
        pairs = [("overheat", "comm_degradation"), ("battery_drain", "gyro_drift"), ("power_spike", "solar_panel")]
        for k, (fa, fb_) in enumerate(pairs):
            for seed in range(3):
                run = _simulate_multi(500 + 7 * k + seed, 380, [(fa, 100, 1.0, 80.0), (fb_, 160, 0.8, 60.0)])
                seqs.append((np.array([x[1] for x in features(run)]), seed))
        self.model_card["lstm"] = self._train_lstm(seqs, log)
        self.model_card["train_seconds"] = round(time.time() - t0, 2)
        self._build_fast(Xn, X)
        log(f"[ASTRA-X] models trained in {self.model_card['train_seconds']} s - "
            f"classifier holdout acc {acc:.3f}, macro-F1 {f1:.3f}")
        self.reset_runtime()
        return self.model_card

    def _train_lstm(self, seqs, log) -> dict:
        hz = HORIZONS.astype(int)
        Xtr, Ytr, Xte, Yte = [], [], [], []
        for R, grp in seqs:
            for t in range(WINDOW - 1 + 15, len(R) - hz[-1] - 1, 3):
                (Xte if grp == 3 else Xtr).append(R[t - WINDOW + 1:t + 1])
                (Yte if grp == 3 else Ytr).append((R[t + hz] - R[t]).reshape(-1))
        Xtr, Ytr, Xte, Yte = map(np.array, (Xtr, Ytr, Xte, Yte))
        # oversample windows where residuals are still evolving (fault onset/growth)
        C = len(CHANNELS)
        last = np.abs(Ytr.reshape(len(Ytr), len(hz), C)[:, -1, :])
        trans = (last > np.percentile(last, 90, axis=0) + 1e-6).any(axis=1)
        Xtr = np.concatenate([Xtr] + [Xtr[trans]] * 2)
        Ytr = np.concatenate([Ytr] + [Ytr[trans]] * 2)
        t0 = time.time()
        self.lstm = LSTMForecaster(C, len(hz) * C, hidden=32, seed=0)
        hist = self.lstm.fit(Xtr, Ytr, epochs=15, batch=256, lr=3e-3)
        pred = self.lstm.predict_batch(Xte).reshape(len(Xte), len(hz), C)
        true = Yte.reshape(len(Yte), len(hz), C)
        rep = {}
        for c in ("temp_payload", "temp_battery", "att_error", "cn0", "soc_rate"):
            ci = CHANNELS.index(c)
            for h in (60, 120):
                j = int(np.where(hz == h)[0][0])
                tv = true[:, j, ci]; e = pred[:, j, ci] - tv
                tr = np.abs(tv) > np.percentile(np.abs(tv), 80)
                rep[f"{c}@{h}s"] = {
                    "lstm_mae": round(float(np.mean(np.abs(e))), 3),
                    "persistence_mae": round(float(np.mean(np.abs(tv))), 3),
                    "lstm_rmse": round(float(np.sqrt(np.mean(e ** 2))), 3),
                    "transient_lstm_mae": round(float(np.mean(np.abs(e[tr]))), 3),
                    "transient_persistence_mae": round(float(np.mean(np.abs(tv[tr]))), 3)}
        log(f"[ASTRA-X] LSTM trained in {time.time() - t0:.1f} s on {len(Xtr)} windows (final loss {hist[-1]:.4f})")
        return {"model": f"LSTM 1x32 (NumPy, {self.lstm.n_params()} params), window {WINDOW} s, horizons 5-120 s",
                "train_windows": int(len(Xtr)), "test_windows": int(len(Xte)),
                "loss_curve": [round(h, 4) for h in hist], "holdout_residual_change": rep,
                "note": "Predicts how twin residuals change. Persistence = residual stays constant. "
                        "'Transient' = top 20 % of held-out windows by actual change (fault onset/growth)."}

    def _build_fast(self, X_if, X_clf):
        self.fast_if = FastIsolationForest(self.iforest)
        self.fast_clf = FastForestClassifier(self.clf)
        err = verify(self.iforest, self.fast_if, self.clf, self.fast_clf, X_if, X_clf)
        self.model_card["fast_inference_max_abs_error"] = err
        if err > 1e-6:
            raise RuntimeError(f"fast forest mismatch {err}")

    def save(self, path):
        import joblib
        joblib.dump({"version": MODEL_VERSION, "std": self.std, "iforest": self.iforest, "clf": self.clf,
                     "signatures": self.signatures, "p50": self.if_p50, "p999": self.if_p995,
                     "lstm": self.lstm,
                     "card": self.model_card}, path)

    def load(self, path) -> bool:
        import joblib, os
        if not os.path.exists(path):
            return False
        try:
            d = joblib.load(path)
            if d.get("version") != MODEL_VERSION:
                return False
        except Exception:
            return False
        self.std, self.iforest, self.clf = d["std"], d["iforest"], d["clf"]
        self.signatures, self.if_p50, self.if_p995 = d["signatures"], d["p50"], d["p999"]
        self.lstm = d.get("lstm")
        self.model_card = d["card"]
        self.classes = list(self.clf.classes_)
        rng = np.random.default_rng(0)
        self._build_fast(rng.normal(size=(50, len(CHANNELS))), rng.normal(size=(50, 2 * len(CHANNELS))))
        self.model_card["loaded_from_cache"] = True
        self.reset_runtime()
        return True

    # ================================================================ runtime
    def reset_runtime(self):
        self.fb = FeatureBuilder(self.std)
        self.anomaly = 0.0
        self.proba = None
        self.risk = {s: 0.0 for s in SUBSYSTEMS}
        self.sev_hist: dict = {}
        self.secondary_hits: dict = {}
        self.rs_hist = deque(maxlen=WINDOW)
        self.calib = TwinCalibrator(self.std)
        self.calib.set_scales(*self._expected_scales())
        self.calib_state = {"active": False, "commissioning": False, "updates": 0, "remaining_s": 0, "rebaselined": False}
        self._soc_full = False
        self.diagnosis = None
        self.diagnoses: list = []
        self.forecast = None
        self.last = {}

    def rebase(self):
        """Called when the operator resolves faults and the twin is resynced."""
        self.fb = FeatureBuilder(self.std)
        self.sev_hist.clear()
        self.secondary_hits.clear()
        self.rs_hist.clear()

    def _fit_weights(self) -> np.ndarray:
        """Per-channel weights for signature fitting.

        1/(noise + 15 % of the largest signature on that channel): signatures are
        steady-state averages, so large channels carry proportional model error.
        Channels that are saturated right now carry no information and get 0
        (battery charge rate is pinned at 0 while the battery is full).
        """
        if not self.signatures:
            return 1.0 / self.std
        smax = np.max(np.abs(np.stack(list(self.signatures.values()))), axis=0)
        w = 1.0 / (self.std + 0.15 * smax)
        if self._soc_full:
            w[CHANNELS.index("soc_rate")] = 0.0
        return w

    def _sev_estimate(self, fault: str) -> float:
        sig = self.signatures.get(fault)
        if sig is None or self.fb.rs is None:
            return 0.5
        w = self._fit_weights() ** 2
        den = float(np.sum(w * sig * sig))
        r = self.fb.lead_residual()
        return float(np.clip(np.sum(w * r * sig) / den, 0.0, 1.2)) if den > 0 else 0.5

    def _severity_trend(self, fault: str, t: float, sev: float) -> float:
        h = self.sev_hist.setdefault(fault, deque(maxlen=30))
        h.append((t, sev))
        if len(h) < 8:
            return 0.0
        ts = np.array([a for a, _ in h]); vs = np.array([b for _, b in h])
        return max(0.0, float(np.polyfit(ts, vs, 1)[0])) if np.ptp(ts) > 0 else 0.0

    def _make_diag(self, fault, prob, sev, slope, source):
        return {"fault": fault, "label": FAULT_LIBRARY[fault]["label"],
                "subsystem": FAULT_LIBRARY[fault]["subsystem"], "probability": round(float(prob), 3),
                "severity_est": round(float(sev), 3), "severity_slope": round(float(slope), 5), "source": source}

    def _decompose(self, seed: str | None) -> list[tuple[str, float, float]]:
        """Concurrent-fault decomposition by greedy weighted NNLS.

        Explains the lead-compensated residual as a non-negative mix of learned
        fault signatures.  Starting from the classifier's pick (if any), a fault
        is added only when it removes at least half of what is still unexplained
        and a clearly significant amount in absolute terms.
        Returns [(fault, severity, explained_fraction)] for faults beyond `seed`.
        """
        if not self.signatures or self.fb.rs is None:
            return []
        w = self._fit_weights()
        b = self.fb.lead_residual() * w
        total = float(b @ b)
        names = list(self.signatures)
        cols = {f: self.signatures[f] * w for f in names}
        chosen = [seed] if seed in cols and float(cols[seed] @ cols[seed]) > 0 else []

        def resid(fs):
            if not fs:
                return total, []
            coef, rn = nnls(np.stack([cols[f] for f in fs], axis=1), b)
            return rn ** 2, coef

        cur, _ = resid(chosen)
        out = []
        while len(chosen) < 3:
            best = None
            for f in names:
                if f in chosen or float(cols[f] @ cols[f]) <= 0:
                    continue
                r2, coef = resid(chosen + [f])
                gain = cur - r2
                if coef[-1] >= 0.15 and gain >= 9.0 and gain >= 0.5 * cur and (best is None or gain > best[1]):
                    best = (f, gain, float(coef[-1]), r2)
            if not best:
                break
            chosen.append(best[0])
            out.append((best[0], min(best[2], 1.2), best[1] / max(total, 1e-9)))
            cur = best[3]
        return out

    def _expected_scales(self):
        """Typical level/spread of each twin channel (fault-free run) for regressor scaling."""
        if getattr(self, "_scales", None) is None:
            tw = Satellite(noise=False)
            E = np.array([[tw.step(1.0)[c] for c in CHANNELS] for _ in range(int(ORBIT_PERIOD_S))])
            self._scales = (E.mean(axis=0), E.std(axis=0) + 1e-3)
        return self._scales

    def recalibrate(self, t: float):
        self.calib.reset(t)

    def update(self, meas: dict, exp: dict, comm: dict) -> dict:
        # self-calibrating twin: expected values corrected for learned bias/gain/lag
        e_vec = np.array([float(exp[c]) for c in CHANNELS])
        X = self.calib.regressors(e_vec)
        corr = self.calib.correction(X)
        exp = {**exp, **{c: float(e_vec[i] + corr[i]) for i, c in enumerate(CHANNELS)}}
        r_raw = np.array([float(meas[c]) for c in CHANNELS]) - e_vec
        active, comm_phase = self.calib.update(X, r_raw, float(meas["t"]), self.anomaly)
        self.calib.prev_e = e_vec
        self.fb.std = self.calib.std()
        cu = self.calib.calib_until
        self.calib_state = {"active": bool(active), "commissioning": bool(comm_phase), "updates": self.calib.updates,
                            "remaining_s": round(max(0.0, cu - float(meas["t"])), 0) if isinstance(cu, float) else 0,
                            "rebaselined": self.calib.if_scale is not None,
                            "max_correction": {c: round(float(corr[i]), 3) for i, c in enumerate(CHANNELS)
                                               if abs(corr[i]) > 2 * self.std[i]}}
        r, z, feat = self.fb.push(meas, exp)
        zs = self.fb.zs
        self.rs_hist.append(self.fb.rs.copy())
        self._soc_full = float(meas.get("soc", 0)) >= 99.0 or float(exp.get("soc", 0)) >= 99.0

        # --- anomaly score (Isolation Forest + residual magnitude)
        s_if = self.fast_if.score(slog(zs))
        t_meas = float(meas["t"])
        self.calib.observe_if(s_if, t_meas)
        p50, p999 = self.if_p50, self.if_p995
        if self.calib.if_scale:  # never more sensitive than the factory baseline
            p50, p999 = max(p50, self.calib.if_scale[0]), max(p999, self.calib.if_scale[1])
        if self.calib.in_commissioning(t_meas):
            if_comp = 0.0  # declared-healthy period: only gross residuals (z) may raise the score
        else:
            if_comp = float(np.clip(40.0 * (s_if - p50) / max(1e-6, p999 - p50), 0, 100))
        z_comp = float(np.clip((np.max(np.abs(zs)) - 3.0) * 8.0, 0, 100))
        self.anomaly = 0.65 * self.anomaly + 0.35 * max(if_comp, z_comp)

        # --- fault classification (root-cause correlation)
        if self.anomaly < 20:
            p = np.array([1.0 if c == "nominal" else 0.0 for c in self.classes])
        else:
            p = self.fast_clf.predict_proba(feat)
        self.proba = p if self.proba is None else 0.7 * self.proba + 0.3 * p
        ranked = sorted(((str(c), float(p_)) for c, p_ in zip(self.classes, self.proba)), key=lambda x: -x[1])
        top_fault = next(((c, pr) for c, pr in ranked if c != "nominal"), (None, 0.0))
        diag, diagnoses = None, []
        t_now = float(meas["t"])
        if self.anomaly >= 30:
            f0 = top_fault[0] if top_fault[0] and top_fault[1] >= 0.45 else None
            if f0:
                sev = self._sev_estimate(f0)
                diagnoses.append(self._make_diag(f0, top_fault[1], sev, self._severity_trend(f0, t_now, sev), "classifier"))
            # concurrent / out-of-distribution faults: signature decomposition, must persist 4 steps
            found = {f: (sv, frac) for f, sv, frac in self._decompose(f0)}
            for f in list(self.secondary_hits):
                if f not in found:
                    del self.secondary_hits[f]
            for f, (sv, frac) in found.items():
                self.secondary_hits[f] = self.secondary_hits.get(f, 0) + 1
                if self.secondary_hits[f] >= 4:
                    diagnoses.append(self._make_diag(f, min(0.99, frac), sv, self._severity_trend(f, t_now, sv),
                                                     "signature decomposition"))
            for f in list(self.sev_hist):
                if f not in {d["fault"] for d in diagnoses}:
                    del self.sev_hist[f]
            diag = diagnoses[0] if diagnoses else None
        else:
            self.sev_hist.clear()
            self.secondary_hits.clear()
        self.diagnosis = diag
        self.diagnoses = diagnoses

        # --- subsystem risk
        idx = {c: i for i, c in enumerate(CHANNELS)}
        raw_risk = {}
        for sub, chans in SUBSYSTEMS.items():
            zmax = max(abs(zs[idx[c]]) for c in chans)
            if sub == "comms":
                rz = float(np.clip((zmax - 2.5) * 8.0, 0, 60))
                if comm.get("available"):
                    rz = max(rz, float(np.clip(comm.get("per", 0) * 600, 0, 90)))
            else:
                # deviation alone means "anomalous" (warning band); critical needs a limit threat
                rz = float(np.clip((zmax - 2.5) * 10.0, 0, 60))
            raw_risk[sub] = rz
        limit_flags = []
        values = dict(meas)
        for ch, lim in LIMITS.items():
            v = float(values[ch])
            lr, why = 0.0, None
            if breached(v, lim["crit"], lim["dir"]):
                lr, why = 100.0, "critical limit exceeded"
            elif breached(v, lim["warn"], lim["dir"]):
                lr, why = 60.0, "warning limit exceeded"
            elif self.forecast and ch in self.forecast["ttl"]:
                ttl = self.forecast["ttl"][ch]
                if ttl.get("crit") is not None:
                    lr, why = 45.0 + 40.0 * (1 - ttl["crit"] / FORECAST_HORIZON), f"forecast to hit critical limit in {ttl['crit']:.0f} s"
                elif ttl.get("warn") is not None:
                    lr, why = 30.0 + 20.0 * (1 - ttl["warn"] / FORECAST_HORIZON), f"forecast to hit warning limit in {ttl['warn']:.0f} s"
            if lr > 0:
                limit_flags.append({"channel": ch, "value": round(v, 2), "risk": round(lr, 1), "why": why})
                for sub in lim["subs"]:
                    raw_risk[sub] = max(raw_risk[sub], lr)
        if not meas.get("payload_on"):
            raw_risk["payload"] = min(raw_risk["payload"], 40.0)
        for sub in SUBSYSTEMS:
            self.risk[sub] = 0.7 * self.risk[sub] + 0.3 * raw_risk[sub]

        max_risk = max(self.risk.values())
        mean_risk = sum(self.risk.values()) / len(self.risk)
        health = float(np.clip(100 - 0.7 * max_risk - 0.3 * mean_risk, 0, 100))
        status = "nominal"
        if max_risk >= 70:
            status = "critical"
        elif max_risk >= 35 or self.anomaly >= 40:
            status = "warning"

        # --- explanation
        obs = []
        order = np.argsort(-np.abs(zs))
        for i in order[:4]:
            if abs(zs[i]) < 3.0:
                break
            c = CHANNELS[i]
            name, unit = CH_META[c]
            obs.append(f"{name} {self.fb.rs[i]:+.2f} {unit} vs digital-twin expectation (z = {zs[i]:+.1f})")
        for fl in sorted(limit_flags, key=lambda f: -f["risk"])[:3]:
            name, unit = CH_META[fl["channel"]]
            obs.append(f"{name} {fl['value']} {unit}: {fl['why']}")
        flagged = [SUB_LABEL[s] for s, v in self.risk.items() if v >= 35]
        if len(diagnoses) > 1:
            obs.append("Concurrent faults: " + "; ".join(f"{d['label']} (sev {d['severity_est']:.2f})" for d in diagnoses))
        elif diag and len(flagged) >= 2:
            obs.append(f"Correlated anomalies across {', '.join(flagged)} attributed to one root cause "
                       f"(p = {diag['probability']:.2f})")
        if diag:
            issue = " + ".join(d["label"] for d in diagnoses)
        elif status != "nominal" and obs:
            issue = "Unclassified anomaly: " + CH_META[CHANNELS[order[0]]][0].lower() + " deviation"
        else:
            issue = None

        self.last = {
            "status": status,
            "health": round(health, 1),
            "anomaly_score": round(self.anomaly, 1),
            "if_component": round(if_comp, 1),
            "subsystems": {s: {"label": SUB_LABEL[s], "risk": round(v, 1),
                               "status": "critical" if v >= 70 else "warning" if v >= 35 else "nominal"}
                           for s, v in self.risk.items()},
            "residuals": [{"channel": c, "label": CH_META[c][0], "unit": CH_META[c][1],
                           "measured": round(float(meas[c]), 3), "expected": round(float(exp[c]), 3),
                           "residual": round(float(self.fb.rs[i]), 3), "z": round(float(zs[i]), 2)}
                          for i, c in enumerate(CHANNELS)],
            "probabilities": {c: round(float(pr), 3) for c, pr in ranked},
            "diagnosis": diag,
            "diagnoses": diagnoses,
            "calibration": self.calib_state,
            "issue": issue,
            "observations": obs,
            "limit_flags": limit_flags,
        }
        return self.last

    # ================================================================ forecast
    def hypothesis_model(self, sim: Satellite, twin: Satellite, diag: dict | None = None) -> Satellite:
        """Fault-free twin clone synced to the live state, carrying the diagnosed fault."""
        m = twin.clone()
        m.sync_state(sim)
        m.faults = {}
        if diag is None:
            diags = self.diagnoses
        elif isinstance(diag, list):
            diags = diag
        else:
            diags = [diag] if diag else []
        for diag in diags:
            sev, slope = diag["severity_est"], diag["severity_slope"]
            target = min(1.0, max(sev, sev + slope * FORECAST_HORIZON))
            if slope > 1e-4 and target > sev:
                ramp = target / slope
                m.faults[diag["fault"]] = {"start": m.t - sev / slope, "ramp": ramp, "target": target}
            else:
                m.faults[diag["fault"]] = {"start": m.t, "ramp": 0.0, "target": sev}
        return m

    def _lstm_forecast(self, sim: Satellite, twin: Satellite) -> dict | None:
        """Data-driven forecast: nominal twin propagation + LSTM-predicted residual evolution."""
        if self.lstm is None or len(self.rs_hist) < WINDOW:
            return None
        delta = self.lstm.predict(np.array(self.rs_hist)).reshape(len(HORIZONS), len(CHANNELS))
        nom_model = twin.clone(); nom_model.sync_state(sim); nom_model.faults = {}
        nom = propagate(nom_model, FORECAST_HORIZON, 5, FORECAST_KEYS)
        r0 = self.rs_hist[-1]
        out = {"t": nom["t"]}
        for k in FORECAST_KEYS:
            if k == "soc":
                ci = CHANNELS.index("soc_rate")
                rates = r0[ci] + delta[:, ci]  # %/min residual at each horizon
                extra, acc, prev = [], 0.0, r0[ci]
                for rt in rates:
                    acc += 0.5 * (prev + rt) * 5.0 / 60.0
                    prev = rt
                    extra.append(acc)
                out[k] = [round(float(np.clip(v + e, 0, 100)), 3) for v, e in zip(nom[k], extra)]
            else:
                ci = CHANNELS.index(k)
                out[k] = [round(float(v + r0[ci] + d), 3) for v, d in zip(nom[k], delta[:, ci])]
        return out

    def run_forecast(self, sim: Satellite, twin: Satellite) -> dict:
        m = self.hypothesis_model(sim, twin)
        traj = propagate(m, FORECAST_HORIZON, 5, FORECAST_KEYS)
        now = sim.t
        idx = {c: i for i, c in enumerate(CHANNELS)}
        bands = {}
        for k in FORECAST_KEYS:
            base = self.std[idx[k]] if k in idx else 0.4
            lo, hi = [], []
            for t, v in zip(traj["t"], traj[k]):
                h = t - now
                w = 2.0 * base * (1 + math.sqrt(h / 20.0)) + (0.02 * h if k == "soc" else 0)
                lo.append(round(v - w, 3)); hi.append(round(v + w, 3))
            bands[k] = {"lo": lo, "hi": hi}
        ttl = {}
        for ch, lim in LIMITS.items():
            if ch not in traj:
                continue
            res = {}
            for lvl in ("warn", "crit"):
                if breached(float(sim.out[ch]), lim[lvl], lim["dir"]):
                    res[lvl] = 0.0
                    continue
                for t, v in zip(traj["t"], traj[ch]):
                    if breached(v, lim[lvl], lim["dir"]):
                        res[lvl] = round(t - now, 1)
                        break
            ttl[ch] = res
        lstm_traj = self._lstm_forecast(sim, twin)
        self.forecast = {"t0": now, "traj": traj, "bands": bands, "ttl": ttl, "lstm": lstm_traj,
                         "hypothesis": [d["fault"] for d in self.diagnoses]}
        return self.forecast


class EdgeMonitor:
    """Onboard (edge) layer: lightweight fixed-threshold checks, no ML, no twin.

    This doubles as the 'traditional threshold monitoring' baseline used to
    measure the AI engine's detection lead time.
    """

    def __init__(self):
        self.tripped: dict[str, float] = {}

    def update(self, meas: dict) -> list[dict]:
        alarms = []
        for ch, lim in LIMITS.items():
            if breached(float(meas[ch]), lim["warn"], lim["dir"]):
                lvl = "critical" if breached(float(meas[ch]), lim["crit"], lim["dir"]) else "warning"
                alarms.append({"channel": ch, "label": CH_META[ch][0], "level": lvl,
                               "value": round(float(meas[ch]), 2)})
        if meas.get("link_visible") and float(meas["cn0"]) < 60.0:
            alarms.append({"channel": "cn0", "label": CH_META["cn0"][0], "level": "warning",
                           "value": round(float(meas["cn0"]), 2)})
        return alarms
