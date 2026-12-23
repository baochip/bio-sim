#!/usr/bin/env python3
"""Decode and check the USB bus traces written by the bio-sim USB model.

Usage: usb_trace.py waveform/usb_tx_fs.vcd [--sim-timing] [--sigrok]
                   [--allow-device-faults]

The VCD has dp, dm, host_oe, dev_oe, dir and pwr, written on every change by
sim/usb_model.cpp.  We recover every packet (SYNC, NRZI, bit stuffing, PID,
CRC5/CRC16, EOP), attribute it to host or device from host_oe/dev_oe, and
check the USB timing rules the model and reference scripts care about:
  - SOF frames every 1 ms and frame numbers counting up
  - host ACK within 7.5 bit times of a device's EOP
  - host timeout wait of at least 18 bit times before retrying
  - device response within 6.5 bit times
  - device clock error <= 1.5%, edge jitter <= 95 ns
  - CRC5/CRC16, PID complement and bit stuffing
with --allow-device-faults, errors caused by the device are reported as
warnings and do not fail the trace.
"""
from __future__ import annotations

import argparse
import math
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from usb_proto import (  # noqa: E402
    ACK, DATA0, DATA1, IN, NAK, OUT, SETUP, SOF, STALL,
    PID_NAMES, crc5, crc16,
)

PID_TYPES = {}
for _p in (OUT, IN, SETUP, SOF):
    PID_TYPES[_p] = "token"
for _p in (DATA0, DATA1):
    PID_TYPES[_p] = "data"
for _p in (ACK, NAK, STALL, 0x1E):
    PID_TYPES[_p] = "handshake"
PID_TYPES[0x3C] = "handshake"  # PRE/ERR

FULL_BIT_US = 1e6 / 12e6
LOW_BIT_US = 1e6 / 1.5e6
FULL_BIT_NS = 1000.0 / 12.0


@dataclass
class Packet:
    src: str
    sop: float          # us, first K transition
    eop_start: float    # us, SE0 starts
    eop_end: float      # us, SE0 returns to J
    transitions: list[float] = field(default_factory=list)
    bit_us: float = 0.0
    jitter_ns: float = 0.0
    bits: list[int] = field(default_factory=list)
    bytes: bytes = b""
    pid: int = 0
    kind: str = ""
    valid: bool = True
    stuff_error: bool = False
    addr: int = 0
    ep: int = 0
    frame: int = 0
    errors: list[str] = field(default_factory=list)

    def desc(self) -> str:
        if self.kind == "token" and self.pid in (OUT, IN, SETUP):
            return f"{PID_NAMES.get(self.pid, '?')} {self.addr}:{self.ep}"
        if self.kind == "sof":
            return f"SOF {self.frame}"
        return PID_NAMES.get(self.pid, f"PID {self.pid:#04x}")


@dataclass
class Err:
    t_us: float
    who: str
    msg: str
    device_fault: bool = False
    warning: bool = False


def parse_vcd(path: Path):
    """Yield (time_ps, {name: value}) groups for the 1-bit channels."""
    names: dict[str, str] = {}
    state: dict[str, int] = {}
    with path.open("r", errors="replace") as f:
        # Header
        for line in f:
            s = line.strip()
            if not s:
                continue
            if s.startswith("$var"):
                p = s.split()
                if len(p) >= 5 and p[2] == "1":
                    names[p[3]] = p[4]
            elif s.startswith("$enddefinitions"):
                break
        # Body: group all changes that share a timestamp.
        changes: dict[str, int] = {}
        t_ps: int | None = None
        for line in f:
            s = line.strip()
            if not s or s.startswith("$"):
                continue
            if s[0] == "#":
                if t_ps is not None and changes:
                    yield t_ps, changes
                t_ps = int(s[1:])
                changes = {}
                continue
            if s[0] in "01":
                ident = s[1:]
                name = names.get(ident)
                if name:
                    changes[name] = int(s[0])
            elif s[0] in "bB":
                p = s.split()
                if len(p) == 2:
                    ident = p[1]
                    name = names.get(ident)
                    if name:
                        # Only scalar channels matter here.
                        changes[name] = 1 if p[0][1:] == "1" else 0
        if t_ps is not None and changes:
            yield t_ps, changes


def decode_packets(groups):
    """Turn VCD groups into raw packets (source, transition times, EOP times)."""
    raw = []
    dp = dm = 0
    host_oe = dev_oe = 0
    have_state = False
    active = False
    waiting_eop = False
    trans: list[float] = []
    sop = 0.0
    eop_start = 0.0
    src = "host"
    prev_state = None
    se0_start = None
    resets = []

    def sym(dp_v, dm_v, full):
        if dp_v == 0 and dm_v == 0:
            return "SE0"
        if dp_v == 1 and dm_v == 1:
            return "SE1"
        j = (dp_v == 1) if full else (dm_v == 1)
        return "J" if j else "K"

    full_speed = None
    # Speed can be inferred from the smallest pulse widths; collect intervals.
    intervals = []
    last_edge_t = None

    all_ev = []
    for t_ps, ch in groups:
        dp = ch.get("dp", dp)
        dm = ch.get("dm", dm)
        host_oe = ch.get("host_oe", host_oe)
        dev_oe = ch.get("dev_oe", dev_oe)
        t_us = t_ps * 1e-6
        all_ev.append((t_us, dp, dm, host_oe, dev_oe))
        if have_state and (ch.get("dp") is not None or ch.get("dm") is not None):
            if last_edge_t is not None:
                dt = t_us - last_edge_t
                if 0 < dt < 20.0:
                    intervals.append(dt)
            last_edge_t = t_us
        have_state = True

    if not all_ev:
        return [], [], False
    # 10th percentile of short intervals separates 83 ns full from 667 ns low.
    cands = sorted(x for x in intervals if x > 0.005)
    if cands:
        p10 = cands[max(0, len(cands) // 10)]
        full_speed = p10 < 0.25
    else:
        full_speed = True

    # Re-walk the grouped timeline with the speed known.
    active = False
    waiting_eop = False
    trans = []
    prev_state = None
    raw = []
    se0_start = None
    resets = []
    for t_us, dp_v, dm_v, h_oe, d_oe in all_ev:
        state = sym(dp_v, dm_v, full_speed)
        if state == "SE1":
            if active or waiting_eop:
                active = False
                waiting_eop = False
                trans = []
            prev_state = state
            continue
        if waiting_eop:
            if state == "SE0":
                pass
            elif state in ("J", "K"):
                raw.append({
                    "src": src,
                    "sop": sop,
                    "eop_start": eop_start,
                    "eop_end": t_us,
                    "trans": trans,
                })
                waiting_eop = False
                active = False
                if state == "K" and prev_state == "J":
                    pass
        elif active:
            if state == "SE0":
                eop_start = t_us
                waiting_eop = True
            elif state in ("J", "K"):
                if prev_state != state:
                    trans.append(t_us)
        else:
            if state == "K" and prev_state == "J":
                active = True
                sop = t_us
                trans = [t_us]
                src = "host" if h_oe else ("device" if d_oe else "host")
                # Also note who drove first if both flags change with the edge.
                if d_oe and not h_oe:
                    src = "device"
            elif state == "SE0":
                if prev_state != "SE0":
                    se0_start = t_us
            elif state == "J" and prev_state == "SE0" and se0_start is not None:
                dur = t_us - se0_start
                if dur > 10.0 * 0.6667:  # reset-like SE0 (>= ~10 low bit times)
                    resets.append((se0_start, t_us))
                se0_start = None
        prev_state = state

    return raw, resets, full_speed


def decode_one(raw, full_speed):
    t_nom = FULL_BIT_US if full_speed else LOW_BIT_US
    tr = raw["trans"]
    sop = raw["sop"]
    eop_start = raw["eop_start"]
    eop_end = raw["eop_end"]
    pkt = Packet(src=raw["src"], sop=sop, eop_start=eop_start, eop_end=eop_end,
                 transitions=tr, bit_us=t_nom)
    if len(tr) < 4:
        pkt.valid = False
        pkt.errors.append("short packet (no SYNC)")
        return pkt
    # Estimate the bit period from the SYNC transitions, then refine using
    # every transition and the EOP boundary.  One SYNC span is quantised to
    # fclk cycles, which accumulates over long full-speed packets; the
    # iterative assignment below removes that drift (and tolerates jitter
    # and a device clock error).
    T = (tr[6] - tr[0]) / 6.0 if len(tr) >= 7 else t_nom
    if not (0.4 * t_nom < T < 2.0 * t_nom):
        T = t_nom
    intercept = tr[0]
    idxs = [0]
    nbits = 8
    for _ in range(5):
        idxs = [0]
        idx = 0
        for i in range(1, len(tr)):
            gap = max(1, int(round((tr[i] - tr[i - 1]) / T)))
            idx += gap
            idxs.append(idx)
        last_gap = max(1, int(round((eop_start - tr[-1]) / T)))
        nbits = idx + last_gap
        if nbits < 8 or nbits > 20000:
            break
        pts = list(zip(idxs, tr)) + [(nbits, eop_start)]
        n = len(pts)
        mx = sum(p[0] for p in pts) / n
        mt = sum(p[1] for p in pts) / n
        den = sum((p[0] - mx) ** 2 for p in pts)
        if den <= 0:
            break
        slope = sum((p[0] - mx) * (p[1] - mt) for p in pts) / den
        if not (0.4 * t_nom < slope < 2.0 * t_nom):
            break
        new_intercept = mt - slope * mx
        if abs(slope - T) < 1e-6:
            T, intercept = slope, new_intercept
            break
        T, intercept = slope, new_intercept
    pkt.bit_us = T
    if len(idxs) > 1:
        pkt.jitter_ns = max(
            abs(t - (intercept + T * j)) for j, t in zip(idxs, tr)
        ) * 1000.0
    # Rebuild the NRZI bit stream from the run lengths between transitions:
    # a transition marks a 0 bit, bits between transitions are 1s.
    if nbits < 8 or nbits > 20000:
        pkt.valid = False
        pkt.errors.append("implausible packet length")
        return pkt
    bits = [0]
    prev = 0
    for j in idxs[1:]:
        gap = j - prev
        if gap <= 0 or len(bits) + gap > 20000:
            bits = []
            break
        bits.extend([1] * (gap - 1))
        bits.append(0)
        prev = j
    if not bits:
        pkt.valid = False
        pkt.errors.append("packet bit decode failed")
        return pkt
    if len(bits) < nbits:
        bits.extend([1] * (nbits - len(bits)))
    else:
        bits = bits[:nbits]
    if len(bits) >= 8 and bits[:8] != [0, 0, 0, 0, 0, 0, 0, 1]:
        pkt.valid = False
        pkt.errors.append("SYNC error")
        return pkt
    pkt.bits = bits
    # Check SYNC = 00000001.
    if bits[:8] != [0, 0, 0, 0, 0, 0, 0, 1]:
        pkt.valid = False
        pkt.errors.append("SYNC error")
        return pkt
    # Remove bit stuffing after SYNC and pack bytes.
    out_bits = []
    ones = 0
    stuff_err = False
    for b in bits[8:]:
        if ones == 6:
            if b == 0:
                ones = 0
                continue
            stuff_err = True
            pkt.stuff_error = True
            pkt.valid = False
            ones = 0
            # Treat the bad bit as data so we can still inspect the packet.
        out_bits.append(b)
        ones = ones + 1 if b else 0
    nbytes = len(out_bits) // 8
    data = bytearray()
    for bi in range(nbytes):
        v = 0
        for k in range(8):
            v |= out_bits[bi * 8 + k] << k
        data.append(v)
    if stuff_err:
        pkt.errors.append("bit stuffing error")
    if len(out_bits) % 8:
        pkt.errors.append(f"bit alignment ({len(out_bits) % 8} leftover bits)")
        pkt.valid = False
    pkt.bytes = bytes(data)
    if not data:
        pkt.valid = False
        pkt.errors.append("no packet bytes")
        return pkt
    pid = data[0]
    pkt.pid = pid
    if ((pid >> 4) ^ 0x0F) != (pid & 0x0F):
        pkt.valid = False
        pkt.errors.append(f"bad PID {pid:#04x}")
        return pkt
    pkt.kind = PID_TYPES.get(pid, "other")
    if pkt.kind == "token":
        if len(data) != 3:
            pkt.valid = False
            pkt.errors.append(f"token length {len(data)} (want 3)")
        else:
            field = data[1] | (data[2] << 8)
            if crc5(field & 0x7FF, 11) != ((field >> 11) & 0x1F):
                pkt.valid = False
                pkt.errors.append("CRC5 error in token")
            if pid == SOF:
                pkt.kind = "sof"
                pkt.frame = field & 0x7FF
            else:
                pkt.addr = field & 0x7F
                pkt.ep = (field >> 7) & 0xF
    elif pkt.kind == "data":
        if len(data) < 3:
            pkt.valid = False
            pkt.errors.append(f"DATA length {len(data)} (want >= 3)")
        else:
            payload = data[1:-2]
            got = data[-2] | (data[-1] << 8)
            if crc16(payload) != got:
                pkt.valid = False
                pkt.errors.append("CRC16 error in DATA")
    elif pkt.kind == "handshake":
        if len(data) != 1:
            pkt.valid = False
            pkt.errors.append(f"handshake length {len(data)} (want 1)")
    else:
        # Unknown but PID-complement-valid (e.g. NYET); leave valid.
        pass
    return pkt


def check_trace(path: Path, sim_timing: bool, allow_device: bool, do_sigrok: bool):
    groups = list(parse_vcd(path))
    raw, resets, full_speed = decode_packets(groups)
    reset_times = list(resets)
    packets = [decode_one(r, full_speed) for r in raw]
    packets.sort(key=lambda p: p.sop)
    t_nom = FULL_BIT_US if full_speed else LOW_BIT_US
    errors: list[Err] = []

    def err(t_us, who, msg, device_fault=False):
        errors.append(Err(t_us, who, msg, device_fault))

    def add_packet_errors(p: Packet):
        for msg in p.errors:
            # A stuffed-bit fault is attributed to the sender of the packet.
            df = p.src == "device"
            err(p.sop, p.src, msg, df)

    # --- packet format checks ---
    for p in packets:
        add_packet_errors(p)

    # --- SOF timing and frame numbers ---
    sofs = [p for p in packets if p.kind == "sof" and p.src == "host"]
    for a, b in zip(sofs, sofs[1:]):
        if any(a.sop < r0 and r1 < b.sop for r0, r1 in reset_times):
            # A bus reset restarts the frame timer and frame number.
            continue
        dt_us = b.sop - a.sop
        if abs(dt_us - 1000.0) > 0.75:
            err(b.sop, "host", f"SOF interval {dt_us:.3f} us (want 1000 us)")
        expect = (a.frame + 1) & 0x7FF
        if b.frame != expect:
            err(b.sop, "host", f"SOF frame {b.frame} after {a.frame} (want {expect})")

    # --- transaction sequence, timeouts and response delays ---
    device_addr = 0
    pending = None  # {"kind": "expect_dev" | "expect_data", ...}
    last_dev_data: Packet | None = None
    device_clock: list[float] = []
    device_jitter = 0.0
    for p in packets:
        # Apply reset state.
        if resets:
            while resets and resets[0][1] <= p.sop:
                device_addr = 0
                pending = None
                resets.pop(0)

        if pending is not None:
            pk = pending["kind"]
            if pk == "expect_dev":
                if p.src == "device":
                    delay = (p.sop - pending["eop_end"]) / t_nom
                    if delay > 6.5:
                        err(p.sop, "device",
                            f"device response {delay:.2f} bit times after host EOP (max 6.5)",
                            True)
                    pending = None
                elif p.src == "host":
                    if p.kind == "sof" and p.pid == SOF:
                        # SOFs may preempt, but do not consume the wait.
                        pass
                    else:
                        gap = (p.sop - pending["eop_end"]) / t_nom
                        if gap < 18.0:
                            err(p.sop, "host",
                                f"host timeout {gap:.2f} bit times before {p.desc()} (min 18)")
                        if pending.get("addr") == device_addr:
                            err(p.sop, "device",
                                f"device no response to {pending['desc']}",
                                True)
                        pending = None
            elif pk == "expect_data":
                if p.src == "host" and p.kind == "data":
                    # DATA follows SETUP/OUT token, handler below will arm expect_dev.
                    pass
                elif p.src == "device":
                    # Unexpected device packet after token without data.
                    pending = None
                elif p.src == "host":
                    gap = (p.sop - pending["eop_end"]) / t_nom
                    if gap < 18.0:
                        err(p.sop, "host",
                            f"host timeout {gap:.2f} bit times before {p.desc()} (min 18)")
                    if pending.get("addr") == device_addr:
                        err(p.sop, "device", f"device no response to {pending['desc']}", True)
                    pending = None

        if p.src == "device":
            if p.kind == "data":
                last_dev_data = p
            else:
                last_dev_data = None
            if p.kind == "data":
                device_clock.append(p.bit_us)
                device_jitter = max(device_jitter, p.jitter_ns)
            continue

        # Host packets.
        if p.kind == "token" and p.pid in (OUT, SETUP):
            pending = {"kind": "expect_data", "eop_end": p.eop_end,
                       "addr": p.addr, "desc": p.desc()}
            last_dev_data = None
            continue
        if p.kind == "token" and p.pid == IN:
            pending = {"kind": "expect_dev", "eop_end": p.eop_end,
                       "addr": p.addr, "desc": p.desc()}
            last_dev_data = None
            continue
        if p.kind == "sof":
            continue
        if p.kind == "data":
            if pending is not None and pending["kind"] == "expect_data":
                tok_addr = pending["addr"]
                tok_desc = pending["desc"]
                # Track SET_ADDRESS (request 5, wValue in payload bytes 4,5 of setup).
                if tok_desc.startswith("SETUP "):
                    d = p.bytes
                    if len(d) >= 11:
                        req = d[2]
                        wval = d[3] | (d[4] << 8)
                        if req == 5:
                            device_addr = wval & 0x7F
                pending = {"kind": "expect_dev", "eop_end": p.eop_end,
                           "addr": tok_addr, "desc": f"{tok_desc} DATA"}
            last_dev_data = None
            continue
        if p.kind == "handshake":
            if p.pid == ACK and last_dev_data is not None:
                ack_bits = (p.sop - last_dev_data.eop_end) / t_nom
                if ack_bits > 7.5:
                    err(p.sop, "host",
                        f"host ACK {ack_bits:.2f} bit times after device EOP (max 7.5)")
                last_dev_data = None
            pending = None
            continue

    # Missing response at the end of the trace (if the host was waiting).
    if pending is not None and pending.get("kind") == "expect_dev":
        if pending.get("addr") == device_addr:
            err(pending["eop_end"], "device",
                f"device no response to {pending['desc']}", True)

    # --- device clock and jitter ---
    if len(device_clock) >= 4:
        device_clock.sort()
        med = device_clock[len(device_clock) // 2]
        pct = (med / t_nom - 1.0) * 100.0
        if abs(pct) > 1.5:
            err(packets[0].sop if packets else 0.0, "device",
                f"device clock error {pct:+.2f}% (limit 1.5%)", True)
    if device_jitter > 95.0:
        err(packets[0].sop if packets else 0.0, "device",
            f"device edge jitter {device_jitter:.0f} ns (limit 95 ns)", True)

    # --- report ---
    print(f"{path}: {len(packets)} packet(s), {'full' if full_speed else 'low'} speed"
          + (f", {len(resets)} reset(s)" if resets else ""))
    n_err = n_warn = 0
    for e in errors:
        if e.device_fault and allow_device:
            e.warning = True
        if e.warning:
            n_warn += 1
            print(f"  WARNING {e.t_us:10.3f} us {e.who:<6} {e.msg}")
        else:
            n_err += 1
            print(f"  ERROR   {e.t_us:10.3f} us {e.who:<6} {e.msg}")
    print(f"{n_err} error(s), {n_warn} warning(s)")

    if do_sigrok:
        sigrok_check(path, packets, full_speed)

    return 1 if n_err else 0


def sigrok_check(path: Path, packets: list[Packet], full_speed: bool):
    exe = shutil.which("sigrok-cli")
    if not exe:
        print("sigrok-cli not found")
        return
    signalling = "full-speed" if full_speed else "low-speed"
    # sigrok 0.7.2/libsigrokdecode 0.5.3: usb_packet stacks on usb_signalling
    # and emits the packet row; the VCD headers name the channels dp/dm.
    attempts = [
        ["-P", f"usb_signalling:dp=dp:dm=dm,usb_packet:signalling={signalling}",
         "-A", "usb_packet=packet"],
        ["-P", f"usb_signalling:dp=usb.dp:dm=usb.dm,usb_packet:signalling={signalling}",
         "-A", "usb_packet=packet"],
    ]
    out = ""
    ok = False
    for a in attempts:
        cp = subprocess.run([exe, "-i", str(path), *a], capture_output=True, text=True)
        if cp.returncode == 0 and "usb_packet-" in cp.stdout:
            out = cp.stdout + cp.stderr
            ok = True
            break
    if not ok:
        print("sigrok DISAGREES (sigrok-cli failed)")
        return
    ours = [PID_NAMES.get(p.pid, "?") for p in packets]
    names = sorted((n for n in PID_NAMES.values() if n and n != "?"), key=len, reverse=True)
    sg = []
    for line in out.splitlines():
        m = re.match(r"^usb_packet-\d+:\s+(.+?)\s*$", line)
        if not m:
            continue
        text = m.group(1)
        for name in names:
            if text == name or text.startswith(name + " "):
                sg.append(name)
                break
    if sg == ours:
        print(f"sigrok agrees: {len(ours)} packets")
    elif sg == ours[1:] and ours and ours[0] == "SOF":
        # sigrok's usb_packet decoder resets its state on the bus reset that
        # follows the initial pre-reset SOF emitted by the test client.
        print(f"sigrok agrees: {len(sg)} packets (ignoring pre-reset SOF)")
    else:
        print(f"sigrok DISAGREES (sigrok {len(sg)} vs trace {len(ours)} packets)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("vcd", type=Path)
    ap.add_argument("--sim-timing", action="store_true",
                    help="allow shortened reset/setup delays used in simulations")
    ap.add_argument("--sigrok", action="store_true",
                    help="cross-check packets against sigrok-cli's usb_signalling decoder")
    ap.add_argument("--allow-device-faults", action="store_true",
                    help="downgrade errors caused by the device to warnings")
    args = ap.parse_args()
    if not args.vcd.exists():
        print(f"{args.vcd}: no such file", file=sys.stderr)
        return 2
    return check_trace(args.vcd, args.sim_timing, args.allow_device_faults, args.sigrok)


if __name__ == "__main__":
    sys.exit(main())
