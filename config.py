"""
config.py
---------
Constants + shared state used across the CanSat GCS backend.

WHY SERIAL_FIELD_ORDER IS HERE, ALONE, AT THE TOP:
Your telemetry radio's exact packet layout isn't finalized yet. Rather than
bury a guess deep in parsing logic, it lives here as one flat list. When your
hardware format is locked in, this is the ONLY place you should need to edit
(reorder the names to match your actual Serial.print() order) — everything
else keys off these names, not positions.
"""

import threading
from collections import deque

# ---------------------------------------------------------------------------
# ASSUMPTION: telemetry arrives as one comma-separated ASCII line per packet,
# terminated with '\n' (e.g. from Arduino `Serial.print(a); Serial.print(",");
# Serial.print(b); ...; Serial.println();`).
#
# Reorder this list to match your board's actual field order once finalized.
# Every packet must contain exactly this many comma-separated values.
# ---------------------------------------------------------------------------
SERIAL_FIELD_ORDER = [
    "team_id",          # string/int identifier, e.g. 2026042
    "packet_count",     # int, increments each packet (board's own counter)
    "software_state",   # int 0-7, decoded via STATE_NAMES below
    "altitude",         # float, meters (barometric, AGL or MSL — your call)
    "pressure",          # float, Pa
    "temp",             # float, deg C
    "voltage",          # float, battery volts
    "gps_lat",          # float, decimal degrees
    "gps_lon",          # float, decimal degrees
    "gps_alt",          # float, meters
    "gnss_sats",        # int, satellite fix count
    "roll",             # float, degrees
    "pitch",            # float, degrees
    "yaw",              # float, degrees
    "soil_type",        # string, blank until payload deployed
    "seed_dropped",     # string, blank until payload deployed
]

# Fields that should be parsed as float vs int vs left as raw string.
FLOAT_FIELDS = {"altitude", "pressure", "temp", "voltage", "gps_lat", "gps_lon",
                 "gps_alt", "roll", "pitch", "yaw"}
INT_FIELDS = {"packet_count", "gnss_sats", "software_state"}

# Numeric software_state -> human label, matching the mission profile implied
# by your dashboard (soil analysis + seed drop payload). Edit freely — this
# is a best guess at your competition's state machine, not a spec.
STATE_NAMES = {
    0: "BOOT",
    1: "IDLE",
    2: "LAUNCH_READY",
    3: "ASCENT",
    4: "APOGEE",
    5: "DESCENT",
    6: "AEROBREAK_RELEASE",
    7: "IMPACT",
}

# Reference descent profile shown in your UI ("1000m -> 600m @ 15m/s -> 2m/s").
# Used to draw the "Ideal descent rate" chart line. Purely a visual reference
# curve, not derived from telemetry — adjust constants if your profile differs.
IDEAL_START_ALTITUDE = 1000.0
IDEAL_TRANSITION_ALTITUDE = 600.0
IDEAL_FAST_RATE = 15.0   # m/s during drogue-only descent
IDEAL_SLOW_RATE = 2.0    # m/s after main chute deploys

# Baud rates offered in the frontend's connection dropdown.
BAUD_OPTIONS = [1200, 2400, 4800, 9600, 14400, 19200, 28800, 38400, 57600, 115200, 230400]

MAX_TELEMETRY_HISTORY = 2000
MAX_SERIAL_LOG = 300

# ---------------------------------------------------------------------------
# Shared, thread-safe mission state
# ---------------------------------------------------------------------------
state_lock = threading.Lock()

mission_state = {
    "connected": False,
    "port": None,
    "baud": None,
    "start_time": None,          # set the moment a connection opens
    "descent_start_time": None,  # set the moment software_state first == DESCENT
    "packet_count": 0,
    "last_altitude": None,
    "last_altitude_time": None,
}

telemetry_history = deque(maxlen=MAX_TELEMETRY_HISTORY)
serial_log = deque(maxlen=MAX_SERIAL_LOG)