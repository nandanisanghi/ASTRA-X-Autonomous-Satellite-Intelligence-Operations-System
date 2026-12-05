"""Adaptive communication intelligence.

Link model: C/N0 from the simulator -> Es/N0 for a chosen symbol rate.
ModCod table follows DVB-S2 quasi-error-free Es/N0 thresholds (approximate).
BER is an engineering approximation around each threshold, adequate for
comparing configurations - not a certified link budget.

Predictive adaptation: the engine extrapolates the C/N0 trend and selects the
highest-throughput ModCod / symbol-rate pair that still keeps >= 1 dB margin
at the *predicted* (not just current) channel quality.
"""
from __future__ import annotations

import math
from collections import deque

import numpy as np

MODCODS = [
    ("QPSK 1/4", 0.49, -2.35),
    ("QPSK 1/2", 0.99, 1.00),
    ("QPSK 3/4", 1.49, 4.03),
    ("8PSK 2/3", 1.98, 6.62),
    ("8PSK 5/6", 2.48, 9.35),
    ("16APSK 3/4", 2.97, 10.21),
    ("16APSK 8/9", 3.52, 12.89),
    ("32APSK 5/6", 4.12, 14.28),
]
SYMBOL_RATES = [0.5e6, 1.0e6, 2.0e6]
FRAME_BITS = 8192
TARGET_MARGIN_DB = 1.0
PAYLOAD_DATA_RATE = 1.2  # Mbit per sim-second generated while payload is on
FIXED_CONFIG = (3, 1.0e6)  # 8PSK 2/3 @ 1 Msps: conventional static configuration


def link_metrics(cn0: float, visible: bool, mc: int, rs: float) -> dict:
    name, eff, req = MODCODS[mc]
    if not visible:
        return {"available": False, "modcod": name, "rs_msps": rs / 1e6, "esn0": None, "margin": None,
                "ber": None, "per": 1.0, "throughput": 0.0}
    esn0 = cn0 - 10.0 * math.log10(rs)
    margin = esn0 - req
    ber = min(0.5, max(1e-12, 1e-7 * 10 ** (-1.8 * margin)))
    per = -math.expm1(FRAME_BITS * math.log1p(-ber))
    thr = rs * eff * (1.0 - per) / 1e6
    return {"available": True, "modcod": name, "rs_msps": rs / 1e6, "esn0": round(esn0, 2),
            "margin": round(margin, 2), "ber": ber, "per": per, "throughput": round(thr, 3)}


def best_config(cn0: float, margin: float = TARGET_MARGIN_DB):
    best, best_thr = (0, SYMBOL_RATES[0]), -1.0
    for rs in SYMBOL_RATES:
        esn0 = cn0 - 10.0 * math.log10(rs)
        for i, (_, eff, req) in enumerate(MODCODS):
            if esn0 - req >= margin and rs * eff > best_thr:
                best, best_thr = (i, rs), rs * eff
    return best


def link_class(cn0: float, visible: bool) -> str:
    if not visible:
        return "unavailable"
    q = cn0 - 60.0  # Es/N0 at 1 Msps
    return "excellent" if q >= 11 else "moderate" if q >= 5 else "poor"


CLASS_ADVICE = {
    "excellent": "Higher-order modulation (16/32APSK), wider symbol rate",
    "moderate": "More robust modulation (QPSK/8PSK), keep margin",
    "poor": "Lower data rate and stronger coding (QPSK 1/4-1/2)",
    "unavailable": "Buffer data onboard; resume when the link returns",
}


class CommsEngine:
    def __init__(self):
        self.adaptive = True
        self.current = FIXED_CONFIG
        self.pending = None
        self.pending_count = 0
        self.hist = deque(maxlen=25)
        self.delivered = {"adaptive": 0.0, "fixed": 0.0}
        self.frames = {"adaptive": [0, 0], "fixed": [0, 0]}  # [sent, lost]
        self.buffer_mb = 0.0
        self.switches = 0
        self.last = {}

    def set_adaptive(self, on: bool):
        self.adaptive = on
        if not on:
            self.current = FIXED_CONFIG

    def update(self, meas: dict, dt: float = 1.0) -> tuple[dict, str | None]:
        cn0, vis, t = float(meas["cn0"]), bool(meas["link_visible"]), float(meas["t"])
        event = None
        pred = cn0
        if vis:
            self.hist.append((t, cn0))
            if len(self.hist) >= 8:
                ts = np.array([a for a, _ in self.hist]); vs = np.array([b for _, b in self.hist])
                slope = float(np.polyfit(ts - ts[-1], vs, 1)[0])
                pred = cn0 + slope * 20.0
        else:
            self.hist.clear()
        planning_cn0 = min(cn0, pred)
        rec = best_config(planning_cn0)
        # hysteresis: stepping UP to a faster config requires extra margin
        cap = lambda c: c[1] * MODCODS[c[0]][1]
        if cap(rec) > cap(self.current):
            rec = best_config(planning_cn0, TARGET_MARGIN_DB + 1.0)
            if cap(rec) <= cap(self.current):
                rec = self.current

        if self.adaptive and vis:
            cur = link_metrics(cn0, True, *self.current)
            if rec != self.current:
                self.pending_count = self.pending_count + 1 if self.pending == rec else 1
                self.pending = rec
                need = 2 if cap(rec) < cap(self.current) else 4
                if self.pending_count >= need or cur["margin"] < 0.3:
                    old = MODCODS[self.current[0]][0], self.current[1] / 1e6
                    self.current = rec
                    self.switches += 1
                    self.pending, self.pending_count = None, 0
                    event = (f"Link adapted {old[0]} @ {old[1]:g} Msps -> {MODCODS[rec[0]][0]} @ "
                             f"{rec[1] / 1e6:g} Msps (C/N0 {cn0:.1f}, predicted {pred:.1f} dB-Hz)")
            else:
                self.pending, self.pending_count = None, 0

        act = link_metrics(cn0, vis, *self.current)
        fix = link_metrics(cn0, vis, *FIXED_CONFIG)
        for key, m in (("adaptive" if self.adaptive else "fixed_live", act), ("fixed", fix)):
            if key == "fixed_live":
                continue
            self.delivered[key] += m["throughput"] * dt
            if m["available"]:
                n = m["rs_msps"] * 1e6 * MODCODS[[x[0] for x in MODCODS].index(m["modcod"])][1] * dt / FRAME_BITS
                self.frames[key][0] += n
                self.frames[key][1] += n * m["per"]
        gen = PAYLOAD_DATA_RATE * dt if meas.get("payload_on") else 0.0
        self.buffer_mb = max(0.0, self.buffer_mb + gen - act["throughput"] * dt)

        cls = link_class(cn0, vis)
        ladder = []
        for i, (name, eff, req) in enumerate(MODCODS):
            m = link_metrics(planning_cn0, vis, i, 1e6)
            ladder.append({"modcod": name, "eff": eff, "req_esn0": req,
                           "margin": m["margin"], "feasible": bool(vis and m["margin"] is not None and m["margin"] >= TARGET_MARGIN_DB)})
        self.last = {
            **act,
            "cn0": round(cn0, 2), "cn0_pred": round(pred, 2), "elevation": round(float(meas["elevation"]), 1),
            "link_class": cls, "advice": CLASS_ADVICE[cls],
            "recommended": {"modcod": MODCODS[rec[0]][0], "rs_msps": rec[1] / 1e6} if vis else None,
            "adaptive": self.adaptive,
            "fixed": fix,
            "delivered_mb": {k: round(v, 1) for k, v in self.delivered.items()},
            "frame_loss": {k: (round(v[1] / v[0], 5) if v[0] else 0.0) for k, v in self.frames.items()},
            "buffer_mb": round(self.buffer_mb, 1),
            "switches": self.switches,
            "ladder": ladder,
        }
        return self.last, event
