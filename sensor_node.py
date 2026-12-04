"""A simulated sensor node: it behaves like door counters that send people counts to the server.

Run the server first (python app.py), then in a SECOND Command Prompt:

    python sensor_node.py                 -> readings follow the real clock
    python sensor_node.py 12              -> pretend it is 12 noon (demo)
    python sensor_node.py 15 surge=B16    -> pretend it is 3 PM but the Cafeteria fills up (builds up over `ramp` seconds)
    python sensor_node.py surge=B16 ramp=60  -> same, but the build-up takes 60 seconds (default 40)
    python sensor_node.py day=0 hour=12   -> pretend it is Monday noon

Readings from a demo (pretend time or surge) are shown on the map and used for routing,
but are NOT saved for training, so the AI model is not confused by fake events.
Stop with Ctrl+C.
"""
import json
import os
import random
import sys
import time
import urllib.request
from datetime import datetime

from simulator import ZONES, one_count, capacity_of

SERVER = "http://127.0.0.1:5000/api/sensor"
INTERVAL = 3   # seconds between readings
# Must match CAMPUSNAV_SENSOR_KEY on the server (set the same environment variable before running both).
API_KEY = os.environ.get("CAMPUSNAV_SENSOR_KEY", "campusnav-sensor-key")

day = hour = None
surge = []
ramp = 40          # seconds the surge takes to build up (a gradual rise is what the 15-minute forecast detects)
for arg in sys.argv[1:]:
    if arg.startswith("surge="):
        surge = arg[6:].split(",")
    elif arg.startswith("ramp="):
        ramp = float(arg[5:])
    elif arg.startswith("day="):
        day = int(arg[4:])
    elif arg.startswith("hour="):
        hour = int(arg[5:])
    elif arg.isdigit():
        hour = int(arg)
demo = hour is not None or day is not None or bool(surge)

last = {}
started = time.time()
print("Sensor node started: %d door counters" % len(ZONES), "(demo mode, readings not saved for training)" if demo else "(real-time mode)")
while True:
    now = datetime.now()
    d = now.weekday() if day is None else day
    h = now.hour if hour is None else hour
    readings = []
    for z in ZONES:
        count, cap, ratio = one_count(z, d, h)
        if z["id"] in surge:
            grow = min(1.0, (time.time() - started) / ramp)
            count = int(count + (cap * random.uniform(0.9, 1.0) - count) * grow)
        count = round(0.6 * last.get(z["id"], count) + 0.4 * count)   # smooth, so numbers change gradually
        last[z["id"]] = count
        readings.append({"zone": z["id"], "count": count, "sensor": z["id"] + "-door-counter",
                         "day": d, "hour": h, "demo": demo})
    body = json.dumps({"readings": readings}).encode()
    req = urllib.request.Request(SERVER, data=body, headers={"Content-Type": "application/json", "X-API-Key": API_KEY})
    try:
        reply = json.loads(urllib.request.urlopen(req, timeout=5).read())
        print(now.strftime("%H:%M:%S"), "sent", reply.get("accepted"), "readings",
              "| surge: " + ",".join(surge) if surge else "")
    except Exception as e:
        print("Could not reach the server (is 'python app.py' running?):", e)
    time.sleep(INTERVAL)