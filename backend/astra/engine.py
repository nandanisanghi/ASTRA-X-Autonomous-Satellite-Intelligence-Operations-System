"""ASTRA-X orchestrator: ties plant, twin, AI, comms, decisions and history together."""
from __future__ import annotations

import time
from collections import deque

import os

from .ai_engine import CHANNELS, AIEngine, EdgeMonitor
from .comms import CommsEngine
from .decision import DecisionEngine
from .history import History
from .simulator import ACTIONS, FAULT_LIBRARY, Satellite, propagate

SCENARIOS = {
    "demo": {
        "title": "SIH demo: payload overheating + communication degradation",
        "steps": [
            (2, "note", "Scenario phase 1: nominal operations - AI learns nothing new, twin and telemetry agree"),
            (20, "inject", ("overheat", 1.0, 120)),
            (95, "inject", ("comm_degradation", 0.85, 50)),
        ],
    },
    "battery": {"title": "Abnormal battery discharge", "steps": [(5, "inject", ("battery_drain", 1.0, 90))]},
    "power": {"title": "Payload bus over-current", "steps": [(5, "inject", ("power_spike", 1.0, 45))]},
    "adcs": {"title": "Gyroscope bias drift", "steps": [(5, "inject", ("gyro_drift", 0.9, 80))]},
    "solar": {"title": "Solar array string failure", "steps": [(5, "inject", ("solar_panel", 1.0, 60))]},
    "comms": {"title": "RF link degradation", "steps": [(5, "inject", ("comm_degradation", 0.9, 60))]},
}

# limit channels an onboard threshold alarm must trip on to count as detecting each fault
FAULT_CHANNELS = {
    "overheat": {"temp_payload", "temp_obc", "bus_current"},
    "battery_drain": {"soc", "battery_voltage", "temp_battery"},
    "power_spike": {"bus_current", "temp_payload"},
    "comm_degradation": {"cn0"},
    "gyro_drift": {"att_error"},
    "solar_panel": {"soc", "battery_voltage"},
}

TELEMETRY_FIELDS = ("temp_payload", "temp_battery", "temp_obc", "temp_panel", "battery_voltage", "bus_current",
                    "soc", "solar_power", "load_power", "att_error", "gyro_z", "cn0", "elevation")


class Engine:
    def __init__(self, db_path: str, seed: int = 7, log=print, model_path: str | None = None):
        self.history = History(db_path)
        self.ai = AIEngine()
        model_path = model_path or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                                "models", "astra_models.joblib")
        os.makedirs(os.path.dirname(model_path), exist_ok=True)
        if self.ai.load(model_path):
            log(f"[ASTRA-X] models loaded from {model_path}")
        else:
            self.ai.train(log=log)
            self.ai.save(model_path)
        self.decisions = DecisionEngine()
        self.seed = seed
        self.reset(seed)

    # ---------------------------------------------------------------- set-up
    def reset(self, seed: int | None = None):
        autonomy = self.decisions.autonomy
        self.session = time.strftime("%Y%m%d-%H%M%S")
        self.sim = Satellite(seed=seed if seed is not None else self.seed, params=getattr(self, "plant_params", None))
        self.twin = Satellite(noise=False)
        self.comms = CommsEngine()
        self.decisions = DecisionEngine()
        self.decisions.autonomy = autonomy
        self.edge = EdgeMonitor()
        self.ai.reset_runtime()
        if getattr(self, "plant_params", None):
            self.ai.recalibrate(self.sim.t)  # plant known to differ from the twin: commission again
        self.speed = 1
        self.paused = False
        self.events: deque = deque(maxlen=400)
        self._eid = 0
        self.telemetry: deque = deque(maxlen=1800)
        self.injections: dict = {}
        self.schedule: list = []
        self.scenario = None
        self.status_prev = "nominal"
        self.edge_seen: dict = {}
        self.ai_out: dict = {}
        self.comm: dict = {}
        self.edge_alarms: list = []
        self.last_forecast_t = -1e9
        self.hil = {"active": False, "device": None, "last_wall": 0.0, "samples": 0, "raw": {},
                    "baseline": None, "_cal": [], "enabled": True}
        self.log("system", "info", None, "ASTRA-X session started - models loaded, digital twin synchronised")
        self._step()

    def log(self, kind: str, level: str, subsystem, message: str):
        self._eid += 1
        ev = {"id": self._eid, "t": round(self.sim.t, 1), "wall": time.strftime("%H:%M:%S"),
              "kind": kind, "level": level, "subsystem": subsystem, "message": message}
        self.events.append(ev)
        try:
            self.history.add(self.session, ev)
        except Exception:  # history must never stop the loop
            pass

    # -------------------------------------------------------------- commands
    def inject(self, fault: str, severity: float = 1.0, ramp: float = 60.0):
        self.sim.inject(fault, severity, ramp)
        self.injections[fault] = {"t": self.sim.t, "severity": severity, "ramp": ramp,
                                  "ai_detect": None, "ai_diag": None, "edge_detect": None}
        self.log("fault", "warning", FAULT_LIBRARY[fault]["subsystem"],
                 f"[SIMULATION] Fault injected: {FAULT_LIBRARY[fault]['label']} "
                 f"(severity {severity:.2f}, ramp {ramp:.0f} s)")

    def clear_faults(self):
        self.sim.clear()
        self.twin.sync_state(self.sim)
        self.ai.rebase()
        self.injections.clear()
        self.schedule.clear()
        self.scenario = None
        self.log("system", "info", None, "[SIMULATION] All faults cleared; digital twin re-synchronised")

    def apply_action(self, action: str, source: str = "operator"):
        if action not in ACTIONS:
            raise ValueError(action)
        self.sim.apply_action(action)
        self.twin.apply_action(action)
        self.log("action", "info", None, f"{ACTIONS[action]} - by {source} (simulated)")

    def set_plant_params(self, params: dict):
        """Make the simulated spacecraft differ from its digital twin (model-mismatch demo)."""
        clean = {k: float(v) for k, v in params.items() if k in Satellite.DEFAULT_PARAMS}
        self.plant_params = clean
        self.sim.params = {**Satellite.DEFAULT_PARAMS, **clean}
        self.ai.recalibrate(self.sim.t)
        self.log("system", "warning", None, f"[SIMULATION] Plant now differs from the twin: {clean or 'none'}; "
                                             "twin self-calibration restarted")

    def recalibrate(self):
        self.ai.recalibrate(self.sim.t)
        self.log("system", "info", None, f"Digital-twin calibration restarted (commissioning window {self.ai.calib.commissioning_s:.0f} s)")

    def start_scenario(self, name: str):
        sc = SCENARIOS[name]
        self.clear_faults()
        self.apply_action("nominal_mode", source="scenario reset")
        now = self.sim.t
        self.schedule = [(now + dt, kind, arg) for dt, kind, arg in sc["steps"]]
        self.scenario = name
        self.log("scenario", "info", None, f"Scenario started: {sc['title']}")

    # ------------------------------------------------------- hardware-in-loop
    def hil_ingest(self, data: dict):
        h = self.hil
        h["device"] = data.get("device_id", "esp32")
        h["last_wall"] = time.time()
        h["samples"] += 1
        raw = {k: float(data[k]) for k in ("temp_c", "bus_voltage_v", "current_ma", "gyro_z_dps",
                                            "accel_x_g", "accel_y_g", "accel_z_g") if k in data}
        h["raw"] = raw
        if h["baseline"] is None:
            h["_cal"].append(raw)
            if len(h["_cal"]) >= 8:
                keys = set().union(*h["_cal"])
                h["baseline"] = {k: sum(r.get(k, 0.0) for r in h["_cal"]) / len(h["_cal"]) for k in keys}
                self.log("hil", "info", None, f"Hardware sensor '{h['device']}' calibrated - baseline captured")

    def hil_calibrate(self):
        self.hil["baseline"] = None
        self.hil["_cal"] = []

    def _apply_hil(self, meas: dict, exp: dict):
        h = self.hil
        h["active"] = time.time() - h["last_wall"] < 5.0
        if not (h["active"] and h["enabled"] and h["baseline"]):
            return
        raw, base = h["raw"], h["baseline"]
        if "temp_c" in raw:
            meas["temp_obc"] = exp["temp_obc"] + (raw["temp_c"] - base.get("temp_c", raw["temp_c"]))
        if "gyro_z_dps" in raw:
            meas["gyro_z"] = meas["gyro_z"] + (raw["gyro_z_dps"] - base.get("gyro_z_dps", 0.0)) / 10.0

    # ------------------------------------------------------------------ loop
    def tick(self) -> bool:
        if self.paused:
            return False
        for _ in range(self.speed):
            self._step()
        return True

    def _step(self):
        now = self.sim.t
        due = [s for s in self.schedule if s[0] <= now]
        self.schedule = [s for s in self.schedule if s[0] > now]
        for _, kind, arg in due:
            if kind == "inject":
                self.inject(*arg)
            elif kind == "note":
                self.log("scenario", "info", None, arg)

        self.twin.soc = self.sim.soc
        meas = dict(self.sim.step(1.0))
        exp = self.twin.step(1.0)
        self._apply_hil(meas, exp)
        self.meas, self.exp = meas, exp

        self.comm, ev = self.comms.update(meas)
        if ev:
            self.log("comms", "info", "comms", ev)
        ai = self.ai.update(meas, exp, self.comm)
        self.ai_out = ai
        if self.sim.t - self.last_forecast_t >= 5:
            self.ai.run_forecast(self.sim, self.twin)
            self.last_forecast_t = self.sim.t
        self.edge_alarms = self.edge.update(meas)
        self._detections(ai)
        self.decisions.consider(self, ai)

        row = {"t": meas["t"], "eclipse": meas["in_eclipse"]}
        row.update({k: round(float(meas[k]), 3) for k in TELEMETRY_FIELDS})
        row.update({"exp_" + k: round(float(exp[k]), 3) for k in ("temp_payload", "temp_battery", "battery_voltage",
                                                                 "bus_current", "att_error", "cn0")})
        row.update({"anomaly": ai["anomaly_score"], "health": ai["health"],
                    "thr": self.comm.get("throughput", 0), "thr_fixed": self.comm["fixed"]["throughput"],
                    "esn0": self.comm.get("esn0"), "margin": self.comm.get("margin"),
                    "per": self.comm.get("per"), "per_fixed": self.comm["fixed"]["per"]})
        self.telemetry.append(row)

    def _detections(self, ai):
        t = self.sim.t
        st = ai["status"]
        if st != self.status_prev:
            if st == "nominal":
                self.log("recovery", "info", None, f"Satellite status returned to NOMINAL (health {ai['health']:.0f})")
            else:
                lvl = "critical" if st == "critical" else "warning"
                self.log("anomaly", lvl, None, f"AI status {self.status_prev.upper()} -> {st.upper()}: "
                         f"{ai.get('issue') or 'anomaly detected'} (anomaly score {ai['anomaly_score']:.0f})")
            self.status_prev = st
        diag = ai.get("diagnosis")
        for fault, inj in self.injections.items():
            sub = FAULT_LIBRARY[fault]["subsystem"]
            if inj["ai_detect"] is None and (ai["subsystems"][sub]["risk"] >= 35
                                             or any(d["fault"] == fault for d in ai.get("diagnoses") or [])):
                inj["ai_detect"] = round(t - inj["t"], 1)
                self.log("detection", "info", FAULT_LIBRARY[fault]["subsystem"],
                         f"Ground AI flagged the anomaly {inj['ai_detect']:.0f} s after fault onset")
            match = next((d for d in ai.get("diagnoses") or [] if d["fault"] == fault), None)
            if inj["ai_diag"] is None and match:
                diag = match
                inj["ai_diag"] = round(t - inj["t"], 1)
                self.log("diagnosis", "warning", diag["subsystem"],
                         f"Root cause identified: {diag['label']} (p = {diag['probability']:.2f}, "
                         f"est. severity {diag['severity_est']:.2f}) {inj['ai_diag']:.0f} s after onset")
            if inj["edge_detect"] is None and any(a["channel"] in FAULT_CHANNELS[fault] for a in self.edge_alarms):
                inj["edge_detect"] = round(t - inj["t"], 1)
                lead = (inj["edge_detect"] - inj["ai_detect"]) if inj["ai_detect"] is not None else None
                msg = f"Onboard threshold alarm tripped {inj['edge_detect']:.0f} s after fault onset"
                if lead is not None:
                    msg += f" - AI detection lead time {lead:.0f} s"
                self.log("detection", "info", FAULT_LIBRARY[fault]["subsystem"], msg)
        for a in self.edge_alarms:
            key = (a["channel"], a["level"])
            if t - self.edge_seen.get(key, -1e9) > 20:
                self.log("edge", "critical" if a["level"] == "critical" else "warning", None,
                         f"Onboard limit alarm: {a['label']} = {a['value']} ({a['level']})")
            self.edge_seen[key] = t

    # --------------------------------------------------------------- what-if
    def whatif(self, action: str, horizon: int = 180, fault: str | None = None,
               severity: float = 0.0, use_diagnosis: bool = True) -> dict:
        base = self.ai.hypothesis_model(self.sim, self.twin, list(self.ai.diagnoses) if use_diagnosis else [])
        if not use_diagnosis:
            base.faults = {}
        if fault:
            base.faults[fault] = {"start": base.t, "ramp": 30.0, "target": float(severity)}
        keys = ("temp_payload", "temp_battery", "soc", "battery_voltage", "bus_current", "att_error", "cn0")
        a = base.clone(); a.apply_action(action)
        return {"t0": self.sim.t, "action": action, "hypothesis": list(base.faults),
                "no_action": propagate(base.clone(), horizon, 5, keys),
                "with_action": propagate(a, horizon, 5, keys)}

    # --------------------------------------------------------------- output
    def snapshot(self) -> dict:
        m = self.meas
        tel = {k: (round(float(v), 4) if isinstance(v, float) else v) for k, v in m.items()}
        return {
            "type": "state",
            "session": self.session,
            "t": round(self.sim.t, 1),
            "speed": self.speed,
            "paused": self.paused,
            "autonomy": self.decisions.autonomy,
            "scenario": self.scenario,
            "telemetry": tel,
            "rows": list(self.telemetry)[-max(1, self.speed):],
            "expected": {k: round(float(self.exp[k]), 4) for k in CHANNELS + ["soc"]},
            "ai": self.ai_out,
            "plant_params": getattr(self, "plant_params", None) or {},
            "forecast": self.ai.forecast,
            "comms": self.comm,
            "edge": self.edge_alarms,
            "decisions": self.decisions.public(8),
            "events": list(self.events)[-30:],
            "faults_injected": {f: round(self.sim.fault_sev(f), 3) for f in self.sim.faults},
            "detection": self.injections,
            "hil": {k: v for k, v in self.hil.items() if not k.startswith("_")},
            "config": self.sim.config(),
        }
