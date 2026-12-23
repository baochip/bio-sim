#!/usr/bin/env python3
"""Run the Rust host stack (xous-core's services/usb-bao1x-host) against bio-sim.

Each case starts bio-sim with one of bio-sim's xact configs (the BIO
programs on cores 0, 1 and 3, and the device model), and runs the crate's
bio-sim-host runner against it (on Linux, or on Windows with bio-sim in
WSL). The runner enumerates the device
through cotton-usb-host and runs its driver: the keyboard must type the text
the model is given, and block 0 of the mass storage device must match the
model's. The fault cases have the model break about one answer in five
(bad CRC, no answer, bit stuffing error, 6 bit times late); the result must
still be right. In kbd_from_full the host starts at full speed and must
change to the keyboard's low speed. The runner sets core 0's clock through
the driven socket's `clock` request, which needs a bio-sim built after it
was added.

The check_ cases run the bus check instead (the service's first step at
boot). With a healthy fixture every step must pass. The others break one
thing, in the device model, in the host's idea of the fixture, or in the
BIO's setup (a command of bio-sim's config changed, or one added), and the
step that finds it must fail with a hint that names it.

The pins_ cases put D+, D-, DIR on other BIO pins than the Dabao's,
in the device model, the input inversion and the runner (--pins) alike, and
must give the same results; pins_apart gives
the runner data pins that are not neighbours, which core 0 must refuse.
Device VBUS power is out-of-band (model command / IOX GPIO).

Run it on Linux, or on Windows with bio-sim in WSL; bio-sim must have been
built (build/bio_sim) with the BIO programs (sw/usb_host, sw/usb_edge,
sw/usb_rx), and xous-core must be available. Set XOUS_CORE if it is not the
sibling directory ../xous-core.

    python3 usb-scripts/rust_host.py                    # build the runner, run every case
    python3 usb-scripts/rust_host.py --only faults      # cases whose name contains "faults"
    python3 usb-scripts/rust_host.py --no-build -v      # show the runner's output

A case takes one to two minutes: one millisecond of bus time is a few seconds
of simulation, and every FIFO access is a round trip over the socket.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

# Out of the way of usb-scripts/regress.py and usb-scripts/sweep_rx.py (5555).
DEFAULT_PORT = 5556

# About one answer in five broken, one way or another.
FAULTS = [
    {"kind": "crc", "prob": 0.05},
    {"kind": "noresp", "prob": 0.05},
    {"kind": "stuff", "prob": 0.05},
    {"kind": "late", "prob": 0.05, "bits": 6},
]


@dataclass(frozen=True)
class Case:
    name: str
    what: str
    config: str  # bio-sim config this one is made from
    speed: str
    seed: int | None = None  # with faults
    args: tuple[str, ...] = ()  # more runner options
    device: tuple[tuple[str, object], ...] = ()  # device model settings to change
    # Config commands to change: the keys a command must match, and what to
    # set in it.
    commands: tuple[tuple[dict, dict], ...] = ()
    # Config commands to add: the keys of the command to put it after, and
    # the new command.
    inserts: tuple[tuple[dict, dict], ...] = ()
    # D+, D- and DIR on other BIO pins than the Dabao's: the device,
    # the input inversion and the host all move.
    # Device VBUS power is out-of-band (model command / IOX GPIO).
    pins: tuple[int, int, int] | None = None
    # With --check and a fault: the step that must fail, and words its hint
    # must contain.
    fails: tuple[int, str] | None = None

    @property
    def check(self) -> bool:
        return "--check" in self.args


LS = "configs/usb_xact_ls.jsonc"
FS = "configs/usb_xact_fs.jsonc"

CASES = [
    Case("kbd_ls", "low speed boot keyboard types a line", LS, "low"),
    Case("msc_fs", "full speed mass storage: capacity, block 0", FS, "full"),
    Case("kbd_ls_faults", "the keyboard, one answer in five broken", LS, "low", 5),
    Case("msc_fs_faults", "the mass storage, one answer in five broken", FS, "full", 3),
    Case("kbd_from_full", "the keyboard, the host starting at full speed", LS, "full"),
    Case("check_fs", "bus check, full speed device", FS, "full", args=("--check",)),
    Case("check_ls", "bus check, low speed device, starting at full", LS, "full", args=("--check",)),
    Case("check_no_device", "bus check, nothing plugged in", FS, "full", args=("--check", "--model", "detach"),
         fails=(3, "no device attached")),
    Case("check_invert", "bus check, inputs taken as not inverted", FS, "full",
         args=("--check", "--no-invert"), fails=(2, "inputs_inverted")),
    Case("check_dir", "bus check, DIR taken the wrong way round", FS, "full",
         args=("--check", "--dir-high"), fails=(2, "dir_drive_high")),
    Case("check_skew", "bus check, the device's D+ 50 ns behind its D-", FS, "full",
         args=("--check", "--model", "set skew_ns 50"), fails=(5, "D+ and D-")),
    Case("check_swapped", "bus check, D+ and D- swapped", FS, "full", args=("--check",),
         device=(("pins", {"dp": 17, "dm": 18, "dir": 23}),), fails=(5, "swapped")),
    # The first run on the chip looked like this: core 3 decodes the answer,
    # but its report waits for room on FIFO3 that is never signalled.
    Case("check_fifo3", "bus check, FIFO3's room event never set", FS, "full", args=("--check",),
         commands=(({"cmd": "fifo_event", "fifo": 3}, {"level": 0, "less_than": True}),), fails=(1, "FIFO3")),
    # Other pin maps than the Dabao's (D+ 18, D- 17, DIR 23, PWR 19). The
    # programs take the pins from PINS at run time; these try the ends of
    # the range, bit 31, D+ below D- (at low speed J is on the other wire),
    # and the data pins across BIO15 and BIO16.
    Case("pins_low", "mass storage, D+ 1, D- 0, DIR 2", FS, "full", pins=(1, 0, 2)),
    Case("pins_high", "mass storage, D+ 31, D- 30, DIR 0", FS, "full", pins=(31, 30, 0)),
    Case("pins_dp_below", "mass storage, D+ 17 below D- 18", FS, "full", pins=(17, 18, 23)),
    Case("pins_dp_below_ls", "the keyboard, D+ 17 below D- 18", LS, "low", pins=(17, 18, 23)),
    Case("pins_edge", "mass storage, D+ 16, D- 15, DIR 31", FS, "full", pins=(16, 15, 31)),
    # A map core 0 must refuse: the data pins are not neighbours. Only the
    # runner's pins change; the config keeps the Dabao's.
    Case("pins_apart", "bus check, D+ 18 and D- 16 not neighbours", FS, "full",
         args=("--check", "--pins", "18,16,23"), fails=(1, "pin map")),
]


def wsl_path(path: Path) -> str:
    out = subprocess.run(["wsl", "-e", "wslpath", "-a", path.resolve().as_posix()],
                         capture_output=True, text=True, check=True)
    return out.stdout.strip()


def make_config(case: Case, sim_root: Path, port: int, out: Path) -> None:
    """The case's config: bio-sim's, on our port, without the VCD trace
    (it slows the simulation down), with the faults if any, and with the
    case's changes to the device and the commands, and its commands added."""
    text = (sim_root / case.config).read_text()
    # jsonc: whole-line comments only in these files
    cfg = json.loads("\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//")))
    dev = cfg["usb_device"]
    dev.pop("trace", None)
    dev.update(case.device)
    if case.seed is not None:
        dev["seed"] = case.seed
        dev["faults"] = FAULTS
    for match, update in case.commands:
        hits = [c for c in cfg["commands"] if all(c.get(k) == v for k, v in match.items())]
        if not hits:
            raise SystemExit(f"{case.config}: no command matches {match}")
        for c in hits:
            c.update(update)
    for match, new in case.inserts:
        cmds = cfg["commands"]
        hits = [i for i, c in enumerate(cmds) if all(c.get(k) == v for k, v in match.items())]
        if len(hits) != 1:
            raise SystemExit(f"{case.config}: {len(hits)} commands match {match}, not one")
        cmds.insert(hits[0] + 1, dict(new))
    if case.pins is not None:
        dp, dm, dir_ = case.pins
        dev["pins"] = {"dp": dp, "dm": dm, "dir": dir_, "pwr": -1}
        ios = [c for c in cfg["commands"] if c.get("cmd") == "io_config"]
        if len(ios) != 1:
            raise SystemExit(f"{case.config}: expected one io_config command")
        ios[0]["i_inv"] = hex(1 << dp | 1 << dm)
    serves =[c for c in cfg["commands"] if c.get("cmd") == "serve"]
    if len(serves) != 1:
        raise SystemExit(f"{case.config}: expected one serve command")
    serves[0]["port"] = port
    out.write_text(json.dumps(cfg, indent=2) + "\n")


@dataclass
class Result:
    ok: bool
    note: str
    seconds: float


def run_case(case: Case, args: argparse.Namespace, runner: Path) -> Result:
    cfg = args.log_dir / f"{case.name}.json"
    sim_log = args.log_dir / f"{case.name}.sim.log"
    host_log = args.log_dir / f"{case.name}.host.log"
    make_config(case, args.sim_root, args.port, cfg)
    start = time.monotonic()
    with sim_log.open("w") as slog:
        if sys.platform == "win32":
            sim_cmd = ["wsl", "-e", "bash", "-lc",
                       f"cd '{wsl_path(args.sim_root)}' && exec timeout {args.timeout} build/bio_sim '{wsl_path(cfg)}'"]
        else:
            sim_cmd = [str(args.sim_root / "build" / "bio_sim"), str(cfg)]
        sim = subprocess.Popen(sim_cmd, cwd=None if sys.platform == "win32" else args.sim_root,
                               stdout=slog, stderr=subprocess.STDOUT)
        cmd = [str(runner), "--addr", f"127.0.0.1:{args.port}", "--speed", case.speed, *case.args]
        if case.pins is not None:
            cmd += ["--pins", ",".join(map(str, case.pins))]
        if case.seed is not None:
            cmd += ["--faults", "--debug"]
        try:
            host = subprocess.run(cmd, capture_output=True, text=True, timeout=args.timeout)
            host_out, host_rc = host.stdout + host.stderr, host.returncode
        except subprocess.TimeoutExpired as e:
            host_out, host_rc = f"{e.stdout or ''}\n(timed out)", -1
        host_log.write_text(host_out)
        try:
            sim_rc = sim.wait(timeout=60)
        except subprocess.TimeoutExpired:
            sim.kill()
            sim_rc = -1
    seconds = time.monotonic() - start
    if args.verbose:
        print(host_out)
    sim_text = sim_log.read_text(errors="replace")
    errors = re.search(r"^\[usb\] errors=(\d+)", sim_text, re.M)
    last = host_out.strip().splitlines()[-1] if host_out.strip() else "(no output)"
    if case.fails is not None:
        return check_failure(case, host_out, host_rc, seconds)
    if host_rc != 0:
        return Result(False, f"runner exit {host_rc}: {last}", seconds)
    if sim_rc != 0 or not errors or errors.group(1) != "0":
        model = f"errors={errors.group(1)}" if errors else "no error count"
        return Result(False, f"bio-sim exit {sim_rc}, model {model}", seconds)
    # With the stack's waits shortened, the bus is never idle for 3 ms before
    # the reset, and the frames start with it: a suspend means they stopped.
    suspends = re.findall(r"suspends=(\d+)", sim_text)
    if any(n != "0" for n in suspends):
        return Result(False, f"the device suspended ({suspends[-1]} times)", seconds)
    if case.check:
        return Result(True, "every step passed", seconds)
    xfer = re.search(r"^XFER: (.*)$", host_out, re.M)
    retries = re.search(r"(\d+) retries", host_out)
    note = (xfer.group(1).split(";")[0] if xfer else "")
    if retries and retries.group(1) != "0":
        note += f"; {retries.group(1)} retried"
    return Result(True, note, seconds)


def check_failure(case: Case, host_out: str, host_rc: int, seconds: float) -> Result:
    """A bus check with a fault: the step that must fail does, and the hint
    under it names the fault. The model's error count is not looked at, as
    a broken fixture breaks packets."""
    step, words = case.fails
    lines = host_out.splitlines()
    at = next((i for i, line in enumerate(lines) if line.endswith(": FAIL")), None)
    if at is None:
        return Result(False, f"no step failed (runner exit {host_rc})", seconds)
    failed = re.search(r"bus check (\d+)/", lines[at])
    hint = lines[at + 1].split("]", 1)[-1].strip() if at + 1 < len(lines) else ""
    if not failed or int(failed.group(1)) != step:
        return Result(False, f"{lines[at].strip()} (step {step} should have)", seconds)
    if words not in hint:
        return Result(False, f"step {step} failed, but the hint does not say {words!r}: {hint}", seconds)
    if host_rc != 1:
        return Result(False, f"step {step} failed as it should, but the runner exited {host_rc}", seconds)
    saw = lines[at].split(": ", 2)[-1].removesuffix(": FAIL")
    return Result(True, f"step {step} failed: {saw}", seconds)


def main() -> int:
    here = Path(__file__).resolve().parent
    xous_default = Path(os.environ.get("XOUS_CORE", here.parent.parent / "xous-core"))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sim-root", type=Path, default=here.parent, help="bio-sim checkout")
    ap.add_argument("--xous-root", type=Path, default=xous_default, help="xous-core checkout")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--only", default="", help="run the cases whose name contains this")
    ap.add_argument("--no-build", action="store_true", help="use the runner as last built")
    ap.add_argument("--timeout", type=int, default=600, help="seconds per case")
    ap.add_argument("--log-dir", type=Path, default=Path(tempfile.gettempdir()) / "bio-usb-rust-host")
    ap.add_argument("-v", "--verbose", action="store_true", help="print the runner's output")
    args = ap.parse_args()

    if not args.no_build:
        build = subprocess.run(["cargo", "build", "-p", "usb-bao1x-host", "--features", "sim"], cwd=args.xous_root)
        if build.returncode != 0:
            return build.returncode
    runner = args.xous_root / "target" / "debug" / ("bio-sim-host.exe" if sys.platform == "win32" else "bio-sim-host")
    if not runner.exists():
        print(f"{runner} is missing", file=sys.stderr)
        return 2
    args.log_dir.mkdir(parents=True, exist_ok=True)
    print(f"bio-sim: {args.sim_root}\nrunner:  {runner}\nlogs:    {args.log_dir}\n")

    cases = [c for c in CASES if args.only in c.name]
    failed = 0
    base_port = args.port
    for i, case in enumerate(cases):
        print(f"{case.name:<15} {case.what} ...", flush=True)
        # A port of its own: WSL's forwarding can keep the last simulator's
        # port open for a moment after it exits.
        args.port = base_port + i
        r = run_case(case, args, runner)
        failed += not r.ok
        print(f"{'':<15} {'PASS' if r.ok else 'FAIL'} ({r.seconds:.0f} s) {r.note}", flush=True)
    print(f"\n{len(cases) - failed}/{len(cases)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
