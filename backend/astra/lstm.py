"""Dependency-free LSTM (NumPy) for multi-horizon residual forecasting.

Why NumPy: it must run on modest ground hardware and on machines where large
ML runtimes are unavailable (PyTorch is blocked by policy on the dev machine),
and the model is small (one LSTM layer, 32 units).

The network reads the last WINDOW seconds of twin residuals (telemetry minus
fault-free digital twin) and predicts how each residual will *change* over the
next HORIZONS.  Added to a nominal twin propagation this gives a purely
data-driven forecast that needs no fault hypothesis - complementing the
physics/hypothesis forecast.  Gradients are verified numerically in
`gradient_check()`.
"""
from __future__ import annotations

import numpy as np

WINDOW = 30
HORIZONS = np.arange(5, 121, 5)  # seconds ahead


def slog(x):
    return np.sign(x) * np.log1p(np.abs(x))


def islog(y):
    return np.sign(y) * np.expm1(np.minimum(np.abs(y), 30))


def _sig(x):
    return 1.0 / (1.0 + np.exp(-np.clip(x, -30, 30)))


class LSTMForecaster:
    def __init__(self, n_ch: int, n_out: int, hidden: int = 32, seed: int = 0):
        """n_ch raw residual channels; the network sees 2*n_ch features per step."""
        rng = np.random.default_rng(seed)
        H = hidden
        n_in = 2 * n_ch
        self.H, self.n_in, self.n_out = H, n_in, n_out
        k = 1.0 / np.sqrt(H)
        self.p = {
            "Wx": rng.uniform(-k, k, (n_in, 4 * H)),
            "Wh": rng.uniform(-k, k, (H, 4 * H)),
            "b": np.zeros(4 * H),
            "Wy": rng.uniform(-k, k, (H, n_out)),
            "by": np.zeros(n_out),
        }
        self.p["b"][H:2 * H] = 1.0  # forget-gate bias
        self.scale_in = np.ones(n_ch)
        self.scale_out = np.ones(n_out)

    def _inputs(self, X):
        """(B,T,C) raw residuals -> log-compressed level + change relative to the latest sample."""
        Xs = X / self.scale_in
        return np.concatenate([slog(Xs), slog(Xs - Xs[:, -1:, :])], axis=2)

    # ----------------------------------------------------------------- core
    def _forward(self, X):
        p, H = self.p, self.H
        B, T, _ = X.shape
        h = np.zeros((B, H)); c = np.zeros((B, H))
        cache = []
        for t in range(T):
            x = X[:, t, :]
            z = x @ p["Wx"] + h @ p["Wh"] + p["b"]
            i, f, o = _sig(z[:, :H]), _sig(z[:, H:2 * H]), _sig(z[:, 2 * H:3 * H])
            g = np.tanh(z[:, 3 * H:])
            c_prev, h_prev = c, h
            c = f * c_prev + i * g
            tc = np.tanh(c)
            h = o * tc
            cache.append((x, h_prev, c_prev, i, f, o, g, tc))
        y = h @ p["Wy"] + p["by"]
        return y, h, cache

    def loss_and_grads(self, X, Y):
        p, H = self.p, self.H
        y, hT, cache = self._forward(X)
        diff = y - Y
        # Huber loss (delta = 1) in scaled units: robust to large transients
        ad = np.abs(diff)
        loss = float(np.mean(np.where(ad <= 1, 0.5 * diff ** 2, ad - 0.5)))
        dy = np.where(ad <= 1, diff, np.sign(diff)) / diff.size
        g = {k: np.zeros_like(v) for k, v in p.items()}
        g["Wy"] = hT.T @ dy
        g["by"] = dy.sum(0)
        dh = dy @ p["Wy"].T
        dc = np.zeros_like(dh)
        for x, h_prev, c_prev, i, f, o, gg, tc in reversed(cache):
            do = dh * tc
            dc = dc + dh * o * (1 - tc ** 2)
            di, dg, df = dc * gg, dc * i, dc * c_prev
            dz = np.concatenate([di * i * (1 - i), df * f * (1 - f), do * o * (1 - o), dg * (1 - gg ** 2)], axis=1)
            g["Wx"] += x.T @ dz
            g["Wh"] += h_prev.T @ dz
            g["b"] += dz.sum(0)
            dh = dz @ p["Wh"].T
            dc = dc * f
        return loss, g

    # ------------------------------------------------------------ training
    def fit(self, X, Y, epochs: int = 12, batch: int = 128, lr: float = 3e-3, seed: int = 0, log=None, scale_in=None):
        """X: (N, WINDOW, n_ch) raw residuals; Y: (N, n_out) raw residual deltas."""
        if scale_in is not None:
            self.scale_in = np.asarray(scale_in, float)
        else:
            self.scale_in = np.maximum(np.percentile(np.abs(X.reshape(-1, X.shape[-1])), 90, axis=0), 1e-3)
        self.scale_out = np.maximum(np.percentile(np.abs(Y), 90, axis=0), 1e-3)
        Xs, Ys = self._inputs(X), slog(Y / self.scale_out)
        rng = np.random.default_rng(seed)
        m = {k: np.zeros_like(v) for k, v in self.p.items()}
        v = {k: np.zeros_like(v_) for k, v_ in self.p.items()}
        step, hist = 0, []
        for ep in range(epochs):
            idx = rng.permutation(len(Xs))
            tot, nb = 0.0, 0
            for s in range(0, len(idx), batch):
                b = idx[s:s + batch]
                loss, g = self.loss_and_grads(Xs[b], Ys[b])
                step += 1
                gn = np.sqrt(sum(float(np.sum(x * x)) for x in g.values()))
                clip = min(1.0, 5.0 / (gn + 1e-12))
                for k in self.p:
                    gk = g[k] * clip
                    m[k] = 0.9 * m[k] + 0.1 * gk
                    v[k] = 0.999 * v[k] + 0.001 * gk * gk
                    mh, vh = m[k] / (1 - 0.9 ** step), v[k] / (1 - 0.999 ** step)
                    self.p[k] -= lr * mh / (np.sqrt(vh) + 1e-8)
                tot += loss; nb += 1
            hist.append(tot / max(nb, 1))
            if log:
                log(f"[ASTRA-X] LSTM epoch {ep + 1}/{epochs} loss {hist[-1]:.4f}")
        return hist

    def predict(self, window: np.ndarray) -> np.ndarray:
        """window: (WINDOW, n_ch) raw residuals -> (n_out,) raw deltas."""
        return self.predict_batch(window[None])[0]

    def predict_batch(self, X: np.ndarray) -> np.ndarray:
        out = []
        for s in range(0, len(X), 512):
            y, _, _ = self._forward(self._inputs(X[s:s + 512]))
            out.append(islog(y) * self.scale_out)
        return np.concatenate(out)

    def n_params(self) -> int:
        return int(sum(v.size for v in self.p.values()))


def gradient_check(seed: int = 1) -> float:
    """Max relative error between analytic and numerical gradients (should be < 1e-5)."""
    rng = np.random.default_rng(seed)
    net = LSTMForecaster(3, 4, hidden=5, seed=seed)
    X = rng.normal(size=(4, 6, 6)); Y = rng.normal(size=(4, 4)) * 0.3
    _, g = net.loss_and_grads(X, Y)
    worst = 0.0
    for k, P in net.p.items():
        for _ in range(6):
            ix = tuple(rng.integers(0, s) for s in P.shape)
            old = P[ix]
            P[ix] = old + 1e-6; lp, _ = net.loss_and_grads(X, Y)
            P[ix] = old - 1e-6; lm, _ = net.loss_and_grads(X, Y)
            P[ix] = old
            num = (lp - lm) / 2e-6
            worst = max(worst, abs(num - g[k][ix]) / max(1e-8, abs(num) + abs(g[k][ix])))
    return worst
