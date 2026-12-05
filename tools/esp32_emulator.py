"""Software stand-in for the ESP32 sensor node (no hardware needed).

    python tools/esp32_emulator.py                    # nominal readings
    python tools/esp32_emulator.py --heat-after 30    # start "warming the sensor" after 30 s
    python tools/esp32_emulator.py --spin-after 30    # rotate the board after 30 s

Posts the same JSON the firmware sends to /api/ingest twice per second.
Standard library only.
"""
import argparse
import json
import math
import random
import time
import urllib.request

ap = argparse.ArgumentParser()
ap.add_argument("--url", default="http://localhost:8000/api/ingest")
ap.add_argument("--heat-after", type=float, default=None, help="seconds before the temperature starts rising")
ap.add_argument("--spin-after", type=float, default=None, help="seconds before the gyro shows rotation")
a = ap.parse_args()

t0 = time.time()
temp = 27.0
print(f"Emulated ESP32 -> {a.url}  (Ctrl+C to stop)")
while True:
    el = time.time() - t0
    target = 27.0 + (9.0 if a.heat_after is not None and el > a.heat_after else 0.0)
    temp += (target - temp) * 0.04 + random.gauss(0, 0.05)
    gz = random.gauss(0, 0.4) + (25.0 * math.sin(el) if a.spin_after is not None and el > a.spin_after else 0.0)
    body = {"device_id": "esp32-emulator", "temp_c": round(temp, 2), "bus_voltage_v": round(5.02 + random.gauss(0, 0.01), 3),
            "current_ma": round(120 + random.gauss(0, 2), 1), "gyro_z_dps": round(gz, 2),
            "accel_x_g": 0.01, "accel_y_g": -0.02, "accel_z_g": 1.0}
    try:
        req = urllib.request.Request(a.url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=2).read()
        print(f"\rT+{el:6.1f}s temp {temp:5.2f} C  gyro_z {gz:6.2f} dps", end="", flush=True)
    except Exception as exc:
        print("\nserver not reachable:", exc)
        time.sleep(2)
    time.sleep(0.5)
