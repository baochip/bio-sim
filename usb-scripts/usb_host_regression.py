#!/usr/bin/env python3
"""Run the usb-bao1x-host Rust host regression on Linux against a local bio-sim.

This is the Linux counterpart of usb-scripts/rust_host.py: it imports the same case
table (kbd_ls, msc_fs, check_fs, pins_*, ...) and generates one jsonc config
per case from configs/usb_xact_*.jsonc.  Each case runs bio-sim on its own
port and drives it with the `bio-sim-host` binary built by
`cargo build -p usb-bao1x-host --bin bio-sim-host --features sim` in a
xous-core checkout (the sibling ../xous-core by default, or $XOUS_CORE).

Prerequisites:
  * a built bio-sim executable (build/bio_sim, or --sim-bin)
  * the three BIO USB firmware images in sw/usb_{host,edge,rx}
  * a xous-core checkout with the usb-bao1x-host crate

Examples:
  python3 usb-scripts/usb_host_regression.py --no-build
  python3 usb-scripts/usb_host_regression.py --no-build --only check
  XOUS_CORE=/path/to/xous-core python3 usb-scripts/usb_host_regression.py
  python3 usb-scripts/usb_host_regression.py --sim-bin /tmp/bio_sim_ds2 \\
      --no-build --only pins_dp_below_ls
  python3 usb-scripts/usb_host_regression.py --list
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_SIM_ROOT = HERE.parent
DEFAULT_XOUS_ROOT = Path(os.environ.get("XOUS_CORE", HERE.parent.parent / "xous-core"))


def cases_module():
    path = HERE / "rust_host.py"
    if not path.exists():
        raise SystemExit(f"{path} is missing; this runner needs the case table in usb-scripts/rust_host.py")
    spec = importlib.util.spec_from_file_location("bio_usb_rust_host_cases", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def host_command(runner: Path, port: int, case) -> list[str]:
    cmd = [str(runner), "--addr", f"127.0.0.1:{port}", "--speed", case.speed, *case.args]
    if case.pins is not None:
        cmd += ["--pins", ",".join(map(str, case.pins))]
    if case.seed is not None:
        cmd += ["--faults", "--debug"]
    return cmd


def check_failure(case, host_out: str, host_rc: int):
    step, words = case.fails
    lines = host_out.splitlines()
    at = next((i for i, line in enumerate(lines) if line.endswith(": FAIL")), None)
    if at is None:
        return False, f"no step failed (exit {host_rc})"
    failed = re.search(r"bus check (\d+)/", lines[at])
    hint = lines[at + 1].split("]", 1)[-1].strip() if at + 1 < len(lines) else ""
    if not failed or int(failed.group(1)) != step:
        return False, f"{lines[at].strip()} (step {step} should have)"
    if words not in hint:
        return False, f"step {step} wrong hint: {hint}"
    if host_rc != 1:
        return False, f"step {step} failed but runner exited {host_rc}"
    return True, f"step {step} failed ok: {hint}"


def run_case(case, rh, sim_root: Path, sim_bin: Path, runner: Path, port: int,
             outdir: Path, timeout: float, verbose: bool):
    cfg = outdir / f"{case.name}.json"
    simlog = outdir / f"{case.name}.sim.log"
    hostlog = outdir / f"{case.name}.host.log"
    rh.make_config(case, sim_root, port, cfg)

    t0 = time.monotonic()
    with simlog.open("w") as slog:
        sim = subprocess.Popen([str(sim_bin), str(cfg)], cwd=sim_root, stdout=slog, stderr=subprocess.STDOUT)
    try:
        host = subprocess.run(
            host_command(runner, port, case),
            capture_output=True, text=True, timeout=timeout,
        )
        host_out, host_rc = host.stdout + host.stderr, host.returncode
    except subprocess.TimeoutExpired as e:
        host_out = (e.stdout or "") + "\n(timed out)"
        if isinstance(host_out, bytes):
            host_out = host_out.decode(errors="replace")
        host_rc = -1
    hostlog.write_text(host_out)
    if verbose:
        print(host_out, flush=True)
    try:
        sim_rc = sim.wait(timeout=15)
    except subprocess.TimeoutExpired:
        sim.kill()
        sim.wait()
        sim_rc = -1

    secs = time.monotonic() - t0
    sim_text = simlog.read_text(errors="replace")
    if case.fails is not None:
        ok, note = check_failure(case, host_out, host_rc)
        return ok, note, secs
    errors = re.search(r"^\[usb\] errors=(\d+)", sim_text, re.M)
    last = host_out.strip().splitlines()[-1] if host_out.strip() else "(no output)"
    if host_rc != 0:
        return False, f"runner exit {host_rc}: {last}", secs
    if sim_rc != 0 or not errors or errors.group(1) != "0":
        model = f"errors={errors.group(1)}" if errors else "no error count"
        return False, f"bio-sim exit {sim_rc}, model {model}", secs
    suspends = re.findall(r"suspends=(\d+)", sim_text)
    if any(n != "0" for n in suspends):
        return False, f"device suspended ({suspends[-1]})", secs
    if case.check:
        return True, "every step passed", secs
    xfer = re.search(r"^XFER: (.*)$", host_out, re.M)
    retries = re.search(r"(\d+) retries", host_out)
    note = xfer.group(1).split(";")[0] if xfer else ""
    if retries and retries.group(1) != "0":
        note += f"; {retries.group(1)} retried"
    return True, note, secs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sim-root", type=Path, default=DEFAULT_SIM_ROOT,
                    help="bio-sim checkout (default: directory containing this usb-scripts/ script)")
    ap.add_argument("--xous-root", type=Path, default=DEFAULT_XOUS_ROOT,
                    help=f"xous-core checkout (default: $XOUS_CORE or {DEFAULT_XOUS_ROOT})")
    ap.add_argument("--sim-bin", type=Path,
                    default=Path(os.environ.get("BIO_SIM_BIN", "")) if os.environ.get("BIO_SIM_BIN") else None,
                    help="bio-sim executable (default: <sim-root>/build/bio_sim, or BIO_SIM_BIN)")
    ap.add_argument("--runner", type=Path,
                    default=Path(os.environ.get("BIO_SIM_HOST", "")) if os.environ.get("BIO_SIM_HOST") else None,
                    help="bio-sim-host binary (default: <xous-root>/target/debug/bio-sim-host)")
    ap.add_argument("--no-build", action="store_true", help="do not run cargo build for bio-sim-host")
    ap.add_argument("--offline", action="store_true", help="pass --offline to cargo build")
    ap.add_argument("--only", action="append", default=[], help="run cases whose name contains this (repeatable)")
    ap.add_argument("--port", type=int, default=5700, help="first driven-serve port (incremented per case)")
    ap.add_argument("--timeout", type=float, default=240.0, help="seconds per case")
    ap.add_argument("--log-dir", type=Path, default=Path(tempfile.gettempdir()) / "usb-host-regression",
                    help="directory for generated configs and sim/host logs")
    ap.add_argument("--list", action="store_true", help="list cases and exit")
    ap.add_argument("-v", "--verbose", action="store_true", help="print each runner's output")
    args = ap.parse_args()

    sim_root = args.sim_root.resolve()
    rh = cases_module()
    cases = [c for c in rh.CASES if not args.only or any(s in c.name for s in args.only)]
    if args.list:
        for c in cases:
            print(f"{c.name:<18} {c.what}")
        return 0
    if not cases:
        print("no case matches --only", file=sys.stderr)
        return 2

    sim_bin = args.sim_bin.resolve() if args.sim_bin else sim_root / "build" / "bio_sim"
    if not sim_bin.exists():
        print(
            f"{sim_bin} is missing: build bio-sim with `make build` in {sim_root}, "
            "or pass --sim-bin / set BIO_SIM_BIN",
            file=sys.stderr,
        )
        return 2

    xous_root = args.xous_root.resolve()
    runner = args.runner.resolve() if args.runner else xous_root / "target" / "debug" / "bio-sim-host"
    if not args.no_build:
        build = ["cargo", "build", "-p", "usb-bao1x-host", "--bin", "bio-sim-host", "--features", "sim"]
        if args.offline:
            build.append("--offline")
        rc = subprocess.run(build, cwd=xous_root).returncode
        if rc != 0:
            return rc
    if not runner.exists():
        print(
            f"{runner} is missing: run `cargo build -p usb-bao1x-host --bin bio-sim-host --features sim` "
            "in xous-core, or pass --runner / set BIO_SIM_HOST",
            file=sys.stderr,
        )
        return 2

    args.log_dir.mkdir(parents=True, exist_ok=True)
    print(f"bio-sim: {sim_bin}\nrunner:  {runner}\nlogs:    {args.log_dir}\n", flush=True)

    failed = 0
    for i, case in enumerate(cases):
        ok, note, secs = run_case(
            case, rh, sim_root, sim_bin, runner, args.port + i, args.log_dir, args.timeout, args.verbose
        )
        print(f"{case.name:<18} {'PASS' if ok else 'FAIL'} ({secs:.1f}s) {note}", flush=True)
        if not ok:
            failed += 1
            hostlog = args.log_dir / f"{case.name}.host.log"
            if hostlog.exists():
                print("  --- host tail ---")
                for line in hostlog.read_text(errors="replace").splitlines()[-12:]:
                    print(" ", line)
    print(f"\n{len(cases) - failed}/{len(cases)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
