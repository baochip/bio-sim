#!/usr/bin/env python3
"""Drive the BIO USB host program (sw/usb_host) through a DRIVEN serve socket.

Plays the part of the host CPU: it writes command words to FIFO0, reads the
replies from FIFO1 and checks them, and asks the USB device model what it
saw. The transmit test (--test tx, the default) sends plain bursts (SEND),
not transactions, so it sticks to sequences that need no host handshake:

  - PINS / SPEED (core 0 times its own bit period) / STATUS
  - POWER on, then attach and device speed seen in STATUS (D+ or D- high)
  - bus RESET, SOF (full speed) or keep-alive (low speed) every frame
  - SETUP + DATA0 GET_DESCRIPTOR: the device ACKs and enters its data stage
  - OUT + zero length DATA1: early status, which ends the control transfer
  - IN to an address nobody has: no answer, the bus stays reserved
  - OUT + DATA to that address with all-ones, all-zeros and random payloads
    of every length up to the maximum packet size
  - bursts queued back to back over several frames, so some meet the frame
    guard and have to wait for the SOF
  - the error replies: zero length packet, unknown opcode, a burst too long
    for the buffer

Afterwards check the bus trace (timing, SOF interval, frame guard):

  build/bio_sim configs/usb_tx_fs_driven.jsonc &
  python3 clients/usb_bio_host.py --speed full
  python3 usb-scripts/usb_trace.py waveform/usb_tx_fs_driven.vcd --sim-timing --sigrok

The receive test (--test rx, configs/usb_rx_fs.jsonc and usb_rx_ls.jsonc)
reads what core 3 (sw/usb_rx) decodes from FIFO3 and checks every packet,
byte for byte, against what went over the bus:

  - the model's reference host enumerates the device and runs the class
    driver (mass storage at full speed, the keyboard at low speed) while the
    BIO only listens; data patterns of all zeros, all ones, 0x7E, 0x55 and
    random, in packets of the maximum length
  - the BIO's own transactions (XFER) with the device: the SETUP's ACK, the
    descriptor's data stage in packets of the maximum size, each ACKed by the
    BIO, the status stage, STALL, NAK (host-transmitted edges are suppressed
    by the polled edge core, so the BIO's own packets are not echoed)
  - the decoder's worst cases (core 3's STATS records) as headroom

The transaction test (--test xact, configs/usb_xact_fs.jsonc, usb_xact_ls.jsonc
and usb_xact_faults.jsonc) makes the BIO the whole host. usb_refhost's
transaction layer (data toggles, retries) and drivers run unchanged over
BioLink, which sends each transaction as an XFER and reads the answer from
FIFO3; the BIO waits for the answer, ACKs good data and times out by itself:

  - enumeration, then no device at all: four timeouts, then an error
  - mass storage (full speed): identify, capacity, sector reads and writes
    with all-zero, all-one, 0x7E, 0x55 and random patterns
  - the keyboard (low speed): polled once a frame, the typed text checked
  - with usb_xact_faults: answers broken on purpose, retried until right
  - at the end: every outcome as expected, no strays on FIFO3, no drops, and
    the device model saw no bad packet

With --sweep <param>=<v1>,<v2>,... (any number of times) it sets each value
of a device timing parameter in turn ("usb set", see sim/usb_model.h), runs
a shorter workload of both kinds at each, and prints one SWEEP line per
value; scripts in the bench repository collect those into tables. --set
<param>=<v> holds another parameter at a value under every point, for the
corners where several are at their limits at once.
"""

from __future__ import annotations

import argparse
import os
import random
import socket
import struct
import sys
import time
from dataclasses import dataclass

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "usb-scripts"))
import usb_proto as usb  # noqa: E402
import usb_refhost  # noqa: E402

FIFO_DEPTH = 8
CMD_FIFO = 0
REPLY_FIFO = 1

# sw/usb_host protocol: opcode in the top byte
OP_PINS, OP_SPEED, OP_SOF, OP_RESET, OP_SEND, OP_STATUS, OP_RX, OP_XFER = (1, 2, 4, 5, 6, 7, 8, 9)
OP_ERROR = 0x7F
OP_NAMES = {OP_PINS: "PINS", OP_SPEED: "SPEED", OP_SOF: "SOF", OP_RESET: "RESET",
            OP_SEND: "SEND", OP_STATUS: "STATUS", OP_RX: "RX", OP_XFER: "XFER"}
ERR_NAMES = {1: "unknown opcode", 2: "bad pins", 3: "not configured", 4: "too long",
             6: "bad length"}
SEND_MORE = 0x800
SEND_RESERVE_SHIFT = 12
PROTOCOL_VERSION = 4
# how an XFER went, bits 13:11 of its reply
XFER_ACK, XFER_ANSWER, XFER_TIMEOUT, XFER_NO_END = range(4)
XFER_NAMES = ("ack", "answer", "timeout", "no-end")
PINS_DIR_DRIVE_HIGH, PINS_INPUTS_INVERTED = 1 << 15, 1 << 16
RX_ECHO, RX_STATS = 0x1, 0x2

# STATUS flags (bits 13 and up of the reply)
F_PINS, F_SPEED, F_FULL, F_SOF, F_RESETTING, F_DROPPED = 1 << 0, 1 << 1, 1 << 2, 1 << 4, 1 << 5, 1 << 6

# the bit times to keep the bus free after a burst with no answer expected:
# a host must wait at least 18 bit times for a response that does not come
NO_ANSWER_BITS = 24


def answer_reserve(max_payload: int) -> int:
    """The bit times an XFER keeps after its burst, for an answer of up to
    max_payload data bytes: the time the BIO waits for the answer to start
    (16), the answer with every possible bit stuffed and its EOP, core 3's
    decoding (under 8), the ACK (19 symbols and the release), and a spare."""
    bits = 8 + 8 * (3 + max_payload)  # SYNC, PID, payload, CRC16
    return 16 + bits + bits // 6 + 3 + 8 + 20 + 8


class Check(Exception):
    """Something the BIO or the device model did that it should not have."""


def check(cond: bool, what: str) -> None:
    if not cond:
        raise Check(what)


class BioError(Exception):
    def __init__(self, op: int, code: int):
        super().__init__(f"{OP_NAMES.get(op, hex(op))}: {ERR_NAMES.get(code, code)}")
        self.op = op
        self.code = code


class DrivenLink:
    """The driven serve socket: the sim only advances on our commands."""

    def __init__(self, host: str, port: int, fclk_mhz: float, verbose: bool, wait_s: float = 15.0):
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
        self.cycles_per_us = fclk_mhz
        banner = self.rf.readline().strip()
        if "driven" not in banner:
            sys.exit(f"not a driven serve socket: {banner!r}")

    def _line(self) -> str:
        raw = self.rf.readline()
        if not raw:
            raise ConnectionError("sim closed the connection")
        raw = raw.strip()
        if raw.startswith("#"):
            raise Check(f"sim: {raw}")
        return raw

    def request(self, line: str) -> str:
        self.sock.sendall(f"{line}\n".encode())
        reply = self._line()
        if self.verbose:
            print(f"    {line} -> {reply}")
        return reply

    def run(self, cycles: int) -> None:
        self.request(f"run {cycles}")

    def run_us(self, us: float) -> None:
        self.run(max(1, round(us * self.cycles_per_us)))

    def flevel(self, fifo: int) -> int:
        reply = self.request("flevel")
        return (int(reply.split()[1], 16) >> (4 * fifo)) & 0xF

    def fifo_write(self, fifo: int, words: list[int]) -> None:
        reply = self.request(f"fifo_write {fifo} " + " ".join(f"0x{w:08x}" for w in words))
        check(reply == f"wrote {fifo} {len(words)}", f"fifo_write: {reply!r}")

    def fifo_read(self, fifo: int, count: int) -> list[int]:
        reply = self.request(f"fifo_read {fifo} {count}")
        check(reply == f"drain {fifo} {count}", f"fifo_read: {reply!r}")
        return [int(self._line().split()[1], 16) for _ in range(count)]

    def usb(self, line: str) -> str:
        return self.request(f"usb {line}")

    def close(self) -> None:
        try:
            self.sock.sendall(b"stop\n")
        finally:
            self.sock.close()


@dataclass
class Status:
    frame: int
    dp: int
    dm: int
    flags: int

    @property
    def line(self) -> str:
        return {(0, 0): "SE0", (1, 0): "D+", (0, 1): "D-", (1, 1): "SE1"}[(self.dp, self.dm)]


class BioHost:
    """The host CPU side of the sw/usb_host protocol."""

    def __init__(self, link: DrivenLink, poll_us: float):
        self.link = link
        self.poll_us = poll_us

    def push(self, words: list[int]) -> None:
        # A write to a full FIFO is dropped by the hardware, so only ever
        # write as many words as there is room for.
        while words:
            room = FIFO_DEPTH - self.link.flevel(CMD_FIFO)
            if room == 0:
                self.link.run_us(self.poll_us)
                continue
            self.link.fifo_write(CMD_FIFO, words[:room])
            words = words[room:]

    def reply(self, timeout_us: float) -> int:
        waited = 0.0
        while self.link.flevel(REPLY_FIFO) == 0:
            check(waited < timeout_us, f"no reply from the BIO within {timeout_us:g} us")
            self.link.run_us(self.poll_us)
            waited += self.poll_us
        return self.link.fifo_read(REPLY_FIFO, 1)[0]

    def command(self, op: int, words: list[int], timeout_us: float = 2000.0) -> int:
        """Send one command and return the 24-bit payload of its reply."""
        self.push(words)
        w = self.reply(timeout_us)
        if w >> 24 == 0x80 | OP_ERROR:
            raise BioError((w >> 8) & 0xFF, w & 0xFF)
        check(w >> 24 == 0x80 | op, f"{OP_NAMES[op]}: unexpected reply 0x{w:08x}")
        return w & 0xFFFFFF

    def pins(self, dp: int, dm: int, dir_: int, dir_drive_level: int = 0,
             inputs_inverted: bool = False) -> int:
        w = dp | dm << 5 | dir_ << 10
        w |= (PINS_DIR_DRIVE_HIGH if dir_drive_level else 0)
        w |= PINS_INPUTS_INVERTED if inputs_inverted else 0
        return self.command(OP_PINS, [OP_PINS << 24 | w])

    def speed(self, full: bool) -> int:
        return self.command(OP_SPEED, [OP_SPEED << 24 | int(full)])

    def power(self, on: bool) -> None:
        # Device VBUS is out-of-band from the BIO: drive the model switch.
        reply = self.link.usb("power on" if on else "power off")
        check(reply.startswith("usb ok"), f"power command failed: {reply!r}")

    def sof(self, on: bool) -> None:
        self.command(OP_SOF, [OP_SOF << 24 | int(on)])

    def reset(self, bits: int, timeout_us: float) -> int:
        return self.command(OP_RESET, [OP_RESET << 24 | bits], timeout_us)

    def status(self) -> Status:
        r = self.command(OP_STATUS, [OP_STATUS << 24])
        return Status(r & 0x7FF, (r >> 11) & 1, (r >> 12) & 1, r >> 13)

    def rx(self, echo: bool, stats: bool = False) -> int:
        """Echo bit (legacy; the polled edge core suppresses host packets); optionally ask
        core 3 for a STATS record. Returns the shared event bits."""
        return self.command(OP_RX, [OP_RX << 24 | (RX_ECHO if echo else 0) | (RX_STATS if stats else 0)])

    @staticmethod
    def send_words(packets: list[bytes], reserve_bits: int, last_op: int = OP_SEND) -> list[int]:
        """The words of one burst; last_op XFER makes it wait for an answer."""
        words = []
        for i, pkt in enumerate(packets):
            more = i + 1 < len(packets)
            hdr = (OP_SEND if more else last_op) << 24 | len(pkt) | (SEND_MORE if more else 0)
            if not more:
                hdr |= reserve_bits << SEND_RESERVE_SHIFT
            words.append(hdr)
            words += [int.from_bytes(pkt[j:j + 4].ljust(4, b"\0"), "little") for j in range(0, len(pkt), 4)]
        return words

    def send(self, packets: list[bytes], reserve_bits: int = NO_ANSWER_BITS, timeout_us: float = 3000.0) -> int:
        """Send packets as one burst; returns the frame number it went out in."""
        return self.command(OP_SEND, self.send_words(packets, reserve_bits), timeout_us)

    def xfer(self, packets: list[bytes], reserve_bits: int, timeout_us: float = 3000.0) -> tuple[int, int]:
        """Send packets as one burst and wait for the device's answer, which
        the BIO ACKs if it is good DATA. Returns how it went (XFER_*) and the
        frame number; the answer itself comes from core 3, with PF_RESP."""
        r = self.command(OP_XFER, self.send_words(packets, reserve_bits, OP_XFER), timeout_us)
        return (r >> 11) & 7, r & 0x7FF


# ---------------------------------------------------------------------------
# The receive side: core 3 (sw/usb_rx) puts what it decodes on FIFO3
# ---------------------------------------------------------------------------
RX_FIFO = 3
REC_PACKET, REC_STATS, REC_DROP = 0xA, 0xC, 0xE
RX_MAX_WORDS = 17  # a PACKET record keeps at most 68 bytes
# PACKET flags, bits 27:18 of the header word shifted down
PF_RESP, PF_OWN, PF_CRC, PF_STUFF, PF_ALIGN, PF_PID, PF_LEN, PF_LONG, PF_NO_EOP, PF_SYNC = (1 << i for i in range(10))
PF_NAMES = ("resp", "own", "crc", "stuff", "align", "pid", "len", "long", "no-eop", "sync")
STAMP_MASK = (1 << 29) - 1  # the time stamp is x31 bits 28:0


def wire_bits(pkt: bytes) -> int:
    """Bit times from a packet's first transition to its EOP: the SYNC, the
    bytes, and the stuffed bits (the SYNC's last bit is a one and counts)."""
    bits, ones = 8, 1
    for b in pkt:
        for i in range(8):
            bits += 1
            ones = ones + 1 if b >> i & 1 else 0
            if ones == 6:
                bits += 1
                ones = 0
    return bits


def describe(pkt: bytes) -> str:
    return f"{usb.PID_NAMES.get(pkt[0], f'pid {pkt[0]:02x}')} {len(pkt)} bytes {pkt.hex()}"


@dataclass
class RxPacket:
    flags: int
    length: int  # bytes on the wire, PID and CRC included
    pid: int
    stamp: int  # fclk cycle of the first transition, modulo 2^29
    data: bytes  # what core 3 kept: the PID byte first, at most 68 bytes

    @property
    def own(self) -> bool:
        return bool(self.flags & PF_OWN)

    def __str__(self) -> str:
        names = " ".join(n for i, n in enumerate(PF_NAMES) if self.flags >> i & 1)
        text = describe(self.data) if self.data else "no bytes"
        if len(self.data) != self.length:
            text += f" (length {self.length})"
        return text + (f" [{names}]" if names else "")


@dataclass
class RxStats:
    packets: int  # decoded since the last STATS
    sop_lag: int  # cycles from a packet's first transition to the decoder reading it, worst case
    done: int  # cycles from an SE0 to the CRC16 verdict, worst case
    dropped: int  # since the start, for want of room in the ring


class RxReader:
    """Splits core 3's FIFO3 words into records."""

    def __init__(self) -> None:
        self.words: list[int] = []

    def feed(self, words: list[int]) -> list[RxPacket | RxStats | int]:
        """Returns the records completed so far; an int is a DROP count."""
        self.words += words
        out: list[RxPacket | RxStats | int] = []
        while self.words:
            w = self.words[0]
            kind = w >> 28
            if kind == REC_PACKET:
                length = (w >> 8) & 0x3FF
                nw = min((length + 3) // 4, RX_MAX_WORDS)
                if len(self.words) < 2 + nw:
                    break
                body = b"".join(x.to_bytes(4, "little") for x in self.words[2:2 + nw])
                out.append(RxPacket((w >> 18) & 0x3FF, length, w & 0xFF, self.words[1], body[:length]))
                del self.words[:2 + nw]
            elif kind == REC_STATS:
                check(w == 0xC0000004, f"FIFO3: STATS header 0x{w:08x}")
                if len(self.words) < 5:
                    break
                out.append(RxStats(*self.words[1:5]))
                del self.words[:5]
            elif kind == REC_DROP:
                out.append(w & 0x0FFFFFFF)
                del self.words[:1]
            else:
                raise Check(f"FIFO3: 0x{w:08x} does not start a record")
        return out


@dataclass
class Want:
    """A packet core 3 should report; pkt None stands for whatever is left
    (the reference host could not make sense of the device's answer)."""
    pkt: bytes | None
    own: bool = False  # the BIO sent it
    device: bool = False  # the device sent it
    resp: bool = False  # the answer to an XFER of the BIO's

    @property
    def flags(self) -> int:
        return (PF_OWN if self.own else 0) | (PF_RESP if self.resp else 0)


class RxMonitor:
    """Reads what core 3 decoded and checks it against what went over the bus.

    Each check asks core 0 for a STATS record and reads FIFO3 up to it, so
    everything decoded before the request has been read, and the STATS
    record's worst cases add up to the headroom figures."""

    def __init__(self, host: BioHost, plan: Plan, fclk_mhz: float, strict: bool):
        self.host = host
        self.link = host.link
        self.plan = plan
        self.bit_cycles = fclk_mhz * plan.bit_us
        self.dev_bit = 1.0  # the device's bit time in the host's (its clock error)
        self.strict = strict
        self.reader = RxReader()
        self.pending: list[RxPacket | RxStats | int] = []
        self.echo = False
        self.last_sof: RxPacket | None = None
        self.reset_counts()

    def reset_counts(self) -> None:
        self.packets = self.verified = self.unverified = self.sofs = 0
        self.mismatches = 0
        self.first_mismatch = ""
        self.max_sop = self.max_done = 0
        self.worst_sop = self.worst_done = ""  # what was on the bus when each worst case came
        self.dropped = 0
        self.turnaround: list[float] = []  # the device's answer after a host packet, in bit times
        self.host_hs: list[float] = []  # the BIO's ACK after the device's DATA, in bit times (echo on)

    def set_echo(self, on: bool) -> None:
        self.host.rx(on)
        self.echo = on
        self.last_sof = None

    def fail(self, what: str) -> None:
        if self.strict:
            raise Check(what)
        self.mismatches += 1
        if not self.first_mismatch:
            self.first_mismatch = what
        if self.mismatches <= 3:
            print(f"    mismatch: {what}")

    def records(self, what: str) -> list[RxPacket | int]:
        """Everything core 3 has decoded so far."""
        p = self.plan
        # Let the last EOP reach the decoder before core 0 asks for STATS.
        self.link.run_us(16 * p.bit_us)
        self.host.rx(self.echo, stats=True)
        waited = 0.0
        while True:
            for i, r in enumerate(self.pending):
                if isinstance(r, RxStats):
                    got, self.pending = self.pending[:i], self.pending[i + 1:]
                    if r.sop_lag > self.max_sop:
                        self.max_sop, self.worst_sop = r.sop_lag, what
                    if r.done > self.max_done:
                        self.max_done, self.worst_done = r.done, what
                    if r.dropped != self.dropped:
                        self.fail(f"core 3 dropped {r.dropped - self.dropped} packets: no room in its ring")
                        self.dropped = r.dropped
                    return got
            n = self.link.flevel(RX_FIFO)
            if n:
                self.pending += self.reader.feed(self.link.fifo_read(RX_FIFO, n))
                continue
            check(waited < 3000 * p.bit_us, "no STATS record from core 3")
            self.link.run_us(self.host.poll_us)
            waited += self.host.poll_us

    def sof(self, r: RxPacket) -> None:
        """SOFs come between everything else: check them and take them out."""
        self.sofs += 1
        frame = r.data[1] | (r.data[2] & 7) << 8
        last = self.last_sof
        if last is not None and last.own == r.own:
            lframe = last.data[1] | (last.data[2] & 7) << 8
            if frame != (lframe + 1) & 0x7FF:
                self.fail(f"SOF frame {frame} after {lframe}")
            # The BIO's own frames are exact; the reference host's wait for a transaction.
            interval = ((r.stamp - last.stamp) & STAMP_MASK) / (12000 * self.bit_cycles)
            if r.own and abs(interval - 1) * 12000 > 1:
                self.fail(f"SOF {frame} came {interval:.6f} ms after the last")
        self.last_sof = r

    def expect(self, want: list[Want], what: str) -> None:
        got: list[RxPacket] = []
        for r in self.records(what):
            if isinstance(r, int):
                self.fail(f"{what}: DROP record, {r} packets")
                continue
            self.packets += 1
            if r.pid == usb.SOF and r.length == 3 and r.flags & ~PF_OWN == 0:
                self.sof(r)
            else:
                got.append(r)
        for i, w in enumerate(want):
            if w.pkt is None:
                self.unverified += max(0, len(got) - i)
                return
            if i >= len(got):
                self.fail(f"{what}: missing {describe(w.pkt)}" + (" (own)" if w.own else ""))
                return
            g = got[i]
            if g.flags != w.flags or g.data != w.pkt or g.length != len(w.pkt):
                self.fail(f"{what}: got {g}, want {describe(w.pkt)}" + (" (own)" if w.own else "")
                          + (" (answer)" if w.resp else ""))
                return
            self.verified += 1
            if i > 0 and w.device != want[i - 1].device and (w.device or w.own):
                # from the end of the last packet's 2-bit EOP to this one's first transition
                # (a device's packet lasts its own bit times)
                prev = got[i - 1]
                length = (wire_bits(prev.data) + 2) * (self.dev_bit if want[i - 1].device else 1.0)
                gap = ((g.stamp - prev.stamp) & STAMP_MASK) / self.bit_cycles - length
                (self.turnaround if w.device else self.host_hs).append(gap)
        if len(got) > len(want):
            self.fail(f"{what}: unexpected {got[len(want)]}")

    def summary(self) -> str:
        b = self.bit_cycles

        def rng(v: list[float]) -> str:
            return f"{min(v):.2f}..{max(v):.2f}" if v else "-"

        return (f"packets={self.packets} verified={self.verified} unverified={self.unverified} sofs={self.sofs} "
                f"mismatches={self.mismatches} dropped={self.dropped} sop_lag={self.max_sop / b:.2f} "
                f"done={self.max_done / b:.2f} turnaround={rng(self.turnaround)} host_hs={rng(self.host_hs)}")


class SniffLink(usb_refhost.SimLink):
    """The reference host's view of the driven socket that DrivenLink opened.

    Every command that runs the bus is followed by a check that core 3
    decoded what the reference host sent and received."""

    BUS_COMMANDS = ("xact", "reset", "wait", "sof")

    def __init__(self, mon: RxMonitor):  # pylint: disable=super-init-not-called
        # The socket is already open (and the banner read) by DrivenLink.
        link = mon.link
        self.sock, self.rf, self.verbose = link.sock, link.rf, link.verbose
        self.mon = mon
        self.errors = 0  # transactions the reference host itself got no clean answer to

    def usb(self, line: str) -> usb_refhost.Reply:
        r = super().usb(line)
        words = line.split()
        if words[0] in self.BUS_COMMANDS:
            want = self.transaction(words[1:], r) if words[0] == "xact" else []
            self.mon.expect(want, line[:60])
        return r

    def transaction(self, args: list[str], r: usb_refhost.Reply) -> list[Want]:
        kind, addr, ep = args[0], int(args[1]), int(args[2])
        if kind == "setup":
            want = [usb.token(usb.SETUP, addr, ep), usb.data(usb.DATA0, bytes.fromhex(args[3]))]
        elif kind == "out":
            payload = bytes.fromhex("".join(args[4:]))
            want = [usb.token(usb.OUT, addr, ep), usb.data(usb.DATA1 if int(args[3]) else usb.DATA0, payload)]
        else:
            want = [usb.token(usb.IN, addr, ep)]
        out = [Want(p) for p in want]
        if r.kind in ("ack", "nak", "stall"):
            out.append(Want(usb.handshake({"ack": usb.ACK, "nak": usb.NAK, "stall": usb.STALL}[r.kind]), device=True))
        elif r.kind in ("data0", "data1"):
            out.append(Want(usb.data(usb.DATA1 if r.kind == "data1" else usb.DATA0, r.data), device=True))
            out.append(Want(usb.handshake(usb.ACK)))
        else:
            # A timeout or a garbled answer: whatever the BIO saw, nobody can say what it should have been.
            self.errors += 1
            out.append(Want(None))
        return out


@dataclass
class Plan:
    full: bool
    device: str  # the model's personality name
    bit_us: float
    max_data: int  # largest DATA payload at this speed
    reset_bits: int
    recovery_us: float
    inputs_inverted: bool = False  # the config reads D+ and D- inverted (for the edge cores)


class Test:
    def __init__(self, host: BioHost, plan: Plan, args: argparse.Namespace):
        self.host = host
        self.link = host.link
        self.plan = plan
        self.args = args
        self.rng = random.Random(args.seed)
        self.packets_sent = 0  # every packet the device should have received, SOFs aside

    def device_status(self, expect: str) -> None:
        reply = self.link.usb("status")
        check(reply.startswith("usb ok " + expect), f"device status {reply!r}, want {expect!r}")

    def send(self, packets: list[bytes], reserve_bits: int = NO_ANSWER_BITS) -> int:
        frame = self.host.send(packets, reserve_bits)
        self.packets_sent += len(packets)
        return frame

    def setup(self) -> None:
        h, p = self.host, self.plan
        version = h.pins(18, 17, 23, dir_drive_level=0, inputs_inverted=p.inputs_inverted)
        check(version == PROTOCOL_VERSION, f"protocol version {version}, want {PROTOCOL_VERSION}")
        qper = h.speed(p.full)
        want = self.args.fclk_mhz * p.bit_us * 256
        print(f"  bit period {qper / 256:.4f} cycles ({qper}/256; nominal {want / 256:.4f})")
        check(abs(qper - want) < 2, f"measured bit period {qper}/256 cycles, expected about {want:.1f}/256")

        st = h.status()
        check(st.line == "SE0", f"unpowered bus reads {st.line}, want SE0 (pull-downs only)")
        check(st.flags & (F_PINS | F_SPEED) == F_PINS | F_SPEED, f"status flags 0x{st.flags:x}")
        check(bool(st.flags & F_FULL) == p.full, "status speed flag")

        h.power(True)
        waited = 0.0
        while (st := h.status()).line == "SE0":
            check(waited < 1000, "no device attached within 1 ms of power on")
            self.link.run_us(10)
            waited += 10
        got = {"D+": "full", "D-": "low"}.get(st.line, st.line)
        print(f"  attach after {waited:.0f} us: {got} speed device")
        check(got == ("full" if p.full else "low"), f"attached device is {got} speed")
        self.device_status(f"dev={p.device} speed={'full' if p.full else 'low'} attached=1 powered=1 reset_seen=0")

    def reset(self) -> None:
        h, p = self.host, self.plan
        h.sof(True)  # frames run as soon as the reset ends
        reset_us = p.reset_bits * p.bit_us
        frame = h.reset(p.reset_bits, timeout_us=reset_us + 2000)
        print(f"  reset {reset_us:.0f} us, ended in frame {frame}")
        st = h.status()
        check(not st.flags & F_RESETTING, "still resetting after the RESET reply")
        self.device_status(f"dev={p.device} speed={'full' if p.full else 'low'} attached=1 powered=1 reset_seen=1 "
                           "addr=0 config=0 ep0=idle")
        self.link.run_us(p.recovery_us)

    def control_without_data_stage(self) -> None:
        get_desc = usb.data(usb.DATA0, bytes.fromhex("8006000100004000"))
        f = self.send([usb.token(usb.SETUP, 0, 0), get_desc])
        reply = self.link.usb("status")
        check("ep0=data-in" in reply, f"after SETUP the device should be in its data stage: {reply!r}")
        self.send([usb.token(usb.OUT, 0, 0), usb.data(usb.DATA1, b"")])
        reply = self.link.usb("status")
        check("ep0=idle" in reply, f"after the OUT status stage the device should be idle: {reply!r}")
        print(f"  SETUP + DATA0, OUT + DATA1 accepted (frame {f})")

    def no_answer(self) -> None:
        p = self.plan
        self.send([usb.token(usb.IN, 9, 0)])
        out = usb.token(usb.OUT, 9, 1)
        patterns = [b"\xff" * p.max_data, b"\x00" * p.max_data, b"\xaa" * p.max_data, b"\x7f" * p.max_data]
        for i, payload in enumerate(patterns):
            self.send([out, usb.data(usb.DATA1 if i & 1 else usb.DATA0, payload)])
        for n in range(p.max_data + 1):
            payload = bytes(self.rng.randrange(256) for _ in range(n))
            self.send([out, usb.data(self.rng.choice((usb.DATA0, usb.DATA1)), payload)])
        print(f"  IN and OUT + DATA to address 9: {len(patterns) + p.max_data + 1} payloads, 0..{p.max_data} bytes")

    def back_to_back(self) -> None:
        """Queue bursts with no pause, over several frames: the next burst's
        words are already waiting in FIFO0 while the BIO sends the last one."""
        p = self.plan
        out = usb.token(usb.OUT, 9, 2)
        frames = set()
        bursts = self.args.bursts
        pending = 0

        def collect(r: int) -> None:
            nonlocal pending
            check(r >> 24 == 0x80 | OP_SEND, f"back to back: reply 0x{r:08x}")
            frames.add(r & 0x7FF)
            pending -= 1

        for _ in range(bursts):
            payload = bytes(self.rng.randrange(256) for _ in range(self.rng.randrange(p.max_data + 1)))
            self.host.push(BioHost.send_words([out, usb.data(usb.DATA0, payload)], NO_ANSWER_BITS))
            self.packets_sent += 2
            pending += 1
            for r in self.link.fifo_read(REPLY_FIFO, self.link.flevel(REPLY_FIFO)):
                collect(r)
        while pending:
            collect(self.host.reply(3000))
        print(f"  {bursts} bursts back to back over {len(frames)} frames")
        check(len(frames) >= 2, "the back-to-back bursts should span a frame boundary")

    def errors(self) -> None:
        h = self.host

        def expect_error(words: list[int], code: int) -> None:
            h.push(words)
            w = h.reply(3000)
            check(w >> 24 == 0x80 | OP_ERROR and w & 0xFF == code,
                  f"want error {ERR_NAMES[code]!r}, got reply 0x{w:08x}")

        expect_error([OP_SEND << 24], 6)  # zero length packet
        expect_error([0x42 << 24], 1)
        # 200 bytes encode to far more than the 1024 symbol buffer holds
        expect_error(BioHost.send_words([usb.token(usb.OUT, 9, 3), usb.data(usb.DATA0, bytes(200))],
                                        NO_ANSWER_BITS), 4)
        st = h.status()
        check(not st.flags & F_DROPPED, "a reply was dropped")
        print("  error replies: bad length, unknown opcode, too long")

    def finish(self) -> None:
        h = self.host
        self.link.run_us(1500)
        stats = dict(kv.split("=") for kv in self.link.usb("stats").split()[2:])
        sofs = int(stats["sofs"])
        rx, bad, tx = int(stats["rx"]), int(stats["bad"]), int(stats["tx"])
        print(f"  device: rx={rx} bad={bad} tx={tx} sofs={sofs} keepalives={stats['keepalives']}")
        check(bad == 0, f"device saw {bad} bad packets")
        check(rx == sofs + self.packets_sent, f"device received {rx} packets, sent {sofs} SOFs + {self.packets_sent}")
        check(tx == 2, f"device sent {tx} packets, want 2 ACKs")
        if self.plan.full:
            check(sofs >= 3, f"only {sofs} SOFs")
        else:
            check(int(stats["keepalives"]) >= 3, "too few keep-alives")
        h.sof(False)
        h.power(False)
        check(h.status().line == "SE0", "bus not SE0 after power off")
        print("  power off: SE0")


# The device model's timing parameters ("usb set"), and what a sweep puts back
SWEEP_DEFAULTS = {"clock_ppm": "0", "jitter_ns": "0", "skew_ns": "0", "eop_bits": "2", "resp_delay_bits": "3",
                  "resp_delay_max_bits": "3", "handshake_timeout_bits": "16"}
SWEEP_LBA = 6000  # where the pattern sectors go
DEVICE_ADDR = 7  # the address the reference host gives the device


class Workload:
    """Class driver traffic through usb_refhost, for the tests that have a
    reference host (self.ref), an enumerated device (self.dev) and self.rng."""

    ref: usb_refhost.Host
    dev: usb_refhost.DeviceInfo | None
    rng: random.Random

    def patterns(self, n: int) -> list[bytes]:
        """Payloads that stress the decoder: all zeros (a transition every
        bit), all ones (a stuffed bit every six), 0x7E (six ones and a zero),
        alternate bits, random."""
        return [b"\x00" * n, b"\xff" * n, b"\x7e" * n, b"\x55" * n, bytes(self.rng.randrange(256) for _ in range(n))]

    def msc(self) -> usb_refhost.Msc:
        return usb_refhost.Msc(self.ref, self.dev, next(i for i in self.dev.intfs if i.cls == 8))

    def read_sectors(self, lba: int, count: int) -> bytes:
        cb = bytes([0x28, 0]) + struct.pack(">I", lba) + bytes([0]) + struct.pack(">H", count) + bytes([0])
        st, got, _ = self.msc().command(cb, 512 * count, label=f"READ(10) {lba}")
        check(st == 0 and len(got) == 512 * count, f"READ(10) {lba}: status {st}, {len(got)} bytes")
        return got

    def write_pattern_sectors(self) -> bytes:
        data = b"".join(self.patterns(512))
        cb = bytes([0x2A, 0]) + struct.pack(">I", SWEEP_LBA) + bytes([0]) + struct.pack(">H", 5) + bytes([0])
        st, _, _ = self.msc().command(cb, len(data), dir_in=False, data=data, label="WRITE(10)")
        check(st == 0, f"WRITE(10): status {st}")
        return data


class RxTest(Test, Workload):
    """The receive side: core 3 reports every packet on the bus, and each one
    is checked byte for byte against what was really sent.

    First the model's reference host enumerates the device and runs the class
    driver while the BIO only listens; then the BIO is the host again and
    core 3 hears the device's answers."""

    def __init__(self, host: BioHost, plan: Plan, args: argparse.Namespace, strict: bool):
        super().__init__(host, plan, args)
        self.mon = RxMonitor(host, plan, args.fclk_mhz, strict)
        self.sniff = SniffLink(self.mon)
        self.ref = usb_refhost.Host(self.sniff)
        self.dev: usb_refhost.DeviceInfo | None = None
        self.desc = b""  # the device descriptor

    def setup(self) -> None:
        super().setup()
        self.mon.set_echo(False)
        self.mon.expect([], "power on")

    # -- the reference host drives the bus, the BIO listens ------------------
    def ref_on(self, sof: bool = True) -> None:
        r = self.sniff.usb("host on")
        check(r.kind == "ok", f"host on: {r.text}")
        self.mon.last_sof = None
        if sof:
            check(self.sniff.usb("sof on").kind == "ok", "sof on")

    def ref_off(self) -> None:
        check(self.sniff.usb("sof off").kind == "ok", "sof off")
        r = self.sniff.usb("host off")
        check(r.kind == "ok", f"host off: {r.text}")

    def enumerate(self) -> None:
        # enumerate_device turns the SOFs on itself, and the model's "sof on"
        # restarts the frame timer: a second one would send an early SOF
        self.ref_on(sof=False)
        self.ref.toggle.clear()
        self.dev = usb_refhost.enumerate_device(self.ref, DEVICE_ADDR, reset_us=20.0)
        self.desc = self.ref.get_descriptor(self.dev.addr, 1, 0, 18, self.dev.mps0)
        check(len(self.desc) == 18, f"device descriptor {self.desc.hex()}")

    def ep_in(self) -> int:
        return next(e.address for i in self.dev.intfs for e in i.endpoints if e.address & 0x80) & 0x0F

    def drain_reports(self) -> None:
        """Poll the keyboard until it NAKs, so nothing is left queued."""
        self.ref.nak_limit = 0
        try:
            while True:
                self.ref.data_in(self.dev.addr, self.ep_in())
        except usb_refhost.UsbError:
            pass
        finally:
            self.ref.nak_limit = 2000

    def sniff_traffic(self) -> None:
        """The class driver, run by the reference host, every packet checked."""
        a = self.dev.addr
        if self.plan.full:
            usb_refhost.run_msc(self.ref, self.dev)
            data = self.write_pattern_sectors()
            check(self.read_sectors(SWEEP_LBA, 5) == data, "pattern sectors read back wrong")
            print("  pattern sectors (zeros, ones, 7e, 55, random) written and read back")
        else:
            check(self.sniff.usb("type Hi BIO").kind == "ok", "type")
            usb_refhost.run_keyboard(self.ref, self.dev, "Hi BIO", max_polls=400)
            self.drain_reports()
            reports = self.patterns(8)
            for rep in reports:
                check(self.sniff.usb(f"kbd_report {rep.hex()}").kind == "ok", "kbd_report")
            for rep in reports:
                got = self.ref.data_in(a, self.ep_in())
                check(got == rep, f"keyboard report {got.hex()}, want {rep.hex()}")
            self.drain_reports()
            print("  pattern reports (zeros, ones, 7e, 55, random) read")
        print(f"  core 3, reference host traffic: {self.mon.summary()}")

    # -- the BIO is the host -------------------------------------------------
    def bio_xact(self, packets: list[bytes], answer: bytes | None, what: str) -> None:
        """One of the BIO's own transactions. With an answer it is an XFER:
        the answer comes back flagged as one, and DATA gets the BIO's ACK."""
        want = [Want(p, own=True) for p in packets] if self.mon.echo else []
        if answer is None:
            self.host.send(packets)
        else:
            data = answer[0] in (usb.DATA0, usb.DATA1)
            outcome, _ = self.host.xfer(packets, answer_reserve(len(answer) - 3 if data else 0))
            check(outcome == (XFER_ACK if data else XFER_ANSWER),
                  f"{what}: XFER {XFER_NAMES[outcome]}, the answer was {describe(answer)}")
            want.append(Want(answer, device=True, resp=True))
            if data and self.mon.echo:
                want.append(Want(usb.handshake(usb.ACK), own=True))
        self.mon.expect(want, what)

    def own_packets(self) -> None:
        """Echo on: everything the BIO sends comes back from core 3."""
        p = self.plan
        self.mon.set_echo(True)
        out = usb.token(usb.OUT, 9, 1)
        payloads = self.patterns(p.max_data)
        payloads += [bytes(self.rng.randrange(256) for _ in range(n)) for n in range(p.max_data + 1)]
        for i, payload in enumerate(payloads):
            self.bio_xact([out, usb.data(usb.DATA1 if i & 1 else usb.DATA0, payload)], None, f"own OUT {len(payload)}")
        self.bio_xact([usb.token(usb.IN, 9, 0)], None, "own IN")
        print(f"  own packets with echo on: {len(payloads)} payloads, 0..{p.max_data} bytes")

    def bio_host(self, echo_modes: tuple[bool, ...] = (False,), own: bool = False) -> None:
        """The BIO's own transactions with the device: core 3 hears the
        answers, and the BIO ACKs the device's DATA.  Host-transmitted edges
        are suppressed by the polled edge core, so echo modes are device-only."""
        h, a, mps0 = self.host, self.dev.addr, self.dev.mps0
        self.ref_off()
        h.sof(True)
        if own:
            raise Check("host echo is not supported by the polled edge core")
        setup, in0 = usb.token(usb.SETUP, a, 0), usb.token(usb.IN, a, 0)
        get_desc = usb.data(usb.DATA0, struct.pack("<BBHHH", 0x80, 6, 0x0100, 0, 64))
        unknown = usb.data(usb.DATA0, struct.pack("<BBHHH", 0x80, 0xFF, 0, 0, 8))
        # the data stage: the descriptor in packets of up to mps0, DATA1 first
        stage = [usb.data(usb.DATA0 if i & 1 else usb.DATA1, self.desc[k:k + mps0])
                 for i, k in enumerate(range(0, len(self.desc), mps0))]
        ack, nak, stall = (usb.handshake(pid) for pid in (usb.ACK, usb.NAK, usb.STALL))
        for echo in echo_modes:
            self.mon.set_echo(echo)
            self.bio_xact([setup, get_desc], ack, "BIO SETUP GET_DESCRIPTOR")
            for i, pkt in enumerate(stage):
                self.bio_xact([in0], pkt, f"BIO IN, data stage {i}")
            self.bio_xact([usb.token(usb.OUT, a, 0), usb.data(usb.DATA1, b"")], ack, "BIO OUT, status stage")
            self.bio_xact([setup, unknown], ack, "BIO SETUP, unknown request")
            self.bio_xact([in0], stall, "BIO IN after an unknown request")
            self.bio_xact([usb.token(usb.IN, a, self.ep_in())], nak, "BIO IN, nothing to send")
        h.sof(False)
        self.mon.set_echo(False)
        self.mon.expect([], "BIO SOF off")
        self.ref_on()

    def finish(self) -> None:
        stats = dict(kv.split("=") for kv in self.link.usb("stats").split()[2:])
        print(f"  device: rx={stats['rx']} bad={stats['bad']} tx={stats['tx']}")
        check(int(stats["bad"]) == 0, f"device saw {stats['bad']} bad packets")
        m, b = self.mon, self.mon.bit_cycles
        print(f"  core 3: {m.summary()}")
        print(f"  headroom: worst SE0 to CRC verdict {m.max_done} cycles ({m.max_done / b:.2f} bits; "
              f"an ACK must start by 9.5), in {m.worst_done!r}")
        print(f"            worst first transition to decoder {m.max_sop} cycles ({m.max_sop / b:.2f} bits), "
              f"in {m.worst_sop!r}")
        check(m.mismatches == 0 and m.dropped == 0, "core 3 got something wrong")
        self.ref_off()
        self.host.power(False)
        check(self.host.status().line == "SE0", "bus not SE0 after power off")

    # -- sweeps --------------------------------------------------------------
    def set_param(self, name: str, value: str) -> None:
        for _ in range(100):
            reply = self.link.usb(f"set {name} {value}")
            if reply.startswith("usb ok"):
                if name == "clock_ppm":
                    self.mon.dev_bit = 1e6 / (1e6 + float(value))
                return
            check(reply == "usb err busy", f"usb set {name} {value}: {reply}")
            self.link.run_us(10 * self.plan.bit_us)
        raise Check(f"usb set {name} {value}: the device stays busy")

    def sweep_workload(self, sectors: bytes) -> None:
        a, m = self.dev.addr, self.dev.mps0
        check(self.ref.get_descriptor(a, 1, 0, 18, m) == self.desc, "device descriptor read wrong")
        if self.plan.full:
            check(self.read_sectors(SWEEP_LBA, 5) == sectors, "pattern sectors read wrong")
        else:
            reports = self.patterns(8)
            for rep in reports:
                check(self.sniff.usb(f"kbd_report {rep.hex()}").kind == "ok", "kbd_report")
            for rep in reports:
                check(self.ref.data_in(a, self.ep_in()) == rep, "keyboard report read wrong")
            self.drain_reports()
        self.bio_host(echo_modes=(False,))

    def recover(self) -> None:
        """After a failure: back to the reference host, reset, enumerate again."""
        try:
            self.host.sof(False)
        except BioError:
            pass
        self.mon.set_echo(False)
        self.enumerate()

    def sweep(self, specs: list[str], base: dict[str, str]) -> bool:
        """Each value of each swept parameter in turn, on top of the base
        settings; between points (and for a recovery) everything is back at
        its default."""
        sectors = self.write_pattern_sectors() if self.plan.full else b""
        held = ",".join(f"{k}={v}" for k, v in base.items()) or "-"
        ok = True
        for spec in specs:
            name, _, values = spec.partition("=")
            check(name in SWEEP_DEFAULTS and values, f"--sweep {spec!r}: want <param>=<v1>,<v2>,...")
            for value in values.split(","):
                for k, v in base.items():
                    self.set_param(k, v)
                self.set_param(name, value)
                self.mon.reset_counts()
                self.sniff.errors = 0
                note = ""
                try:
                    self.sweep_workload(sectors)
                except (Check, BioError, usb_refhost.UsbError, usb_refhost.Check) as e:
                    note = str(e)
                for k in {name, *base}:
                    self.set_param(k, SWEEP_DEFAULTS[k])
                m = self.mon
                bio = "PASS" if m.mismatches == 0 and m.dropped == 0 else "FAIL"
                ref = "ok" if not note and not self.sniff.errors else "FAIL"
                ok &= bio == "PASS" and ref == "ok"
                line = (f"SWEEP {name}={value} base={held} bio={bio} ref={ref} ref_errors={self.sniff.errors} "
                        f"{m.summary()}")
                if m.first_mismatch:
                    line += f" first_mismatch=\"{m.first_mismatch}\""
                if note:
                    line += f" note=\"{note}\""
                print(line, flush=True)
                if note:
                    self.recover()
        return ok


class BioLink(usb_refhost.SimLink):
    """The reference host's link ("usb xact ...", "usb reset ...") with the
    BIO as the host, so that usb_refhost's enumeration and class drivers,
    with their NAK and error retries, run unchanged on top of the BIO.

    A transaction is one XFER: the BIO sends the token (and DATA), waits for
    the answer, ACKs good DATA itself, and core 3 reports the answer on
    FIFO3. Lines that are not about the bus go to the device model."""

    def __init__(self, host: BioHost, plan: Plan):  # pylint: disable=super-init-not-called
        # The socket is already open (and the banner read) by DrivenLink.
        link = host.link
        self.sock, self.rf, self.verbose = link.sock, link.rf, link.verbose
        self.host, self.link, self.plan = host, link, plan
        self.reader = RxReader()
        self.records: list[RxPacket | RxStats | int] = []
        self.outcomes = {name: 0 for name in XFER_NAMES}
        self.stray: list[str] = []  # what core 3 reported that answered nothing of ours
        # interrupt IN endpoints, (addr, ep): poll at most once every so many frames
        self.poll_frames: dict[tuple[int, int], int] = {}
        self.polls: dict[tuple[int, int], list[int]] = {}  # the frames they were polled in

    def usb(self, line: str) -> usb_refhost.Reply:
        words = line.split()
        if words[0] == "xact":
            r = self.xact(words[1], int(words[2]), int(words[3]), words[4:])
        elif words[0] == "sof":
            self.host.sof(words[1] == "on")
            r = usb_refhost.Reply("ok")
        elif words[0] == "reset":
            us = float(words[1])
            self.host.reset(round(us / self.plan.bit_us), timeout_us=us + 2000)
            r = usb_refhost.Reply("ok")
        elif words[0] == "wait":
            self.link.run_us(1000 * float(words[1]))
            r = usb_refhost.Reply("ok")
        else:
            return super().usb(line)
        if self.verbose:
            print(f"    bio {line} -> {r.kind} {r.text}")
        return r

    def frame(self) -> int:
        return self.host.status().frame

    def pace(self, key: tuple[int, int]) -> None:
        """Interrupt polling: wait for the endpoint's next frame."""
        n, last = self.poll_frames.get(key), self.polls.get(key)
        if not n or not last:
            return
        while (self.frame() - last[-1]) & 0x7FF < n:
            self.link.run_us(100)

    def xact(self, kind: str, addr: int, ep: int, rest: list[str]) -> usb_refhost.Reply:
        if kind == "setup":
            packets = [usb.token(usb.SETUP, addr, ep), usb.data(usb.DATA0, bytes.fromhex(rest[0]))]
            reserve = answer_reserve(0)
        elif kind == "out":
            payload = bytes.fromhex("".join(rest[1:]))
            packets = [usb.token(usb.OUT, addr, ep), usb.data(usb.DATA1 if int(rest[0]) else usb.DATA0, payload)]
            reserve = answer_reserve(0)
        else:
            self.pace((addr, ep))
            packets = [usb.token(usb.IN, addr, ep)]
            reserve = answer_reserve(self.plan.max_data)
        outcome, frame = self.host.xfer(packets, reserve)
        if (addr, ep) in self.poll_frames and kind == "in":
            self.polls.setdefault((addr, ep), []).append(frame)
        self.outcomes[XFER_NAMES[outcome]] += 1
        if outcome == XFER_TIMEOUT:
            return usb_refhost.Reply("timeout", text="no answer")
        if outcome == XFER_NO_END:
            self.answer(must=False)
            return usb_refhost.Reply("err", text="the answer was not decoded in time")
        pkt = self.answer(must=True)
        good = pkt.flags == PF_RESP
        is_data = pkt.pid in (usb.DATA0, usb.DATA1) and pkt.length >= 3
        if outcome == XFER_ACK:
            check(good and is_data, f"the BIO ACKed {pkt}")
            return usb_refhost.Reply("data1" if pkt.pid == usb.DATA1 else "data0", pkt.data[1:-2], str(pkt))
        check(not (good and is_data and kind == "in"), f"the BIO did not ACK {pkt}")
        names = {usb.ACK: "ack", usb.NAK: "nak", usb.STALL: "stall"}
        if good and pkt.length == 1 and pkt.pid in names:
            return usb_refhost.Reply(names[pkt.pid], text=str(pkt))
        return usb_refhost.Reply("err", text=str(pkt))

    def answer(self, must: bool) -> RxPacket | None:
        """The answer core 3 reported: the next PACKET with PF_RESP. Core 3
        holds a packet back until the bus has been quiet for 12 bit times."""
        waited = 0.0
        while True:
            while self.records:
                r = self.records.pop(0)
                if isinstance(r, RxPacket) and r.flags & PF_RESP:
                    return r
                self.stray.append(str(r))
                print(f"    core 3 reported {r}, which answers nothing")
            n = self.link.flevel(RX_FIFO)
            if n:
                self.records += self.reader.feed(self.link.fifo_read(RX_FIFO, n))
                continue
            if waited >= 200 * self.plan.bit_us:
                check(not must, "core 3 reported no answer")
                return None
            self.link.run_us(self.host.poll_us)
            waited += self.host.poll_us

    def stats(self) -> RxStats:
        """Core 3's worst cases since the last time."""
        self.host.rx(False, stats=True)
        waited = 0.0
        while True:
            for i, r in enumerate(self.records):
                if isinstance(r, RxStats):
                    del self.records[i]
                    return r
            n = self.link.flevel(RX_FIFO)
            if n:
                self.records += self.reader.feed(self.link.fifo_read(RX_FIFO, n))
                continue
            check(waited < 3000 * self.plan.bit_us, "no STATS record from core 3")
            self.link.run_us(self.host.poll_us)
            waited += self.host.poll_us


class XactTest(Test, Workload):
    """The BIO as the host: usb_refhost's enumeration and class drivers run
    on BioLink, so every transaction is an XFER and the BIO ACKs the device's
    data itself. Mass storage at full speed, the keyboard at low speed, with
    its interrupt endpoint polled once a frame."""

    def __init__(self, host: BioHost, plan: Plan, args: argparse.Namespace):
        super().__init__(host, plan, args)
        self.bl = BioLink(host, plan)
        self.ref = usb_refhost.Host(self.bl)
        self.dev: usb_refhost.DeviceInfo | None = None

    def setup(self) -> None:
        super().setup()
        self.host.rx(False)

    def run(self) -> None:
        self.dev = usb_refhost.enumerate_device(self.ref, DEVICE_ADDR, reset_us=20.0)
        self.no_device()
        if self.plan.full:
            self.mass_storage()
        else:
            self.keyboard()

    def no_device(self) -> None:
        """An address nobody has: every try times out, and the host gives up."""
        before = self.bl.outcomes["timeout"]
        try:
            self.ref.data_in(9, 0)
            raise Check("an IN to address 9 got an answer")
        except usb_refhost.UsbError:
            pass
        tries = self.bl.outcomes["timeout"] - before
        check(tries == self.ref.retries + 1, f"{tries} timeouts for address 9, want {self.ref.retries + 1}")
        print(f"  IN to address 9: {tries} timeouts, then the host gave up")

    def mass_storage(self) -> None:
        usb_refhost.run_msc(self.ref, self.dev)
        data = self.write_pattern_sectors()
        check(self.read_sectors(SWEEP_LBA, 5) == data, "pattern sectors read back wrong")
        print("  pattern sectors (zeros, ones, 7e, 55, random) written and read back")

    def keyboard(self) -> None:
        kbd = next(i for i in self.dev.intfs if i.cls == 3)
        ep = next(e for e in kbd.endpoints if e.address & 0x80)
        key = (self.dev.addr, ep.address & 0x0F)
        self.bl.poll_frames[key] = 1
        check(self.bl.usb("type Hi BIO").kind == "ok", "type")
        usb_refhost.run_keyboard(self.ref, self.dev, "Hi BIO", max_polls=400)
        frames = self.bl.polls.get(key, [])
        steps = [(b - a) & 0x7FF for a, b in zip(frames, frames[1:])]
        check(steps and min(steps) >= 1, f"interrupt polls in frames {frames}")
        print(f"  interrupt endpoint polled {len(frames)} times, {min(steps)} to {max(steps)} frames apart "
              f"(bInterval {ep.interval})")

    def finish(self) -> None:
        bl = self.bl
        st = bl.stats()
        b = self.args.fclk_mhz * self.plan.bit_us
        print("  XFER outcomes: " + " ".join(f"{k}={v}" for k, v in bl.outcomes.items()))
        print(f"  core 3: worst SE0 to CRC verdict {st.done / b:.2f} bits, worst first transition to decoder "
              f"{st.sop_lag / b:.2f} bits, dropped {st.dropped}")
        stats = dict(kv.split("=") for kv in self.link.usb("stats").split()[2:])
        print(f"  device: rx={stats['rx']} bad={stats['bad']} tx={stats['tx']}")
        check(int(stats["bad"]) == 0, f"device saw {stats['bad']} bad packets")
        check(not bl.stray, f"core 3 reported {len(bl.stray)} packets that answered nothing")
        check(st.dropped == 0, "core 3 dropped packets")
        check(bl.outcomes["ack"] > 0, "the BIO never ACKed anything")
        self.host.sof(False)
        self.host.power(False)
        check(self.host.status().line == "SE0", "bus not SE0 after power off")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5555)
    ap.add_argument("--speed", choices=("full", "low"), required=True)
    ap.add_argument("--fclk-mhz", type=float, default=700.0, help="must match the config's fclk_mhz")
    ap.add_argument("--real-timing", action="store_true",
                    help="10 ms reset and 10 ms reset recovery, as the spec asks (slow to simulate)")
    ap.add_argument("--bursts", type=int, default=0, help="back-to-back bursts (default 40 FS, 12 LS)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--test", choices=("tx", "rx", "xact"), default="tx",
                    help="transmit side, receive side (core 3), or transactions (the BIO as the host)")
    ap.add_argument("--sweep", action="append", default=[], metavar="PARAM=V1,V2,...",
                    help=f"rx: sweep a device timing parameter, one of {', '.join(SWEEP_DEFAULTS)}")
    ap.add_argument("--set", action="append", default=[], metavar="PARAM=V",
                    help="rx sweep: hold a device timing parameter at this value under every point")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    base = dict(s.partition("=")[::2] for s in args.set)
    if any(k not in SWEEP_DEFAULTS or not v for k, v in base.items()) or (base and not args.sweep):
        ap.error(f"--set wants <param>=<value> with one of {', '.join(SWEEP_DEFAULTS)}, and a --sweep")

    full = args.speed == "full"
    bit_us = 1 / 12 if full else 1 / 1.5
    real = args.real_timing
    plan = Plan(full=full, device="msc" if full else "keyboard", bit_us=bit_us, max_data=64 if full else 8,
                reset_bits=round((10_000 if real else 1000) / bit_us), recovery_us=10_000 if real else 2000,
                inputs_inverted=args.test in ("rx", "xact"))
    if not args.bursts:
        args.bursts = 40 if full else 12

    link = DrivenLink(args.host, args.port, args.fclk_mhz, args.verbose)
    host = BioHost(link, poll_us=5 if full else 20)
    ok = True
    try:
        print(f"{args.speed} speed, {plan.device}, {args.test} test:")
        if args.test == "tx":
            test = Test(host, plan, args)
            test.setup()
            test.reset()
            test.control_without_data_stage()
            test.no_answer()
            test.back_to_back()
            test.errors()
            test.finish()
        elif args.test == "xact":
            xt = XactTest(host, plan, args)
            xt.setup()
            xt.run()
            xt.finish()
        else:
            rx = RxTest(host, plan, args, strict=not args.sweep)
            rx.setup()
            rx.enumerate()
            if args.sweep:
                ok = rx.sweep(args.sweep, base)
            else:
                rx.sniff_traffic()
                rx.bio_host(own=False)
                rx.finish()
    except (Check, BioError, usb_refhost.Check, usb_refhost.UsbError) as e:
        print(f"FAIL: {e}")
        link.close()
        return 1
    link.close()
    print("PASS" if ok else "FAIL: sweep points failed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
