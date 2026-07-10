"""
app.py
------
Entry point. Wires together:
  - Flask REST API      (connect/disconnect/config/control endpoints)
  - Flask-SocketIO      (broadcasts live telemetry to the React frontend)
  - Background threads  (one reads the serial port, one monitors it for
                          disconnects and tries to reconnect)

Run with:  python app.py
Then the frontend should point its Socket.IO client at http://<this-host>:5000
and listen for the 'telemetry' event.

IMPORTANT: if your frontend's socket code expects a different event name
than 'telemetry', or different REST paths than the ones below, tell me and
I'll adjust — I couldn't fetch your frontend repo to check directly.
"""

import threading
import time

import eventlet
eventlet.monkey_patch()

from flask import Flask, jsonify, request
from flask_cors import CORS
from flask_socketio import SocketIO

from config import gcs_state, port_state, data_lock, PORT_MONITOR_INTERVAL_SEC
import ports
import serial_reader
import telemetry
import tx_packet

# The repo's own test scripts do `from rxbackend import create_tx_packet,
# create_simple_tx_packet` — both names historically built the identical
# 78-byte packet, so both are aliased to the same builder here.
create_tx_packet = tx_packet.build_tx_packet
create_simple_tx_packet = tx_packet.build_tx_packet

# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------
app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}})
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="eventlet")

# Mutable handles to running threads / open connections. These live at
# module level (not in config.py) because they're runtime objects, not
# serializable state.
rx_thread = None
rx_stop_event = threading.Event()
tx_serial = None
monitor_thread_started = False


# ---------------------------------------------------------------------------
# Callback fired every time a new telemetry packet is parsed off the wire
# ---------------------------------------------------------------------------
def on_packet(raw_packet):
    try:
        structured = telemetry.update_calculations(raw_packet)

        # Forward to TX port if one is connected
        if port_state["connected"]:
            if not tx_packet.send_tx_packet(tx_serial, raw_packet):
                print("[FORWARD] TX send failed")
            else:
                with data_lock:
                    gcs_state["packets_forwarded"] += 1
                    gcs_state["last_forwarded_time"] = time.time()

        socketio.emit("telemetry", structured)
    except Exception as e:
        print(f"[ERROR] on_packet failed: {e}")


# ---------------------------------------------------------------------------
# Connection management
# ---------------------------------------------------------------------------
def start_rx_listener(device, baud):
    """(Re)start the background thread reading XBee CSV telemetry."""
    global rx_thread, rx_stop_event

    if rx_thread and rx_thread.is_alive():
        rx_stop_event.set()
        rx_thread.join(timeout=2)

    rx_stop_event = threading.Event()
    rx_thread = threading.Thread(
        target=serial_reader.listen_xbee_serial,
        args=(device, baud, on_packet, rx_stop_event, telemetry.next_packet_counter),
        daemon=True,
        name=f"RX-{device}",
    )
    rx_thread.start()
    port_state["rx_port"] = device
    port_state["rx_baud"] = baud


def start_tx_link(device, baud):
    """Open the outbound forwarding serial connection."""
    global tx_serial
    if tx_serial:
        try:
            tx_serial.close()
        except Exception:
            pass
    try:
        tx_serial = ports.open_serial(device, baud, timeout=0.1)
        port_state["tx_port"] = device
        port_state["tx_baud"] = baud
        port_state["connected"] = True
        print(f"[TX] Connected to {device} @ {baud}")
        return True
    except Exception as e:
        print(f"[TX] Failed to open {device}: {e}")
        port_state["connected"] = False
        return False


def auto_connect():
    """
    Find Arduino-like USB ports and claim the first as RX, a *different*
    one (if any) as TX. Returns True if at least RX was connected.
    """
    candidates = ports.detect_arduino_ports()
    if not candidates:
        print("[AUTO] No Arduino-like ports found")
        return False

    rx_device = None
    for p in candidates:
        if ports.port_is_available(p["device"], port_state["rx_baud"]):
            rx_device = p["device"]
            break

    if not rx_device:
        print("[AUTO] No available port for RX")
        return False

    start_rx_listener(rx_device, port_state["rx_baud"])
    print(f"[AUTO] RX listening on {rx_device}")

    tx_device = None
    for p in candidates:
        if p["device"] != rx_device and ports.port_is_available(p["device"], port_state["tx_baud"]):
            tx_device = p["device"]
            break

    if tx_device:
        start_tx_link(tx_device, port_state["tx_baud"])
    else:
        print("[AUTO] No separate port available for TX — forwarding disabled")
        port_state["connected"] = False

    return True


def monitor_ports():
    """Background loop: if a claimed port disappears, clear state so the
    next /api/auto-detect (or a future auto-retry) can pick a new one."""
    while True:
        time.sleep(PORT_MONITOR_INTERVAL_SEC)
        try:
            rx = port_state.get("rx_port")
            tx = port_state.get("tx_port")
            if rx and not ports.port_is_available(rx, port_state["rx_baud"], timeout=0.1):
                print(f"[MONITOR] RX port {rx} disappeared")
                port_state["rx_port"] = None
            if tx and tx != rx and not ports.port_is_available(tx, port_state["tx_baud"], timeout=0.1):
                print(f"[MONITOR] TX port {tx} disappeared")
                port_state["tx_port"] = None
                port_state["connected"] = False
        except Exception as e:
            print(f"[MONITOR] Error: {e}")


# ---------------------------------------------------------------------------
# REST API
# ---------------------------------------------------------------------------
@app.route("/api/data", methods=["GET"])
def get_latest_data():
    with data_lock:
        return jsonify(gcs_state["latest_telemetry"])


@app.route("/api/ports", methods=["GET"])
def list_ports():
    return jsonify({
        "all_ports": ports.list_usb_ports(),
        "arduino_ports": ports.detect_arduino_ports(),
        "current": port_state,
    })


@app.route("/api/auto-detect", methods=["POST"])
def api_auto_detect():
    success = auto_connect()
    if success:
        return jsonify({"status": "success", "config": port_state})
    return jsonify({"status": "warning", "message": "No Arduino ports detected",
                    "available_ports": ports.list_usb_ports()})


@app.route("/api/connect", methods=["POST"])
def api_connect():
    body = request.get_json(silent=True) or {}

    if body.get("auto"):
        if auto_connect():
            return jsonify({"status": "success", "config": port_state})
        return jsonify({"error": "Auto-connection failed — no suitable ports found"}), 500

    device = body.get("port")
    baud = int(body.get("baud", port_state["rx_baud"]))
    if not device or not (device.startswith("/dev/") or device.startswith("COM")):
        return jsonify({"error": "Valid serial port path required"}), 400

    start_rx_listener(device, baud)
    with data_lock:
        gcs_state["latest_telemetry"]["status"] = f"Connected to {device} @ {baud}"
    return jsonify({"status": "success", "message": f"Connected to {device} @ {baud}"})


@app.route("/api/test_telemetry", methods=["GET", "POST"])
def api_test_telemetry():
    """
    Inject one telemetry packet directly over HTTP, bypassing serial entirely.
    Lets you drive the full pipeline (calculations -> Socket.IO broadcast ->
    frontend update) with no hardware plugged in — this is what
    real_telemetry_simulator.py and test_socket_connection.py call.

    POST with a JSON body -> uses your values (same field names on_packet expects).
    POST/GET with no body  -> uses a small built-in sample packet, useful for a
                              quick "is this endpoint alive" check.
    """
    body = request.get_json(silent=True)

    if not body:
        body = {
            "team_id": 142,
            "packet_counter": int(time.time()) % 256,
            "altitude_agl": 500.0,
            "rocket_gps_altitude": 520.0,
            "rocket_latitude": 41.015234,
            "rocket_longitude": 28.979530,
            "payload_gps_altitude": 515.0,
            "payload_latitude": 41.015244,
            "payload_longitude": 28.979540,
            "stage_gps_altitude": 510.0,
            "stage_latitude": 41.015224,
            "stage_longitude": 28.979520,
            "gyro_x": 0.0, "gyro_y": 0.0, "gyro_z": 0.0,
            "accel_x": 0.0, "accel_y": 0.0, "accel_z": -9.8,
            "angle": 0.0,
            "status_code": 2,
        }

    try:
        on_packet(body)  # reuses the same path real serial packets go through
        return jsonify({"status": "success", "sent": body})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/disconnect", methods=["POST"])
def api_disconnect():
    global tx_serial
    if rx_thread and rx_thread.is_alive():
        rx_stop_event.set()
        rx_thread.join(timeout=3)
    if tx_serial:
        try:
            tx_serial.close()
        except Exception:
            pass
        tx_serial = None

    port_state.update({"rx_port": None, "tx_port": None, "connected": False})
    with data_lock:
        gcs_state["latest_telemetry"]["status"] = "Disconnected"
    return jsonify({"status": "success", "message": "Disconnected"})


@app.route("/api/ports/status", methods=["GET"])
def api_ports_status():
    return jsonify({
        "rx": {
            "connected": bool(rx_thread and rx_thread.is_alive()),
            "port": port_state.get("rx_port"),
            "baud": port_state["rx_baud"],
        },
        "tx": {
            "connected": port_state["connected"],
            "port": port_state.get("tx_port"),
            "baud": port_state["tx_baud"],
        },
        "forwarding": {
            "packets_forwarded": gcs_state.get("packets_forwarded", 0),
            "last_forwarded": gcs_state.get("last_forwarded_time"),
        },
    })


@app.route("/api/config", methods=["GET", "POST"])
def api_config():
    with data_lock:
        if request.method == "POST":
            body = request.get_json(silent=True)
            if body is None:
                return jsonify({"error": "Content-Type must be application/json"}), 400
            if "target_altitude" in body:
                val = body["target_altitude"]
                if not isinstance(val, (int, float)) or val <= 0:
                    return jsonify({"error": "Invalid target_altitude"}), 400
            gcs_state["config"].update(body)
            return jsonify({"status": "success", "config": gcs_state["config"]})
        return jsonify(gcs_state["config"])


def _send_command_endpoint(command_text, label):
    """Shared logic for the parachute/reset control buttons — they all just
    write a text command to the RX serial link and return success/failure."""
    device = port_state.get("rx_port")
    if not device:
        return jsonify({"error": f"{label} failed — RX port not connected"}), 500
    try:
        rx_serial = ports.open_serial(device, port_state["rx_baud"], timeout=0.2)
        rx_serial.write((command_text + "\n").encode("utf-8"))
        rx_serial.flush()
        rx_serial.close()
        return jsonify({"status": "success", "message": f"{label} sent"})
    except Exception as e:
        return jsonify({"error": f"{label} failed: {e}"}), 500


@app.route("/api/control/zero-altitude", methods=["POST"])
def zero_altitude():
    return _send_command_endpoint("ZERO_ALT", "Zero altitude command")


@app.route("/api/control/reset-counters", methods=["POST"])
def reset_counters():
    return _send_command_endpoint("RESET_CNT", "Reset counters command")


@app.route("/api/control/main-activate", methods=["POST"])
def main_activate():
    return _send_command_endpoint("MAIN_ACTIVATE", "Main parachute activation")


@app.route("/api/control/main-release", methods=["POST"])
def main_release():
    return _send_command_endpoint("MAIN_RELEASE", "Main parachute release")


@app.route("/api/control/backup-activate", methods=["POST"])
def backup_activate():
    return _send_command_endpoint("BACKUP_ACTIVATE", "Backup parachute activation")


@app.route("/api/control/backup-release", methods=["POST"])
def backup_release():
    return _send_command_endpoint("BACKUP_RELEASE", "Backup parachute release")


# ---------------------------------------------------------------------------
# Socket.IO events
# ---------------------------------------------------------------------------
@socketio.on("connect")
def handle_connect():
    print("[SOCKET] Frontend client connected")
    with data_lock:
        if gcs_state["latest_telemetry"].get("status") not in (None, "Disconnected"):
            socketio.emit("telemetry", gcs_state["latest_telemetry"])


@socketio.on("disconnect")
def handle_disconnect():
    print("[SOCKET] Frontend client disconnected")


@socketio.on("telemetry_request")
def handle_telemetry_request():
    """Frontend can emit this to pull the latest snapshot on demand
    (e.g. right after mounting, before the next live packet arrives)."""
    with data_lock:
        if gcs_state["latest_telemetry"].get("status") not in (None, "Disconnected"):
            socketio.emit("telemetry", gcs_state["latest_telemetry"], room=request.sid)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    print("Starting GCS backend on http://127.0.0.1:5000")
    print("Data flow: Serial radio -> parse -> calculate -> Socket.IO 'telemetry' event")

    if auto_connect():
        print(f"[INIT] RX: {port_state['rx_port']}  TX: {port_state['tx_port']}")
    else:
        print("[INIT] No ports auto-connected yet. POST /api/auto-detect once hardware is plugged in.")

    monitor_thread = threading.Thread(target=monitor_ports, daemon=True, name="PortMonitor")
    monitor_thread.start()

    socketio.run(app, host="127.0.0.1", port=5000, debug=False, allow_unsafe_werkzeug=True)