"""
ports.py
--------
Everything about *finding* and *opening* serial ports, separated from the
logic that parses what comes out of them (see serial_reader.py).

Key idea for anyone new to serial communication:
Every serial device the OS sees shows up as a path — `/dev/ttyUSB0` on
Linux, `COM5` on Windows. `pyserial`'s `serial.tools.list_ports` lets you
enumerate all of them along with USB vendor/product IDs, which is how we
guess "this one is probably an Arduino" without the user typing the port
name manually every time.
"""

import serial
import serial.tools.list_ports

from config import ARDUINO_HWID_HINTS


def list_usb_ports():
    """Return every serial port that looks like it's USB-connected."""
    ports = []
    for p in serial.tools.list_ports.comports():
        if "USB" in p.description.upper() or "USB" in p.hwid.upper():
            ports.append({
                "device": p.device,
                "description": p.description,
                "hwid": p.hwid,
                "manufacturer": p.manufacturer,
                "product": p.product,
                "vid": p.vid,
                "pid": p.pid,
            })
    return ports


def detect_arduino_ports():
    """Filter USB ports down to ones matching known Arduino/USB-serial chip IDs."""
    candidates = list_usb_ports()
    matches = []
    for port in candidates:
        haystack = f"{port['description']} {port['hwid']}".upper()
        if any(hint in haystack for hint in ARDUINO_HWID_HINTS):
            matches.append(port)
    return matches


def port_is_available(device, baud, timeout=0.5):
    """Quick open/close test — True if we can claim the port right now."""
    try:
        test = serial.Serial(device, baud, timeout=timeout)
        test.close()
        return True
    except Exception:
        return False


def open_serial(device, baud, timeout=0.1):
    """Open a serial connection with standard 8N1 framing."""
    return serial.Serial(
        port=device,
        baudrate=baud,
        bytesize=serial.EIGHTBITS,
        parity=serial.PARITY_NONE,
        stopbits=serial.STOPBITS_ONE,
        timeout=timeout,
    )