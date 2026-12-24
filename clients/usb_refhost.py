#!/usr/bin/env python3
"""Reference USB host for the bio-sim USB device model.

Talks to a DRIVEN serve socket (see configs/usb_kbd_refhost.jsonc and
configs/usb_msc_refhost.jsonc) and drives the model's built-in reference host
one transaction at a time ("usb xact ..."), so the whole USB stack above the
wire lives here, in plain Python:

  - transactions with NAK / timeout retry and data toggle checking
  - control transfers (setup, data stage in either direction, status stage)
  - enumeration: reset, device descriptor, SET_ADDRESS, configuration,
    strings, SET_CONFIGURATION
  - HID boot keyboard: SET_IDLE, SET_PROTOCOL, report descriptor, interrupt
    polling, keystroke decoding
  - mass storage Bulk-Only Transport: GET_MAX_LUN, CBW/CSW, INQUIRY,
    TEST UNIT READY (+ REQUEST SENSE), READ CAPACITY, READ(10), WRITE(10),
    and the stall / CLEAR_FEATURE(ENDPOINT_HALT) error paths

It checks every answer against what the model is supposed to say and exits
non-zero on the first mismatch, so it doubles as the test that the device
model behaves. The same sequence is what the BIO host stack has to perform.

  build/bio_sim configs/usb_msc_refhost.jsonc &      # waits for a client
  python3 clients/usb_refhost.py --port 5555
"""

from __future__ import annotations

import argparse
import os
import socket
import struct
import sys
import time
from dataclasses import dataclass, field

KEYS = {**{0x04 + i: (chr(ord("a") + i), chr(ord("A") + i)) for i in range(26)},
        **{0x1E + i: (str(i + 1), "!@#$%^&*("[i]) for i in range(9)},
        0x27: ("0", ")"), 0x28: ("\n", "\n"), 0x29: ("\x1b", "\x1b"), 0x2A: ("\b", "\b"), 0x2B: ("\t", "\t"),
        0x2C: (" ", " "), 0x2D: ("-", "_"), 0x2E: ("=", "+"), 0x2F: ("[", "{"), 0x30: ("]", "}"),
        0x31: ("\\", "|"), 0x33: (";", ":"), 0x34: ("'", '"'), 0x35: ("`", "~"), 0x36: (",", "<"),
        0x37: (".", ">"), 0x38: ("/", "?")}


class UsbError(Exception):
    pass


class UsbStall(UsbError):
    pass


class Check(Exception):
    """An answer from the device model that is not what it should be."""


def check(cond: bool, what: str) -> None:
    if not cond:
        raise Check(what)


@dataclass
class Reply:
    kind: str  # ok ack nak stall timeout data0 data1 err
    data: bytes = b""
    text: str = ""


class SimLink:
    """The driven serve socket. Each "usb ..." line gets exactly one reply."""

    def __init__(self, host: str, port: int, verbose: bool, wait_s: float = 15.0):
        # The sim may still be starting up: retry for a while.
        deadline = time.monotonic() + wait_s
        while True:
            try:
                self.sock = socket.create_connection((host, port))
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        self.rf = self.sock.makefile("r")
        self.verbose = verbose
        banner = self.rf.readline().strip()
        if "driven" not in banner:
            sys.exit(f"not a driven serve socket: {banner!r}")

    def usb(self, line: str) -> Reply:
        self.sock.sendall(f"usb {line}\n".encode())
        while True:
            raw = self.rf.readline()
            if not raw:
                raise ConnectionError("sim closed the connection")
            raw = raw.strip()
            if raw.startswith("#"):
                raise UsbError(f"sim: {raw}")
            break
        if self.verbose:
            print(f"    usb {line} -> {raw}")
        parts = raw.split()
        if len(parts) < 2 or parts[0] != "usb":
            raise UsbError(f"bad reply {raw!r}")
        kind = parts[1]
        data = b""
        if kind in ("data0", "data1"):
            n = int(parts[2])
            data = bytes.fromhex(parts[3]) if n else b""
            check(len(data) == n, f"reply length mismatch in {raw!r}")
        return Reply(kind, data, raw)

    def close(self) -> None:
        try:
            self.sock.sendall(b"stop\n")
        finally:
            self.sock.close()


class Host:
    def __init__(self, link: SimLink, nak_limit: int = 2000, retries: int = 3):
        self.link = link
        self.nak_limit = nak_limit
        self.retries = retries
        self.toggle: dict[tuple[int, int], int] = {}  # (addr, endpoint address) -> next DATA pid

    # -- transactions -------------------------------------------------------
    def xact(self, line: str) -> Reply:
        naks = errs = 0
        while True:
            r = self.link.usb(line)
            if r.kind == "nak":
                naks += 1
                if naks > self.nak_limit:
                    raise UsbError(f"{line}: NAKed {naks} times")
                continue
            if r.kind in ("timeout", "err"):
                errs += 1
                if errs > self.retries:
                    raise UsbError(f"{line}: {r.text}")
                continue
            if r.kind == "stall":
                raise UsbStall(line)
            return r

    def data_in(self, addr: int, ep: int) -> bytes:
        """One IN data packet, retried until it carries the expected toggle."""
        key = (addr, 0x80 | ep)
        want = self.toggle.get(key, 0)
        while True:
            r = self.xact(f"xact in {addr} {ep}")
            check(r.kind in ("data0", "data1"), f"IN {addr}.{ep}: expected data, got {r.text}")
            got = 1 if r.kind == "data1" else 0
            if got == want:
                self.toggle[key] = want ^ 1
                return r.data
            print(f"    (IN {addr}.{ep}: DATA{got} repeated, discarding)")

    def data_out(self, addr: int, ep: int, data: bytes) -> None:
        key = (addr, ep)
        t = self.toggle.get(key, 0)
        r = self.xact(f"xact out {addr} {ep} {t} {data.hex()}")
        check(r.kind == "ack", f"OUT {addr}.{ep}: expected ACK, got {r.text}")
        self.toggle[key] = t ^ 1

    # -- control transfers --------------------------------------------------
    def control(self, addr: int, setup: bytes, data: bytes = b"", mps: int = 8) -> bytes:
        r = self.xact(f"xact setup {addr} 0 {setup.hex()}")
        check(r.kind == "ack", f"SETUP: expected ACK, got {r.text}")
        wlen = setup[6] | setup[7] << 8
        self.toggle[(addr, 0x80)] = 1
        self.toggle[(addr, 0x00)] = 1
        if setup[0] & 0x80 and wlen:
            buf = b""
            while True:
                pkt = self.data_in(addr, 0)
                buf += pkt
                if len(pkt) < mps or len(buf) >= wlen:
                    break
            check(len(buf) <= wlen, f"control IN returned {len(buf)} bytes for wLength {wlen}")
            self.toggle[(addr, 0x00)] = 1
            self.data_out(addr, 0, b"")
            return buf
        for i in range(0, len(data), mps):
            self.data_out(addr, 0, data[i : i + mps])
        if data and len(data) % mps == 0 and len(data) < wlen:
            self.data_out(addr, 0, b"")
        self.toggle[(addr, 0x80)] = 1
        status = self.data_in(addr, 0)
        check(status == b"", f"status stage returned {status.hex()}")
        return b""

    def get_descriptor(self, addr: int, dtype: int, index: int, length: int, mps: int,
                       windex: int = 0, recipient: int = 0) -> bytes:
        setup = struct.pack("<BBHHH", 0x80 | recipient, 6, dtype << 8 | index, windex, length)
        return self.control(addr, setup, mps=mps)

    def clear_halt(self, addr: int, ep_addr: int, mps: int) -> None:
        self.control(addr, struct.pack("<BBHHH", 0x02, 1, 0, ep_addr, 0), mps=mps)
        self.toggle[(addr, ep_addr)] = 0


@dataclass
class Endpoint:
    address: int
    attributes: int
    mps: int
    interval: int


@dataclass
class Interface:
    number: int
    cls: int
    subclass: int
    protocol: int
    endpoints: list[Endpoint] = field(default_factory=list)
    hid_report_len: int = 0


def parse_config(cfg: bytes) -> list[Interface]:
    intfs: list[Interface] = []
    i = 0
    while i + 2 <= len(cfg):
        blen, btype = cfg[i], cfg[i + 1]
        check(blen >= 2 and i + blen <= len(cfg), f"bad descriptor at offset {i} in {cfg.hex()}")
        d = cfg[i : i + blen]
        if btype == 4:
            intfs.append(Interface(d[2], d[5], d[6], d[7]))
        elif btype == 5 and intfs:
            intfs[-1].endpoints.append(Endpoint(d[2], d[3], d[4] | d[5] << 8, d[6]))
        elif btype == 0x21 and intfs:
            intfs[-1].hid_report_len = d[7] | d[8] << 8
        i += blen
    return intfs


def string(host: Host, addr: int, idx: int, lang: int, mps: int) -> str:
    if not idx:
        return ""
    d = host.get_descriptor(addr, 3, idx, 255, mps, windex=lang)
    check(d[1] == 3 and d[0] == len(d), f"string {idx}: bad descriptor {d.hex()}")
    return d[2:].decode("utf-16-le")


@dataclass
class DeviceInfo:
    addr: int
    mps0: int
    vid: int
    pid: int
    bcd_usb: int
    strings: tuple[str, str, str]
    intfs: list[Interface]


def enumerate_device(host: Host, addr: int, reset_us: float) -> DeviceInfo:
    link = host.link
    check(link.usb("sof on").kind == "ok", "sof on")
    check(link.usb(f"reset {reset_us}").kind == "ok", "reset")
    check(link.usb("wait 10").kind == "ok", "wait")

    # The first 8 bytes tell the real EP0 max packet size.
    d8 = host.get_descriptor(0, 1, 0, 8, mps=8)
    check(len(d8) == 8 and d8[1] == 1, f"short device descriptor {d8.hex()}")
    mps0 = d8[7]
    check(mps0 in (8, 16, 32, 64), f"bMaxPacketSize0 {mps0}")
    print(f"  bMaxPacketSize0 {mps0}")

    host.control(0, struct.pack("<BBHHH", 0x00, 5, addr, 0, 0), mps=mps0)
    check(link.usb("wait 20").kind == "ok", "wait")  # SET_ADDRESS recovery (2 ms on real hardware)
    dd = host.get_descriptor(addr, 1, 0, 18, mps=mps0)
    check(len(dd) == 18 and dd[0] == 18 and dd[1] == 1, f"device descriptor {dd.hex()}")
    bcd, vid, pid = dd[2] | dd[3] << 8, dd[8] | dd[9] << 8, dd[10] | dd[11] << 8
    print(f"  device: USB {bcd >> 8:x}.{bcd & 0xFF:02x} VID {vid:04x} PID {pid:04x} "
          f"class {dd[4]:02x} configs {dd[17]}")

    c9 = host.get_descriptor(addr, 2, 0, 9, mps=mps0)
    total = c9[2] | c9[3] << 8
    cfg = host.get_descriptor(addr, 2, 0, total, mps=mps0)
    check(len(cfg) == total, f"configuration is {len(cfg)} bytes, wTotalLength {total}")
    intfs = parse_config(cfg)
    print(f"  configuration {cfg[5]}: {total} bytes, {cfg[4]} interface(s), attributes {cfg[7]:02x}, "
          f"{cfg[8] * 2} mA")
    for it in intfs:
        eps = ", ".join(f"EP{e.address:02x} {('ctl', 'iso', 'bulk', 'int')[e.attributes & 3]} {e.mps}"
                        for e in it.endpoints)
        print(f"    interface {it.number}: class {it.cls:02x}/{it.subclass:02x}/{it.protocol:02x}  {eps}")

    langs = host.get_descriptor(addr, 3, 0, 255, mps=mps0)
    lang = langs[2] | langs[3] << 8 if len(langs) >= 4 else 0x0409
    strs = tuple(string(host, addr, dd[i], lang, mps0) for i in (14, 15, 16))
    print(f"  strings: manufacturer {strs[0]!r} product {strs[1]!r} serial {strs[2]!r}")

    host.control(addr, struct.pack("<BBHHH", 0x00, 9, cfg[5], 0, 0), mps=mps0)
    got = host.control(addr, struct.pack("<BBHHH", 0x80, 8, 0, 0, 1), mps=mps0)
    check(got == bytes([cfg[5]]), f"GET_CONFIGURATION returned {got.hex()}")
    print(f"  configured (address {addr})")
    return DeviceInfo(addr, mps0, vid, pid, bcd, strs, intfs)


# ---------------------------------------------------------------------------
# HID boot keyboard
# ---------------------------------------------------------------------------
def run_keyboard(host: Host, dev: DeviceInfo, expect: str | None, max_polls: int) -> None:
    kbd = next((i for i in dev.intfs if i.cls == 3 and i.subclass == 1 and i.protocol == 1), None)
    check(kbd is not None, "no boot keyboard interface")
    ep = next(e for e in kbd.endpoints if e.address & 0x80)
    a, m = dev.addr, dev.mps0
    host.control(a, struct.pack("<BBHHH", 0x21, 0x0A, 0, kbd.number, 0), mps=m)  # SET_IDLE(0)
    host.control(a, struct.pack("<BBHHH", 0x21, 0x0B, 0, kbd.number, 0), mps=m)  # SET_PROTOCOL(boot)
    proto = host.control(a, struct.pack("<BBHHH", 0xA1, 0x03, 0, kbd.number, 1), mps=m)
    check(proto == b"\x00", f"GET_PROTOCOL returned {proto.hex()}")
    rd = host.get_descriptor(a, 0x22, 0, kbd.hid_report_len, m, windex=kbd.number, recipient=1)
    check(len(rd) == kbd.hid_report_len and rd[:4] == bytes([0x05, 0x01, 0x09, 0x06]),
          f"report descriptor {rd.hex()}")
    print(f"  boot keyboard on interface {kbd.number}, EP{ep.address:02x}, report descriptor {len(rd)} bytes")
    # LEDs: caps lock on, as a host would after seeing caps lock pressed.
    host.control(a, struct.pack("<BBHHH", 0x21, 0x09, 0x0200, kbd.number, 1), data=b"\x02", mps=m)

    host.nak_limit = 0
    text = ""
    pressed: set[int] = set()
    polls = 0
    while polls < max_polls and (expect is None or len(text) < len(expect)):
        polls += 1
        try:
            rep = host.data_in(a, ep.address & 0x0F)
        except UsbError:
            continue  # NAK: nothing new
        check(len(rep) == 8, f"report length {len(rep)}")
        shift = bool(rep[0] & 0x22)
        now = {k for k in rep[2:] if k}
        for k in now - pressed:
            ch = KEYS.get(k, ("?", "?"))[1 if shift else 0]
            text += ch
            print(f"    key {k:02x}{' +shift' if shift else ''} -> {ch!r}")
        pressed = now
    host.nak_limit = 2000
    print(f"  typed: {text!r}")
    if expect is not None:
        check(text == expect, f"typed {text!r}, expected {expect!r}")


# ---------------------------------------------------------------------------
# Mass storage, Bulk-Only Transport
# ---------------------------------------------------------------------------
class Msc:
    def __init__(self, host: Host, dev: DeviceInfo, intf: Interface):
        self.host, self.addr, self.mps0 = host, dev.addr, dev.mps0
        self.intf = intf.number
        self.ep_in = next(e for e in intf.endpoints if e.address & 0x80 and e.attributes & 3 == 2)
        self.ep_out = next(e for e in intf.endpoints if not e.address & 0x80 and e.attributes & 3 == 2)
        self.tag = 0x1000

    def bulk_in(self, length: int) -> bytes:
        buf = b""
        while len(buf) < length:
            pkt = self.host.data_in(self.addr, self.ep_in.address & 0x0F)
            buf += pkt
            if len(pkt) < self.ep_in.mps:
                break
        return buf

    def bulk_out(self, data: bytes) -> None:
        mps = self.ep_out.mps
        for i in range(0, len(data), mps):
            self.host.data_out(self.addr, self.ep_out.address, data[i : i + mps])

    def read_csw(self) -> bytes:
        try:
            return self.bulk_in(13)
        except UsbStall:
            # One stall on the status stage is allowed; clear it and retry.
            self.host.clear_halt(self.addr, self.ep_in.address, self.mps0)
            return self.bulk_in(13)

    def command(self, cb: bytes, length: int = 0, dir_in: bool = True, data: bytes = b"",
                label: str = "") -> tuple[int, bytes, int]:
        self.tag += 1
        cbw = struct.pack("<IIIBBB", 0x43425355, self.tag, length, 0x80 if dir_in else 0, 0, len(cb))
        cbw += cb.ljust(16, b"\x00")
        self.bulk_out(cbw)
        got = b""
        if length and dir_in:
            try:
                got = self.bulk_in(length)
            except UsbStall:
                print(f"    {label}: bulk IN stalled in the data stage; clearing the halt")
                self.host.clear_halt(self.addr, self.ep_in.address, self.mps0)
        elif length:
            try:
                self.bulk_out(data)
            except UsbStall:
                print(f"    {label}: bulk OUT stalled in the data stage; clearing the halt")
                self.host.clear_halt(self.addr, self.ep_out.address, self.mps0)
        csw = self.read_csw()
        check(len(csw) == 13, f"{label}: CSW is {len(csw)} bytes")
        sig, tag, residue, status = struct.unpack("<IIIB", csw)
        check(sig == 0x53425355, f"{label}: CSW signature {sig:08x}")
        check(tag == self.tag, f"{label}: CSW tag {tag:08x}, CBW tag {self.tag:08x}")
        return status, got, residue

    def sense(self) -> tuple[int, int, int]:
        st, d, _ = self.command(bytes([0x03, 0, 0, 0, 18, 0]), 18, label="REQUEST SENSE")
        check(st == 0 and len(d) == 18, f"REQUEST SENSE status {st} len {len(d)}")
        return d[2] & 0x0F, d[12], d[13]


def expected_sector(lba: int) -> bytes:
    return bytes((i + 3 * lba + (lba >> 8)) & 0xFF for i in range(512))


def run_msc(host: Host, dev: DeviceInfo) -> None:
    intf = next((i for i in dev.intfs if i.cls == 8 and i.subclass == 6 and i.protocol == 0x50), None)
    check(intf is not None, "no SCSI / Bulk-Only mass storage interface")
    msc = Msc(host, dev, intf)
    lun = host.control(dev.addr, struct.pack("<BBHHH", 0xA1, 0xFE, 0, intf.number, 1), mps=dev.mps0)
    print(f"  mass storage on interface {intf.number}, EP{msc.ep_in.address:02x} in / "
          f"EP{msc.ep_out.address:02x} out, max LUN {lun[0] if lun else 0}")

    st, inq, _ = msc.command(bytes([0x12, 0, 0, 0, 36, 0]), 36, label="INQUIRY")
    check(st == 0 and len(inq) == 36, f"INQUIRY status {st} len {len(inq)}")
    vendor, product, rev = inq[8:16].decode().strip(), inq[16:32].decode().strip(), inq[32:36].decode()
    print(f"  INQUIRY: type {inq[0] & 0x1F} removable {inq[1] >> 7} '{vendor}' '{product}' '{rev}'")
    check((vendor, product) == ("SanDisk", "Cruzer Glide"), "INQUIRY identity")

    for attempt in range(5):
        st, _, _ = msc.command(bytes(6), 0, label="TEST UNIT READY")
        if st == 0:
            break
        key, asc, ascq = msc.sense()
        print(f"  TEST UNIT READY failed: sense {key:x}/{asc:02x}/{ascq:02x}")
    check(st == 0, "unit never became ready")

    st, cap, _ = msc.command(bytes([0x25] + [0] * 9), 8, label="READ CAPACITY")
    check(st == 0 and len(cap) == 8, "READ CAPACITY")
    last, bsize = struct.unpack(">II", cap)
    print(f"  capacity: {last + 1} blocks of {bsize} bytes ({(last + 1) * bsize / 1e9:.2f} GB)")
    check(bsize == 512, "block size")

    st, ms, _ = msc.command(bytes([0x1A, 0, 0x3F, 0, 192, 0]), 192, label="MODE SENSE(6)")
    check(st == 0 and len(ms) >= 4, "MODE SENSE")
    print(f"  MODE SENSE(6): {ms.hex()} (write protect {ms[2] >> 7})")

    st, s0, residue = msc.command(bytes([0x28, 0, 0, 0, 0, 0, 0, 0, 1, 0]), 512, label="READ(10) 0")
    check(st == 0 and len(s0) == 512 and residue == 0, f"READ(10) lba 0 status {st}")
    check(s0[510:512] == b"\x55\xaa", "sector 0 boot signature")
    ptype, start, size = s0[0x1BE + 4], *struct.unpack("<II", s0[0x1BE + 8 : 0x1BE + 16])
    print(f"  sector 0: signature 55aa, partition type {ptype:02x} start {start} size {size}")
    print(f"            text {s0[3:3 + 40]!r}")

    st, two, _ = msc.command(bytes([0x28, 0, 0, 0, 0x03, 0xE8, 0, 0, 2, 0]), 1024, label="READ(10) 1000")
    check(st == 0 and two == expected_sector(1000) + expected_sector(1001), "READ(10) 1000..1001 contents")
    print("  READ(10) 1000..1001: pattern ok")

    payload = os.urandom(512)
    st, _, _ = msc.command(bytes([0x2A, 0, 0, 0, 0x13, 0x88, 0, 0, 1, 0]), 512, dir_in=False, data=payload,
                           label="WRITE(10) 5000")
    check(st == 0, "WRITE(10) status")
    st, back, _ = msc.command(bytes([0x28, 0, 0, 0, 0x13, 0x88, 0, 0, 1, 0]), 512, label="READ(10) 5000")
    check(st == 0 and back == payload, "read back after WRITE(10)")
    print("  WRITE(10) 5000 + read back: ok")

    # Error paths: an unknown opcode, then a read past the end of the medium
    # (the data stage stalls and the host must clear the halt).
    st, _, _ = msc.command(bytes([0xFF] + [0] * 5), 0, label="bad opcode")
    key, asc, ascq = msc.sense()
    check(st == 1 and (key, asc) == (5, 0x20), f"bad opcode: status {st}, sense {key:x}/{asc:02x}")
    print(f"  unknown opcode: status 1, sense {key:x}/{asc:02x}/{ascq:02x}")
    beyond = last + 1
    st, _, residue = msc.command(bytes([0x28, 0]) + struct.pack(">I", beyond) + bytes([0, 0, 1, 0]), 512,
                                 label="READ(10) past the end")
    key, asc, ascq = msc.sense()
    check(st == 1 and residue == 512 and (key, asc) == (5, 0x21), f"read past end: status {st} sense {key:x}/{asc:02x}")
    print(f"  READ(10) past the end: status 1, residue {residue}, sense {key:x}/{asc:02x}/{ascq:02x}")
    st, s0b, _ = msc.command(bytes([0x28, 0, 0, 0, 0, 0, 0, 0, 1, 0]), 512, label="READ(10) 0 again")
    check(st == 0 and s0b == s0, "READ(10) after error recovery")
    print("  recovered: sector 0 reads again")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5555)
    ap.add_argument("--addr", type=int, default=7, help="USB address to assign")
    ap.add_argument("--reset-us", type=float, default=20.0,
                    help="bus reset length; 10000+ on real hardware, short in simulation")
    ap.add_argument("--expect-text", default=None, help="keyboard: the text the model is set to type")
    ap.add_argument("--max-polls", type=int, default=400, help="keyboard: interrupt IN polls before giving up")
    ap.add_argument("-v", "--verbose", action="store_true", help="print every usb command and reply")
    a = ap.parse_args()

    link = SimLink(a.host, a.port, a.verbose)
    host = Host(link)
    rc = 0
    try:
        dev = enumerate_device(host, a.addr, a.reset_us)
        if any(i.cls == 3 for i in dev.intfs):
            expect = a.expect_text.encode().decode("unicode_escape") if a.expect_text is not None else None
            run_keyboard(host, dev, expect, a.max_polls)
        elif any(i.cls == 8 for i in dev.intfs):
            run_msc(host, dev)
        else:
            print("  no driver for this device")
        st = link.usb("status")
        print(f"  {st.text}")
        print("PASS")
    except (Check, UsbError) as e:
        print(f"FAIL: {e}")
        rc = 1
    finally:
        link.close()
    return rc


if __name__ == "__main__":
    sys.exit(main())
