// usb_model.h : USB bus + device model for bio-sim
// ---------------------------------------------------------------------------
// A cycle-stepped model of the USB wiring on the Dabao test fixture plus a
// behavioral USB device on the far end of it.
//
//   BIO pins (D+, D-, DIR)  <->  741T45 level shifter  <->  USB bus  <->  device
//
// The model is stepped once per BIO fclk cycle by the harness. It reads the
// BIO's gpio_out / gpio_dir, resolves the bus (host drive, device drive,
// pull-ups / pull-downs) and returns the gpio_in levels the BIO sees.
//
// Layers:
//   Transmitter / Receiver  line coding (SYNC, NRZI, bit stuffing, EOP) with
//                           configurable clock error, jitter and D+/D- skew
//   Device                  packet + control-transfer engine with a pluggable
//                           Personality (LS keyboard, FS mass storage)
//   RefHost                 a small known-good host (transaction level) used to
//                           validate the device model without any BIO code
//   UsbModel                owns the above, the bus resolution, error checks,
//                           a VCD bus trace and the "usb ..." command interface
//
// Time is kept in fclk cycles (not picoseconds) so that the harness's rounding
// of the fclk period does not leak into the USB bit rates.
// ---------------------------------------------------------------------------
#pragma once

#include <cstdint>
#include <cstdio>
#include <deque>
#include <memory>
#include <random>
#include <string>
#include <vector>

#include "json.hpp"

namespace usbsim {

using Bytes = std::vector<uint8_t>;

enum class Speed : uint8_t { Low, Full };
const char* speed_name(Speed s);

// Levels on the two wires.
struct Wire {
    uint8_t dp = 0, dm = 0;
    bool operator==(const Wire& o) const { return dp == o.dp && dm == o.dm; }
    bool operator!=(const Wire& o) const { return !(*this == o); }
};

// Logical line symbol. J and K map to wire levels according to the speed:
// full speed J = D+ high, low speed J = D- high.
enum class Sym : uint8_t { J, K, SE0, SE1 };
Wire sym_wire(Sym s, Speed spd);
Sym wire_sym(Wire w, Speed spd);

namespace pid {
constexpr uint8_t OUT = 0xE1, IN = 0x69, SOF = 0xA5, SETUP = 0x2D;
constexpr uint8_t DATA0 = 0xC3, DATA1 = 0x4B;
constexpr uint8_t ACK = 0xD2, NAK = 0x5A, STALL = 0x1E, PRE = 0x3C;
}  // namespace pid

const char* pid_name(uint8_t pid);
uint8_t crc5(uint32_t value, int nbits);
uint16_t crc16(const uint8_t* p, size_t n);
Bytes make_token(uint8_t pid, uint8_t addr, uint8_t ep);
Bytes make_sof(uint16_t frame);
Bytes make_data(bool data1, const Bytes& payload);
Bytes make_handshake(uint8_t pid);
// Empty string if the packet is well formed (PID check, length, CRC), else why not.
std::string check_packet(const Bytes& b);
// Lower-case hex, no separators. max > 0 truncates (with a trailing "..").
std::string hex(const Bytes& b, size_t max = 0);
bool parse_hex(const std::string& s, Bytes& out);
std::string describe_packet(const Bytes& b);

// Conversions between fclk cycles and real time.
struct Clock {
    double fclk_hz = 700e6;
    double ns(double n) const { return n * fclk_hz * 1e-9; }
    double us(double u) const { return u * fclk_hz * 1e-6; }
    double to_us(double cyc) const { return cyc * 1e6 / fclk_hz; }
    // Bit period in cycles for a transmitter whose clock is off by `ppm`.
    double bit_cycles(Speed s, double ppm = 0.0) const {
        const double rate = (s == Speed::Full) ? 12e6 : 1.5e6;
        return fclk_hz / (rate * (1.0 + ppm * 1e-6));
    }
};

// SE0 at least this long is a real SE0 (EOP, keep-alive, reset); shorter is a
// transient seen while the two wires cross (between TFST/TLST and TFEOPR/TLEOPR).
double se0_threshold_cycles(const Clock& clk, Speed s);

// ---------------------------------------------------------------------------
// Logging + error accounting shared by the model's parts
// ---------------------------------------------------------------------------
class Log {
public:
    // 0 = errors only, 1 = transfers and bus events, 2 = every packet
    int verbose = 1;
    const Clock* clk = nullptr;
    uint64_t now = 0;
    unsigned errors = 0;
    void msg(int level, const char* who, const char* fmt, ...) __attribute__((format(printf, 4, 5)));
    void error(const char* who, const char* fmt, ...) __attribute__((format(printf, 3, 4)));
};

// ---------------------------------------------------------------------------
// Transmitter: turns packets into timed wire events.
// ---------------------------------------------------------------------------
class Transmitter {
public:
    struct Opts {
        double jitter_cyc = 0.0;  // per-edge uniform +/- jitter
        double skew_cyc = 0.0;    // D+ edges lag D- edges by this much
    };
    struct Result {
        double sop = 0;        // first K
        double eop_start = 0;  // SE0 begins
        double eop_end = 0;    // SE0 -> J
        double release = 0;    // driver off
    };

    void setup(Speed spd, double bit_cyc, Opts o, std::mt19937* rng);
    // Queue a packet whose SYNC starts at t0 (the driver turns on, driving J,
    // one bit earlier). eop_bits is the SE0 width in bit times. stuff_error
    // appends seven ones without a stuffed bit before the EOP.
    Result send(double t0, const Bytes& bytes, double eop_bits = 2.0, bool stuff_error = false);
    // Drive SE0 for `dur` cycles. With then_j, drive J for one bit before
    // releasing (keep-alive / EOP style); otherwise release straight from SE0
    // (bus reset style).
    Result send_se0(double t0, double dur, bool then_j);
    // Apply events that are due. Returns true if oe or out changed.
    bool step(uint64_t now);
    void abort();
    bool idle() const { return head_ >= q_.size() && !oe; }
    double bit() const { return bit_; }

    uint8_t oe = 0;
    Wire out{};

private:
    struct Ev {
        double t;
        uint8_t what;  // 0 = dp, 1 = dm, 2 = oe
        uint8_t v;
    };
    void push(double t, uint8_t what, uint8_t v) { q_.push_back({t, what, v}); }
    void commit();
    double jit();
    // Schedule the wire change from `from` to `to` at time t (with jitter/skew).
    void edge(double t, Sym from, Sym to, bool jitter);

    Speed spd_ = Speed::Full;
    double bit_ = 58.33;
    Opts o_{};
    std::mt19937* rng_ = nullptr;
    std::vector<Ev> q_;
    size_t head_ = 0;
};

// ---------------------------------------------------------------------------
// Receiver: decodes packets from bus changes.
//
// It records the times of differential (J<->K) transitions and converts the
// gaps to bit counts with its own bit period, which is how a real receiver
// with clock recovery behaves for well-formed traffic. SE0 shorter than the
// transient limit is treated as part of a transition.
// ---------------------------------------------------------------------------
struct RxEvent {
    enum class Kind { Packet, Se0 } kind = Kind::Packet;
    Bytes bytes;
    std::string err;   // decode or packet-check failure, empty if fine
    uint64_t sop = 0;  // first K (Packet only)
    uint64_t eop = 0;  // SE0 start
    uint64_t end = 0;  // SE0 end
};

class Receiver {
public:
    void setup(Speed spd, double bit_cyc, double se0_threshold_cyc);
    void resync(uint64_t now, Wire w);
    void feed(uint64_t now, Wire w);
    void poll(uint64_t now);
    // Change the bit period without losing the line state (only between packets).
    void set_bit(double bit_cyc) { bit_ = bit_cyc; }
    bool in_packet() const { return st_ == St::Packet; }
    bool se0() const { return se0_; }
    uint64_t se0_since() const { return se0_start_; }
    uint64_t packet_start() const { return tr_.empty() ? 0 : tr_.front(); }
    bool pending() const { return !out_.empty(); }
    RxEvent pop();

private:
    enum class St { Idle, Packet };
    void finish(uint64_t eop, uint64_t end, const char* why);

    Speed spd_ = Speed::Full;
    double bit_ = 58.33;
    double se0_min_ = 34;
    St st_ = St::Idle;
    int diff_ = -1;        // 1 = J, 0 = K, -1 unknown
    bool exc_ = false;     // bus is in SE0/SE1 after a valid J/K
    uint64_t exc_start_ = 0;
    bool se0_ = false;
    uint64_t se0_start_ = 0;
    std::vector<uint64_t> tr_;
    std::deque<RxEvent> out_;
};

// ---------------------------------------------------------------------------
// Device personalities
// ---------------------------------------------------------------------------
struct Setup {
    uint8_t bmRequestType = 0, bRequest = 0;
    uint16_t wValue = 0, wIndex = 0, wLength = 0;
    static Setup parse(const Bytes& b);
};
std::string describe_setup(const Setup& s);

enum class Hs : uint8_t { Ack, Nak, Stall };

class Personality {
public:
    virtual ~Personality() = default;
    virtual const char* name() const = 0;
    virtual Speed default_speed() const = 0;
    virtual uint8_t ep0_mps() const = 0;
    // GET_DESCRIPTOR. Return false to STALL.
    virtual bool descriptor(uint8_t type, uint8_t index, uint16_t windex, Bytes& out) = 0;
    // Class / vendor requests. For device-to-host requests fill `in`. For
    // host-to-device requests with a data stage this is called once the data
    // has arrived, followed by class_out_data(). Return false to STALL.
    virtual bool class_request(const Setup& s, Bytes& in) = 0;
    virtual void class_out_data(const Setup&, const Bytes&) {}
    virtual void configured(uint8_t cfg, double now_ms) = 0;
    virtual void bus_reset() = 0;
    // Max packet size of a non-control endpoint address, 0 if it doesn't exist.
    virtual uint16_t ep_mps(uint8_t ep_addr) const = 0;
    // IN token on a non-control endpoint. On Ack, `data` is the payload.
    virtual Hs ep_in(uint8_t ep, Bytes& data) = 0;
    // The packet last returned by ep_in() was acknowledged by the host.
    virtual void ep_in_acked(uint8_t ep) = 0;
    // OUT data on a non-control endpoint (already toggle-checked).
    virtual Hs ep_out(uint8_t ep, const Bytes& data) = 0;
    virtual bool halted(uint8_t) const { return false; }
    virtual void set_halt(uint8_t) {}
    virtual void clear_halt(uint8_t) {}
    virtual void tick(double /*now_ms*/) {}
    // Personality-specific "usb ..." commands. Return false if unknown.
    virtual bool command(const std::string&, const std::string&, std::string& reply) {
        reply = "usb err unknown command";
        return false;
    }
    virtual std::string status() const { return ""; }

    Log* log = nullptr;
};

std::unique_ptr<Personality> make_personality(const std::string& kind, const nlohmann::json& cfg);

// ---------------------------------------------------------------------------
// Device: packet layer + control endpoint + personality
// ---------------------------------------------------------------------------
class Device {
public:
    Device(const nlohmann::json& cfg, const Clock& clk, Log& log, std::mt19937& rng);
    void step(uint64_t now, Wire bus);
    void on_bus_change(uint64_t now, Wire bus);
    // The device's pull-up is connected.
    bool pulled_up() const { return attached && powered; }
    Speed speed() const { return spd_; }
    bool command(const std::string& cmd, const std::string& rest, std::string& reply);
    std::string status() const;
    void print_stats() const;

    Transmitter tx;
    bool attached = true;
    bool powered = true;

private:
    enum class Expect { None, SetupData, OutData, Handshake };
    enum class Stage { Idle, DataIn, DataOut, StatusIn, StatusOut };
    struct Fault {
        std::string kind;  // "crc", "noresp", "stuff", "late"
        long nth = -1;     // 1-based response index, or -1 for probabilistic
        double prob = 0.0;
        double bits = 10.0;  // extra delay for "late"
    };

    // "usb set <param> <value>": change a line or timing parameter between
    // packets, so a test can sweep it without restarting the sim.
    bool set_param(const std::string& rest, std::string& reply);
    void check_tx_release(uint64_t now, Wire bus);
    void power_down();
    void bus_reset();
    void frame_marker(uint64_t t);
    void handle_packet(const RxEvent& ev);
    void handle_token(const RxEvent& ev, uint8_t p, uint8_t ep);
    void handle_data(const RxEvent& ev, uint8_t p, const Bytes& payload);
    void respond(const RxEvent& ev, const Bytes& pkt, bool expect_handshake);
    void acked(uint8_t ep);
    // control endpoint
    bool request(const Setup& s, Bytes& in);
    bool std_request(const Setup& s, Bytes& in);
    void ctl_setup(const Bytes& payload);
    Hs ctl_in(Bytes& data);
    void ctl_in_acked();
    Hs ctl_out(const Bytes& payload);
    void ctl_stall(const char* why);
    void finish_status();
    const char* stage_name() const;

    const Clock& clk_;
    Log& log_;
    std::mt19937& rng_;
    std::unique_ptr<Personality> fn_;
    Speed spd_;
    double bit_;  // device bit period, cycles
    Receiver rx_;
    uint64_t now_ = 0;

    // parameters
    double ppm_ = 0.0;
    Transmitter::Opts tx_opts_{};
    double resp_delay_bits_ = 3.0, resp_delay_max_bits_ = 3.0;
    double hs_timeout_bits_ = 16.0;
    double eop_bits_ = 2.0;
    bool require_reset_ = true;
    double reset_detect_cyc_ = 0, suspend_cyc_ = 0;
    std::vector<Fault> faults_;
    long resp_index_ = 0;

    // USB state
    bool was_on_ = false, tx_was_on_ = false;
    uint8_t addr_ = 0, pending_addr_ = 0, config_ = 0;
    bool addr_pending_ = false, remote_wakeup_ = false;
    bool reset_seen_ = false, in_reset_ = false, warned_no_reset_ = false;
    bool suspended_ = false;
    uint64_t last_activity_ = 0;
    bool toggle_in_[16] = {}, toggle_out_[16] = {};
    struct PendingIn {
        bool valid = false;
        Bytes data;
    } pend_[16];

    // packet-level expectation after a token / our data packet
    Expect expect_ = Expect::None;
    bool foreign_token_ = false;  // the last packet was a token for another address
    uint8_t exp_ep_ = 0;
    double exp_deadline_ = 0;
    double our_eop_end_ = 0;   // end of our last packet, for host response timing
    double last_eop_end_ = 0;  // end of the last packet on the bus (either side)
    uint64_t token_end_ = 0;
    uint8_t last_in_ep_ = 0;

    // control transfer state
    Stage stage_ = Stage::Idle;
    Setup setup_{};
    bool ctl_stalled_ = false;
    Bytes ctl_in_;
    size_t ctl_pos_ = 0, ctl_chunk_ = 0;
    bool ctl_need_zlp_ = false;
    Bytes ctl_out_;

    // statistics
    struct Stats {
        unsigned pkts_rx = 0, pkts_tx = 0, bad_rx = 0, tokens_ignored = 0;
        unsigned setups = 0, sofs = 0, keepalives = 0, resets = 0;
        unsigned hs_timeouts = 0, hs_late = 0, suspends = 0, toggle_dups = 0;
        double host_resp_min = 1e9, host_resp_max = 0;
        unsigned host_resp_n = 0;
        double frame_iv_min = 1e18, frame_iv_max = 0;
        uint64_t last_frame = 0;
        bool have_frame = false;
    } st_;
};

// ---------------------------------------------------------------------------
// RefHost: transaction-level reference host for testing the device model
// ---------------------------------------------------------------------------
class RefHost {
public:
    RefHost(const Clock& clk, Log& log);
    void set_speed(Speed s);
    Speed speed() const { return spd_; }
    void step(uint64_t now, Wire bus);
    void on_bus_change(uint64_t now, Wire bus);

    // Start an operation; false (with reply) if it can't start.
    bool start_reset(double us, std::string& reply);
    bool start_xact(const std::string& kind, uint8_t addr, uint8_t ep, int toggle, const Bytes& data,
                    std::string& reply);
    void set_sof(bool on);
    // Gap before each of our packets (token -> DATA, DATA -> ACK, and after
    // any EOP on the bus) and how long to wait for a response, in bit times.
    // 3 and 18 are in spec; other values exist to test the checkers.
    void set_timing(double ipd_bits, double timeout_bits);
    bool busy() const { return op_ != Op::None; }
    const std::string& result() const { return result_; }

    Transmitter tx;

private:
    enum class Op { None, Reset, Xact };
    enum class Step { Token, Wait, Ack };
    void check_tx_release(uint64_t now, Wire bus);
    bool frame_allowed() const;
    // Earliest SOP for our next packet: now, and at least ipd_bits_ after the
    // last EOP on the bus (the minimum inter-packet delay is 2).
    double next_sop() const;
    void send_frame();
    void xact_step();
    void handle_resp(const RxEvent& ev);
    void finish(const std::string& r);
    double xact_estimate() const;

    const Clock& clk_;
    Log& log_;
    Speed spd_ = Speed::Full;
    double bit_ = 58.33;
    double ipd_bits_ = 3.0, timeout_bits_ = 18.0;
    Receiver rx_;
    uint64_t now_ = 0;
    bool tx_was_on_ = false;

    Op op_ = Op::None;
    std::string result_;

    // transaction
    std::string kind_;
    uint8_t addr_ = 0, ep_ = 0;
    int toggle_ = 0;
    Bytes data_;
    Step step_ = Step::Token;
    double wait_deadline_ = 0;
    double ref_eop_ = 0;  // end of our last packet, for device response timing
    double bus_eop_ = 0;  // end of the last packet on the bus, either side
    std::string pending_result_;

    // frames: SOF at full speed, keep-alive EOP at low speed
    bool sof_on_ = false;
    double next_frame_ = 0;
    uint16_t frame_ = 0;
};

// ---------------------------------------------------------------------------
// VCD writer for the bus trace (timescale 1 ps)
// ---------------------------------------------------------------------------
class Vcd {
public:
    ~Vcd();
    bool open(const std::string& path, const std::vector<std::string>& names, double fclk_hz);
    void set(uint64_t cyc, size_t idx, uint8_t v);
    void close();

private:
    FILE* f_ = nullptr;
    double ps_per_cyc_ = 1.0;
    uint64_t last_ps_ = 0;
    std::vector<uint8_t> val_;
};

// ---------------------------------------------------------------------------
// UsbModel: the part the harness talks to
// ---------------------------------------------------------------------------
class UsbModel {
public:
    UsbModel(const nlohmann::json& cfg, double fclk_hz);
    ~UsbModel();

    // Called once per fclk cycle. Returns gpio_in with the D+/D- bits updated.
    uint32_t step(uint64_t cycle, uint32_t gpio_out, uint32_t gpio_dir, uint32_t gpio_in);

    struct CmdResult {
        std::string reply;
        bool wait = false;  // run the sim until command_done(), then use command_result()
    };
    CmdResult command(const std::string& line);
    bool command_done() const;
    std::string command_result() const;
    void summary() const;
    unsigned errors() const { return log_.errors; }

private:
    struct HostDrive {
        uint8_t oe = 0;
        Wire w{};
    };
    struct Episode {
        const char* what;
        bool active = false;
        unsigned count = 0;
        uint64_t cycles = 0;
    };
    uint8_t pin_level(uint32_t out, uint32_t dir, int pin) const;
    void episode(Episode& e, bool cond);

    Clock clk_;
    Log log_;
    std::mt19937 rng_;
    std::unique_ptr<Device> dev_;
    std::unique_ptr<RefHost> host_;
    Vcd vcd_;
    bool tracing_ = false;

    // pins and fixture
    int pin_dp_ = 18, pin_dm_ = 17, pin_dir_ = 23, pin_pwr_ = 19;
    int dir_drive_level_ = 0, pwr_on_level_ = 0;
    // -1: device power follows the modeled PWR pin (legacy configs);
    //  0/1: explicit out-of-band power state set by "usb power off|on"
    int power_override_ = -1;
    std::vector<HostDrive> host_hist_;  // 741T45 A->B delay line
    std::vector<Wire> bus_hist_;        // 741T45 B->A delay line
    size_t hist_pos_ = 0;

    // bus state
    Wire bus_{};
    bool first_ = true;
    uint64_t now_ = 0;
    uint64_t wait_end_ = 0;
    bool host_cmd_ = false;  // the pending command's result comes from the RefHost
    double host_ipd_bits_ = 3.0, host_timeout_bits_ = 18.0;

    // fixture error tracking (episodes, not cycles)
    Episode bus_fight_{"bus contention: host and device both driving"};
    Episode bside_fight_{"level shifter contention: BIO driving D+/D- while DIR = receive"};
    Episode se1_drive_{"host driving SE1 onto the bus"};
};

}  // namespace usbsim
