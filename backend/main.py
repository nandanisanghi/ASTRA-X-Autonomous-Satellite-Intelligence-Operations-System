"""ASTRA-X ground segment server (FastAPI).

Run:  python main.py            (http://localhost:8000)
"""
from __future__ import annotations

import asyncio
import csv
import html
import io
import json
import os
import threading
from contextlib import asynccontextmanager

from fastapi import Body, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from astra.engine import SCENARIOS, Engine
from astra.simulator import Satellite, ACTIONS, FAULT_LIBRARY

BASE = os.path.dirname(os.path.abspath(__file__))
FRONTEND = os.path.join(BASE, "..", "frontend")
DATA = os.environ.get("ASTRA_DATA", os.path.join(BASE, "data"))
TICK_S = 0.5

engine: Engine | None = None
clients: set[WebSocket] = set()
INIT = {"ready": False, "message": "Starting ASTRA-X...", "error": None}


def build_engine():
    """Load (or on first run, train) the models without blocking the web server."""
    global engine

    def log(msg):
        print(msg, flush=True)
        INIT["message"] = msg

    try:
        log("[ASTRA-X] loading AI models (first start trains them, ~30-60 s)...")
        engine = Engine(os.path.join(DATA, "astra.db"), log=log)
        INIT.update(ready=True, message="ready")
    except Exception as exc:  # surface the failure in the UI instead of a dead server
        INIT.update(error=repr(exc), message=f"Model initialisation failed: {exc!r}")
        print("[ASTRA-X] init failed:", repr(exc), flush=True)


def _json_default(o):
    try:
        import numpy as np
        if isinstance(o, np.generic):
            return o.item()
    except ImportError:
        pass
    return str(o)


def dumps(obj) -> str:
    return json.dumps(obj, default=_json_default)


async def run_loop():
    while True:
        await asyncio.sleep(TICK_S)
        if engine is None:
            continue
        try:
            engine.tick()
            if clients:
                msg = dumps(engine.snapshot())
                dead = []
                for ws in list(clients):
                    try:
                        await ws.send_text(msg)
                    except Exception:
                        dead.append(ws)
                for ws in dead:
                    clients.discard(ws)
        except Exception as exc:  # keep mission control alive
            print("[ASTRA-X] loop error:", repr(exc))


def start_mqtt(loop):
    """Optional MQTT ingest: set ASTRA_MQTT_HOST (topic astrax/telemetry)."""
    host = os.environ.get("ASTRA_MQTT_HOST")
    if not host:
        return
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        print("[ASTRA-X] ASTRA_MQTT_HOST set but paho-mqtt not installed; MQTT disabled")
        return

    def on_msg(_c, _u, msg):
        try:
            data = json.loads(msg.payload.decode())
            loop.call_soon_threadsafe(engine.hil_ingest, data)
        except Exception as exc:
            print("[ASTRA-X] bad MQTT payload:", exc)

    c = mqtt.Client()
    c.on_message = on_msg
    c.connect(host, int(os.environ.get("ASTRA_MQTT_PORT", 1883)))
    c.subscribe(os.environ.get("ASTRA_MQTT_TOPIC", "astrax/telemetry"))
    threading.Thread(target=c.loop_forever, daemon=True).start()
    print(f"[ASTRA-X] MQTT ingest listening on {host}")


@asynccontextmanager
async def lifespan(_app):
    loop = asyncio.get_running_loop()
    threading.Thread(target=build_engine, daemon=True).start()

    async def mqtt_when_ready():
        while engine is None and not INIT["error"]:
            await asyncio.sleep(0.5)
        if engine is not None:
            start_mqtt(loop)

    asyncio.create_task(mqtt_when_ready())
    task = asyncio.create_task(run_loop())
    yield
    task.cancel()


app = FastAPI(title="ASTRA-X Mission Control", version="2.0", lifespan=lifespan)


@app.middleware("http")
async def require_engine(request, call_next):
    p = request.url.path
    if p.startswith("/api/") and p != "/api/status" and engine is None:
        return JSONResponse({"detail": INIT["message"], "initializing": True}, status_code=503)
    return await call_next(request)


@app.get("/api/status")
async def api_status():
    return INIT


# ------------------------------------------------------------------ realtime
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    while engine is None:
        try:
            await ws.send_text(dumps({"type": "status", **INIT}))
        except Exception:
            return
        await asyncio.sleep(1.0)
    clients.add(ws)
    await ws.send_text(dumps({"type": "backlog", "telemetry": list(engine.telemetry)[-600:],
                              "meta": meta()}))
    await ws.send_text(dumps(engine.snapshot()))
    try:
        while True:
            await ws.receive_text()  # client pings; commands go over REST
    except WebSocketDisconnect:
        pass
    finally:
        clients.discard(ws)


def meta():
    return {
        "faults": FAULT_LIBRARY,
        "actions": ACTIONS,
        "scenarios": {k: v["title"] for k, v in SCENARIOS.items()},
        "model_card": engine.ai.model_card,
        "session": engine.session,
    }


# ---------------------------------------------------------------------- REST
@app.get("/api/meta")
async def api_meta():
    return JSONResponse(content=json.loads(dumps(meta())))


@app.get("/api/state")
async def api_state():
    return JSONResponse(content=json.loads(dumps(engine.snapshot())))


@app.post("/api/fault")
async def api_fault(body: dict = Body(...)):
    name = body.get("name")
    if name not in FAULT_LIBRARY:
        raise HTTPException(400, f"unknown fault; choose from {list(FAULT_LIBRARY)}")
    engine.inject(name, float(body.get("severity", 1.0)), float(body.get("ramp", 60)))
    return {"ok": True}


@app.post("/api/clear")
async def api_clear():
    engine.clear_faults()
    return {"ok": True}


@app.post("/api/action")
async def api_action(body: dict = Body(...)):
    a = body.get("action")
    if a not in ACTIONS:
        raise HTTPException(400, "unknown action")
    engine.apply_action(a, source="operator (manual)")
    return {"ok": True}


@app.post("/api/scenario/{name}")
async def api_scenario(name: str):
    if name not in SCENARIOS:
        raise HTTPException(404, "unknown scenario")
    engine.start_scenario(name)
    return {"ok": True}


@app.post("/api/control")
async def api_control(body: dict = Body(...)):
    if "speed" in body:
        engine.speed = max(1, min(10, int(body["speed"])))
    if "paused" in body:
        engine.paused = bool(body["paused"])
    if "autonomy" in body and body["autonomy"] in ("advisory", "semi"):
        engine.decisions.autonomy = body["autonomy"]
        engine.log("system", "info", None, f"Autonomy level set to {body['autonomy'].upper()}")
    if "adaptive_comms" in body:
        engine.comms.set_adaptive(bool(body["adaptive_comms"]))
        engine.log("comms", "info", "comms",
                   "Adaptive link control " + ("ENABLED" if body["adaptive_comms"] else "DISABLED (fixed 8PSK 2/3)"))
    if "hil_enabled" in body:
        engine.hil["enabled"] = bool(body["hil_enabled"])
    return {"ok": True}


MISMATCH_PRESET = {"noise_scale": 1.5, "solar_scale": 0.92, "load_scale": 1.06, "capacity_scale": 0.9,
                   "tau_scale": 1.2, "temp_bias": 2.0}


@app.post("/api/plant")
async def api_plant(body: dict = Body(...)):
    """Make the simulated spacecraft differ from its digital twin.
    {"preset": "mismatch" | "matched"} or explicit {"params": {...}}."""
    if body.get("preset") == "mismatch":
        params = MISMATCH_PRESET
    elif body.get("preset") == "matched":
        params = {}
    else:
        params = body.get("params") or {}
        bad = [k for k in params if k not in Satellite.DEFAULT_PARAMS]
        if bad:
            raise HTTPException(400, f"unknown plant parameters {bad}; allowed {list(Satellite.DEFAULT_PARAMS)}")
    engine.set_plant_params(params)
    return {"ok": True, "params": engine.plant_params}


@app.post("/api/recalibrate")
async def api_recalibrate():
    engine.recalibrate()
    return {"ok": True}


@app.post("/api/reset")
async def api_reset():
    engine.reset()
    return {"ok": True}


def _decision(did: int):
    d = next((x for x in engine.decisions.decisions if x["id"] == did), None)
    if not d:
        raise HTTPException(404, "decision not found")
    return d


@app.get("/api/decision/{did}")
async def api_decision(did: int):
    d = _decision(did)
    full = next(x for x in engine.decisions.public(1000, with_traj=True) if x["id"] == did)
    return JSONResponse(content=json.loads(dumps({**full, "t0": d.get("simulated_at", d["created"])})))


@app.post("/api/decision/{did}/approve")
async def api_approve(did: int, body: dict = Body(default={})):
    d = _decision(did)
    if d["status"] != "pending":
        raise HTTPException(409, f"decision is {d['status']}")
    action = body.get("action") or d["recommended"]
    if action not in [c["action"] for c in d["candidates"]]:
        raise HTTPException(400, "action not among evaluated candidates")
    engine.decisions.execute(engine, d, action, by=body.get("operator", "operator"))
    return {"ok": True}


@app.post("/api/decision/{did}/reject")
async def api_reject(did: int):
    d = _decision(did)
    if d["status"] != "pending":
        raise HTTPException(409, f"decision is {d['status']}")
    engine.decisions.reject(engine, d)
    return {"ok": True}


@app.post("/api/decision/{did}/resimulate")
async def api_resim(did: int):
    d = _decision(did)
    engine.decisions.resimulate(engine, d)
    return {"ok": True}


@app.post("/api/whatif")
async def api_whatif(body: dict = Body(...)):
    action = body.get("action", "monitor")
    if action not in ACTIONS:
        raise HTTPException(400, "unknown action")
    fault = body.get("fault") or None
    if fault and fault not in FAULT_LIBRARY:
        raise HTTPException(400, "unknown fault")
    res = engine.whatif(action, int(body.get("horizon", 180)), fault, float(body.get("severity", 0.8)),
                        bool(body.get("use_diagnosis", True)))
    return JSONResponse(content=json.loads(dumps(res)))


@app.post("/api/ingest")
async def api_ingest(body: dict = Body(...)):
    """Hardware-in-the-loop telemetry from the ESP32 node (HTTP JSON)."""
    engine.hil_ingest(body)
    return {"ok": True, "t": engine.sim.t}


@app.post("/api/hil/calibrate")
async def api_hil_cal():
    engine.hil_calibrate()
    return {"ok": True}


@app.get("/api/history")
async def api_history(limit: int = 500, session: str | None = None, kind: str | None = None):
    return {"sessions": engine.history.sessions(),
            "events": engine.history.query(limit, session, kind)}


@app.get("/api/model")
async def api_model():
    return JSONResponse(content=json.loads(dumps(engine.ai.model_card)))


@app.get("/api/telemetry.csv")
async def api_csv():
    rows = list(engine.telemetry)
    buf = io.StringIO()
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                             headers={"Content-Disposition": f"attachment; filename=astrax-{engine.session}.csv"})


@app.get("/api/report", response_class=HTMLResponse)
async def api_report():
    s = engine.snapshot()
    ai, mc = s["ai"], engine.ai.model_card
    esc = html.escape
    det_rows = "".join(
        f"<tr><td>{esc(FAULT_LIBRARY[f]['label'])}</td><td>{d['ai_detect']}</td><td>{d['ai_diag']}</td>"
        f"<td>{d['edge_detect']}</td></tr>" for f, d in s["detection"].items()) or "<tr><td colspan=4>No faults injected in this session</td></tr>"
    dec_rows = "".join(
        f"<tr><td>#{d['id']}</td><td>{esc(d['issue'])}</td><td>{esc(ACTIONS[d['recommended']])}</td>"
        f"<td>{esc(d['status'])}</td><td>{esc(str((d.get('outcome') or {}).get('result', '-')))}</td></tr>"
        for d in engine.decisions.public(100)) or "<tr><td colspan=5>No decisions</td></tr>"
    ev_rows = "".join(f"<tr><td>{e['wall']}</td><td>{e['t']}</td><td>{esc(e['kind'])}</td><td>{esc(e['level'])}</td>"
                      f"<td>{esc(e['message'])}</td></tr>" for e in list(engine.events)[::-1][:200])
    subs = "".join(f"<tr><td>{v['label']}</td><td>{v['risk']}</td><td>{v['status']}</td></tr>"
                   for v in ai["subsystems"].values())
    fc = mc.get("fault_classifier", {})
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>ASTRA-X mission report {engine.session}</title>
<style>body{{font-family:system-ui,Segoe UI,sans-serif;max-width:960px;margin:32px auto;color:#1b2330;padding:0 16px}}
table{{border-collapse:collapse;width:100%;margin:8px 0 24px;font-size:14px}}td,th{{border:1px solid #d5dbe3;padding:6px 8px;text-align:left}}
th{{background:#eef2f7}}h1{{margin-bottom:0}}.muted{{color:#5b6675}}.note{{background:#fff7e0;border:1px solid #f0d78c;padding:10px;border-radius:6px}}</style></head><body>
<h1>ASTRA-X mission report</h1><p class="muted">Session {engine.session} &middot; simulated time {s['t']:.0f} s &middot; status {ai['status'].upper()} &middot; health {ai['health']}</p>
<p class="note">Prototype report. All telemetry is simulated (optionally blended with hardware-in-the-loop sensor data); actions were executed only in simulation. Model metrics come from synthetic data and are not evidence of real spacecraft performance.</p>
<h2>Subsystem risk</h2><table><tr><th>Subsystem</th><th>Risk (0-100)</th><th>Status</th></tr>{subs}</table>
<h2>Detection performance (this session)</h2><p class="muted">Seconds after fault onset. Edge = onboard fixed-threshold monitor.</p>
<table><tr><th>Fault</th><th>AI anomaly flag</th><th>AI root-cause</th><th>Threshold alarm</th></tr>{det_rows}</table>
<h2>Decisions</h2><table><tr><th>ID</th><th>Issue</th><th>Recommended</th><th>Status</th><th>Outcome</th></tr>{dec_rows}</table>
<h2>Communications</h2><p>Adaptive link delivered {s['comms']['delivered_mb'].get('adaptive', 0)} Mbit vs fixed configuration {s['comms']['delivered_mb'].get('fixed', 0)} Mbit; frame loss {s['comms']['frame_loss'].get('adaptive', 0):.4f} vs {s['comms']['frame_loss'].get('fixed', 0):.4f}; {s['comms']['switches']} adaptations.</p>
<h2>Model card</h2><p>Fault classifier hold-out accuracy {fc.get('holdout_accuracy')} / macro-F1 {fc.get('holdout_macro_f1')} on {fc.get('samples')} synthetic samples. {esc(mc.get('data', ''))}.</p>
<h2>Event log</h2><table><tr><th>Wall</th><th>Sim t</th><th>Kind</th><th>Level</th><th>Message</th></tr>{ev_rows}</table>
</body></html>"""


# ------------------------------------------------------------------ frontend
@app.get("/")
async def index():
    return FileResponse(os.path.join(FRONTEND, "index.html"))


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")


if __name__ == "__main__":
    import argparse

    import uvicorn
    ap = argparse.ArgumentParser(description="ASTRA-X mission control server")
    ap.add_argument("--host", default=os.environ.get("ASTRA_HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("ASTRA_PORT", 8000)))
    a = ap.parse_args()
    uvicorn.run(app, host=a.host, port=a.port)
