"""Low-latency single-sample inference for trained scikit-learn forests.

scikit-learn has ~25 ms of per-call overhead, too slow for a 2 Hz loop that
may run several sim-steps per tick (and far too heavy for an edge CPU).
These classes copy the fitted trees into plain arrays and walk them directly;
outputs are verified against scikit-learn at start-up.
"""
from __future__ import annotations

import math

import numpy as np

EULER = 0.5772156649


def _apl(n: float) -> float:
    if n <= 1:
        return 0.0
    if n == 2:
        return 1.0
    return 2.0 * (math.log(n - 1.0) + EULER) - 2.0 * (n - 1.0) / n


def _export(tree):
    t = tree.tree_
    return (t.children_left.tolist(), t.children_right.tolist(), t.feature.tolist(),
            t.threshold.tolist(), t)


class FastIsolationForest:
    def __init__(self, model):
        self.trees = []
        for est, feats in zip(model.estimators_, model.estimators_features_):
            left, right, feat, thr, t = _export(est)
            leaf_add = [_apl(n) - 1.0 for n in t.n_node_samples.tolist()]
            self.trees.append((left, right, [int(feats[f]) if f >= 0 else -1 for f in feat], thr, leaf_add))
        self.denom = len(self.trees) * _apl(model.max_samples_)

    def score(self, x) -> float:
        """Equivalent to -IsolationForest.score_samples([x])[0]."""
        x = list(map(float, x))
        depth = 0.0
        for left, right, feat, thr, leaf_add in self.trees:
            node, d = 0, 1
            while left[node] != -1:
                node = left[node] if x[feat[node]] <= thr[node] else right[node]
                d += 1
            depth += d + leaf_add[node]
        return 2.0 ** (-depth / self.denom)


class FastForestClassifier:
    def __init__(self, model):
        self.classes = list(model.classes_)
        self.trees = []
        for est in model.estimators_:
            left, right, feat, thr, t = _export(est)
            val = t.value[:, 0, :]
            val = val / np.maximum(val.sum(axis=1, keepdims=True), 1e-12)
            self.trees.append((left, right, feat, thr, val))

    def predict_proba(self, x) -> np.ndarray:
        x = list(map(float, x))
        acc = np.zeros(len(self.classes))
        for left, right, feat, thr, val in self.trees:
            node = 0
            while left[node] != -1:
                node = left[node] if x[feat[node]] <= thr[node] else right[node]
            acc += val[node]
        return acc / len(self.trees)


def verify(iforest, fast_if, clf, fast_clf, X_if, X_clf) -> float:
    a = -iforest.score_samples(X_if[:50])
    b = np.array([fast_if.score(x) for x in X_if[:50]])
    c = clf.predict_proba(X_clf[:50])
    d = np.array([fast_clf.predict_proba(x) for x in X_clf[:50]])
    return float(max(np.max(np.abs(a - b)), np.max(np.abs(c - d))))
