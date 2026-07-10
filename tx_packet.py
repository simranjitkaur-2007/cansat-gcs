"""
tx_packet.py
------------
Builds the 78-byte binary packet forwarded out the TX port (e.g. to a
display device or a second radio), and writes it to an already-open
pyserial connection.

Packet layout (matches your reference implementation):
  bytes 0-3   : header       FF FF 54 52
  byte  4     : team_id      (0-255)
  byte  5     : packet_counter (0-255, wraps around)
  bytes 6-73  : 17 x float32, little-endian (68 bytes)
  byte  74    : status_code
  byte  75    : checksum     sum(bytes[4:75]) % 256
  bytes 76-77 : footer       0D 0A
"""

import struct

from serial_reader import FLOAT_FIELD_NAMES


def build_tx_packet(telemetry):
    packet = bytearray()
    packet.extend([0xFF, 0xFF, 0x54, 0x52])
    packet.append(telemetry.get("team_id", 690600) & 0xFF)
    packet.append(telemetry.get("packet_counter", 0) & 0xFF)

    for name in FLOAT_FIELD_NAMES:
        packet.extend(struct.pack("<f", telemetry.get(name, 0.0)))

    packet.append(telemetry.get("status_code", 0) & 0xFF)
    checksum = sum(packet[4:75]) % 256
    packet.append(checksum)
    packet.extend([0x0D, 0x0A])

    assert len(packet) == 78, f"TX packet is {len(packet)} bytes, expected 78"
    return bytes(packet)


def send_tx_packet(tx_serial, telemetry):
    """Write one telemetry packet to an open serial connection. Returns True/False."""
    if tx_serial is None or not tx_serial.is_open:
        return False
    try:
        packet = build_tx_packet(telemetry)
        tx_serial.write(packet)
        tx_serial.flush()
        preview = " ".join(f"{b:02X}" for b in packet[:16])
        print(f"[TX] Sent {len(packet)}B: {preview}... alt={telemetry.get('altitude_agl', 0):.1f}m")
        return True
    except Exception as e:
        print(f"[TX] Send failed: {e}")
        return False