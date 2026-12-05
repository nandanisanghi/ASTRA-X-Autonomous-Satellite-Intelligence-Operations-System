"""Validate ASTRA-X anomaly detection on REAL spacecraft telemetry (NASA SMAP / MSL).

The public SMAP (Soil Moisture Active Passive satellite) and MSL (Curiosity rover)
datasets released with Hundman et al., "Detecting Spacecraft Anomalies Using LSTMs
and Nonparametric Dynamic Thresholding" (KDD 2018) contain expert-labelled
anomalies in real, anonymised telemetry.  This script runs the ASTRA-X
detector on them and reports event-level precision / recall / F1 using the
same scoring convention as that paper (a labelled anomaly is detected if any
flagged sequence overlaps it; flagged sequences overlapping nothing are false
positives).

Expected layout (the dataset's own layout, from github.com/khundman/telemanom):

    <data_dir>/train/<chan>.npy         (T, n_features) - column 0 is the telemetry value
    <data_dir>/test/<chan>.npy
    <data_dir>/labeled_anomalies.csv    chan_id, spacecraft, anomaly_sequences, class, num_values

Get it yourself (about 250 MB unpacked) following the instructions in that repository, then:

    python tools/validate_smap_msl.py --data path/to/data --spacecraft SMAP
    python tools/validate_smap_msl.py --data path/to/data --method robust   # fast baseline

Methods
  lstm   : the ASTRA-X NumPy LSTM forecaster (same code as the residual forecaster)
           trained per channel on the nominal 'train' split to predict the next value;
           prediction errors are EWMA-smoothed.  No labels are used for training or thresholds.
  robust : rolling-median residual with a MAD-based robust z-score (no training).

Thresholds
  ndt    : (default) nonparametric dynamic thresholding with anomaly pruning, as in
           Hundman et al. - a threshold is chosen per window of test errors, then weak
           sequences are pruned relative to the strongest nominal error.
  static : mean + k*std of the training-split errors.

Per-channel errors are cached in datasets/cache, so threshold variants re-run in seconds.

The digital twin cannot be used here: these datasets ship no physical model and
anonymise channel meanings, so this measures the data-driven half of ASTRA-X only.
Results are written to reports/real_telemetry_<spacecraft>_<method>_<threshold>.json/.md.
"""
from __future__ import annotations

import argparse
import ast
import csv
import json
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))
from astra.lstm import LSTMForecaster  # noqa: E402

WIN = 30


def load_labels(path):
    rows = []
    with open(path, newline="") as fh:
        for r in csv.DictReader(fh):
            rows.append({"chan": r["chan_id"].strip(), "spacecraft": r["spacecraft"].strip(),
                         "seqs": [tuple(map(int, s)) for s in ast.literal_eval(r["anomaly_sequences"])]})
    return rows


def ewma(x, alpha=0.05):
    out = np.empty_like(x)
    acc = x[0]
    for i, v in enumerate(x):
        acc = alpha * v + (1 - alpha) * acc
        out[i] = acc
    return out


def windows(x):
    """x: (T, F) with column 0 = telemetry.  Predict the next change of column 0 from the last WIN steps of all F."""
    X = np.lib.stride_tricks.sliding_window_view(x[:-1], WIN, axis=0).transpose(0, 2, 1)
    Y = (x[WIN:, 0] - x[WIN - 1:-1, 0])[:, None]
    return X.astype(float), Y.astype(float)


def score_lstm(train, test, epochs, seed=0):
    """train/test: (T, F).  F = 1 (telemetry only) or 1 + command channels."""
    F = train.shape[1]
    net = LSTMForecaster(F, 1, hidden=16, seed=seed)
    Xtr, Ytr = windows(train)
    if len(Xtr) > 4000:  # keep runtime bounded on long channels
        idx = np.random.default_rng(seed).choice(len(Xtr), 4000, replace=False)
        Xtr, Ytr = Xtr[idx], Ytr[idx]
    # telemetry scaled by its spread; command channels are already 0/1 one-hot encodings
    scale = np.ones(F)
    scale[0] = max(float(np.percentile(np.abs(train[:, 0]), 90)), 1e-3)
    net.fit(Xtr, Ytr, epochs=epochs, batch=128, lr=3e-3, seed=seed, scale_in=scale)
    Xtr_all, Ytr_all = windows(train)
    e_tr = ewma(np.abs(net.predict_batch(Xtr_all)[:, 0] - Ytr_all[:, 0]))
    Xte, Yte = windows(test)
    e_te = ewma(np.abs(net.predict_batch(Xte)[:, 0] - Yte[:, 0]))
    pad = np.zeros(WIN)
    return np.concatenate([pad, e_te]), e_tr


def score_robust(train, test):
    def rz(x):
        med = np.array([np.median(x[max(0, i - 60):i + 1]) for i in range(len(x))])
        r = np.abs(x - med)
        return ewma(r)
    return rz(test), rz(train)


def flag_sequences(err, ref, k, min_len=3, merge_gap=20):
    thr = ref.mean() + k * ref.std() + 1e-9
    on = err > thr
    seqs, i = [], 0
    while i < len(on):
        if on[i]:
            j = i
            while j + 1 < len(on) and on[j + 1]:
                j += 1
            if j - i + 1 >= min_len:
                if seqs and i - seqs[-1][1] <= merge_gap:
                    seqs[-1] = (seqs[-1][0], j)
                else:
                    seqs.append((i, j))
            i = j + 1
        else:
            i += 1
    return seqs


def _sequences(mask):
    idx = np.flatnonzero(mask)
    if not len(idx):
        return []
    cut = np.flatnonzero(np.diff(idx) > 1)
    starts = np.r_[idx[0], idx[cut + 1]]
    ends = np.r_[idx[cut], idx[-1]]
    return list(zip(starts.tolist(), ends.tolist()))


def ndt_sequences(err, window=2100, z_grid=np.arange(2.5, 12.01, 0.5), p=0.13, buffer=50, merge_gap=20):
    """Nonparametric dynamic thresholding with anomaly pruning (Hundman et al., KDD 2018).

    For each window of smoothed errors, pick the threshold eps = mu + z*sigma that best
    separates the window: maximise (dmu/mu + dsigma/sigma) / (n_anom + n_seq^2), where dmu, dsigma are
    the drops in mean and std of the errors once values above eps are removed.  Flagged
    sequences are then pruned: sorted by peak error together with the largest
    non-anomalous error, a sequence survives only if the relative drop to the next
    peak is at least p.  No labels are used.
    """
    n = len(err)
    flagged = np.zeros(n, bool)
    starts = list(range(0, max(1, n - window // 2), window)) or [0]
    for w0 in starts:
        w1 = n if w0 + window >= n - window // 2 else w0 + window
        e = err[w0:w1]
        mu, sd = e.mean(), e.std()
        if sd <= 1e-12:
            continue
        best, best_eps = 0.0, None
        for z in z_grid:
            eps = mu + z * sd
            below = e[e < eps]
            above = e > eps
            if not above.any() or len(below) < 2:
                continue
            n_seq = len(_sequences(above))
            score = ((mu - below.mean()) / mu + (sd - below.std()) / sd) / (above.sum() + n_seq ** 2)
            if score > best:
                best, best_eps = score, eps
        if best_eps is not None:
            flagged[w0:w1] |= e > best_eps
    seqs = _sequences(flagged)
    if not seqs:
        return []
    # pruning
    peaks = [float(err[a:b + 1].max()) for a, b in seqs]
    nominal_max = float(err[~flagged].max()) if (~flagged).any() else 0.0
    order = np.argsort(peaks)[::-1]
    sorted_peaks = [peaks[i] for i in order] + [nominal_max]
    keep_until = -1
    for i in range(len(order)):
        if (sorted_peaks[i] - sorted_peaks[i + 1]) / max(sorted_peaks[i], 1e-12) >= p:
            keep_until = i
    kept = sorted(seqs[order[i]] for i in range(keep_until + 1))
    # error buffer around each anomaly, then merge neighbours
    out = []
    for a, b in kept:
        a, b = max(0, a - buffer), min(n - 1, b + buffer)
        if out and a - out[-1][1] <= merge_gap:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def overlaps(a, b):
    return a[0] <= b[1] and b[0] <= a[1]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True, help="dataset folder containing train/, test/, labeled_anomalies.csv")
    ap.add_argument("--spacecraft", default="SMAP", choices=["SMAP", "MSL", "ALL"])
    ap.add_argument("--method", default="lstm", choices=["lstm", "robust"])
    ap.add_argument("--threshold", default="ndt", choices=["ndt", "static"],
                    help="ndt: nonparametric dynamic thresholding + pruning (default); static: mean + k*std of train errors")
    ap.add_argument("--inputs", default="telemetry", choices=["telemetry", "all"],
                    help="LSTM inputs: the telemetry channel only, or also the command channels in each file")
    ap.add_argument("--k", type=float, default=4.0, help="static threshold = mean + k*std of training-split errors")
    ap.add_argument("--cache", default=os.path.join(ROOT, "datasets", "cache"), help="where per-channel errors are cached")
    ap.add_argument("--epochs", type=int, default=6)
    ap.add_argument("--limit", type=int, default=0, help="only the first N channels (quick look)")
    ap.add_argument("--out", default=os.path.join(ROOT, "reports"))
    a = ap.parse_args()

    labels = [r for r in load_labels(os.path.join(a.data, "labeled_anomalies.csv"))
              if a.spacecraft == "ALL" or r["spacecraft"] == a.spacecraft]
    if a.limit:
        labels = labels[:a.limit]
    tp = fp = fn = 0
    per = []
    t0 = time.time()
    for n, r in enumerate(labels, 1):
        tr_p, te_p = os.path.join(a.data, "train", r["chan"] + ".npy"), os.path.join(a.data, "test", r["chan"] + ".npy")
        if not (os.path.exists(tr_p) and os.path.exists(te_p)):
            print(f"skip {r['chan']}: files missing")
            continue
        train_all, test_all = np.load(tr_p).astype(float), np.load(te_p).astype(float)
        cols = slice(None) if (a.method == "lstm" and a.inputs == "all") else slice(0, 1)
        train, test = train_all[:, cols], test_all[:, cols]
        tag = "_cmd" if cols != slice(0, 1) else ""
        cf = os.path.join(a.cache, f"{a.method}{tag}_e{a.epochs}_{r['chan']}.npz")
        if os.path.exists(cf):
            z = np.load(cf); err, ref = z["err"], z["ref"]
        else:
            err, ref = score_lstm(train, test, a.epochs) if a.method == "lstm" else score_robust(train[:, 0], test[:, 0])
            os.makedirs(a.cache, exist_ok=True)
            np.savez(cf, err=err, ref=ref)
        pred = ndt_sequences(err) if a.threshold == "ndt" else flag_sequences(err, ref, a.k)
        c_tp = sum(1 for s in r["seqs"] if any(overlaps(s, p) for p in pred))
        c_fn = len(r["seqs"]) - c_tp
        c_fp = sum(1 for p in pred if not any(overlaps(s, p) for s in r["seqs"]))
        tp, fp, fn = tp + c_tp, fp + c_fp, fn + c_fn
        per.append({"chan": r["chan"], "spacecraft": r["spacecraft"], "labelled": len(r["seqs"]),
                    "tp": c_tp, "fn": c_fn, "fp": c_fp, "flagged": pred})
        print(f"[{n}/{len(labels)}] {r['chan']:>6}  labelled {len(r['seqs'])}  tp {c_tp}  fn {c_fn}  fp {c_fp}")

    prec = tp / max(1, tp + fp)
    rec = tp / max(1, tp + fn)
    f1 = 2 * prec * rec / max(1e-9, prec + rec)
    res = {"dataset": a.spacecraft, "method": a.method, "inputs": a.inputs if a.method == "lstm" else "telemetry", "threshold": a.threshold, "k": a.k, "channels": len(per), "tp": tp, "fp": fp, "fn": fn,
           "precision": round(prec, 3), "recall": round(rec, 3), "f1": round(f1, 3),
           "runtime_s": round(time.time() - t0, 1), "per_channel": per}
    os.makedirs(a.out, exist_ok=True)
    tag = "_cmd" if (a.method == "lstm" and a.inputs == "all") else ""
    base = os.path.join(a.out, f"real_telemetry_{a.spacecraft}_{a.method}{tag}_{a.threshold}")
    with open(base + ".json", "w") as fh:
        json.dump(res, fh, indent=1)
    with open(base + ".md", "w") as fh:
        fh.write(f"# ASTRA-X on real telemetry: {a.spacecraft} ({a.method})\n\n"
                 f"Channels {len(per)} · labelled anomalies {tp + fn} · threshold mean + {a.k}·std (train split, no labels)\n\n"
                 f"| TP | FP | FN | Precision | Recall | F1 |\n|---|---|---|---|---|---|\n"
                 f"| {tp} | {fp} | {fn} | {prec:.3f} | {rec:.3f} | {f1:.3f} |\n\n"
                 "Event-level scoring as in Hundman et al. (KDD 2018). Physics twin not applicable to this "
                 "anonymised data: this measures the data-driven detector only.\n")
    print(f"\n{a.spacecraft}/{a.method}/{a.threshold}: TP {tp} FP {fp} FN {fn}  precision {prec:.3f} recall {rec:.3f} F1 {f1:.3f}")
    print("written", base + ".md")


if __name__ == "__main__":
    main()
