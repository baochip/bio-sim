#!/usr/bin/env python3
"""Run the BIO USB host regression in bio-sim and print a pass/fail table.

Every USB config in bio-sim is run (with its Python client for the driven
ones), and every trace goes through usb-scripts/usb_trace.py, plus sigrok's
decoders where the trace is in spec. The fault configs are expected to fail
in a particular way, and that is what is checked for them. The receive cases
produce a few trace errors that are known and allowed (RX_KNOWN). The xact
cases have the BIO as the host, ACKing the device's data itself.

Run it where build/bio_sim was built (WSL or Linux). Started on Windows, it
runs itself again inside WSL.

    python3 usb-scripts/regress.py                   # everything
    python3 usb-scripts/regress.py --only tx_        # cases whose name contains "tx_"
    python3 usb-scripts/regress.py --build -v        # rebuild the sim first; show failing logs

The BIO programs (sw/usb_host, sw/usb_edge and sw/usb_rx) are not built by
this script: build them from sw/ with `python3 build_usb.py` first (see
sw/README.md and USB_HOST.md).
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

PORT = "5555"  # every driven config serves on this port, so cases run one at a time


@dataclass(frozen=True)
class Trace:
    """One run of usb-scripts/usb_trace.py over the case's VCD."""

    args: tuple[str, ...] = ()
    sigrok: bool = True
    expect: int = 0
    # errors the case is known to produce, as (pattern, at most this many): a
    # trace whose only errors are these counts as clean
    known: tuple[tuple[str, int], ...] = ()


# In the receive test the reference host and the BIO take turns as the host,
# each with its own frame timer, so the SOFs jump where one hands over to the
# other.
RX_KNOWN = (
    (r"^SOF interval", 2),
    (r"^SOF frame", 2),
)


@dataclass(frozen=True)
class Case:
    name: str
    what: str
    config: str  # configs/<config>.jsonc, which writes waveform/<config>.vcd
    client: tuple[str, ...] = ()  # a driven config's client, relative to bio-sim
    sim_expect: int = 0
    traces: tuple[Trace, ...] = (Trace(),)
    needs_bio: bool = False  # runs sw/usb_host/usb_host.bin
    needs_rx: bool = False  # also runs sw/usb_edge/usb_edge.bin and sw/usb_rx/usb_rx.bin


CASES = (
    Case("refhost_smoke", "reference host enumerates the keyboard, scripted", "usb_refhost_smoke"),
    Case("power_pin", "PC3 active low: no program, device off, bus in SE0", "usb_power_pin", traces=()),
    Case(
        "kbd_refhost",
        "keyboard enumeration and typed text (usb_refhost.py)",
        "usb_kbd_refhost",
        client=("clients/usb_refhost.py", "--port", PORT, "--expect-text", r"Hello, BIO!\n"),
    ),
    Case(
        "msc_refhost",
        "mass storage read, write, stall recovery (usb_refhost.py)",
        "usb_msc_refhost",
        client=("clients/usb_refhost.py", "--port", PORT),
    ),
    Case(
        "device_faults",
        "host recovers from a bad device; the checker flags the device",
        "usb_device_faults",
        traces=(Trace(sigrok=False, expect=1), Trace(("--allow-device-faults",), sigrok=False)),
    ),
    Case(
        "host_faults",
        "the model and the checker both catch a sloppy host",
        "usb_host_faults",
        sim_expect=1,
        traces=(Trace(sigrok=False, expect=1),),
    ),
    Case("tx_fs", "BIO transmit, full speed, scripted", "usb_tx_fs", needs_bio=True),
    Case("tx_ls", "BIO transmit, low speed, scripted", "usb_tx_ls", needs_bio=True),
    Case(
        "tx_fs_driven",
        "BIO transmit, full speed, every reply checked (usb_bio_host.py)",
        "usb_tx_fs_driven",
        client=("clients/usb_bio_host.py", "--port", PORT, "--speed", "full"),
        needs_bio=True,
    ),
    Case(
        "tx_ls_driven",
        "BIO transmit, low speed, every reply checked (usb_bio_host.py)",
        "usb_tx_ls_driven",
        client=("clients/usb_bio_host.py", "--port", PORT, "--speed", "low"),
        needs_bio=True,
    ),
    Case(
        "rx_fs",
        "BIO receive, full speed, every decoded packet checked (usb_bio_host.py --test rx)",
        "usb_rx_fs",
        client=("clients/usb_bio_host.py", "--port", PORT, "--speed", "full", "--test", "rx"),
        traces=(Trace(known=RX_KNOWN),),
        needs_bio=True,
        needs_rx=True,
    ),
    Case(
        "rx_ls",
        "BIO receive, low speed, every decoded packet checked (usb_bio_host.py --test rx)",
        "usb_rx_ls",
        client=("clients/usb_bio_host.py", "--port", PORT, "--speed", "low", "--test", "rx"),
        traces=(Trace(known=RX_KNOWN),),
        needs_bio=True,
        needs_rx=True,
    ),
    Case(
        "xact_fs",
        "BIO as the host, full speed: enumeration and mass storage (usb_bio_host.py --test xact)",
        "usb_xact_fs",
        client=("clients/usb_bio_host.py", "--port", PORT, "--speed", "full", "--test", "xact"),
        needs_bio=True,
        needs_rx=True,
    ),
    Case(
        "xact_ls",
        "BIO as the host, low speed: enumeration and the keyboard (usb_bio_host.py --test xact)",
        "usb_xact_ls",
        client=("clients/usb_bio_host.py", "--port", PORT, "--speed", "low", "--test", "xact"),
        needs_bio=True,
        needs_rx=True,
    ),
    Case(
        "xact_faults",
        "BIO as the host recovers from a device that breaks answers; the checker flags the device",
        "usb_xact_faults",
        client=("clients/usb_bio_host.py", "--port", PORT, "--speed", "full", "--test", "xact"),
        traces=(Trace(sigrok=False, expect=1), Trace(("--allow-device-faults",), sigrok=False)),
        needs_bio=True,
        needs_rx=True,
    ),
)


@dataclass
class Step:
    name: str
    status: int | None  # None: timed out
    expect: int
    log: Path
    note: str = ""

    @property
    def ok(self) -> bool:
        return self.status == self.expect

    def describe(self) -> str:
        if self.status is None:
            text = f"{self.name} TIMEOUT"
        elif self.ok and self.expect == 0:
            text = f"{self.name} ok"
        elif self.ok:
            text = f"{self.name} exit {self.status} (expected)"
        else:
            text = f"{self.name} exit {self.status} (want {self.expect})"
        return f"{text} [{self.note}]" if self.note else text


def run(argv: list[str], cwd: Path, log: Path, timeout: float) -> int | None:
    with log.open("w") as out:
        try:
            return subprocess.run(argv, cwd=cwd, stdout=out, stderr=subprocess.STDOUT, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            return None


def sim_note(log: Path) -> str:
    m = re.findall(r"^\[usb\] errors=(\d+)", log.read_text(errors="replace"), re.M)
    return f"model errors {m[-1]}" if m else ""


def client_note(log: Path) -> str:
    lines = [ln.strip() for ln in log.read_text(errors="replace").splitlines() if ln.strip()]
    return lines[-1][:60] if lines else ""


def trace_note(log: Path) -> str:
    text = log.read_text(errors="replace")
    notes = []
    m = re.search(r"(\d+) error\(s\), (\d+) warning\(s\)", text)
    if m:
        notes.append(f"{m[1]} err, {m[2]} warn")
    m = re.search(r"sigrok agrees: (\d+) packets", text)
    if m:
        notes.append(f"sigrok agrees on {m[1]}")
    elif "sigrok DISAGREES" in text:
        notes.append("sigrok DISAGREES")
    elif "sigrok-cli not found" in text:
        notes.append("no sigrok-cli")
    return ", ".join(notes)


ERROR_LINE = re.compile(r"^\s+ERROR\s+[\d.]+ us\s+\S+\s+(.*)$", re.M)


def only_known(log: Path, known: tuple[tuple[str, int], ...]) -> int | None:
    """How many errors the trace check found, if they are all known ones and
    within their counts, and sigrok agreed; otherwise None."""
    text = log.read_text(errors="replace")
    if "sigrok DISAGREES" in text:
        return None
    counts = [0] * len(known)
    for msg in ERROR_LINE.findall(text):
        hit = next((i for i, (pat, _) in enumerate(known) if re.search(pat, msg)), None)
        if hit is None:
            return None
        counts[hit] += 1
    if any(c > most for c, (_, most) in zip(counts, known)):
        return None
    return sum(counts)


def run_case(case: Case, sim_root: Path, logs: Path, args: argparse.Namespace) -> list[Step]:
    py = sys.executable
    sim = [str(sim_root / "build" / "bio_sim"), f"configs/{case.config}.jsonc"]
    sim_log = logs / f"{case.name}-sim.log"
    steps = []

    if case.client:
        client_log = logs / f"{case.name}-client.log"
        with sim_log.open("w") as out:
            proc = subprocess.Popen(sim, cwd=sim_root, stdout=out, stderr=subprocess.STDOUT)
            try:
                client_status = run([py, *case.client], sim_root, client_log, args.timeout)
            finally:
                try:
                    sim_status = proc.wait(timeout=args.grace)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    sim_status = None
        steps.append(Step("sim", sim_status, case.sim_expect, sim_log, sim_note(sim_log)))
        steps.append(Step("client", client_status, 0, client_log, client_note(client_log)))
    else:
        status = run(sim, sim_root, sim_log, args.timeout)
        steps.append(Step("sim", status, case.sim_expect, sim_log, sim_note(sim_log)))

    vcd = f"waveform/{case.config}.vcd"
    for i, tr in enumerate(case.traces):
        argv = [py, "usb-scripts/usb_trace.py", vcd, "--sim-timing", *tr.args]
        if tr.sigrok and not args.no_sigrok:
            argv.append("--sigrok")
        log = logs / f"{case.name}-trace{i}.log"
        name = "trace" + "".join(f" {a}" for a in tr.args)
        status = run(argv, sim_root, log, args.timeout)
        note = trace_note(log)
        if status == 1 and tr.known and (n := only_known(log, tr.known)) is not None:
            status, note = 0, f"{note}, all {n} known"
        steps.append(Step(name, status, tr.expect, log, note))
    return steps


def reexec_in_wsl(script: Path) -> int:
    """Run `script` again inside WSL with this process's arguments (Windows
    paths among them translated); returns its exit status."""
    def to_wsl(path: str) -> str:
        out = subprocess.run(["wsl", "-e", "wslpath", "-a", Path(path).as_posix()], capture_output=True, text=True, check=True)
        return out.stdout.strip()

    argv = [to_wsl(a) if re.match(r"^[A-Za-z]:[\\/]", a) else a for a in sys.argv[1:]]
    return subprocess.call(["wsl", "-e", "python3", to_wsl(str(script.resolve())), *argv])


def main() -> int:
    if sys.platform == "win32":
        return reexec_in_wsl(Path(__file__))

    default_root = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sim-root", type=Path, default=default_root, help=f"bio-sim checkout (default {default_root})")
    ap.add_argument("--only", action="append", default=[], help="run cases whose name contains this (repeatable)")
    ap.add_argument("--build", action="store_true", help="run 'make build' in bio-sim first")
    ap.add_argument("--no-sigrok", action="store_true", help="skip the sigrok cross-check")
    ap.add_argument("--timeout", type=float, default=1200.0, help="seconds per sim, client or trace run")
    ap.add_argument("--grace", type=float, default=120.0, help="seconds a driven sim may take to exit after its client")
    ap.add_argument("--log-dir", type=Path, default=Path(tempfile.gettempdir()) / "bio-usb-regress")
    ap.add_argument("-l", "--list", action="store_true", help="list the cases and exit")
    ap.add_argument("-v", "--verbose", action="store_true", help="print the end of each failing step's log")
    args = ap.parse_args()

    cases = [c for c in CASES if not args.only or any(s in c.name for s in args.only)]
    if args.list:
        for c in cases:
            print(f"{c.name:<16} {c.what}")
        return 0
    if not cases:
        print("no case matches --only", file=sys.stderr)
        return 2

    root = args.sim_root.resolve()
    if args.build and subprocess.run(["make", "build"], cwd=root).returncode:
        print("make build failed", file=sys.stderr)
        return 2
    if not (root / "build" / "bio_sim").exists():
        print(f"{root}/build/bio_sim is missing: run with --build (or 'make build' in bio-sim)", file=sys.stderr)
        return 2
    modules = (["usb_host"] if any(c.needs_bio for c in cases) else []) + (
        ["usb_edge", "usb_rx"] if any(c.needs_rx for c in cases) else []
    )
    missing = [m for m in modules if not (root / f"sw/{m}/{m}.bin").exists()]
    if missing:
        print(
            f"{', '.join(f'sw/{m}/{m}.bin' for m in missing)} missing: in bio-sim/sw run\n"
            + "\n".join(f'  python3 -m ziglang build "-Dmodule={m}" "-Demit-listing=false"' for m in missing),
            file=sys.stderr,
        )
        return 2
    args.log_dir.mkdir(parents=True, exist_ok=True)

    print(f"bio-sim: {root}\nlogs:    {args.log_dir}\n")
    print(f"{'case':<16} {'result':<6} {'time':>7}  steps")
    failed = []
    for case in cases:
        t0 = time.monotonic()
        steps = run_case(case, root, args.log_dir, args)
        ok = all(s.ok for s in steps)
        if not ok:
            failed.append(case.name)
        print(f"{case.name:<16} {'PASS' if ok else 'FAIL':<6} {time.monotonic() - t0:6.1f}s  {steps[0].describe()}")
        for s in steps[1:]:
            print(f"{'':<32}{s.describe()}")
        if args.verbose:
            for s in steps:
                if not s.ok:
                    tail = s.log.read_text(errors="replace").splitlines()[-25:]
                    print("\n".join(f"{'':<34}| {ln}" for ln in tail))
        sys.stdout.flush()

    print(f"\n{len(cases) - len(failed)} of {len(cases)} cases passed" + (f"; failed: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
