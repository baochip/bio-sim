#!/usr/bin/env python3
"""Sweep the BIO USB receiver against the device model's timing faults.

For each speed, each device timing parameter ("usb set" in bio-sim's
sim/usb_model.h) goes through its in-spec range and then beyond, one sim run
per parameter; bio-sim's clients/usb_bio_host.py --test rx --sweep runs the
workload at every point and checks each packet the BIO decoded. Then the
in-spec corners (everything at its limit at once), and the lowest system
clock at which the receiver still keeps up.

The result is a markdown report (default results/rx_sweep.md): a table per
parameter, the failure point found beyond the spec in each direction, the
decoder's worst-case timing (bit times from the SE0 to the CRC16 verdict, and
from a packet's first transition to the decoder reading it), and the BIO's
latest ACK after the device's EOP (7.5 bit times at most).

Like usb-scripts/regress.py it runs in WSL (started on Windows, it runs itself
again there), with bio-sim's build/bio_sim and the three BIO programs built.

    python3 usb-scripts/sweep_rx.py                        # everything (about an hour and a half)
    python3 usb-scripts/sweep_rx.py --speed full --only jitter_ns
    python3 usb-scripts/sweep_rx.py --quick                # a few points per parameter
    python3 usb-scripts/sweep_rx.py --port 5556            # alongside usb-scripts/regress.py
"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from regress import PORT, reexec_in_wsl

BINS = ("sw/usb_host/usb_host.bin", "sw/usb_edge/usb_edge.bin", "sw/usb_rx/usb_rx.bin")


@dataclass(frozen=True)
class Param:
    """A device timing parameter: its default, the in-spec values, and the
    values beyond the spec that look for the failure point."""

    name: str
    unit: str
    default: float
    inspec: tuple[float, ...]
    beyond: tuple[float, ...]
    why: str  # where the in-spec limit comes from


@dataclass(frozen=True)
class Speed:
    name: str  # full or low
    config: str  # configs/<config>.jsonc in bio-sim
    params: tuple[Param, ...]
    corner: dict[str, float]  # the in-spec limits held together for the corner runs
    corner_why: str  # how the corner's values follow from the spec
    fclks: tuple[int, ...]  # MHz, for the lowest system clock


# Response delays (bit times after the EOP): the device may answer from 2 to
# 6.5 bits at either speed.
RESP = Param("resp_delay_bits", "bits", 3, (2, 2.25, 2.5, 3, 3.5, 4, 4.75, 5.5, 6, 6.5), (1.75, 1.5, 1, 0.5, 7.5, 10, 15),
             "device turnaround 2..6.5 bit times (USB 2.0 7.1.18.1)")

SPEEDS = {
    "full": Speed(
        "full",
        "usb_rx_fs",
        (
            Param("clock_ppm", "ppm", 0, (-2500, -1250, 0, 1250, 2500),
                  (-5000, 5000, -10000, 10000, -20000, 20000, -40000, 40000, -60000, 60000, -80000, 80000),
                  "full speed data rate 12 Mb/s +-0.25%"),
            Param("jitter_ns", "ns", 0, (0, 2, 4, 6, 9), (12, 15, 18, 21, 25, 30),
                  "receiver jitter tolerance 18.5 ns to the next transition (TJR1); the model moves each edge "
                  "by up to +-j, so a gap by up to 2j. Paired transitions (TJR2, 9 ns) would allow only "
                  "4.5; the sweep holds the receiver to TJR1"),
            Param("skew_ns", "ns", 0, (0, 5, 10, 14), (20, 25, 30, 35, 40, 50),
                  "SE0 during a differential transition up to 14 ns (TFST)"),
            Param("eop_bits", "bits", 2, (1, 1.5, 2, 2.1), (0.9, 0.75, 0.6, 0.5, 0.4, 3, 4),
                  "EOP sent 160..175 ns (2..2.1 bits); a receiver must take 82 ns (1 bit)"),
            RESP,
        ),
        {"clock_ppm": 2500, "jitter_ns": 9, "skew_ns": 14},
        "The jitter is TJR1 (18.5 ns to the next transition), which already holds the 1.5 ns a 0.25% clock "
        "makes over seven bits (USB 2.0 7.1.15.1), so the clock error counts twice here; and the skew is TFST "
        "(14 ns), more than the crossover voltage range allows (VCRS 1.3 to 2.0 V over a 20 ns fall, about "
        "5 ns). Both make this corner a little harder than the spec.",
        (700, 600, 500, 450, 400, 350),
    ),
    "low": Speed(
        "low",
        "usb_rx_ls",
        (
            Param("clock_ppm", "ppm", 0, (-15000, -7500, 0, 7500, 15000),
                  (-25000, 25000, -40000, 40000, -60000, 60000, -80000, 80000, -100000, 100000),
                  "low speed data rate 1.5 Mb/s +-1.5%"),
            Param("jitter_ns", "ns", 0, (0, 25, 50, 75), (100, 125, 150, 175, 200, 250),
                  "receiver jitter tolerance 152 ns to the next transition (TUJR1), here with an exact clock; "
                  "the model moves each edge by up to +-j, so a gap by up to 2j"),
            Param("skew_ns", "ns", 0, (0, 40, 80), (100, 150, 210, 250, 300, 333, 400),
                  "the D+ falls lag the D- falls by up to 80 ns: a larger delay between the wires puts the "
                  "crossover outside VCRS (1.3 to 2.0 V) on the slowest fall (300 ns). TLST (210 ns, both "
                  "wires below VIH during a transition) comes from slow edges and a low crossover, which move "
                  "no fall; the points past 80 include it"),
            Param("eop_bits", "bits", 2, (1, 1.5, 2, 2.25), (0.9, 0.75, 0.6, 0.5, 0.4, 3, 4),
                  "EOP sent 1.25..1.5 us (1.9..2.25 bits); a receiver must take 670 ns (1 bit)"),
            RESP,
        ),
        {"clock_ppm": 15000, "jitter_ns": 41, "skew_ns": 80},
        "The jitter totals include the clock error (USB 2.0 7.1.15.1): TUJR1, 152 ns to the next transition, "
        "holds the 70 ns a 1.5% clock makes over seven bits, which leaves 82 ns for the edges, 41 each. The skew "
        "is the most the crossover voltage range allows (see skew_ns). An earlier corner of 75 ns jitter on top "
        "of the clock error, with TLST's 210 ns as the skew, failed: its worst gap is 0.65 bit off, and the "
        "decoder rounds at the half bit.",
        (700, 500, 300, 200, 150, 100),
    ),
}

SWEEP_LINE = re.compile(r"^SWEEP (\w+)=(\S+) (.*)$")
MAX_HANDSHAKE_BITS = 7.5  # a host's ACK after the device's EOP (USB 2.0 7.1.18.1)
FIELD = re.compile(r'(\w+)=("[^"]*"|\S+)')
SET_LINE = re.compile(r"\bdev  set (\w+)=(\S+)")  # the device model logging "usb set"


@dataclass
class Point:
    param: str
    value: float
    fields: dict[str, str]
    model_errors: int = 0  # what the device model logged as errors while the point was set
    model_error: str = ""  # the first of them

    @property
    def bio_ok(self) -> bool:
        return self.fields.get("bio") == "PASS"

    @property
    def ref_ok(self) -> bool:
        return self.fields.get("ref") == "ok"

    def num(self, key: str) -> float:
        return float(self.fields.get(key, "nan"))

    def handshake(self) -> float:
        """The BIO's latest ACK, in bit times after the end of the device's
        EOP. The client counts from the end of a 2-bit EOP; with a shorter
        one the ACK is that much later."""
        text = self.fields.get("host_hs", "-")
        if ".." not in text:
            return float("nan")
        late = float(text.split("..")[1])
        return late + (2 - self.value if self.param == "eop_bits" else 0)

    @property
    def ack_ok(self) -> bool:
        return not self.handshake() > MAX_HANDSHAKE_BITS

    @property
    def ok(self) -> bool:
        return self.bio_ok and self.ref_ok and self.ack_ok and not self.model_errors

    def verdict(self) -> str:
        if not self.ack_ok:
            return "FAIL (ACK late)"
        if self.bio_ok and self.ref_ok and not self.model_errors:
            return "pass"
        if self.bio_ok and self.ref_ok:
            return "pass (device model errors)"
        if self.bio_ok:
            return "pass (reference host or device failed)"
        return "FAIL"

    def detail(self) -> str:
        f = self.fields
        text = (f.get("first_mismatch") or f.get("note") or "").strip('"')
        if self.model_errors:
            model = f"device model: {self.model_errors} errors, first: {self.model_error}"
            text = f"{text}; {model}" if text else model
        return text[:120]


@dataclass
class Run:
    """One sim run: its points, and whether the client got through."""

    title: str
    argv: list[str]
    points: list[Point] = field(default_factory=list)
    status: int | None = None
    seconds: float = 0.0
    log: Path | None = None
    setup_errors: int = 0  # device model errors before the first point


def strip_jsonc(text: str) -> str:
    """Drop // comments (outside strings) so json can read a .jsonc file."""
    out, in_str, i = [], False, 0
    while i < len(text):
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\":
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.append(c)
        elif text.startswith("//", i):
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        else:
            out.append(c)
        i += 1
    return "".join(out)


def make_config(sim_root: Path, base: str, fclk: int, port: str) -> str:
    """A copy of the config at this system clock and port, without the bus
    trace (it would grow large over a sweep); returns its path relative to
    bio-sim."""
    cfg = json.loads(strip_jsonc((sim_root / "configs" / f"{base}.jsonc").read_text()))
    cfg["fclk_mhz"] = fclk
    cfg.get("usb_device", {}).pop("trace", None)
    for cmd in cfg.get("commands", []):
        if cmd.get("cmd") == "serve":
            cmd["port"] = int(port)
    rel = f"build/sweep_{base}_{fclk}_{port}.jsonc"
    (sim_root / rel).write_text(json.dumps(cfg, indent=2) + "\n")
    return rel


def run_sim(run: Run, sim_root: Path, config: str, logs: Path, timeout: float, port: str) -> None:
    py = sys.executable
    sim_log = logs / f"{run.log.stem}-sim.log"
    t0 = time.monotonic()
    # The sim's stderr (its progress bar and warnings) gets a file of its own:
    # stdout to a file is written in blocks, and the progress bar written
    # between two blocks would split a line of the device model's log.
    with sim_log.open("w") as out, sim_log.with_suffix(".err").open("w") as err:
        proc = subprocess.Popen([str(sim_root / "build" / "bio_sim"), config], cwd=sim_root, stdout=out,
                                stderr=err)
        try:
            with run.log.open("w") as clog:
                try:
                    run.status = subprocess.run([py, "clients/usb_bio_host.py", "--port", port, *run.argv],
                                                cwd=sim_root, stdout=clog, stderr=subprocess.STDOUT,
                                                timeout=timeout).returncode
                except subprocess.TimeoutExpired:
                    run.status = None
        finally:
            try:
                proc.wait(timeout=120)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    run.seconds = time.monotonic() - t0
    for line in run.log.read_text(errors="replace").splitlines():
        m = SWEEP_LINE.match(line)
        if m:
            run.points.append(Point(m[1], float(m[2]), dict(FIELD.findall(m[3]))))
    run.setup_errors = count_model_errors(sim_log, run.points)


def count_model_errors(sim_log: Path, points: list[Point]) -> int:
    """Give each point the errors the device model logged while it was set:
    from the "set" that gives the swept parameter the point's value to the
    next "set", which puts the parameters back. Returns the errors logged
    before the first point."""
    pending = list(points)
    current: Point | None = None
    started = False
    setup = 0
    for line in sim_log.read_text(errors="replace").splitlines():
        m = SET_LINE.search(line)
        if m:
            current = None
            if pending and m[1] == pending[0].param and float(m[2]) == pending[0].value:
                current = pending.pop(0)
                started = True
            continue
        if "ERROR" not in line:
            continue
        if current is not None:
            current.model_errors += 1
            if not current.model_error:
                current.model_error = line.split("ERROR", 1)[1].strip()
        elif not started:
            setup += 1
    return setup


def fmt(v: float) -> str:
    return f"{v:g}"


def failure_points(param: Param, points: list[Point]) -> list[str]:
    """In each direction from the default: the last value that passed and the
    first that failed, beyond the spec."""
    out = []
    for sign, label in ((-1, "below"), (1, "above")):
        side = sorted((p for p in points if (p.value - param.default) * sign > 0), key=lambda p: abs(p.value - param.default))
        if not side:
            continue
        last_ok, first_bad, ref_first = None, None, None
        for p in side:
            if not (p.bio_ok and p.ack_ok):
                first_bad = p
                break
            if not p.ref_ok and ref_first is None:
                ref_first = p
            last_ok = p
        text = f"{label} {fmt(param.default)} {param.unit}: "
        if first_bad is None:
            text += f"no BIO failure up to {fmt(side[-1].value)}"
        else:
            text += (f"BIO fails at {fmt(first_bad.value)}" + (" (ACK late)" if first_bad.bio_ok else "")
                     + (f", passes at {fmt(last_ok.value)}" if last_ok else ""))
        if ref_first is not None:
            text += f" (the reference host or device failed first, at {fmt(ref_first.value)})"
        out.append(text)
    return out


def table(points: list[Point], inspec: set[float] | None, unit: str) -> list[str]:
    """One row per point. Without inspec (the corners) every point is in spec
    and the first column names the parameter too."""
    rows = [f"| {'value' if inspec is not None else 'point'} | in spec | result | packets checked "
            "| verdict (bits after SE0) | first transition to decoder (bits) | device turnaround (bits) "
            "| BIO's ACK, latest (bits after EOP) | note |",
            "|---|---|---|---|---|---|---|---|---|"]
    for p in points:
        f = p.fields
        label = f"{fmt(p.value)} {unit}" if inspec is not None else f"{p.param}={fmt(p.value)}"
        spec = "yes" if inspec is None or p.value in inspec else "no"
        hs = p.handshake()
        rows.append(f"| {label} | {spec} | {p.verdict()} | {f.get('verified', '?')} | {f.get('done', '?')} "
                    f"| {f.get('sop_lag', '?')} | {f.get('turnaround', '?')} | {'-' if math.isnan(hs) else f'{hs:.2f}'} "
                    f"| {p.detail()} |")
    return rows


def main() -> int:
    if sys.platform == "win32":
        return reexec_in_wsl(Path(__file__))

    default_root = Path(__file__).resolve().parent.parent
    bench = default_root
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sim-root", type=Path, default=default_root, help=f"bio-sim checkout (default {default_root})")
    ap.add_argument("--speed", choices=("full", "low", "both"), default="both")
    ap.add_argument("--only", action="append", default=[],
                    help="run only these parts: a parameter name, 'corner' or 'fclk' (repeatable)")
    ap.add_argument("--quick", action="store_true", help="the in-spec limits and two points beyond, per parameter")
    ap.add_argument("--timeout", type=float, default=3600.0, help="seconds per sim run")
    ap.add_argument("--port", default=PORT, help=f"port for the sims (default {PORT}, the regression's)")
    ap.add_argument("--out", type=Path, default=bench / "results" / "rx_sweep.md")
    ap.add_argument("--log-dir", type=Path, default=Path(tempfile.gettempdir()) / "bio-usb-sweep")
    args = ap.parse_args()

    root = args.sim_root.resolve()
    missing = [b for b in ("build/bio_sim", *BINS) if not (root / b).exists()]
    if missing:
        print(f"missing in {root}: {', '.join(missing)} (make build; and in sw/, the zig build of each module)",
              file=sys.stderr)
        return 2
    args.log_dir.mkdir(parents=True, exist_ok=True)

    def wanted(part: str) -> bool:
        return not args.only or part in args.only

    intro = ["# BIO USB receiver sweeps", "",
             f"Generated by usb-scripts/sweep_rx.py on {time.strftime('%Y-%m-%d %H:%M')}, bio-sim at {root}.", ""]
    report = ["Each point runs the workload of `clients/usb_bio_host.py --test rx --sweep`: the reference host's "
              "transfers (mass storage sectors of all zeros, all ones, 0x7E, 0x55 and random in 64-byte packets "
              "at full speed; keyboard reports of the same patterns at low speed), then the BIO's own transactions "
              "with the device, echo off and on, in which the BIO ACKs the device's DATA itself. Every packet "
              "core 3 reports is checked byte for byte. "
              "\"pass (reference host or device failed)\" means the BIO decoded everything that went over the "
              "bus, but the model's reference host or device could not, so the workload stopped early.", "",
              "The decoder's timing columns are the worst cases over the point, in bit times: from the start "
              "of an SE0 to the CRC16 verdict (a host must start its ACK by 9.5), and from a packet's first "
              "transition to the decoder reading it (eight records fit in FIFO2). The last is the BIO's latest "
              "ACK after the end of the device's EOP, from core 3's own time stamps with echo on and the "
              "device's packet counted in the device's bit times; it must be "
              "7.5 at most, and a point with a later one fails (\"ACK late\").", "",
              "The device model's own checks (bus contention, malformed packets, the host's ACK after 7.5 bit "
              "times, and the rest) count against the point that was set when they logged an error: an in-spec "
              "point with any fails, and a point beyond the spec shows \"pass (device model errors)\" if the BIO "
              "decoded everything.", ""]
    failed_inspec: list[str] = []

    def sim(run: Run, cfg: str) -> None:
        run_sim(run, root, cfg, args.log_dir, args.timeout, args.port)
        if run.setup_errors:
            failed_inspec.append(f"{run.title}: the device model logged {run.setup_errors} errors before the "
                                 "first point")
    speeds = [SPEEDS[s] for s in (("full", "low") if args.speed == "both" else (args.speed,))]
    n = 0
    for sp in speeds:
        report += [f"## {sp.name.capitalize()} speed", ""]
        config = make_config(root, sp.config, 700, args.port)
        for param in sp.params:
            if not wanted(param.name):
                continue
            beyond = param.beyond
            inspec = param.inspec
            if args.quick:
                inspec = (min(inspec), max(inspec)) if min(inspec) != max(inspec) else inspec
                beyond = beyond[:2]
            n += 1
            run = Run(f"{sp.name} {param.name}",
                      ["--speed", sp.name, "--test", "rx", "--sweep",
                       f"{param.name}=" + ",".join(fmt(v) for v in (*inspec, *beyond))],
                      log=args.log_dir / f"{sp.name}-{param.name}.log")
            print(f"[{sp.name}] {param.name}: {len(inspec) + len(beyond)} points ...", flush=True)
            sim(run, config)
            print(f"    {len(run.points)} points in {run.seconds:.0f}s, client exit {run.status}", flush=True)
            spec = set(inspec)
            for p in run.points:
                if p.value in spec and not p.ok:
                    failed_inspec.append(f"{sp.name} {param.name}={fmt(p.value)}: {p.verdict()} {p.detail()}")
            report += [f"### {param.name}", "", f"In spec: {param.why}.", ""]
            report += table(run.points, spec, param.unit) + [""]
            report += [f"- {t}" for t in failure_points(param, [p for p in run.points if p.value not in spec])]
            if len(run.points) < len(inspec) + len(beyond):
                report.append(f"- the client stopped after {len(run.points)} points (exit {run.status}); "
                              f"see {run.log}")
            report.append("")

        if wanted("corner"):
            report += ["### In-spec corners", "",
                       "Clock error, jitter and skew all at their in-spec limits at once, with the response delay "
                       "and the EOP width at theirs.", "", sp.corner_why, ""]
            for sign in (1, -1):
                held = [f"{k}={fmt(v * sign) if k == 'clock_ppm' else fmt(v)}" for k, v in sp.corner.items()]
                run = Run(f"{sp.name} corner {sign:+d}",
                          ["--speed", sp.name, "--test", "rx", *[a for h in held for a in ("--set", h)],
                           "--sweep", "resp_delay_bits=2,6.5", "--sweep", "eop_bits=1"],
                          log=args.log_dir / f"{sp.name}-corner{'+' if sign > 0 else '-'}.log")
                print(f"[{sp.name}] corner {' '.join(held)} ...", flush=True)
                sim(run, config)
                print(f"    {len(run.points)} points in {run.seconds:.0f}s, client exit {run.status}", flush=True)
                report += [f"Held: {', '.join(held)}", ""]
                for p in run.points:
                    if not p.ok:
                        failed_inspec.append(f"{sp.name} corner {' '.join(held)} {p.param}={fmt(p.value)}: "
                                             f"{p.verdict()} {p.detail()}")
                report += table(run.points, None, "") + [""]
                if len(run.points) < 3:
                    failed_inspec.append(f"{sp.name} corner {' '.join(held)}: the client stopped (exit {run.status})")

        if wanted("fclk"):
            report += ["### System clock", "",
                       "The nominal point and the in-spec corner, at lower system clocks: the lowest clock at which "
                       "the receiver still decodes everything, and its timing there.", "",
                       "| fclk MHz | nominal | corner, delay 2 | corner, delay 6.5 | worst verdict (bits) "
                       "| worst first transition to decoder (bits) | BIO's ACK, latest (bits after EOP) |",
                       "|---|---|---|---|---|---|---|"]
            lowest = None
            for fclk in sp.fclks:
                cfg = make_config(root, sp.config, fclk, args.port)
                held = [f"{k}={fmt(v)}" for k, v in sp.corner.items()]
                run = Run(f"{sp.name} fclk {fclk}",
                          ["--speed", sp.name, "--test", "rx", "--fclk-mhz", str(fclk), "--sweep", "clock_ppm=0"],
                          log=args.log_dir / f"{sp.name}-fclk{fclk}.log")
                corner = Run(f"{sp.name} fclk {fclk} corner",
                             ["--speed", sp.name, "--test", "rx", "--fclk-mhz", str(fclk),
                              *[a for h in held for a in ("--set", h)], "--sweep", "resp_delay_bits=2,6.5"],
                             log=args.log_dir / f"{sp.name}-fclk{fclk}-corner.log")
                print(f"[{sp.name}] fclk {fclk} MHz ...", flush=True)
                sim(run, cfg)
                sim(corner, cfg)
                pts = run.points + corner.points
                cells = [p.verdict() for p in pts] + ["no result"] * (3 - len(pts))
                ok = len(pts) == 3 and all(p.bio_ok and p.ack_ok and not p.model_errors for p in pts)
                done = max((p.num("done") for p in pts), default=float("nan"))
                lag = max((p.num("sop_lag") for p in pts), default=float("nan"))
                hs = max((p.handshake() for p in pts if not math.isnan(p.handshake())), default=float("nan"))
                report.append(f"| {fclk} | {' | '.join(cells[:3])} | {done:.2f} | {lag:.2f} | {hs:.2f} |")
                print(f"    {'ok' if ok else 'FAIL'}: verdict {done:.2f} bits, first transition {lag:.2f} bits, "
                      f"ACK {hs:.2f} bits after EOP", flush=True)
                if ok:
                    lowest = fclk
                else:
                    break
            report += ["", f"Lowest system clock that passed: {lowest} MHz." if lowest else "No clock passed.", ""]

    intro.append("In-spec result: " + ("every in-spec point passed." if not failed_inspec else
                                       "FAILURES:\n\n" + "\n".join(f"- {f}" for f in failed_inspec)))
    intro.append("")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(intro + report) + "\n")
    print(f"\n{n} parameter runs; report in {args.out}")
    if failed_inspec:
        print("in-spec failures:\n  " + "\n  ".join(failed_inspec))
        return 1
    print("every in-spec point passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
