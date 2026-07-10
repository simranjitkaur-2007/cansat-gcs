"""
telemetry.py
------------
Takes one parsed raw packet (from serial_reader.parse_packet) and produces
the exact dict shape templates/index.html's `socket.on('telemetry_update', ...)`
handler expects — same field names as the original simulator, just filled
from real hardware instead of `random`/`math.sin`.
"""

import time

from config import (
    state_lock, mission_state, telemetry_history,
    STATE_NAMES, IDEAL_START_ALTITUDE, IDEAL_TRANSITION_ALTITUDE,
    IDEAL_FAST_RATE, IDEAL_SLOW_RATE,
)


def _format_mission_time(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _ideal_altitude(elapsed_since_descent):
    """
    Reference descent curve from your UI's own label:
    "1000m -> 600m @ 15m/s -> 2m/s". Purely a visual comparison line, not
    derived from telemetry — see config.py to change the profile.
    """
    if elapsed_since_descent is None:
        return IDEAL_START_ALTITUDE

    fast_phase_duration = (IDEAL_START_ALTITUDE - IDEAL_TRANSITION_ALTITUDE) / IDEAL_FAST_RATE
    if elapsed_since_descent <= fast_phase_duration:
        alt = IDEAL_START_ALTITUDE - IDEAL_FAST_RATE * elapsed_since_descent
    else:
        t_slow = elapsed_since_descent - fast_phase_duration
        alt = IDEAL_TRANSITION_ALTITUDE - IDEAL_SLOW_RATE * t_slow
    return round(max(0.0, alt), 1)


def build_structured_packet(raw):
    """
    Fold one raw parsed packet into mission_state and return the fully
    structured dict ready to `socketio.emit('telemetry_update', packet)`.
    """
    with state_lock:
        now = time.time()

        if mission_state["start_time"] is None:
            mission_state["start_time"] = now

        mission_state["packet_count"] += 1

        state_code = raw.get("software_state", 0)
        state_label = STATE_NAMES.get(state_code, f"UNKNOWN({state_code})")

        # Track when DESCENT first begins, to drive the ideal-descent curve.
        if state_label == "DESCENT" and mission_state["descent_start_time"] is None:
            mission_state["descent_start_time"] = now

        # --- descent rate: derivative of altitude over time ---
        current_alt = raw.get("altitude", 0.0)
        descent_rate = 0.0
        if mission_state["last_altitude"] is not None and mission_state["last_altitude_time"] is not None:
            dt = now - mission_state["last_altitude_time"]
            if dt > 0:
                d_alt = mission_state["last_altitude"] - current_alt  # +ve while descending
                descent_rate = round(d_alt / dt, 1)
        mission_state["last_altitude"] = current_alt
        mission_state["last_altitude_time"] = now

        elapsed = now - mission_state["start_time"]
        elapsed_descent = (now - mission_state["descent_start_time"]) if mission_state["descent_start_time"] else None

        packet = {
            "team_id": raw.get("team_id", "UNKNOWN"),
            "timestamp": time.strftime("%H:%M:%S", time.localtime()),
            "mission_time": int(elapsed),
            "mission_time_str": _format_mission_time(elapsed),
            "packet_count": mission_state["packet_count"],
            "actual_altitude": round(current_alt, 1),
            "ideal_altitude": _ideal_altitude(elapsed_descent),
            "pressure": round(raw.get("pressure", 0.0), 1),
            "temp": round(raw.get("temp", 0.0), 1),
            "voltage": round(raw.get("voltage", 0.0), 2),
            "descent_rate": descent_rate,
            "software_state": f"{state_code} ({state_label})",
            "gps_lat": raw.get("gps_lat", 0.0),
            "gps_lon": raw.get("gps_lon", 0.0),
            "gps_alt": round(raw.get("gps_alt", 0.0), 1),
            "gnss_sats": raw.get("gnss_sats", 0),
            "roll": round(raw.get("roll", 0.0), 1),
            "pitch": round(raw.get("pitch", 0.0), 1),
            "yaw": round(raw.get("yaw", 0.0), 1),
            "soil_type": raw.get("soil_type", ""),
            "seed_dropped": raw.get("seed_dropped", ""),
        }

        telemetry_history.append(packet.copy())
        return packet