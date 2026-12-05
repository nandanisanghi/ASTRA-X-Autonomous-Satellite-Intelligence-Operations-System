"""ASTRA-X satellite plant simulator.

A lightweight, time-compressed physical model of a 6U-class CubeSat:
electrical power system (solar array, Li-ion battery, loads), thermal nodes,
attitude control (ADCS) and an RF downlink geometry.  It supports gradual
(ramped) fault injection so that predictive detection has something to predict.

The same class is used three ways:
  * the "actual" satellite (noise on, faults injectable),
  * the fault-free digital twin running in lock-step (noise off),
  * throw-away clones for forecasting / what-if / decision simulation.
"""
from __future__ import annotations

import copy
import math
import random

ORBIT_PERIOD_S = 360.0      # simulated seconds per orbit (time compressed)
TIME_COMPRESSION = 16.0     # 1 sim-second ~ 16 s of a real 96-minute LEO orbit
ECLIPSE_START = 0.64        # orbit phase at which eclipse begins (~36 % eclipse)
BATTERY_WH = 80.0
SOLAR_PEAK_W = 75.0

TX_POWER_W = {"low": 5.0, "normal": 9.0, "high": 14.0}
TX_GAIN_DB = {"low": -3.0, "normal": 0.0, "high": 2.5}

FAULT_LIBRARY = {
    "overheat": {"label": "Payload electronics thermal runaway", "subsystem": "thermal"},
    "battery_drain": {"label": "Abnormal battery discharge (cell degradation)", "subsystem": "power"},
    "power_spike": {"label": "Over-current on payload power bus", "subsystem": "power"},
    "comm_degradation": {"label": "RF link degradation (fading / interference)", "subsystem": "comms"},
    "gyro_drift": {"label": "IMU gyroscope bias drift", "subsystem": "adcs"},
    "solar_panel": {"label": "Solar array string failure", "subsystem": "power"},
}

# Operator / autonomy commands the plant understands.
ACTIONS = {
    "monitor": "Continue monitoring (no change)",
    "payload_off": "Power down payload / isolate payload bus",
    "payload_on": "Power up payload",
    "load_shed": "Shed non-essential loads (payload off, TX low)",
    "safe_mode": "Enter SAFE mode (payload off, TX low, coarse ADCS)",
    "nominal_mode": "Return to NOMINAL mode",
    "tx_low": "Set transmitter to LOW power",
    "tx_normal": "Set transmitter to NORMAL power",
    "tx_high": "Set transmitter to HIGH power",
    "heater_off": "Disable battery heater",
    "heater_on": "Enable battery heater",
    "gyro_recal": "Recalibrate gyroscope bias",
}

STATE_FIELDS = (
    "t", "soc", "temp_payload", "temp_battery", "temp_obc", "temp_panel", "att_error",
    "heater_on", "payload_on", "heater_enabled", "tx_power", "adcs_mode", "gyro_cal",
)


def _relax(value: float, target: float, tau: float, dt: float) -> float:
    if dt <= 0:
        return value
    return value + (target - value) * (1.0 - math.exp(-dt / tau))


class Satellite:
    # Plant parameters. The digital twin always uses the defaults; the "actual"
    # satellite can be given different values to test robustness to model mismatch.
    DEFAULT_PARAMS = {"noise_scale": 1.0, "solar_scale": 1.0, "load_scale": 1.0, "capacity_scale": 1.0,
                      "tau_scale": 1.0, "temp_bias": 0.0}

    def __init__(self, seed: int | None = None, noise: bool = True, params: dict | None = None):
        self.params = {**self.DEFAULT_PARAMS, **(params or {})}
        self.rng = random.Random(seed)
        self.noise = noise
        self.t = 0.0
        # configuration
        self.payload_on = True
        self.heater_enabled = True
        self.heater_on = False
        self.tx_power = "normal"
        self.adcs_mode = "nominal"
        self.gyro_cal = 0.0
        # physical state
        self.soc = 88.0
        self.temp_payload = 30.0
        self.temp_battery = 17.0
        self.temp_obc = 27.0
        self.temp_panel = 50.0
        self.att_error = 0.4
        self.faults: dict[str, dict] = {}
        self.out: dict = {}
        self._compute(0.0)

    # ------------------------------------------------------------------ faults
    def fault_sev(self, name: str) -> float:
        f = self.faults.get(name)
        if not f:
            return 0.0
        if f["ramp"] <= 0:
            return f["target"]
        frac = (self.t - f["start"]) / f["ramp"]
        return max(0.0, min(1.0, frac)) * f["target"]

    def inject(self, name: str, severity: float = 1.0, ramp: float = 60.0) -> None:
        if name not in FAULT_LIBRARY:
            raise ValueError(f"unknown fault {name}")
        self.faults[name] = {"start": self.t, "ramp": float(ramp), "target": float(severity)}

    def clear(self, name: str | None = None) -> None:
        if name is None:
            self.faults.clear()
        else:
            self.faults.pop(name, None)

    # ----------------------------------------------------------------- actions
    def apply_action(self, action: str) -> None:
        if action == "payload_off":
            self.payload_on = False
        elif action == "payload_on":
            self.payload_on = True
        elif action == "load_shed":
            self.payload_on = False
            self.tx_power = "low"
        elif action == "safe_mode":
            self.payload_on = False
            self.tx_power = "low"
            self.adcs_mode = "safe"
        elif action == "nominal_mode":
            self.payload_on = True
            self.tx_power = "normal"
            self.adcs_mode = "nominal"
            self.heater_enabled = True
        elif action in ("tx_low", "tx_normal", "tx_high"):
            self.tx_power = action[3:]
        elif action == "heater_off":
            self.heater_enabled = False
        elif action == "heater_on":
            self.heater_enabled = True
        elif action == "gyro_recal":
            self.gyro_cal = 0.9 * self.fault_sev("gyro_drift")
        elif action == "monitor":
            pass
        else:
            raise ValueError(f"unknown action {action}")

    # ------------------------------------------------------------ twin helpers
    def sync_state(self, other: "Satellite") -> None:
        for f in STATE_FIELDS:
            setattr(self, f, getattr(other, f))

    def clone(self) -> "Satellite":
        return copy.deepcopy(self)

    def config(self) -> dict:
        return {
            "payload_on": self.payload_on,
            "heater_enabled": self.heater_enabled,
            "heater_on": self.heater_on,
            "tx_power": self.tx_power,
            "adcs_mode": self.adcs_mode,
        }

    # ---------------------------------------------------------------- dynamics
    def _n(self, sigma: float) -> float:
        return self.rng.gauss(0.0, sigma * self.params["noise_scale"]) if self.noise else 0.0

    def step(self, dt: float = 1.0) -> dict:
        self.t += dt
        self._compute(dt)
        return self.out

    def _compute(self, dt: float) -> None:
        phase = (self.t % ORBIT_PERIOD_S) / ORBIT_PERIOD_S
        eclipse = phase >= ECLIPSE_START
        sv = {k: self.fault_sev(k) for k in FAULT_LIBRARY}

        # --- power generation
        sun = 0.0 if eclipse else 0.82 + 0.18 * math.sin(math.pi * phase / ECLIPSE_START)
        P = self.params
        solar = P["solar_scale"] * SOLAR_PEAK_W * sun * (1.0 - 0.55 * sv["solar_panel"])

        # --- battery heater thermostat (hysteresis)
        if self.heater_enabled:
            if self.temp_battery < 8.0:
                self.heater_on = True
            elif self.temp_battery > 14.0:
                self.heater_on = False
        else:
            self.heater_on = False

        # --- loads
        payload_w = 0.0
        if self.payload_on:
            payload_w = 16.0 + 14.0 * sv["power_spike"] + 5.0 * sv["overheat"]
        adcs_w = 4.0 if self.adcs_mode == "nominal" else 2.5
        heater_w = 6.0 if self.heater_on else 0.0
        load = (9.0 + adcs_w + payload_w + heater_w + TX_POWER_W[self.tx_power]) * P["load_scale"]
        leak = 22.0 * sv["battery_drain"]  # internal self-discharge, not on the bus

        net = solar - load - leak
        if net > 0:
            net *= 0.92  # charge efficiency
        prev_soc = self.soc
        self.soc = min(100.0, max(0.0, self.soc + net * dt * TIME_COMPRESSION / 3600.0 / (BATTERY_WH * P["capacity_scale"]) * 100.0))
        soc_rate = (self.soc - prev_soc) / dt * 60.0 if dt > 0 else 0.0  # % per sim-minute

        v_oc = 6.2 + 2.1 * self.soc / 100.0
        i_batt = (load - solar) / max(5.5, v_oc)
        v = min(8.45, v_oc - 0.07 * i_batt - 0.25 * sv["battery_drain"])
        v_noise = 0.012 + 0.12 * sv["overheat"] + 0.10 * sv["power_spike"]
        bus_i = load / max(v, 5.0)

        # --- thermal nodes
        tp_target = (2.0 if eclipse else 18.0) + (14.0 if self.payload_on else 0.0)
        tp_target += 40.0 * sv["overheat"] * (1.0 if self.payload_on else 0.25)
        tp_target += 12.0 * sv["power_spike"] if self.payload_on else 0.0
        tb_target = (8.0 if eclipse else 18.0) + (7.0 if self.heater_on else 0.0) + 20.0 * sv["battery_drain"]
        to_target = (20.0 if eclipse else 27.0) + 0.15 * (self.temp_payload - 20.0)
        tpan_target = (-35.0 if eclipse else 55.0) + 8.0 * sv["solar_panel"]
        ts, tb = P["tau_scale"], P["temp_bias"]
        self.temp_payload = _relax(self.temp_payload, tp_target + tb, 25.0 * ts, dt)
        self.temp_battery = _relax(self.temp_battery, tb_target + tb, 40.0 * ts, dt)
        self.temp_obc = _relax(self.temp_obc, to_target + tb, 30.0 * ts, dt)
        self.temp_panel = _relax(self.temp_panel, tpan_target, 20.0 * ts, dt)

        # --- attitude
        drift = 0.9 * sv["gyro_drift"] - self.gyro_cal
        att_target = (0.4 if self.adcs_mode == "nominal" else 1.0) + 6.0 * abs(drift)
        self.att_error = _relax(self.att_error, att_target, 15.0, dt)

        # --- RF geometry: two ground-station passes per orbit with a short handover gap
        pp = (phase * 2.0) % 1.0
        elev = 6.0 + 74.0 * math.sin(math.pi * pp / 0.88) if pp < 0.88 else -5.0
        visible = elev > 5.0
        cn0 = 61.5 + 13.0 * math.sin(math.radians(max(elev, 0.0))) + TX_GAIN_DB[self.tx_power]
        cd = sv["comm_degradation"]
        cn0 -= 11.0 * cd + 3.0 * cd * (0.5 + 0.5 * math.sin(self.t / 7.0))

        self.out = {
            "t": round(self.t, 2),
            "phase": phase,
            "in_eclipse": eclipse,
            "solar_power": max(0.0, solar + self._n(0.4)),
            "load_power": load,
            "battery_voltage": v + self._n(v_noise),
            "bus_current": bus_i + self._n(0.03),
            "soc": self.soc,
            "soc_rate": soc_rate + self._n(0.02),
            "temp_payload": self.temp_payload + self._n(0.12),
            "temp_battery": self.temp_battery + self._n(0.12),
            "temp_obc": self.temp_obc + self._n(0.12),
            "temp_panel": self.temp_panel + self._n(0.3),
            "gyro_x": self._n(0.02),
            "gyro_y": self._n(0.02),
            "gyro_z": drift + self._n(0.02),
            "att_error": self.att_error + self._n(0.03),
            "elevation": elev,
            "link_visible": visible,
            "cn0": cn0 + self._n(0.35),
            **self.config(),
        }


def propagate(model: Satellite, steps: int, record_every: int = 5, keys=None) -> dict:
    """Run a (cloned) model forward and return sampled trajectories."""
    keys = keys or ("temp_payload", "temp_battery", "soc", "battery_voltage", "bus_current", "att_error", "cn0")
    traj = {k: [] for k in keys}
    traj["t"] = []
    for i in range(1, steps + 1):
        out = model.step(1.0)
        if i % record_every == 0:
            traj["t"].append(out["t"])
            for k in keys:
                traj[k].append(round(float(out[k]), 3))
    return traj
