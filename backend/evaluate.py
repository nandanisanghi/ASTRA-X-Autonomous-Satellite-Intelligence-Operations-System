"""ASTRA-X evaluation harness.

Runs repeated simulated fault scenarios and nominal runs through the full
pipeline and compares the AI engine with a fixed-threshold monitor.

    python evaluate.py              (3 seeds per fault/severity)
    python evaluate.py --runs 5

Writes reports/evaluation.md and reports/evaluation.json.
All numbers are from SYNTHETIC simulator data and say nothing about real
spacecraft performance.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import statistics as st
import time

from astra.engine import Engine
from astra.simulator import FAULT_LIBRARY, ORBIT_PERIOD_S

BASE = os.path.dirname(os.path.abspath(__file__))


# Plant/twin model mismatch used for the robustness cases (the twin keeps the nominal model).
MISMATCH = {"noise_scale": 1.5, "solar_scale": 0.92, "load_scale": 1.06, "capacity_scale": 0.9,
            "tau_scale": 1.2, "temp_bias": 2.0}
DUAL = [("overheat", "comm_degradation"), ("overheat", "battery_drain"), ("power_spike", "gyro_drift"),
        ("solar_panel", "comm_degradation"), ("battery_drain", "gyro_drift")]


def fresh(engine: Engine, seed: int, plant: dict | None = None):
    engine.plant_params = {}
    engine.reset(seed)
    off = random.Random(seed).uniform(0, ORBIT_PERIOD_S)
    engine.sim.t = engine.twin.t = off
    engine.log = lambda *a, **k: None  # silence history during evaluation
    if plant:
        engine.set_plant_params(plant)
        # healthy commissioning window: the twin calibrates itself to the real plant
        for _ in range(int(engine.ai.calib.commissioning_s) + 60):
            engine._step()


def run_fault(engine, fault, sev, seed, pre=120, post=320, ramp=90, plant=None):
    fresh(engine, seed, plant)
    for _ in range(pre):
        engine._step()
    engine.inject(fault, sev, ramp)
    wrong_first = None
    for _ in range(post):
        engine._step()
        d = engine.ai.diagnosis
        if wrong_first is None and d:
            wrong_first = d["fault"] != fault
    inj = engine.injections[fault]
    return {"fault": fault, "severity": sev, "seed": seed, "ai_detect": inj["ai_detect"],
            "ai_diag": inj["ai_diag"], "edge_detect": inj["edge_detect"],
            "first_diag_wrong": bool(wrong_first)}


def run_dual(engine, pair, seed, pre=120, gap=30, post=400):
    """Two concurrent faults (second injected `gap` s after the first). Success = both named."""
    fresh(engine, seed)
    for _ in range(pre):
        engine._step()
    engine.inject(pair[0], 1.0, 90)
    seen: dict = {}
    for i in range(post):
        if i == gap:
            engine.inject(pair[1], 1.0, 90)
        engine._step()
        for d in engine.ai.diagnoses:
            seen[d["fault"]] = seen.get(d["fault"], 0) + 1
    named = {f for f, n in seen.items() if n >= 10}
    return {"pair": list(pair), "seed": seed, "both_found": set(pair) <= named,
            "spurious": sorted(named - set(pair)), "steps_named": seen}


def run_nominal(engine, seed, steps=1500, plant=None):
    fresh(engine, seed, plant)
    rng = random.Random(seed)
    ai_flag = edge_flag = 0
    ai_episodes = edge_episodes = 0
    prev_ai = prev_edge = False
    for i in range(steps):
        if i and i % 200 == 0:
            engine.apply_action(rng.choice(["payload_on", "payload_off", "tx_low", "tx_normal", "tx_high"]))
        engine._step()
        if i < 30:
            continue
        a = engine.ai_out["status"] != "nominal"
        e = bool(engine.edge_alarms)
        ai_flag += a; edge_flag += e
        ai_episodes += a and not prev_ai; edge_episodes += e and not prev_edge
        prev_ai, prev_edge = a, e
    n = steps - 30
    return {"steps": n, "ai_fp_rate": ai_flag / n, "edge_fp_rate": edge_flag / n,
            "ai_episodes": ai_episodes, "edge_episodes": edge_episodes}


def med(xs):
    xs = [x for x in xs if x is not None]
    return round(st.median(xs), 1) if xs else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    a = ap.parse_args()
    t0 = time.time()
    engine = Engine(":memory:", model_path=os.path.join(BASE, "models", "astra_models.joblib"))
    rows = []
    for fault in FAULT_LIBRARY:
        for sev in (0.6, 1.0):
            for k in range(a.runs):
                r = run_fault(engine, fault, sev, 1000 + 17 * k + int(sev * 10))
                rows.append(r)
                print(f"{fault:17s} sev {sev:.1f} seed {r['seed']}: AI {r['ai_detect']}s  root-cause {r['ai_diag']}s  "
                      f"threshold {r['edge_detect']}s")
    nominal = [run_nominal(engine, 50 + k) for k in range(max(2, a.runs))]

    dual = []
    for pair in DUAL:
        for k in range(a.runs):
            r = run_dual(engine, pair, 2000 + 31 * k)
            dual.append(r)
            print(f"dual {pair[0]} + {pair[1]} seed {r['seed']}: both found {r['both_found']}  spurious {r['spurious']}")

    mm_rows = []
    for fault in FAULT_LIBRARY:
        for k in range(a.runs):
            r = run_fault(engine, fault, 1.0, 3000 + 13 * k, plant=MISMATCH)
            mm_rows.append(r)
            print(f"mismatch {fault:17s} seed {r['seed']}: AI {r['ai_detect']}s  root-cause {r['ai_diag']}s")
    mm_nominal = [run_nominal(engine, 70 + k, plant=MISMATCH) for k in range(max(2, a.runs))]

    summary = []
    for fault in FAULT_LIBRARY:
        rs = [r for r in rows if r["fault"] == fault]
        n = len(rs)
        leads = [r["edge_detect"] - r["ai_detect"] for r in rs if r["edge_detect"] is not None and r["ai_detect"] is not None]
        summary.append({
            "fault": fault, "label": FAULT_LIBRARY[fault]["label"], "runs": n,
            "ai_detected": sum(r["ai_detect"] is not None for r in rs),
            "ai_root_cause": sum(r["ai_diag"] is not None for r in rs),
            "threshold_detected": sum(r["edge_detect"] is not None for r in rs),
            "median_ai_s": med([r["ai_detect"] for r in rs]),
            "median_root_cause_s": med([r["ai_diag"] for r in rs]),
            "median_threshold_s": med([r["edge_detect"] for r in rs]),
            "median_lead_s": med(leads),
            "first_diag_wrong": sum(r["first_diag_wrong"] for r in rs),
        })
    steps = sum(x["steps"] for x in nominal)
    fp = {
        "nominal_steps": steps,
        "ai_flag_rate": round(sum(x["ai_fp_rate"] * x["steps"] for x in nominal) / steps, 5),
        "threshold_flag_rate": round(sum(x["edge_fp_rate"] * x["steps"] for x in nominal) / steps, 5),
        "ai_false_episodes": sum(x["ai_episodes"] for x in nominal),
        "threshold_false_episodes": sum(x["edge_episodes"] for x in nominal),
    }
    dual_sum = {"cases": len(dual), "both_found": sum(r["both_found"] for r in dual),
                "with_spurious": sum(bool(r["spurious"]) for r in dual)}
    mm_steps = sum(x["steps"] for x in mm_nominal)
    mm = {"params": MISMATCH, "runs": len(mm_rows),
          "detected": sum(r["ai_detect"] is not None for r in mm_rows),
          "root_cause": sum(r["ai_diag"] is not None for r in mm_rows),
          "first_diag_wrong": sum(r["first_diag_wrong"] for r in mm_rows),
          "per_fault": {f: {"median_ai_s": med([r["ai_detect"] for r in mm_rows if r["fault"] == f]),
                            "median_root_cause_s": med([r["ai_diag"] for r in mm_rows if r["fault"] == f])}
                        for f in FAULT_LIBRARY},
          "nominal_steps": mm_steps,
          "ai_flag_rate": round(sum(x["ai_fp_rate"] * x["steps"] for x in mm_nominal) / mm_steps, 5),
          "ai_false_episodes": sum(x["ai_episodes"] for x in mm_nominal),
          "threshold_false_episodes": sum(x["edge_episodes"] for x in mm_nominal)}
    out = {"generated": time.strftime("%Y-%m-%d %H:%M:%S"), "runtime_s": round(time.time() - t0, 1),
           "runs_per_case": a.runs, "summary": summary, "nominal": fp, "raw": rows,
           "dual_faults": {"summary": dual_sum, "raw": dual}, "model_mismatch": {**mm, "raw": mm_rows},
           "classifier_holdout": engine.ai.model_card.get("fault_classifier")}
    os.makedirs(os.path.join(BASE, "..", "reports"), exist_ok=True)
    with open(os.path.join(BASE, "..", "reports", "evaluation.json"), "w") as fh:
        json.dump(out, fh, indent=2)

    lines = ["# ASTRA-X evaluation (synthetic data)", "",
             f"Generated {out['generated']} - {a.runs} seeds x 2 severities (0.6, 1.0) per fault, 90 s fault ramp. "
             "Times are seconds after fault onset; 'threshold' is the fixed-limit onboard monitor.", "",
             "| Fault | AI detected | Root cause found | Threshold detected | Median AI (s) | Median root cause (s) | Median threshold (s) | Median AI lead (s) | First diagnosis wrong |",
             "|---|---|---|---|---|---|---|---|---|"]
    for s in summary:
        lines.append(f"| {s['label']} | {s['ai_detected']}/{s['runs']} | {s['ai_root_cause']}/{s['runs']} | "
                     f"{s['threshold_detected']}/{s['runs']} | {s['median_ai_s']} | {s['median_root_cause_s']} | "
                     f"{s['median_threshold_s']} | {s['median_lead_s']} | {s['first_diag_wrong']} |")
    lines += ["", "## False alarms on nominal runs", "",
              f"{fp['nominal_steps']} nominal steps with random configuration changes.", "",
              "| Monitor | Fraction of steps flagged | Separate false-alarm episodes |", "|---|---|---|",
              f"| AI engine | {fp['ai_flag_rate']:.4f} | {fp['ai_false_episodes']} |",
              f"| Fixed thresholds | {fp['threshold_flag_rate']:.4f} | {fp['threshold_false_episodes']} |", "",
              "## Concurrent (dual) faults", "",
              f"Second fault injected 30 s after the first; a fault counts as named if it is in the diagnosis list for "
              f">= 10 s. Both faults named in **{dual_sum['both_found']}/{dual_sum['cases']}** cases; "
              f"{dual_sum['with_spurious']} cases also named a fault that was not injected.", "",
              "| Pair | Both named | Spurious |", "|---|---|---|"]
    for pair in DUAL:
        rs = [r for r in dual if tuple(r["pair"]) == pair]
        lines.append(f"| {pair[0]} + {pair[1]} | {sum(r['both_found'] for r in rs)}/{len(rs)} | "
                     f"{', '.join(sorted({x for r in rs for x in r['spurious']})) or '-'} |")
    lines += ["", "## Robustness: spacecraft differs from its digital-twin model", "",
              "Plant parameters: " + ", ".join(f"{k} {v}" for k, v in MISMATCH.items()) +
              ". The twin keeps the nominal model and self-calibrates during a "
              f"{engine.ai.calib.commissioning_s:.0f} s healthy commissioning window; corrections are then frozen.", "",
              f"Faults detected {mm['detected']}/{mm['runs']}, root cause found {mm['root_cause']}/{mm['runs']}, "
              f"first diagnosis wrong {mm['first_diag_wrong']}. Nominal: {mm_steps} steps, AI flag rate "
              f"{mm['ai_flag_rate']:.4f}, {mm['ai_false_episodes']} AI false-alarm episodes "
              f"(fixed thresholds: {mm['threshold_false_episodes']}).", "",
              "| Fault | Median AI (s) | Median root cause (s) |", "|---|---|---|"]
    lines += [f"| {FAULT_LIBRARY[f]['label']} | {v['median_ai_s']} | {v['median_root_cause_s']} |" for f, v in mm["per_fault"].items()]
    lines += ["",
              "Caveat: the simulator generated both the training and the test data, so these figures show that the "
              "pipeline works end-to-end, not how it would perform on a real spacecraft. Validate on public telemetry "
              "(e.g. NASA SMAP/MSL) before making accuracy claims."]
    with open(os.path.join(BASE, "..", "reports", "evaluation.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
