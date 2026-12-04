CampusNav DNSC  -  how to run
=============================
One time setup:   pip install -r requirements.txt

Security settings (set BEFORE starting the server and the sensor node, same Command Prompt/terminal):
    set CAMPUSNAV_ADMIN_PASSWORD=your-own-password        (Windows;  Linux/Mac: export ...)
    set CAMPUSNAV_SENSOR_KEY=your-own-sensor-key
    set CAMPUSNAV_SECRET_KEY=any-long-random-text         (optional, keeps admin logins after a restart)
  If you skip this, the demo defaults are used (admin password: campusnav-admin) and a warning is printed.
  /admin and the model/retrain endpoints need the admin login (/login). /api/sensor needs the X-API-Key header,
  which sensor_node.py sends automatically from CAMPUSNAV_SENSOR_KEY.
  If waitress is installed (it is in requirements.txt) the server uses it instead of the Flask development server.

Terminal 1 (the server):
    venv\Scripts\activate
    python app.py              -> open http://127.0.0.1:5000   (admin page: /admin, asks for the admin password)

Terminal 2 (the simulated sensors):
    venv\Scripts\activate
    python sensor_node.py                      real-time readings (saved for AI training)
    python sensor_node.py 12                   demo: pretend it is 12 noon
    python sensor_node.py 15 surge=B16         demo: Cafeteria suddenly gets very busy at 3 PM
  (demo readings are shown and used for routing, but NOT saved for training)

Demo script
  1. Open the map: the sensor line says "not connected (simulated numbers)".
  2. Start sensor_node.py: the line changes to "61/61 reporting live".
  3. Tick "Avoid crowded paths", choose Administration Building -> Bugsai TBI Office.
  4. Stop it and start:  python sensor_node.py 15 surge=B16   then choose "Sensors only": the route changes.
     Choose "AI prediction only": it does not (the AI expects a quiet 3 PM). "Smart" uses the busier of both.
  5. Open /admin: see the sensors, the AI model (rows learned, accuracy) and press "Retrain model now".

How the IoT + AI parts connect
  sensor_node.py --HTTP POST--> /api/sensor --> sensor_store.py --> live readings + sensor_log.csv
  crowd_history.csv + sensor_log.csv --> model.py (decision tree) --> AI predictions
  live readings + AI predictions --> crowd levels --> routing.py (crowd_penalties) --> the route
  new sensor rows (300+) --> automatic retraining; or use the button on /admin

15-minute AI forecast (the "real AI signal")
  The first start creates crowd_series.csv (simulated 5-minute data with surges) and trains a forecast model (about 10 s).
  For "Right now", the AI uses each sensor's recent trend to predict the crowd 15 minutes ahead, so it can react
  to a surge that has just started. It needs 15 minutes of sensor history per building.
  Quick demo: start the server with  CAMPUSNAV_TIME_SCALE=30  set (1 real second counts as 30 seconds), run
  python sensor_node.py for about 40 seconds, stop it, then run  python sensor_node.py surge=B16 ramp=40
  and choose "AI prediction only" or "Smart" with "Avoid crowded paths" ticked.
  The admin page shows how the forecast compares with the hour-average method on 3 days it never trained on.

Construction (closed paths)
  Admin: open /admin, click a white path on the map, choose Closed or Narrow / slow, add a reason and an optional end date, Save.
  Users see the path in red (closed) or amber (slow) on the map, a "Construction notices" list, and routes avoid closed paths
  (a note shows the detour). "Reopen path" removes it; a notice with an end date reopens by itself after that day.
  Notices are saved in closures.json. The 3D map does not draw them yet, but its routes still avoid closed paths.

Adding a new building (admin)
  1. Open /admin, turn on editor mode (pencil icon), click "Add building".
  2. Type the name (and optionally the capacity in people), then click the corners of the building on the satellite
     picture (3 or more). Click the first yellow corner again, or press "Finish building".
  3. The building gets its id (B62, B63, ...) and one entrance (blue dot) on its outline. Drag the dot if the door is
     elsewhere, then use "Draw / connect path" to join it to a nearby path. After that it can be chosen in the navigator.
  4. Sensors and AI: no restart is needed. Run sensor_node.py again so it reports the new building (real counters just
     send the new id). Until the AI has about 100 rows for it, it uses the typical weekday pattern for that place; it learns
     the building by itself from the sensor log (automatic retraining, or "Retrain model now").
  A building added by mistake can be deleted: click it in editor mode, then "Delete this building" (this also removes its
  entrances and the paths attached to them). The original campus buildings can not be deleted. Deleted ids are never reused.

Connecting paths to junctions (admin, editor mode)
  - "Add junction": click ON an existing path and the junction is placed on it; the path is split in two there, so other
    paths can connect to it. (Clicking in empty space makes a free-standing junction as before.)
  - "Draw / connect path": starting or ending ON an existing path splits it and joins your new path to it.
  - To make an existing path end at a different junction: drag its junction and drop it on top of the other junction (or an
    entrance), then Save. The two are merged and every path that ended there now ends at the other point.
  - A junction that split a path can be undone: click it, then "Reset to original". The path is joined back together.

Undoing map edits
  - One item: in editor mode click the building / path / dot, then "Reset to original" (or "Delete this building").
  - Everything: editor mode, then the red "Revert ALL map edits" button. The map goes back to campus_original.geojson and your
    current map is first saved as campus_before_revert_<date>.geojson (copy it back over campus.geojson to undo the revert).
  - Without the button: stop the server, copy campus_original.geojson over campus.geojson, start the server again.
  Anything you added (buildings, paths, junctions) is not in the original, so it is removed too.

Extra tools
  python get_vendor.py                          one time, with internet: saves the map libraries locally (offline scripts)
  python -m unittest discover -s tests -v       automated tests
  python benefit_report.py                      measures what "Avoid crowded paths" gains vs. costs (saves benefit_report.csv)
  DEPLOYMENT.md                                 how to deploy and run a campus pilot

Files
  app.py          server, admin login, sensor API key and all /api endpoints
  static/campusmap.js  map code shared by the navigator and admin page (default view, layers, building names)
  sensor_store.py keeps the sensor readings and saves sensor_log.csv
  sensor_node.py  simulated door-counter device
  model.py        AI model (loads history + sensor log, retrain(), predict)
  simulator.py    pattern rules used to make the simulated numbers / history
  routing.py      graph, Dijkstra shortest path, crowd penalties, closed / slow paths
  closures.py     construction notices saved in closures.json
  make_qr.py      makes the QR codes (run again if your Wi-Fi address changes)

Safety: app.py runs with debug=False. Only set debug=True while coding on your own laptop.