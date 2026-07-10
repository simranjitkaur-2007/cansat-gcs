"""
serial_reader.py
----------------
Finds serial ports and turns one raw comma-separated line into a telemetry
dict keyed by config.SERIAL_FIELD_ORDER. The background read loop
(`listen_serial`) runs in its own thread and calls two callbacks:

  on_packet(dict)   - once per successfully parsed telemetry line
  on_raw_line(str)  - once per raw line received, BEFORE parsing — this is
                      what feeds the "Raw Serial Log" panel in your UI, so
                      you see real wire traffic even if parsing fails.
"""

import os
import time

import serial
import serial.tools.list_ports

from config import SERIAL_FIELD_ORDER, FLOAT_FIELDS, INT_FIELDS


def list_serial_ports():
    """All serial ports the OS currently sees (USB or otherwise)."""
    out = []
    for p in serial.tools.list_ports.comports():
        out.append({
            "device": p.device,
            "description": p.description or "Unknown device",
        })
    return out


def parse_packet(line):
    """
    Parse one comma-separated line into a dict matching SERIAL_FIELD_ORDER.
    Returns None (and logs why) if the line doesn't match the expected shape
    — this keeps one malformed packet from crashing the read loop.
    """
    parts = [p.strip() for p in line.strip().split(",")]

    if len(parts) != len(SERIAL_FIELD_ORDER):
        print(f"[PARSE] Expected {len(SERIAL_FIELD_ORDER)} fields, got {len(parts)}: {line!r}")
        return None

    data = {}
    for name, raw_value in zip(SERIAL_FIELD_ORDER, parts):
        try:
            if name in FLOAT_FIELDS:
                data[name] = float(raw_value) if raw_value else 0.0
            elif name in INT_FIELDS:
                data[name] = int(float(raw_value)) if raw_value else 0
            else:
                data[name] = raw_value  # left as string (team_id, soil_type, seed_dropped)
        except ValueError:
            print(f"[PARSE] Bad value for '{name}': {raw_value!r} in line {line!r}")
            return None

    return data


def listen_serial(port, baud, on_packet, on_raw_line, stop_event):
    """Background thread body: read lines until stop_event is set."""
    print(f"[SERIAL] Opening {port} @ {baud} baud")

    if not os.path.exists(port) and not port.upper().startswith("COM"):
        print(f"[SERIAL] Port {port} does not exist")
        on_raw_line(f"ERROR: port {port} not found")
        return

    try:
        ser = serial.Serial(port, baud, timeout=1)
    except Exception as e:
        print(f"[SERIAL] Failed to open {port}: {e}")
        on_raw_line(f"ERROR: failed to open {port}: {e}")
        return

    on_raw_line(f"Connected to {port} @ {baud} baud")

    try:
        while not stop_event.is_set():
            if ser.in_waiting > 0:
                try:
                    raw_line = ser.readline().decode("utf-8", errors="replace").strip()
                except Exception as e:
                    print(f"[SERIAL] Decode error: {e}")
                    continue

                if not raw_line:
                    continue

                on_raw_line(raw_line)
                parsed = parse_packet(raw_line)
                if parsed:
                    on_packet(parsed)
            else:
                time.sleep(0.01)
    except Exception as e:
        print(f"[SERIAL] Read loop error: {e}")
        on_raw_line(f"ERROR: {e}")
    finally:
        if ser.is_open:
            ser.close()
        on_raw_line(f"Disconnected from {port}")
        print(f"[SERIAL] Closed {port}")


def write_command(port, baud, command_text):
    """Open the port briefly to send an uplink command (e.g. from user_command)."""
    try:
        ser = serial.Serial(port, baud, timeout=0.5)
        ser.write((command_text.strip() + "\n").encode("utf-8"))
        ser.flush()
        ser.close()
        return True
    except Exception as e:
        print(f"[SERIAL] Command write failed: {e}")
        return False