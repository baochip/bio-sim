"""USB packet helpers for the bio-sim test clients (mirrors sim/usb_model.cpp)."""

OUT = 0xE1
IN = 0x69
SOF = 0xA5
SETUP = 0x2D
DATA0 = 0xC3
DATA1 = 0x4B
ACK = 0xD2
NAK = 0x5A
STALL = 0x1E
PRE = 0x3C

PID_NAMES = {
    OUT: "OUT", IN: "IN", SOF: "SOF", SETUP: "SETUP",
    DATA0: "DATA0", DATA1: "DATA1", ACK: "ACK", NAK: "NAK",
    STALL: "STALL", PRE: "PRE", 0x87: "DATA2", 0x0F: "MDATA",
    0x96: "NYET", 0x78: "SPLIT", 0xB4: "PING",
}


def crc5(value: int, nbits: int) -> int:
    crc = 0x1F
    for i in range(nbits):
        bit = (value >> i) & 1
        crc = ((crc ^ bit) & 1) and ((crc >> 1) ^ 0x14) or (crc >> 1)
    return crc ^ 0x1F


def crc16(payload: bytes) -> int:
    crc = 0xFFFF
    for byte in payload:
        crc ^= byte
        for _ in range(8):
            crc = ((crc >> 1) ^ 0xA001) if (crc & 1) else (crc >> 1)
    return crc ^ 0xFFFF


def token(pid: int, addr: int, ep: int) -> bytes:
    field = (addr & 0x7F) | ((ep & 0x0F) << 7)
    field |= crc5(field, 11) << 11
    return bytes([pid, field & 0xFF, (field >> 8) & 0xFF])


def sof(frame: int) -> bytes:
    f = frame & 0x7FF
    value = f | (crc5(f, 11) << 11)
    return bytes([SOF, value & 0xFF, (value >> 8) & 0xFF])


def data(pid: int, payload: bytes) -> bytes:
    c = crc16(payload)
    return bytes([pid]) + payload + bytes([c & 0xFF, (c >> 8) & 0xFF])


def handshake(pid: int) -> bytes:
    return bytes([pid])
