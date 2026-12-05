"""Risk-aware intelligent decision engine.

Workflow per diagnosed anomaly:
  1. receive the diagnosis from the AI engine (fault hypothesis + severity)
  2. determine the affected subsystem
  3. generate candidate corrective actions from the playbook
  4. simulate each candidate on a digital-twin clone carrying the fault hypothesis
  5. check every trajectory against power / thermal / attitude constraints
  6. rank by safety, then mission impact and data return
  7. auto-execute only low-impact, violation-free actions in semi-autonomous mode;
     critical actions ALWAYS wait for operator approval
  8. record the decision and verify the outcome afterwards

Everything here is simulation: no command is sent to a real spacecraft.
"""
from __future__ import annotations

import itertools

from .comms import MODCODS, best_config
from .simulator import ACTIONS, FAULT_LIBRARY, propagate

PLAYBOOK = {
    "overheat": ["payload_off", "safe_mode", "tx_low", "monitor"],
    "battery_drain": ["load_shed", "heater_off", "safe_mode", "monitor"],
    "power_spike": ["payload_off", "load_shed", "safe_mode", "monitor"],
    "comm_degradation": ["tx_high", "safe_mode", "monitor"],
    "gyro_drift": ["gyro_recal", "safe_mode", "monitor"],
    "solar_panel": ["load_shed", "payload_off", "safe_mode", "monitor"],
    None: ["safe_mode", "payload_off", "load_shed", "monitor"],
}
IMPACT = {"monitor": 0, "payload_off": 30, "load_shed": 35, "safe_mode": 55, "tx_low": 10,
          "tx_high": 8, "tx_normal": 0, "heater_off": 6, "gyro_recal": 5}
CRITICAL = {"payload_off", "load_shed", "safe_mode", "heater_off"}
CONSTRAINTS = [
    # key, kind, limit, penalty scale (points per unit of excess), label
    ("temp_payload", "max", 65.0, 2.0, "Payload temp ≤ 65 °C"),
    ("temp_battery", "max", 40.0, 3.0, "Battery temp ≤ 40 °C"),
    ("soc", "min", 25.0, 2.0, "Battery SOC ≥ 25 %"),
    ("battery_voltage", "min", 6.8, 50.0, "Bus voltage ≥ 6.8 V"),
    ("att_error", "max", 4.0, 10.0, "Pointing error ≤ 4°"),
]
HORIZON = 180
KEYS = ("temp_payload", "temp_battery", "soc", "battery_voltage", "bus_current", "att_error", "cn0")


def _data_return(cn0s) -> float:
    tot = 0.0
    for c in cn0s:
        mc, rs = best_config(c)
        tot += rs * MODCODS[mc][1] / 1e6
    return tot / max(1, len(cn0s))


class DecisionEngine:
    def __init__(self):
        self.decisions: list[dict] = []
        self._ids = itertools.count(1)
        self.cooldown: dict[str, float] = {}
        self.autonomy = "advisory"  # advisory | semi
        self.diag_since: dict = {}

    # ------------------------------------------------------------ simulation
    def simulate_candidates(self, base_model, fault: str | None, now: float) -> list[dict]:
        results = []
        baseline = None
        for action in PLAYBOOK.get(fault, PLAYBOOK[None]):
            m = base_model.clone()
            before = m.config()
            m.apply_action(action)
            if action not in ("monitor", "gyro_recal") and m.config() == before:
                continue  # already in that configuration
            traj = propagate(m, HORIZON, 5, KEYS)
            summary = {
                "peak_temp_payload": max(traj["temp_payload"]),
                "peak_temp_battery": max(traj["temp_battery"]),
                "min_soc": min(traj["soc"]),
                "min_voltage": min(traj["battery_voltage"]),
                "peak_att_error": max(traj["att_error"]),
                "data_return_mbps": round(_data_return(traj["cn0"]), 2),
            }
            violations, penalty = [], 0.0
            for key, kind, lim, scale, label in CONSTRAINTS:
                vals = traj[key]
                worst = max(vals) if kind == "max" else min(vals)
                excess = worst - lim if kind == "max" else lim - worst
                if excess > 0:
                    idx = next(i for i, v in enumerate(vals) if (v > lim if kind == "max" else v < lim))
                    violations.append({"constraint": label, "worst": round(worst, 2),
                                       "at_s": round(traj["t"][idx] - now, 0)})
                    penalty += 25.0 + min(25.0, excess * scale)
            safety = max(0.0, 100.0 - penalty)
            impact = IMPACT.get(action, 20)
            res = {
                "action": action,
                "description": ACTIONS[action],
                "critical": action in CRITICAL,
                "summary": {k: round(v, 2) for k, v in summary.items()},
                "violations": violations,
                "safety_score": round(safety, 1),
                "mission_impact": impact,
                "trajectory": traj,
            }
            if action == "monitor":
                baseline = res
            results.append(res)
        max_dr = max((r["summary"]["data_return_mbps"] for r in results), default=1.0) or 1.0
        for r in results:
            r["score"] = round(0.65 * r["safety_score"] + 0.25 * (100 - r["mission_impact"])
                               + 0.10 * 100 * r["summary"]["data_return_mbps"] / max_dr, 1)
            if baseline and r is not baseline:
                b, s = baseline["summary"], r["summary"]
                r["vs_no_action"] = {
                    "peak_temp_payload": round(s["peak_temp_payload"] - b["peak_temp_payload"], 1),
                    "min_soc": round(s["min_soc"] - b["min_soc"], 1),
                    "peak_att_error": round(s["peak_att_error"] - b["peak_att_error"], 2),
                }
        results.sort(key=lambda r: (len(r["violations"]), -r["score"]))
        return results

    # -------------------------------------------------------------- lifecycle
    def active_for(self, fault):
        return next((d for d in self.decisions if d["fault"] == fault and d["status"] == "pending"), None)

    def consider(self, engine, ai: dict) -> dict | None:
        """Called every tick. Opens a new decision when a confident diagnosis appears."""
        now = engine.sim.t
        diags = {d["fault"]: d for d in ai.get("diagnoses") or []}
        # expire pending decisions whose cause has gone away; refresh the rest
        for d in self.decisions:
            if d["status"] == "pending":
                if d["fault"] in diags or (d["fault"] is None and ai["status"] == "critical"):
                    d["last_seen"] = now
                    if now - d.get("simulated_at", now) >= 10:
                        self.resimulate(engine, d)
                elif now - d.get("last_seen", now) > 30:
                    d["status"] = "expired"
                    engine.log("decision", "info", d["subsystem"], f"Decision #{d['id']} expired (condition cleared)")
        # verify outcomes
        for d in self.decisions:
            if d["status"] in ("executed", "auto-executed") and d.get("verify_at") and now >= d["verify_at"]:
                after = ai["subsystems"][d["subsystem"]]["risk"]
                before = d["risk_before"]
                from .ai_engine import LIMITS
                threatened = [f for f in ai.get("limit_flags", []) if d["subsystem"] in LIMITS[f["channel"]]["subs"]]
                if not threatened:
                    # no limit breached or forecast: safe; a residual anomaly may remain (fault isolated, not repaired)
                    outcome = "resolved" if after < 35 else "contained"
                else:
                    outcome = "improved" if after <= before - 15 else "not effective"
                if outcome == "not effective" and d.get("checks", 0) < 2:
                    d["checks"] = d.get("checks", 0) + 1  # slow thermal/power dynamics: look again later
                    d["verify_at"] = now + 60
                    continue
                d["outcome"] = {"result": outcome, "risk_before": before, "risk_after": after}
                d["verify_at"] = None
                engine.log("outcome", "info" if outcome != "not effective" else "warning", d["subsystem"],
                           f"Decision #{d['id']} outcome: {outcome} (risk {before:.0f} -> {after:.0f})")
        if ai["status"] == "nominal":
            self.diag_since.clear()
            return None
        faults = list(diags) or ([None] if ai["status"] == "critical" else [])
        # require each diagnosis to persist before opening a decision for it
        self.diag_since = {f: self.diag_since.get(f, now) for f in faults}
        opened = None
        for fault in faults:
            if now - self.diag_since[fault] < 6:
                continue
            if self.active_for(fault) or now < self.cooldown.get(fault, -1):
                continue
            opened = self.open(engine, ai, fault) or opened
        return opened

    def open(self, engine, ai, fault):
        now = engine.sim.t
        diag = next((d for d in ai.get("diagnoses") or [] if d["fault"] == fault), None)
        base = engine.ai.hypothesis_model(engine.sim, engine.twin, list(ai.get("diagnoses") or []))
        cands = self.simulate_candidates(base, fault, now)
        sub = FAULT_LIBRARY[fault]["subsystem"] if fault else max(ai["subsystems"], key=lambda s: ai["subsystems"][s]["risk"])
        rec = cands[0]
        if rec["action"] == "monitor" and not rec["violations"]:
            # contained: no action beats monitoring and nothing is predicted to break
            self.cooldown[fault] = now + 20
            return None
        d = {
            "id": next(self._ids),
            "created": now,
            "last_seen": now,
            "fault": fault,
            "issue": diag["label"] if diag else (ai.get("issue") or "Anomaly"),
            "concurrent": [x["label"] for x in ai.get("diagnoses") or [] if x["fault"] != fault],
            "subsystem": sub,
            "severity": ai["status"],
            "probability": diag["probability"] if diag else None,
            "severity_est": diag["severity_est"] if diag else None,
            "candidates": cands,
            "recommended": rec["action"],
            "status": "pending",
            "requires_approval": True,
            "risk_before": ai["subsystems"][sub]["risk"],
            "simulated_at": now,
            "revisions": 1,
        }
        self.decisions.append(d)
        self.cooldown[fault] = now + 90
        engine.log("decision", "warning", sub,
                   f"Decision #{d['id']} opened for '{d['issue']}': recommend '{ACTIONS[rec['action']]}' "
                   f"(score {rec['score']}, {len(rec['violations'])} constraint violations predicted)")
        if self.autonomy == "semi" and not rec["critical"] and not rec["violations"] and rec["action"] != "monitor":
            self.execute(engine, d, rec["action"], by="autonomy")
        return d

    def resimulate(self, engine, d):
        diag = next((x for x in engine.ai.diagnoses if x["fault"] == d["fault"]), None)
        base = engine.ai.hypothesis_model(engine.sim, engine.twin, list(engine.ai.diagnoses))
        d["concurrent"] = [x["label"] for x in engine.ai.diagnoses if x["fault"] != d["fault"]]
        d["candidates"] = self.simulate_candidates(base, d["fault"], engine.sim.t)
        old = d["recommended"]
        d["recommended"] = d["candidates"][0]["action"]
        d["simulated_at"] = engine.sim.t
        d["revisions"] = d.get("revisions", 1) + 1
        if diag:
            d["severity_est"] = diag["severity_est"]
            d["probability"] = diag["probability"]
        if old != d["recommended"]:
            engine.log("decision", "warning", d["subsystem"],
                       f"Decision #{d['id']} re-simulated with updated fault estimate: recommendation changed "
                       f"'{ACTIONS[old]}' -> '{ACTIONS[d['recommended']]}'")
            top = d["candidates"][0]
            if self.autonomy == "semi" and not top["critical"] and not top["violations"] and top["action"] != "monitor":
                self.execute(engine, d, top["action"], by="autonomy")

    def execute(self, engine, d, action, by="operator"):
        engine.apply_action(action, source=f"decision #{d['id']} ({by})")
        d["status"] = "auto-executed" if by == "autonomy" else "executed"
        d["executed_action"] = action
        d["executed_at"] = engine.sim.t
        d["approved_by"] = by
        d["risk_before"] = engine.ai.risk[d["subsystem"]]
        d["verify_at"] = engine.sim.t + 60
        self.cooldown[d["fault"]] = engine.sim.t + 120
        engine.log("action", "info", d["subsystem"],
                   f"Decision #{d['id']}: '{ACTIONS[action]}' executed in simulation ({by})")

    def reject(self, engine, d, by="operator"):
        d["status"] = "rejected"
        d["approved_by"] = by
        engine.log("decision", "info", d["subsystem"], f"Decision #{d['id']} rejected by {by}")

    def public(self, limit=12, with_traj=False):
        out = []
        for d in self.decisions[-limit:][::-1]:
            c = dict(d)
            c["candidates"] = [{k: v for k, v in x.items() if with_traj or k != "trajectory"} for x in d["candidates"]]
            out.append(c)
        return out
