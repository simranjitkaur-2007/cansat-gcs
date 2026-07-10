"""
app.py
------
Real-hardware backend for your CanSat GCS dashboard. Replaces the old
`simulate_cansat_telemetry()` random-data thread with an actual serial
reader, while keeping every Socket.IO event name and REST route your
templates/index.html already uses:

  socket.on('telemetry_update', ...)   <- unchanged shape, real data now
  socket.on('serial_log', ...)         <- unchanged
  socket.emit('user_command', {...})   <- now actually writes to the port
  GET  /api/export/csv                 <- unchanged
  GET  /api/export/graphs              <- unchanged
  POST /api/sync-pc-time               <- unchanged

New, needed because baud isn't fixed:
  GET  /api/ports   -> list of serial ports + available baud rates
  POST /api/connect  {port, baud}
  POST /api/disconnect
  GET  /api/status

Run with:  python app.py
Then open http://127.0.0.1:5000 — use the new Connection panel in the header
to pick your port and baud rate before telemetry will start flowing.
"""

import csv
import io
import json
import threading
import time

from flask import Flask, render_template, Response, jsonify, request
from flask_socketio import SocketIO

from config import mission_state, state_lock, telemetry_history, serial_log, BAUD_OPTIONS
import serial_reader
import telemetry

app = Flask(__name__)
app.config["SECRET_KEY"] = "cansat_secret_2026"
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="threading")

read_thread = None
stop_event = threading.Event()


# ---------------------------------------------------------------------------
# Logging helper — mirrors the original append_serial(), same event name
# ---------------------------------------------------------------------------
def append_serial(message):
    entry = {"time": time.strftime("%H:%M:%S", time.localtime()), "message": message}
    serial_log.append(entry)
    socketio.emit("serial_log", entry)


def on_raw_line(line):
    append_serial(f"RX: {line}")


def on_packet(raw):
    try:
        packet = telemetry.build_structured_packet(raw)
        socketio.emit("telemetry_update", packet)
    except Exception as e:
        print(f"[ERROR] Failed to process packet: {e}")
        append_serial(f"ERROR processing packet: {e}")


# ---------------------------------------------------------------------------
# Connection management
# ---------------------------------------------------------------------------
def start_reading(port, baud):
    global read_thread, stop_event

    if read_thread and read_thread.is_alive():
        stop_event.set()
        read_thread.join(timeout=2)

    stop_event = threading.Event()
    read_thread = threading.Thread(
        target=serial_reader.listen_serial,
        args=(port, baud, on_packet, on_raw_line, stop_event),
        daemon=True,
        name=f"Serial-{port}",
    )
    read_thread.start()

    with state_lock:
        mission_state["connected"] = True
        mission_state["port"] = port
        mission_state["baud"] = baud
        mission_state["start_time"] = time.time()


def stop_reading():
    global read_thread
    if read_thread and read_thread.is_alive():
        stop_event.set()
        read_thread.join(timeout=3)
    read_thread = None
    with state_lock:
        mission_state["connected"] = False
        mission_state["port"] = None
        mission_state["baud"] = None


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/ports", methods=["GET"])
def api_ports():
    return jsonify({
        "ports": serial_reader.list_serial_ports(),
        "baud_options": BAUD_OPTIONS,
    })


@app.route("/api/connect", methods=["POST"])
def api_connect():
    body = request.get_json(silent=True) or {}
    port = body.get("port")
    baud = body.get("baud")

    if not port:
        return jsonify({"error": "port is required"}), 400
    if not baud or int(baud) not in BAUD_OPTIONS:
        return jsonify({"error": f"baud must be one of {BAUD_OPTIONS}"}), 400

    start_reading(port, int(baud))
    append_serial(f"Connecting to {port} @ {baud} baud...")
    return jsonify({"status": "success", "port": port, "baud": int(baud)})


@app.route("/api/disconnect", methods=["POST"])
def api_disconnect():
    stop_reading()
    append_serial("Disconnected by user")
    return jsonify({"status": "success"})


@app.route("/api/status", methods=["GET"])
def api_status():
    with state_lock:
        return jsonify(mission_state)


@app.route("/api/export/csv")
def export_csv():
    if not telemetry_history:
        return jsonify({"error": "No telemetry data yet"}), 404

    output = io.StringIO()
    fieldnames = list(telemetry_history[0].keys())
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(telemetry_history)

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=cansat_telemetry.csv"},
    )


@app.route("/api/export/graphs")
def export_graphs():
    if not telemetry_history:
        return jsonify({"error": "No telemetry data yet"}), 404

    series = {
        "timestamps": [r["timestamp"] for r in telemetry_history],
        "ideal_altitude": [r["ideal_altitude"] for r in telemetry_history],
        "actual_altitude": [r["actual_altitude"] for r in telemetry_history],
        "temperature": [r["temp"] for r in telemetry_history],
        "pressure": [r["pressure"] for r in telemetry_history],
        "voltage": [r["voltage"] for r in telemetry_history],
    }
    return Response(
        json.dumps(series, indent=2),
        mimetype="application/json",
        headers={"Content-Disposition": "attachment; filename=cansat_graphs.json"},
    )


@app.route("/api/sync-pc-time", methods=["POST"])
def sync_pc_time():
    now = time.strftime("%H:%M:%S", time.localtime())
    append_serial(f"SYNC: PC time aligned to {now}")
    return jsonify({"status": "ok", "pc_time": now})


# ---------------------------------------------------------------------------
# Socket.IO events
# ---------------------------------------------------------------------------
@socketio.on("connect")
def handle_connect():
    for entry in list(serial_log)[-50:]:
        socketio.emit("serial_log", entry)


@socketio.on("user_command")
def handle_user_command(data):
    cmd = (data or {}).get("command", "").strip()
    if not cmd:
        return
    with state_lock:
        port, baud = mission_state["port"], mission_state["baud"]
    if not port:
        append_serial(f"CMD FAILED (not connected): {cmd}")
        return
    if serial_reader.write_command(port, baud, cmd):
        append_serial(f"CMD SENT: {cmd}")
    else:
        append_serial(f"CMD FAILED: {cmd}")


if __name__ == "__main__":
    append_serial("SYSTEM: Ground control online — waiting for serial connection")
    socketio.run(app, host="0.0.0.0", port=5000, debug=True)