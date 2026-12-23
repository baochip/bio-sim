# USB Host Artifacts in `bio-sim`

This guide covers the USB host firmware, device models, Python clients, trace
checker, and the two USB host test layers in this repository:

* **Self-contained tests (no `xous-core` needed):** `bio-sim` + the three BIO
  firmware images + the Python clients in `clients/` + `usb-scripts/usb_trace.py`.
  The entry point is `usb-scripts/regress.py` (15 raw cases).
* **Rust host stack tests (need `xous-core`):** `services/usb-bao1x-host`
  runs through `bio-sim-host` using the 19-case table in `usb-scripts/rust_host.py`.
  The Linux entry point is `usb-scripts/usb_host_regression.py`; `usb-scripts/rust_host.py`
  is the same suite for Linux or Windows/WSL.

## What is in the tree

| Path | Purpose |
| --- | --- |
| `sw/usb_host/` | Core 0 BIO firmware: bus timeline, TX bit engine, FIFO0/FIFO1 command/reply interface, SOF scheduler, XFER verdicts. `usb_host.bin` is the image loaded by configs. |
| `sw/usb_edge/` | Core 1 polled edge sampler for both data pins (core 2 is free). |
| `sw/usb_rx/` | Core 3 packet decoder/CRC/verdict firmware. |
| `sw/build_usb.py` | Standalone firmware build driver for `usb_host`, `usb_edge`, and `usb_rx`; uses the local `clang2rustasm.py`, `map_regs.py`, and `bio_errata_check.py`. |
| `sw/usb_host`, `sw/usb_edge`, `sw/usb_rx` | In the standalone repo these are ordinary directories containing the firmware sources and built `.bin`/`.rs`. In a development checkout they may be symlinks to `../xous-core/services/usb-bao1x-host/bio/*`; follow the symlink when staging a standalone tree. |
| `configs/usb_*.jsonc` | Device-model and BIO setup configs for USB tests. |
| `clients/usb_refhost.py` | Python USB reference host for device-model/refhost tests. |
| `clients/usb_bio_host.py` | Python host-CPU driver for the BIO firmware protocol (`--test tx`, `rx`, `xact`, `--sweep`). |
| `usb-scripts/usb_trace.py` | USB waveform/trace decoder and timing checker for `waveform/*.vcd`. |
| `usb-scripts/usb_proto.py` | Shared wire/protocol helpers for the Python clients. |
| `usb-scripts/regress.py` | Raw `bio-sim` USB regression: every USB config + Python client + USB trace checker (15 cases). |
| `usb-scripts/sweep_rx.py` | Optional long-running receiver timing/fault sweep, based on `usb_bio_host.py --test rx --sweep`. |
| `usb-scripts/rust_host.py` | Authoritative 19-case Rust host stack table and runner (Linux, or Windows with `bio-sim` in WSL). |
| `usb-scripts/usb_host_regression.py` | Linux runner for the same 19-case Rust suite; imports the case table from `usb-scripts/rust_host.py`. |
| `../xous-core/services/usb-bao1x-host/` | Optional Rust crate (`Bao1xHost`, Cotton `HostController` impl, bus check, Xous service, `bio-sim-host` bin). |

## Clean-environment setup (Debian/Ubuntu)

Tested in a clean Ubuntu 24.04 environment with Python 3.12 and the packages
below.

### 1. Install system packages

```bash
sudo apt-get install \
    build-essential perl zlib1g-dev liblz4-dev verilator g++-11 \
    python3 python3-pip ca-certificates curl git \
    binutils-riscv64-linux-gnu sigrok-cli
```

Check that `verilator` has a version >= 5.0.53. It's very unlikely that your
distribution is older than this, so expect to clone the verilator repo and
build from source.

`binutils-riscv64-linux-gnu` is optional: it supplies a RISC-V `objdump` for
`--listing`; without it the firmware build still succeeds and skips the `.dis`
listing.

Install the Zig compiler used by the firmware build:

```bash
python3 -m pip install --break-system-packages ziglang==0.15.2
```

If you prefer a virtual environment, activate it first and drop
`--break-system-packages`:

```bash
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install ziglang==0.15.2
```

All Python test scripts use only the standard library.

### Version notes

* **Verilator:** tested with **Verilator 5.053** (the current oss-cad-suite
  build; `liblz4-dev` is needed to compile its FST support). Ubuntu 24.04's
  `verilator` 5.020 package compiles the simulator, but in a clean-room check
  with 5.020 the resulting `build/bio_sim` failed the receive/transaction
  cases (`rx_fs`: no STATS record; `xact_fs`: no answer). Use Verilator 5.053
  or newer (for example, the oss-cad-suite release) if your distro ships
  5.020.
* **sigrok:** tested with `sigrok-cli 0.7.2` and `libsigrokdecode 0.5.3`
  (Ubuntu 24.04 packages). `--sigrok` requires the `usb_signalling` and
  `usb_packet` decoders. `usb-scripts/usb_trace.py` invokes them as
  `usb_signalling:dp=dp:dm=dm,usb_packet:signalling=<full-speed|low-speed>`
  and accepts either `dp/dm` or `usb.dp/usb.dm` VCD channel names.
* **zig:** the firmware build checks `$ZIG`, then `zig` on `PATH`, then
  `python3 -m ziglang`; with the pip package installed no separate `zig`
  binary is needed.

### 2. Build the USB firmware images

From the `bio-sim` checkout:

```bash
cd sw
python3 build_usb.py --listing usb_host usb_edge usb_rx
cd ..
```

This writes `sw/usb_host/usb_host.bin`, `sw/usb_edge/usb_edge.bin`, and
`sw/usb_rx/usb_rx.bin` (plus `.rs` and, with `--listing`, `.dis`) and checks
the BIO errata rules. The expected image sizes are:

* `usb_host.bin`: 3744 bytes (core 0 stack reservation 250 B, image limit
  `0xF06`, 102 B free)
* `usb_edge.bin`: 120 bytes
* `usb_rx.bin`: 3496 bytes

Core 2 is unused.

### 3. Build `bio-sim`

```bash
make build
```

This fetches `sim/json.hpp` from GitHub if missing (needs network) and
produces `build/bio_sim`. If you are offline, copy a copy of the single-header
`nlohmann/json` into `sim/json.hpp` before running `make build`.

## Run the tests that do not need `xous-core`

### All raw USB tests (15 cases)

```bash
python3 usb-scripts/regress.py
```

`usb-scripts/regress.py` runs every `configs/usb_*.jsonc` case in the table below,
starts its Python client when the case is driven, and runs
`usb-scripts/usb_trace.py --sim-timing` on the generated VCD (`--sigrok` is
included by default when `sigrok-cli` is installed). Logs are written to
`/tmp/bio-usb-regress` by default.

Useful options:

```bash
python3 usb-scripts/regress.py --list                  # list the 15 cases
python3 usb-scripts/regress.py --only tx_ -v           # subset; print failing logs
python3 usb-scripts/regress.py --no-sigrok             # skip sigrok-cli cross-check
python3 usb-scripts/regress.py --build                 # run 'make build' first
python3 usb-scripts/regress.py --log-dir /tmp/my-logs
python3 usb-scripts/regress.py --timeout 1200          # seconds per step
```

The script exits 0 only when all selected cases pass. In a clean Ubuntu 24.04
environment with the packages above and Verilator 5.053, the full `--no-sigrok`
run ends with `15 of 15 cases passed` (about six minutes; the sigrok
cross-check adds time proportional to the waveform size).

| Case | What it runs/checks |
| --- | --- |
| `refhost_smoke` | `usb_refhost_smoke.jsonc` + trace: reference host enumerates the low-speed keyboard and reads one key; no BIO firmware. |
| `power_pin` | `usb_power_pin.jsonc`: PC3/pin 19 active-low VBUS and D+/D- pull-down fixture behavior; no trace. |
| `kbd_refhost` | `usb_kbd_refhost.jsonc` + `usb_refhost.py --expect-text "Hello, BIO!\n"` + trace; reference host keyboard enumeration and typing. |
| `msc_refhost` | `usb_msc_refhost.jsonc` + `usb_refhost.py` + trace; reference host mass storage read/write and stall recovery. |
| `device_faults` | `usb_device_faults.jsonc`: host recovery from a deliberately bad device; trace flags device errors, or downgrades them with `--allow-device-faults`. |
| `host_faults` | `usb_host_faults.jsonc`: intentionally sloppy reference host; model exits 1 and trace flags host errors. |
| `tx_fs` / `tx_ls` | `usb_tx_fs.jsonc` / `usb_tx_ls.jsonc`: scripted BIO core 0 transmit at full/low speed, plus trace. |
| `tx_fs_driven` / `tx_ls_driven` | Driven core 0 transmit configs + `usb_bio_host.py` + trace; checks all replies, frame guard, and error replies. |
| `rx_fs` / `rx_ls` | Receive/decoder configs + `usb_bio_host.py --test rx` + trace; reference-host traffic and BIO device-answer transactions checked byte-for-byte, with the known SOF-handover trace exceptions. |
| `xact_fs` / `xact_ls` | BIO as whole host via XFER, full-speed MSC or low-speed keyboard; trace checks timing and packet contents. |
| `xact_faults` | BIO host against deliberately broken device answers; must recover; trace flags device faults (or use `--allow-device-faults`). |

### Individual raw cases

Start a config and run its client directly; examples:

```bash
# Full-speed transmit, driven, checked by the Python host-CPU driver
build/bio_sim configs/usb_tx_fs_driven.jsonc &
python3 clients/usb_bio_host.py --port 5555 --speed full
python3 usb-scripts/usb_trace.py waveform/usb_tx_fs_driven.vcd --sim-timing --sigrok

# Full-speed BIO-as-host transaction test
build/bio_sim configs/usb_xact_fs.jsonc &
python3 clients/usb_bio_host.py --port 5555 --speed full --test xact
python3 usb-scripts/usb_trace.py waveform/usb_xact_fs.vcd --sim-timing

# Low-speed keyboard receive test
build/bio_sim configs/usb_rx_ls.jsonc &
python3 clients/usb_bio_host.py --port 5555 --speed low --test rx
python3 usb-scripts/usb_trace.py waveform/usb_rx_ls.vcd --sim-timing
```

`usb_bio_host.py` sends plain SEND bursts for `--test tx` (default), checks
core 3 FIFO3 decoder records against reference-host traffic for `--test rx`,
and runs the transaction/class-driver path over XFER for `--test xact`.
`usb_refhost.py --help` documents the reference-host options; use
`--expect-text` for the keyboard config.

### Optional receiver timing sweep

```bash
python3 usb-scripts/sweep_rx.py --quick
python3 usb-scripts/sweep_rx.py --speed full --only jitter_ns
```

This is a longer report generator over `clock_ppm`, `jitter_ns`, `skew_ns`,
`eop_bits`, and response-delay timing; it writes
`results/rx_sweep.md` by default and is not part of the short regression.

### Known escapes and expected diagnostics

* **`rx_fs` / `rx_ls` SOF handover:** the reference host and BIO each have a
  frame timer during handoff, so up to two `SOF interval` and two `SOF frame`
  trace diagnostics are expected. `usb-scripts/regress.py` allows exactly these
  four via `RX_KNOWN`.
* **Pre-reset initial SOF:** the test clients enable SOF just before the
  initial bus reset; core 0 emits one SOF immediately and then resets the
  frame number. `usb-scripts/usb_trace.py` does not compare SOF timing across a
  reset, and its sigrok cross-check accepts sigrok's omission of that initial
  pre-reset SOF (`ignoring pre-reset SOF`).
* **Intentional fault cases:** `device_faults`, `host_faults`, and
  `xact_faults` are expected to produce model/trace errors or a nonzero exit
  as noted in the table. They are not regressions.
* **sigrok missing:** if `sigrok-cli` is not installed, `--sigrok` prints
  `sigrok-cli not found` and the trace checker still runs; use `--no-sigrok`
  to make this explicit.

## Run the tests that require `xous-core`

The Rust host stack lives in `xous-core/services/usb-bao1x-host` and is built
as the `bio-sim-host` binary. Clone `xous-core` if you do not already have it:

```bash
git clone https://github.com/betrusted-io/xous-core.git /path/to/xous-core
```

Point the scripts at it with `XOUS_CORE` (the default is the sibling
`../xous-core`), then run:

```bash
cd /path/to/bio-sim
XOUS_CORE=/path/to/xous-core python3 usb-scripts/usb_host_regression.py
```

`usb-scripts/usb_host_regression.py` runs `cargo build -p usb-bao1x-host --bin
bio-sim-host --features sim` in `XOUS_CORE` unless `--no-build` is passed,
then drives the 19 cases against the three-core `configs/usb_xact_*.jsonc`
configs. Use `--only SUBSTRING`, `--list`, `--port`, `--timeout`,
`--log-dir`, or `--runner PATH` as needed. The older cross-platform
`usb-scripts/rust_host.py` runs the same case table directly (including on Windows
with `bio-sim` in WSL):

```bash
XOUS_CORE=/path/to/xous-core python3 usb-scripts/rust_host.py --only check
```

### Rust host regression cases (19)

| Case | What it tests |
| --- | --- |
| `kbd_ls` | Low-speed boot keyboard types `Hi BIO` through Cotton HID. |
| `msc_fs` | Full-speed mass storage identifies and reads block 0 (MBR signature/text). |
| `kbd_ls_faults` | Low-speed keyboard with ~1-in-5 broken answers; retries must still type `Hi BIO`. |
| `msc_fs_faults` | Full-speed mass storage with ~1-in-5 broken answers; retries must still read block 0. |
| `kbd_from_full` | Host starts at full speed, detects low-speed keyboard, switches core 0 clock and types. |
| `check_fs` | Bus check passes all 5 steps for a full-speed device. |
| `check_ls` | Bus check passes all 5 steps for a low-speed device while starting at full speed. |
| `check_no_device` | Bus check fails step 3 with `no device attached`. |
| `check_invert` | Input inversion fault: fails step 2 naming `inputs_inverted`. |
| `check_dir` | DIR drive-polarity fault: fails step 2 naming `dir_drive_high`. |
| `check_skew` | D+ 50 ns behind D- in device model: fails step 5 naming `D+ and D-`. |
| `check_swapped` | D+/D- swapped in model/pins: fails step 5 naming `swapped`. |
| `check_fifo3` | Disabled FIFO3 room event: fails step 1 naming `FIFO3`. |
| `pins_low` | Alternative pins D+1/D-0/DIR2: mass storage still reads block 0. |
| `pins_high` | Alternative pins D+31/D-30/DIR0: mass storage still reads block 0. |
| `pins_dp_below` | D+17 below D-18, full speed MSC; validates arbitrary adjacent order. |
| `pins_dp_below_ls` | D+17 below D-18, low-speed keyboard typing; validates low-speed J/K swap. |
| `pins_edge` | Pins across BIO15/BIO16 boundary (D+16/D-15/DIR31): MSC works. |
| `pins_apart` | Non-adjacent D+/D- (18/16): core 0 refuses with PINS error 2 / pin-map hint. |

Expected final line for the complete Linux suite: `19/19 passed`. The Rust
stack's bus check and class drivers are described in
`../xous-core/services/usb-bao1x-host/README.md`.

## Simulator and hardware timing notes

* **Reset length.** Configs/reference scripts use a short reset (`reset 20` in
  simulation); `Bao1xHost::reset_20us()` uses ~10.3 ms on real hardware
  (spec >= 10 ms) and sleeps 11 ms before waiting for the reply. Hardware
  also waits ~2.6 s after VBUS rise for stick controllers such as the Lexar
  to settle.
* **Response timeout / NAK.** Hardware waits about 1 ms between NAK retries
  and allows up to 1000 NAKs; simulation uses short cycle waits. Transfer
  error retry budgets are smaller on hardware (3 vs. 24) to fail fast.
* **SOF/suspend.** Hardware devices suspend after ~3 ms without bus activity;
  the service enables SOF during active enumeration/class transfers and
  powers the port down on cleanup. Simulation keeps SOF/frame scheduling
  testable via configs and the host runner.
* **Echo mode and ACK margin.** The polled edge core suppresses
  host-transmitted edges, so core 3 decodes device answers and external
  reference-host traffic only; `usb_bio_host.py --test rx` checks those
  paths. Normal MSC runs show host handshake max ~7.0 bits and `errors=0`,
  and the Rust host suite requires `errors=0` for every case.
* **Trace timing.** Always pass `--sim-timing` to `usb-scripts/usb_trace.py` for
  waveform traces produced by these configs because simulation intentionally
  shortens reset/setup intervals. Use `--sigrok` only when `sigrok-cli` and
  the `usb_signalling`/`usb_packet` decoders are installed.
* **Driven ports.** Each driven config listens on its configured port (5555
  in shipped configs; `usb-scripts/rust_host.py` and `usb-scripts/usb_host_regression.py`
  rewrite the `serve` command per case). Do not run multiple driven sims for
  the same case/port simultaneously; wait for a simulator to exit before
  reusing its port.
