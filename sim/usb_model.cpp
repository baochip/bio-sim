// usb_model.cpp : USB bus + device model for bio-sim (see usb_model.h)
#include "usb_model.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdarg>
#include <cstring>
#include <map>
#include <sstream>
#include <stdexcept>

namespace usbsim {

using nlohmann::json;

// ===========================================================================
// Packet helpers
// ===========================================================================
const char* speed_name(Speed s) { return s == Speed::Full ? "full" : "low"; }

Wire sym_wire(Sym s, Speed spd) {
    switch (s) {
    case Sym::J:
        return spd == Speed::Full ? Wire{1, 0} : Wire{0, 1};
    case Sym::K:
        return spd == Speed::Full ? Wire{0, 1} : Wire{1, 0};
    case Sym::SE0:
        return Wire{0, 0};
    case Sym::SE1:
        break;
    }
    return Wire{1, 1};
}

Sym wire_sym(Wire w, Speed spd) {
    if (w.dp && w.dm) return Sym::SE1;
    if (!w.dp && !w.dm) return Sym::SE0;
    const bool j = (spd == Speed::Full) ? w.dp : w.dm;
    return j ? Sym::J : Sym::K;
}

const char* pid_name(uint8_t p) {
    switch (p) {
    case pid::OUT: return "OUT";
    case pid::IN: return "IN";
    case pid::SOF: return "SOF";
    case pid::SETUP: return "SETUP";
    case pid::DATA0: return "DATA0";
    case pid::DATA1: return "DATA1";
    case 0x87: return "DATA2";
    case 0x0F: return "MDATA";
    case pid::ACK: return "ACK";
    case pid::NAK: return "NAK";
    case pid::STALL: return "STALL";
    case 0x96: return "NYET";
    case pid::PRE: return "PRE";
    case 0x78: return "SPLIT";
    case 0xB4: return "PING";
    default: return "?";
    }
}

// USB token CRC: x^5 + x^2 + 1 over the field LSB first, seeded with ones and
// inverted on output. The result is sent LSB first after the field.
uint8_t crc5(uint32_t value, int nbits) {
    uint8_t crc = 0x1F;
    for (int i = 0; i < nbits; i++) {
        const uint8_t bit = (value >> i) & 1;
        crc = ((crc ^ bit) & 1) ? (uint8_t)((crc >> 1) ^ 0x14) : (uint8_t)(crc >> 1);
    }
    return crc ^ 0x1F;
}

// USB data CRC: x^16 + x^15 + x^2 + 1, reflected, seeded with ones, inverted.
uint16_t crc16(const uint8_t* p, size_t n) {
    uint16_t crc = 0xFFFF;
    for (size_t i = 0; i < n; i++) {
        crc ^= p[i];
        for (int k = 0; k < 8; k++) crc = (crc & 1) ? (uint16_t)((crc >> 1) ^ 0xA001) : (uint16_t)(crc >> 1);
    }
    return crc ^ 0xFFFF;
}

static Bytes make_token11(uint8_t p, uint16_t field) {
    uint16_t v = field & 0x7FF;
    v |= (uint16_t)(crc5(v, 11) << 11);
    return Bytes{p, (uint8_t)(v & 0xFF), (uint8_t)(v >> 8)};
}

Bytes make_token(uint8_t p, uint8_t addr, uint8_t ep) {
    return make_token11(p, (uint16_t)((addr & 0x7F) | ((ep & 0x0F) << 7)));
}

Bytes make_sof(uint16_t frame) { return make_token11(pid::SOF, frame); }

Bytes make_data(bool data1, const Bytes& payload) {
    Bytes b;
    b.reserve(payload.size() + 3);
    b.push_back(data1 ? pid::DATA1 : pid::DATA0);
    b.insert(b.end(), payload.begin(), payload.end());
    const uint16_t c = crc16(payload.data(), payload.size());
    b.push_back((uint8_t)(c & 0xFF));
    b.push_back((uint8_t)(c >> 8));
    return b;
}

Bytes make_handshake(uint8_t p) { return Bytes{p}; }

std::string check_packet(const Bytes& b) {
    if (b.empty()) return "empty packet";
    const uint8_t p = b[0];
    if (((p >> 4) ^ 0x0F) != (p & 0x0F)) return "PID check field error";
    char buf[64];
    switch (p) {
    case pid::OUT:
    case pid::IN:
    case pid::SETUP:
    case pid::SOF: {
        if (b.size() != 3) {
            snprintf(buf, sizeof buf, "token length %zu (want 3)", b.size());
            return buf;
        }
        const uint16_t v = (uint16_t)(b[1] | (b[2] << 8));
        if (crc5(v & 0x7FF, 11) != (v >> 11)) return "CRC5 error";
        return "";
    }
    case pid::DATA0:
    case pid::DATA1: {
        if (b.size() < 3) return "data packet too short";
        const size_t n = b.size() - 3;
        const uint16_t c = crc16(b.data() + 1, n);
        if (b[b.size() - 2] != (c & 0xFF) || b[b.size() - 1] != (c >> 8)) return "CRC16 error";
        return "";
    }
    case pid::ACK:
    case pid::NAK:
    case pid::STALL:
    case pid::PRE:
        if (b.size() != 1) {
            snprintf(buf, sizeof buf, "%s length %zu (want 1)", pid_name(p), b.size());
            return buf;
        }
        return "";
    default:
        snprintf(buf, sizeof buf, "unsupported PID %s (0x%02x)", pid_name(p), p);
        return buf;
    }
}

std::string hex(const Bytes& b, size_t max) {
    static const char* d = "0123456789abcdef";
    const size_t n = (max && b.size() > max) ? max : b.size();
    std::string s;
    s.reserve(2 * n + 2);
    for (size_t i = 0; i < n; i++) {
        s += d[b[i] >> 4];
        s += d[b[i] & 15];
    }
    if (n < b.size()) s += "..";
    return s;
}

bool parse_hex(const std::string& s, Bytes& out) {
    out.clear();
    int nib = -1;
    for (char c : s) {
        int v;
        if (c >= '0' && c <= '9') v = c - '0';
        else if (c >= 'a' && c <= 'f') v = c - 'a' + 10;
        else if (c >= 'A' && c <= 'F') v = c - 'A' + 10;
        else if (c == ' ' || c == '\t' || c == ':' || c == ',' || c == '_') continue;
        else return false;
        if (nib < 0) nib = v;
        else {
            out.push_back((uint8_t)((nib << 4) | v));
            nib = -1;
        }
    }
    return nib < 0;
}

std::string describe_packet(const Bytes& b) {
    if (b.empty()) return "(empty)";
    char buf[160];
    const uint8_t p = b[0];
    switch (p) {
    case pid::OUT:
    case pid::IN:
    case pid::SETUP:
        if (b.size() >= 3) {
            snprintf(buf, sizeof buf, "%s addr=%d ep=%d", pid_name(p), b[1] & 0x7F, (b[1] >> 7) | ((b[2] & 7) << 1));
            return buf;
        }
        break;
    case pid::SOF:
        if (b.size() >= 3) {
            snprintf(buf, sizeof buf, "SOF frame=%d", (b[1] | (b[2] << 8)) & 0x7FF);
            return buf;
        }
        break;
    case pid::DATA0:
    case pid::DATA1:
        if (b.size() >= 3) {
            const Bytes pl(b.begin() + 1, b.end() - 2);
            snprintf(buf, sizeof buf, "%s len=%zu %s", pid_name(p), pl.size(), hex(pl, 24).c_str());
            return buf;
        }
        break;
    default:
        break;
    }
    snprintf(buf, sizeof buf, "%s [%s]", pid_name(p), hex(b, 24).c_str());
    return buf;
}

double se0_threshold_cycles(const Clock& clk, Speed s) {
    // FS: TFST 14 ns .. TFEOPR 82 ns. LS: TLST 210 ns .. TLEOPR 670 ns.
    return s == Speed::Full ? clk.ns((14.0 + 82.0) / 2) : clk.ns((210.0 + 670.0) / 2);
}

// ===========================================================================
// Log
// ===========================================================================
void Log::msg(int level, const char* who, const char* fmt, ...) {
    if (level > verbose) return;
    char buf[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    printf("[usb %12.3f us] %-4s %s\n", clk ? clk->to_us((double)now) : 0.0, who, buf);
}

void Log::error(const char* who, const char* fmt, ...) {
    errors++;
    char buf[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    printf("[usb %12.3f us] %-4s ERROR %s\n", clk ? clk->to_us((double)now) : 0.0, who, buf);
}

// ===========================================================================
// Transmitter
// ===========================================================================
void Transmitter::setup(Speed spd, double bit_cyc, Opts o, std::mt19937* rng) {
    spd_ = spd;
    bit_ = bit_cyc;
    o_ = o;
    rng_ = rng;
    abort();
}

void Transmitter::abort() {
    q_.clear();
    head_ = 0;
    oe = 0;
    out = sym_wire(Sym::J, spd_);
}

double Transmitter::jit() {
    if (!rng_ || o_.jitter_cyc <= 0) return 0.0;
    return std::uniform_real_distribution<double>(-o_.jitter_cyc, o_.jitter_cyc)(*rng_);
}

void Transmitter::edge(double t, Sym from, Sym to, bool jitter) {
    const Wire a = sym_wire(from, spd_), b = sym_wire(to, spd_);
    const double j = jitter ? jit() : 0.0;
    if (a.dp != b.dp) push(t + j + o_.skew_cyc, 0, b.dp);
    if (a.dm != b.dm) push(t + j, 1, b.dm);
}

void Transmitter::commit() {
    std::stable_sort(q_.begin() + (long)head_, q_.end(), [](const Ev& a, const Ev& b) { return a.t < b.t; });
}

Transmitter::Result Transmitter::send(double t0, const Bytes& bytes, double eop_bits, bool stuff_error) {
    // SYNC (seven zeros and a one) then the data LSB first with bit stuffing.
    // The one that ends SYNC counts toward the first run of ones.
    std::vector<uint8_t> bits(7, 0);
    bits.push_back(1);
    int ones = 1;
    for (uint8_t byte : bytes) {
        for (int i = 0; i < 8; i++) {
            const uint8_t b = (byte >> i) & 1;
            bits.push_back(b);
            if (b) {
                if (++ones == 6) {
                    bits.push_back(0);
                    ones = 0;
                }
            } else {
                ones = 0;
            }
        }
    }
    if (stuff_error)
        for (int i = 0; i < 7; i++) bits.push_back(1);

    // Turn the driver on half a bit early, driving the idle state. A whole
    // bit early would overlap the J that ends the other side's EOP when the
    // answer comes at the shortest turnaround (2 bits) from a fast clock.
    const Wire j = sym_wire(Sym::J, spd_);
    push(t0 - bit_ / 2, 2, 1);
    push(t0 - bit_ / 2, 0, j.dp);
    push(t0 - bit_ / 2, 1, j.dm);

    // NRZI: a zero is a transition, a one is no change.
    Sym level = Sym::J;
    double t = t0;
    for (uint8_t b : bits) {
        if (b == 0) {
            const Sym next = (level == Sym::J) ? Sym::K : Sym::J;
            edge(t, level, next, true);
            level = next;
        }
        t += bit_;
    }
    Result r;
    r.sop = t0;
    r.eop_start = t;
    edge(t, level, Sym::SE0, true);
    r.eop_end = t + eop_bits * bit_;
    edge(r.eop_end, Sym::SE0, Sym::J, false);
    r.release = r.eop_end + bit_;
    push(r.release, 2, 0);
    commit();
    return r;
}

Transmitter::Result Transmitter::send_se0(double t0, double dur, bool then_j) {
    push(t0, 2, 1);
    push(t0, 0, 0);
    push(t0, 1, 0);
    Result r;
    r.sop = r.eop_start = t0;
    r.eop_end = t0 + dur;
    if (then_j) {
        const Wire j = sym_wire(Sym::J, spd_);
        push(r.eop_end, 0, j.dp);
        push(r.eop_end, 1, j.dm);
        r.release = r.eop_end + bit_;
    } else {
        r.release = r.eop_end;
    }
    push(r.release, 2, 0);
    commit();
    return r;
}

bool Transmitter::step(uint64_t now) {
    bool changed = false;
    const double tn = (double)now;
    while (head_ < q_.size() && q_[head_].t <= tn) {
        const Ev& e = q_[head_++];
        switch (e.what) {
        case 0: out.dp = e.v; break;
        case 1: out.dm = e.v; break;
        default: oe = e.v; break;
        }
        changed = true;
    }
    if (head_ > 0 && head_ == q_.size()) {
        q_.clear();
        head_ = 0;
    }
    return changed;
}

// ===========================================================================
// Receiver
// ===========================================================================
void Receiver::setup(Speed spd, double bit_cyc, double se0_threshold_cyc) {
    spd_ = spd;
    bit_ = bit_cyc;
    se0_min_ = se0_threshold_cyc;
    out_.clear();
    resync(0, sym_wire(Sym::J, spd));
}

void Receiver::resync(uint64_t now, Wire w) {
    st_ = St::Idle;
    tr_.clear();
    const Sym s = wire_sym(w, spd_);
    // Coming up in the middle of an SE0 (a bus reset, say) must look exactly
    // like having watched it start, or its end is never seen.
    exc_ = (s == Sym::SE0 || s == Sym::SE1);
    exc_start_ = now;
    se0_ = (s == Sym::SE0);
    se0_start_ = now;
    diff_ = (s == Sym::J) ? 1 : (s == Sym::K) ? 0 : -1;
}

void Receiver::feed(uint64_t now, Wire w) {
    const Sym s = wire_sym(w, spd_);
    if (s == Sym::SE0 || s == Sym::SE1) {
        if (!exc_) {
            exc_ = true;
            exc_start_ = now;
        }
        if (s == Sym::SE0) {
            if (!se0_) {
                se0_ = true;
                se0_start_ = now;
            }
        } else {
            se0_ = false;
        }
        return;
    }
    const int d = (s == Sym::J) ? 1 : 0;
    uint64_t t = now;
    if (exc_) {
        exc_ = false;
        const bool real_se0 = se0_ && (double)(now - se0_start_) >= se0_min_;
        se0_ = false;
        if (real_se0) {
            if (st_ == St::Packet) {
                finish(se0_start_, now, nullptr);
            } else {
                RxEvent ev;
                ev.kind = RxEvent::Kind::Se0;
                ev.eop = se0_start_;
                ev.end = now;
                out_.push_back(ev);
            }
            diff_ = d;
            if (d == 0) {  // K straight after SE0: treat as the start of a packet
                st_ = St::Packet;
                tr_.assign(1, now);
            }
            return;
        }
        // A short excursion is part of a transition: put it in the middle.
        t = exc_start_ + (now - exc_start_) / 2;
    }
    if (d == diff_) return;
    const int prev = diff_;
    diff_ = d;
    if (st_ == St::Idle) {
        if (d == 0 && prev == 1) {
            st_ = St::Packet;
            tr_.assign(1, t);
        }
        return;
    }
    tr_.push_back(t);
}

void Receiver::poll(uint64_t now) {
    if (st_ != St::Packet || se0_ || tr_.empty()) return;
    // Valid traffic never goes more than 7 bit times without a transition.
    if ((double)(now - tr_.back()) > 16.0 * bit_) finish(now, now, "no EOP (bus stopped toggling)");
}

void Receiver::finish(uint64_t eop, uint64_t end, const char* why) {
    RxEvent ev;
    ev.kind = RxEvent::Kind::Packet;
    ev.sop = tr_.front();
    ev.eop = eop;
    ev.end = end;
    std::string err = why ? why : "";
    char buf[96];

    // Transition gaps -> NRZI-decoded bits. A transition starts a '0' cell and
    // every further bit cell without a transition is a '1'.
    std::vector<uint8_t> bits;
    bits.reserve(tr_.size() * 2 + 16);
    bits.push_back(0);
    for (size_t i = 1; i < tr_.size(); i++) {
        const double g = (double)(tr_[i] - tr_[i - 1]) / bit_;
        const long n = std::lround(g);
        if (n < 1) {
            if (err.empty()) {
                snprintf(buf, sizeof buf, "glitch (transitions %.2f bit times apart)", g);
                err = buf;
            }
            continue;
        }
        for (long k = 1; k < n; k++) bits.push_back(1);
        bits.push_back(0);
    }
    const long tail = std::lround(((double)eop - (double)tr_.back()) / bit_);
    if (tail > 64 && err.empty()) err = "no EOP within 64 bit times of the last transition";
    for (long k = 1; k < std::min(tail, 64L); k++) bits.push_back(1);

    // SYNC: a run of zeros (KJKJ...) ending with a one (KK).
    size_t i = 0;
    while (i < bits.size() && bits[i] == 0) i++;
    if (i >= bits.size()) {
        if (err.empty()) err = "no SYNC";
    } else if (i < 3 && err.empty()) {
        snprintf(buf, sizeof buf, "short SYNC (%zu zero bits)", i);
        err = buf;
    }
    i++;

    // Remove stuffed bits and pack LSB first.
    Bytes bytes;
    uint8_t cur = 0;
    int nb = 0, ones = 1;
    for (; i < bits.size(); i++) {
        const uint8_t b = bits[i];
        if (ones == 6) {
            if (b) {
                if (err.empty()) err = "bit stuffing error (7 ones)";
                break;
            }
            ones = 0;
            continue;
        }
        ones = b ? ones + 1 : 0;
        cur |= (uint8_t)(b << nb);
        if (++nb == 8) {
            bytes.push_back(cur);
            cur = 0;
            nb = 0;
        }
    }
    if (nb != 0 && err.empty()) {
        snprintf(buf, sizeof buf, "not byte aligned (%d extra bits)", nb);
        err = buf;
    }
    ev.bytes = std::move(bytes);
    if (err.empty()) err = check_packet(ev.bytes);
    ev.err = err;
    out_.push_back(std::move(ev));
    st_ = St::Idle;
    tr_.clear();
}

RxEvent Receiver::pop() {
    RxEvent ev = std::move(out_.front());
    out_.pop_front();
    return ev;
}

// ===========================================================================
// Setup packets
// ===========================================================================
Setup Setup::parse(const Bytes& b) {
    Setup s;
    if (b.size() < 8) return s;
    s.bmRequestType = b[0];
    s.bRequest = b[1];
    s.wValue = (uint16_t)(b[2] | (b[3] << 8));
    s.wIndex = (uint16_t)(b[4] | (b[5] << 8));
    s.wLength = (uint16_t)(b[6] | (b[7] << 8));
    return s;
}

std::string describe_setup(const Setup& s) {
    static const char* std_names[] = {"GET_STATUS",     "CLEAR_FEATURE", "?",           "SET_FEATURE",
                                      "?",              "SET_ADDRESS",   "GET_DESCRIPTOR", "SET_DESCRIPTOR",
                                      "GET_CONFIGURATION", "SET_CONFIGURATION", "GET_INTERFACE", "SET_INTERFACE",
                                      "SYNCH_FRAME"};
    static const char* desc_names[] = {"?",         "DEVICE",           "CONFIGURATION", "STRING",
                                       "INTERFACE", "ENDPOINT",         "DEVICE_QUALIFIER",
                                       "OTHER_SPEED_CONFIGURATION"};
    char buf[200];
    const int type = (s.bmRequestType >> 5) & 3;
    std::string name;
    if (type == 0 && s.bRequest < 13) {
        name = std_names[s.bRequest];
        if (s.bRequest == 6) {
            const int dt = s.wValue >> 8;
            if (dt < 8) name += std::string("(") + desc_names[dt] + ")";
            else if (dt == 0x21) name += "(HID)";
            else if (dt == 0x22) name += "(HID_REPORT)";
        }
    } else if (type == 1) {
        static const std::map<int, const char*> cls = {{0x01, "GET_REPORT"}, {0x02, "GET_IDLE"},
                                                       {0x03, "GET_PROTOCOL"}, {0x09, "SET_REPORT"},
                                                       {0x0A, "SET_IDLE"}, {0x0B, "SET_PROTOCOL"},
                                                       {0xFE, "GET_MAX_LUN"}, {0xFF, "BULK_ONLY_RESET"}};
        auto it = cls.find(s.bRequest);
        name = std::string("class ") + (it != cls.end() ? it->second : "?");
    } else {
        name = type == 2 ? "vendor" : "?";
    }
    snprintf(buf, sizeof buf, "%s [%02x %02x wValue=%04x wIndex=%04x wLength=%u]", name.c_str(), s.bmRequestType,
             s.bRequest, s.wValue, s.wIndex, s.wLength);
    return buf;
}

// ===========================================================================
// Personalities
// ===========================================================================
static Bytes string_desc(const std::string& s) {
    Bytes d;
    d.push_back((uint8_t)(2 + 2 * s.size()));
    d.push_back(3);
    for (char c : s) {
        d.push_back((uint8_t)c);
        d.push_back(0);
    }
    return d;
}

static const Bytes kLangIds = {0x04, 0x03, 0x09, 0x04};  // en-US

static std::string unescape(const std::string& s) {
    std::string o;
    for (size_t i = 0; i < s.size(); i++) {
        if (s[i] != '\\' || i + 1 >= s.size()) {
            o += s[i];
            continue;
        }
        const char c = s[++i];
        switch (c) {
        case 'n': o += '\n'; break;
        case 'r': o += '\r'; break;
        case 't': o += '\t'; break;
        case 'b': o += '\b'; break;
        case 'e': o += '\x1b'; break;
        case 's': o += ' '; break;
        default: o += c; break;
        }
    }
    return o;
}

// ASCII -> HID boot keyboard usage (+ left shift). False if not typeable.
static bool ascii_to_hid(char c, uint8_t& mod, uint8_t& key) {
    mod = 0;
    if (c >= 'a' && c <= 'z') {
        key = (uint8_t)(0x04 + (c - 'a'));
        return true;
    }
    if (c >= 'A' && c <= 'Z') {
        mod = 0x02;
        key = (uint8_t)(0x04 + (c - 'A'));
        return true;
    }
    if (c >= '1' && c <= '9') {
        key = (uint8_t)(0x1E + (c - '1'));
        return true;
    }
    if (c == '0') {
        key = 0x27;
        return true;
    }
    static const char* plain = "\n\x1b\b\t -=[]\\;'`,./";
    static const uint8_t plain_key[] = {0x28, 0x29, 0x2A, 0x2B, 0x2C, 0x2D, 0x2E, 0x2F,
                                        0x30, 0x31, 0x33, 0x34, 0x35, 0x36, 0x37, 0x38};
    static const char* shifted = "_+{}|:\"~<>?!@#$%^&*()";
    static const uint8_t shifted_key[] = {0x2D, 0x2E, 0x2F, 0x30, 0x31, 0x33, 0x34, 0x35, 0x36, 0x37, 0x38,
                                          0x1E, 0x1F, 0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27};
    if (const char* p = c ? strchr(plain, c) : nullptr) {
        key = plain_key[p - plain];
        return true;
    }
    if (const char* p = c ? strchr(shifted, c) : nullptr) {
        mod = 0x02;
        key = shifted_key[p - shifted];
        return true;
    }
    if (c == '\r') {
        key = 0x28;
        return true;
    }
    return false;
}

// Best-effort reverse mapping, for log messages only.
static std::string hid_report_text(const Bytes& r) {
    if (r.size() < 8) return "?";
    std::string keys;
    for (int i = 2; i < 8; i++) {
        if (!r[i]) continue;
        const uint8_t k = r[i];
        bool found = false;
        for (int c = 1; c < 127 && !found; c++) {
            uint8_t m, kk;
            if (ascii_to_hid((char)c, m, kk) && kk == k && ((m & 0x02) != 0) == ((r[0] & 0x22) != 0)) {
                if (c == '\n') keys += "\\n";
                else if (c == '\b') keys += "\\b";
                else if (c == '\t') keys += "\\t";
                else if (c == 0x1b) keys += "\\e";
                else keys += (char)c;
                found = true;
            }
        }
        if (!found) {
            char b[12];
            snprintf(b, sizeof b, "<%02x>", k);
            keys += b;
        }
    }
    if (keys.empty()) return r[0] ? "modifiers only" : "release";
    return "'" + keys + "'";
}

// ---------------------------------------------------------------------------
// Low speed HID keyboard, modelled on the reference keyboard in PINOUT.md
// (VID 1c4f PID 0002 "SEM" / "HCT Keyboard"). Interface 0 is a boot keyboard
// on EP 0x81, interface 1 a system/consumer control collection on EP 0x82.
// The report descriptors are the standard boot keyboard descriptor and a
// small consumer/system one, so their lengths differ from the real device's.
// ---------------------------------------------------------------------------
class Keyboard : public Personality {
public:
    explicit Keyboard(const json& cfg) {
        type_text_ = unescape(cfg.value("type_text", std::string("")));
        start_ms_ = cfg.value("start_ms", 0.0);
        interval_ms_ = cfg.value("interval_ms", 0.0);
    }
    const char* name() const override { return "keyboard"; }
    Speed default_speed() const override { return Speed::Low; }
    uint8_t ep0_mps() const override { return 8; }

    bool descriptor(uint8_t type, uint8_t index, uint16_t windex, Bytes& out) override {
        switch (type) {
        case 1:
            out = {0x12, 0x01, 0x10, 0x01, 0x00, 0x00, 0x00, 0x08, 0x4F,
                   0x1C, 0x02, 0x00, 0x10, 0x01, 0x01, 0x02, 0x00, 0x01};
            return true;
        case 2:
            if (index != 0) return false;
            out = config();
            return true;
        case 3:
            if (index == 0) out = kLangIds;
            else if (index == 1) out = string_desc("SEM");
            else if (index == 2) out = string_desc("HCT Keyboard");
            else return false;
            return true;
        case 0x21:
            if (windex > 1) return false;
            out = hid_desc(windex);
            return true;
        case 0x22:
            if (windex == 0) out = kBootReport;
            else if (windex == 1) out = kSysReport;
            else return false;
            return true;
        default:
            return false;  // no device qualifier: this is a USB 1.1 device
        }
    }

    bool class_request(const Setup& s, Bytes& in) override {
        switch (s.bmRequestType << 8 | s.bRequest) {
        case 0x210A:  // SET_IDLE
            idle_ = (uint8_t)(s.wValue >> 8);
            return true;
        case 0xA102:  // GET_IDLE
            in = {idle_};
            return true;
        case 0x210B:  // SET_PROTOCOL
            protocol_ = (uint8_t)(s.wValue & 1);
            return true;
        case 0xA103:  // GET_PROTOCOL
            in = {protocol_};
            return true;
        case 0x2109:  // SET_REPORT (LED output report)
            return true;
        case 0xA101:  // GET_REPORT
            in = last_report_;
            return true;
        default:
            return false;
        }
    }

    void class_out_data(const Setup& s, const Bytes& d) override {
        if (s.bRequest == 0x09 && !d.empty()) {
            leds_ = d[0];
            log->msg(1, "kbd", "LEDs <- %02x (num=%d caps=%d scroll=%d)", leds_, leds_ & 1, (leds_ >> 1) & 1,
                     (leds_ >> 2) & 1);
        }
    }

    void configured(uint8_t cfg, double now_ms) override {
        if (cfg && !typed_ && !type_text_.empty()) {
            typed_ = true;
            const size_t n = schedule(type_text_, now_ms + start_ms_);
            log->msg(1, "kbd", "configured; typing %zu reports", n);
        }
    }

    void bus_reset() override {
        queue_.clear();
        protocol_ = 1;
        idle_ = 0;
    }

    uint16_t ep_mps(uint8_t ep) const override { return (ep == 0x81 || ep == 0x82) ? 8 : 0; }

    Hs ep_in(uint8_t ep, Bytes& data) override {
        if (ep != 1 || queue_.empty()) return Hs::Nak;
        data = queue_.front();
        return Hs::Ack;
    }

    void ep_in_acked(uint8_t ep) override {
        if (ep != 1 || queue_.empty()) return;
        last_report_ = queue_.front();
        queue_.pop_front();
        sent_++;
        log->msg(1, "kbd", "report delivered %s %s (%zu left)", hex(last_report_).c_str(),
                 hid_report_text(last_report_).c_str(), queue_.size() + scheduled_.size());
    }

    Hs ep_out(uint8_t, const Bytes&) override { return Hs::Stall; }

    void tick(double now_ms) override {
        while (!scheduled_.empty() && scheduled_.front().first <= now_ms) {
            queue_.push_back(scheduled_.front().second);
            scheduled_.pop_front();
        }
    }

    bool command(const std::string& cmd, const std::string& rest, std::string& reply) override {
        if (cmd == "type") {
            const size_t n = schedule(unescape(rest), -1.0);
            reply = "usb ok queued " + std::to_string(n) + " reports";
            return true;
        }
        if (cmd == "kbd_report") {
            Bytes r;
            if (!parse_hex(rest, r) || r.size() != 8) {
                reply = "usb err kbd_report needs 8 bytes of hex";
                return false;
            }
            queue_.push_back(r);
            reply = "usb ok";
            return true;
        }
        return Personality::command(cmd, rest, reply);
    }

    std::string status() const override {
        char b[160];
        snprintf(b, sizeof b, "kbd protocol=%u idle=%u leds=%02x queued=%zu scheduled=%zu sent=%u", protocol_, idle_,
                 leds_, queue_.size(), scheduled_.size(), sent_);
        return b;
    }

private:
    // Press + release report per character. t0 < 0 queues immediately.
    size_t schedule(const std::string& text, double t0) {
        size_t n = 0;
        double t = t0;
        for (char c : text) {
            uint8_t mod, key;
            if (!ascii_to_hid(c, mod, key)) {
                log->msg(1, "kbd", "cannot type character 0x%02x; skipped", (uint8_t)c);
                continue;
            }
            const Bytes press = {mod, 0, key, 0, 0, 0, 0, 0};
            const Bytes release = {0, 0, 0, 0, 0, 0, 0, 0};
            for (const Bytes* r : {&press, &release}) {
                if (t0 < 0 || interval_ms_ <= 0) {
                    if (t0 < 0) queue_.push_back(*r);
                    else scheduled_.emplace_back(t0, *r);
                } else {
                    scheduled_.emplace_back(t, *r);
                    t += interval_ms_;
                }
                n++;
            }
        }
        return n;
    }

    Bytes hid_desc(uint16_t intf) const {
        const size_t n = intf == 0 ? kBootReport.size() : kSysReport.size();
        return {0x09, 0x21, 0x10, 0x01, 0x00, 0x01, 0x22, (uint8_t)(n & 0xFF), (uint8_t)(n >> 8)};
    }

    Bytes config() const {
        Bytes c = {0x09, 0x02, 0x00, 0x00, 0x02, 0x01, 0x00, 0xA0, 0x31,
                   // interface 0: boot keyboard
                   0x09, 0x04, 0x00, 0x00, 0x01, 0x03, 0x01, 0x01, 0x00};
        const Bytes h0 = hid_desc(0), h1 = hid_desc(1);
        c.insert(c.end(), h0.begin(), h0.end());
        const Bytes ep1 = {0x07, 0x05, 0x81, 0x03, 0x08, 0x00, 0x0A};
        c.insert(c.end(), ep1.begin(), ep1.end());
        // interface 1: system / consumer control
        const Bytes i1 = {0x09, 0x04, 0x01, 0x00, 0x01, 0x03, 0x00, 0x00, 0x00};
        c.insert(c.end(), i1.begin(), i1.end());
        c.insert(c.end(), h1.begin(), h1.end());
        const Bytes ep2 = {0x07, 0x05, 0x82, 0x03, 0x08, 0x00, 0x0A};
        c.insert(c.end(), ep2.begin(), ep2.end());
        c[2] = (uint8_t)(c.size() & 0xFF);
        c[3] = (uint8_t)(c.size() >> 8);
        return c;
    }

    static const Bytes kBootReport, kSysReport;

    std::string type_text_;
    double start_ms_ = 0, interval_ms_ = 0;
    bool typed_ = false;
    uint8_t idle_ = 0, protocol_ = 1, leds_ = 0;
    unsigned sent_ = 0;
    Bytes last_report_ = Bytes(8, 0);
    std::deque<Bytes> queue_;
    std::deque<std::pair<double, Bytes>> scheduled_;
};

// HID 1.11 appendix B.1 boot keyboard report descriptor (63 bytes).
const Bytes Keyboard::kBootReport = {
    0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0x05, 0x07, 0x19, 0xE0, 0x29, 0xE7, 0x15, 0x00, 0x25, 0x01,
    0x75, 0x01, 0x95, 0x08, 0x81, 0x02, 0x95, 0x01, 0x75, 0x08, 0x81, 0x01, 0x95, 0x05, 0x75, 0x01,
    0x05, 0x08, 0x19, 0x01, 0x29, 0x05, 0x91, 0x02, 0x95, 0x01, 0x75, 0x03, 0x91, 0x01, 0x95, 0x06,
    0x75, 0x08, 0x15, 0x00, 0x25, 0x65, 0x05, 0x07, 0x19, 0x00, 0x29, 0x65, 0x81, 0x00, 0xC0};

// Consumer control (report 1, one 16-bit usage) and system control (report 2).
const Bytes Keyboard::kSysReport = {
    0x05, 0x0C, 0x09, 0x01, 0xA1, 0x01, 0x85, 0x01, 0x15, 0x00, 0x26, 0xFF, 0x03, 0x19, 0x00,
    0x2A, 0xFF, 0x03, 0x75, 0x10, 0x95, 0x01, 0x81, 0x00, 0xC0, 0x05, 0x01, 0x09, 0x80, 0xA1,
    0x01, 0x85, 0x02, 0x19, 0x81, 0x29, 0x83, 0x15, 0x00, 0x25, 0x01, 0x75, 0x01, 0x95, 0x03,
    0x81, 0x02, 0x95, 0x05, 0x81, 0x01, 0xC0};

// ---------------------------------------------------------------------------
// Full speed USB mass storage (Bulk-Only Transport, SCSI transparent command
// set), modelled on the SanDisk Cruzer Glide in PINOUT.md. The medium is a
// sparse RAM disk: unwritten sectors read back as a deterministic pattern
// (sector 0 is a small MBR), or come from an optional image file.
// ---------------------------------------------------------------------------
class MassStorage : public Personality {
public:
    explicit MassStorage(const json& cfg) {
        blocks_ = cfg.value("blocks", (uint64_t)15633408);
        write_protect_ = cfg.value("write_protect", false);
        unit_attention_cfg_ = cfg.value("unit_attention", false);
        bulk_in_naks_ = cfg.value("bulk_in_naks", 0);
        const std::string img = cfg.value("image", std::string(""));
        if (!img.empty()) {
            image_ = fopen(img.c_str(), "rb");
            if (!image_) throw std::runtime_error("usb_device: cannot open msc image " + img);
            fseek(image_, 0, SEEK_END);
            const long sz = ftell(image_);
            if (!cfg.contains("blocks")) blocks_ = (uint64_t)sz / 512;
        }
        unit_attention_ = unit_attention_cfg_;
    }
    ~MassStorage() override {
        if (image_) fclose(image_);
    }
    const char* name() const override { return "msc"; }
    Speed default_speed() const override { return Speed::Full; }
    uint8_t ep0_mps() const override { return 64; }

    bool descriptor(uint8_t type, uint8_t index, uint16_t, Bytes& out) override {
        switch (type) {
        case 1:
            out = {0x12, 0x01, 0x00, 0x02, 0x00, 0x00, 0x00, 0x40, 0x81,
                   0x07, 0x75, 0x55, 0x27, 0x01, 0x01, 0x02, 0x03, 0x01};
            return true;
        case 2:
            if (index != 0) return false;
            out = config(0x02, 64);
            return true;
        case 6:
            out = {0x0A, 0x06, 0x00, 0x02, 0x00, 0x00, 0x00, 0x40, 0x01, 0x00};
            return true;
        case 7:
            if (index != 0) return false;
            out = config(0x07, 512);
            return true;
        case 3:
            if (index == 0) out = kLangIds;
            else if (index == 1) out = string_desc("SanDisk");
            else if (index == 2) out = string_desc("Cruzer Glide");
            else if (index == 3) out = string_desc("20060774020F496010E1");
            else return false;
            return true;
        default:
            return false;
        }
    }

    bool class_request(const Setup& s, Bytes& in) override {
        if (s.bmRequestType == 0xA1 && s.bRequest == 0xFE) {  // GET_MAX_LUN
            in = {0};
            return true;
        }
        if (s.bmRequestType == 0x21 && s.bRequest == 0xFF) {  // Bulk-Only Mass Storage Reset
            log->msg(1, "msc", "bulk-only reset");
            bot_ = Bot::Cbw;
            return true;
        }
        return false;
    }

    void configured(uint8_t, double) override { bot_ = Bot::Cbw; }

    void bus_reset() override {
        bot_ = Bot::Cbw;
        halt_in_ = halt_out_ = false;
        unit_attention_ = unit_attention_cfg_;
        sense_key_ = asc_ = ascq_ = 0;
    }

    uint16_t ep_mps(uint8_t ep) const override { return (ep == 0x81 || ep == 0x02) ? 64 : 0; }

    bool halted(uint8_t ep) const override {
        if (ep == 0x81) return halt_in_;
        if (ep == 0x02) return halt_out_;
        return false;
    }
    void set_halt(uint8_t ep) override {
        if (ep == 0x81) halt_in_ = true;
        if (ep == 0x02) halt_out_ = true;
    }
    void clear_halt(uint8_t ep) override {
        if (ep == 0x81) halt_in_ = false;
        if (ep == 0x02) halt_out_ = false;
    }

    Hs ep_in(uint8_t ep, Bytes& data) override {
        if (ep != 1) return Hs::Nak;
        if (bot_ != Bot::DataIn && bot_ != Bot::Csw) return Hs::Nak;
        if (naks_left_ > 0) {
            naks_left_--;
            return Hs::Nak;
        }
        if (bot_ == Bot::DataIn) {
            const size_t n = std::min<size_t>(64, data_.size() - pos_);
            data.assign(data_.begin() + (long)pos_, data_.begin() + (long)(pos_ + n));
            last_n_ = n;
        } else {
            data = csw();
        }
        return Hs::Ack;
    }

    void ep_in_acked(uint8_t ep) override {
        if (ep != 1) return;
        if (bot_ == Bot::DataIn) {
            pos_ += last_n_;
            if (pos_ >= data_.size()) {
                if (stall_after_data_) halt_in_ = true;
                bot_ = Bot::Csw;
                naks_left_ = bulk_in_naks_;
            }
        } else if (bot_ == Bot::Csw) {
            log->msg(1, "msc", "CSW tag=%08x status=%u residue=%u", tag_, status_, residue_);
            bot_ = Bot::Cbw;
        }
    }

    Hs ep_out(uint8_t ep, const Bytes& d) override {
        if (ep != 2) return Hs::Stall;
        if (bot_ == Bot::Cbw) {
            cbw(d);
            return Hs::Ack;
        }
        if (bot_ == Bot::DataOut) {
            data_.insert(data_.end(), d.begin(), d.end());
            if (data_.size() >= xfer_len_ || d.size() < 64) finish_write();
            return Hs::Ack;
        }
        return Hs::Nak;
    }

    std::string status() const override {
        static const char* names[] = {"cbw", "data-in", "data-out", "csw"};
        char b[200];
        snprintf(b, sizeof b, "msc state=%s halt_in=%d halt_out=%d commands=%u sectors_read=%llu sectors_written=%llu",
                 names[(int)bot_], halt_in_, halt_out_, commands_, (unsigned long long)sectors_read_,
                 (unsigned long long)sectors_written_);
        return b;
    }

    bool command(const std::string& cmd, const std::string& rest, std::string& reply) override {
        if (cmd == "msc_sector") {
            const uint32_t lba = (uint32_t)std::stoul(rest, nullptr, 0);
            uint8_t s[512];
            sector(lba, s);
            reply = "usb ok " + hex(Bytes(s, s + 512));
            return true;
        }
        return Personality::command(cmd, rest, reply);
    }

private:
    enum class Bot { Cbw, DataIn, DataOut, Csw };

    Bytes config(uint8_t type, uint16_t mps) const {
        return {0x09, type, 0x20, 0x00, 0x01, 0x01, 0x00, 0x80, 0x64,
                0x09, 0x04, 0x00, 0x00, 0x02, 0x08, 0x06, 0x50, 0x00,
                0x07, 0x05, 0x81, 0x02, (uint8_t)(mps & 0xFF), (uint8_t)(mps >> 8), 0x00,
                0x07, 0x05, 0x02, 0x02, (uint8_t)(mps & 0xFF), (uint8_t)(mps >> 8), 0x00};
    }

    static uint32_t be32(const uint8_t* p) {
        return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
    }
    static uint16_t be16(const uint8_t* p) { return (uint16_t)(p[0] << 8 | p[1]); }
    static void put_be32(Bytes& b, uint32_t v) {
        for (int s = 24; s >= 0; s -= 8) b.push_back((uint8_t)(v >> s));
    }
    static void put_le32(Bytes& b, uint32_t v) {
        for (int s = 0; s < 32; s += 8) b.push_back((uint8_t)(v >> s));
    }

    void sector(uint32_t lba, uint8_t* out) {
        auto it = written_.find(lba);
        if (it != written_.end()) {
            memcpy(out, it->second.data(), 512);
            return;
        }
        if (image_) {
            memset(out, 0, 512);
            if (fseek(image_, (long)lba * 512, SEEK_SET) == 0 && fread(out, 1, 512, image_) == 512) return;
            memset(out, 0, 512);
            return;
        }
        if (lba == 0) {
            // A small MBR: one FAT32 (LBA) partition from sector 2048.
            memset(out, 0, 512);
            const char* text = "bio-sim USB mass storage model, sector 0\r\n";
            memcpy(out + 3, text, strlen(text));
            out[0x1B8] = 'B';
            out[0x1B9] = 'I';
            out[0x1BA] = 'O';
            out[0x1BB] = 'U';
            uint8_t* pe = out + 0x1BE;
            pe[0] = 0x00;
            pe[1] = 0xFE;
            pe[2] = 0xFF;
            pe[3] = 0xFF;
            pe[4] = 0x0C;
            pe[5] = 0xFE;
            pe[6] = 0xFF;
            pe[7] = 0xFF;
            const uint32_t start = 2048, size = (uint32_t)(blocks_ > 2048 ? blocks_ - 2048 : 0);
            for (int i = 0; i < 4; i++) {
                pe[8 + i] = (uint8_t)(start >> (8 * i));
                pe[12 + i] = (uint8_t)(size >> (8 * i));
            }
            out[510] = 0x55;
            out[511] = 0xAA;
            return;
        }
        for (int i = 0; i < 512; i++) out[i] = (uint8_t)(i + 3 * lba + (lba >> 8));
    }

    void fail(uint8_t key, uint8_t asc, uint8_t ascq) {
        status_ = 1;
        sense_key_ = key;
        asc_ = asc;
        ascq_ = ascq;
    }

    Bytes csw() const {
        Bytes b;
        put_le32(b, 0x53425355);
        put_le32(b, tag_);
        put_le32(b, residue_);
        b.push_back(status_);
        return b;
    }

    void cbw(const Bytes& d) {
        if (d.size() != 31 || (d[0] | d[1] << 8 | d[2] << 16 | (uint32_t)d[3] << 24) != 0x43425355u) {
            log->error("msc", "invalid CBW (%zu bytes: %s); stalling both bulk endpoints", d.size(),
                       hex(d, 16).c_str());
            halt_in_ = halt_out_ = true;
            return;
        }
        tag_ = d[4] | d[5] << 8 | d[6] << 16 | (uint32_t)d[7] << 24;
        xfer_len_ = d[8] | d[9] << 8 | d[10] << 16 | (uint32_t)d[11] << 24;
        dir_in_ = (d[12] & 0x80) != 0;
        const uint8_t* cb = &d[15];
        commands_++;
        status_ = 0;
        residue_ = 0;
        data_.clear();
        pos_ = 0;
        stall_after_data_ = false;
        naks_left_ = bulk_in_naks_;

        Bytes resp;
        uint32_t out_len = 0;
        bool data_in_cmd = false;
        const char* name = "?";
        switch (cb[0]) {
        case 0x00:
            name = "TEST UNIT READY";
            if (unit_attention_) {
                unit_attention_ = false;
                fail(0x06, 0x28, 0x00);
            }
            break;
        case 0x03: {
            name = "REQUEST SENSE";
            data_in_cmd = true;
            resp = {0x70, 0, sense_key_, 0, 0, 0, 0, 0x0A, 0, 0, 0, 0, asc_, ascq_, 0, 0, 0, 0};
            if (resp.size() > cb[4]) resp.resize(cb[4]);
            sense_key_ = asc_ = ascq_ = 0;
            break;
        }
        case 0x12: {
            name = "INQUIRY";
            data_in_cmd = true;
            if (cb[1] & 1) {
                fail(0x05, 0x24, 0x00);
                break;
            }
            resp = {0x00, 0x80, 0x06, 0x02, 0x1F, 0x00, 0x00, 0x00};
            const char* id = "SanDisk Cruzer Glide    1.27";
            resp.insert(resp.end(), id, id + 28);
            const uint16_t alloc = be16(cb + 3);
            if (resp.size() > alloc) resp.resize(alloc);
            break;
        }
        case 0x1A:
            name = "MODE SENSE(6)";
            data_in_cmd = true;
            resp = {0x03, 0x00, (uint8_t)(write_protect_ ? 0x80 : 0x00), 0x00};
            if (resp.size() > cb[4]) resp.resize(cb[4]);
            break;
        case 0x5A: {
            name = "MODE SENSE(10)";
            data_in_cmd = true;
            resp = {0x00, 0x06, 0x00, (uint8_t)(write_protect_ ? 0x80 : 0x00), 0x00, 0x00, 0x00, 0x00};
            const uint16_t alloc = be16(cb + 7);
            if (resp.size() > alloc) resp.resize(alloc);
            break;
        }
        case 0x1E:
            name = "PREVENT ALLOW MEDIUM REMOVAL";
            break;
        case 0x1B:
            name = "START STOP UNIT";
            break;
        case 0x25:
            name = "READ CAPACITY(10)";
            data_in_cmd = true;
            put_be32(resp, (uint32_t)(blocks_ - 1));
            put_be32(resp, 512);
            break;
        case 0x23: {
            name = "READ FORMAT CAPACITIES";
            data_in_cmd = true;
            resp = {0, 0, 0, 8};
            put_be32(resp, (uint32_t)blocks_);
            resp.insert(resp.end(), {0x02, 0x00, 0x02, 0x00});
            const uint16_t alloc = be16(cb + 7);
            if (resp.size() > alloc) resp.resize(alloc);
            break;
        }
        case 0x28: {
            name = "READ(10)";
            data_in_cmd = true;
            const uint32_t lba = be32(cb + 2);
            const uint16_t n = be16(cb + 7);
            log->msg(1, "msc", "READ(10) lba=%u blocks=%u", lba, n);
            if ((uint64_t)lba + n > blocks_) {
                fail(0x05, 0x21, 0x00);
                break;
            }
            resp.resize((size_t)n * 512);
            for (uint16_t i = 0; i < n; i++) sector(lba + i, &resp[(size_t)i * 512]);
            sectors_read_ += n;
            break;
        }
        case 0x2A: {
            name = "WRITE(10)";
            const uint32_t lba = be32(cb + 2);
            const uint16_t n = be16(cb + 7);
            log->msg(1, "msc", "WRITE(10) lba=%u blocks=%u", lba, n);
            if (write_protect_) fail(0x07, 0x27, 0x00);
            else if ((uint64_t)lba + n > blocks_) fail(0x05, 0x21, 0x00);
            else {
                out_len = (uint32_t)n * 512;
                write_lba_ = lba;
            }
            break;
        }
        case 0x2F:
            name = "VERIFY(10)";
            break;
        case 0x35:
            name = "SYNCHRONIZE CACHE(10)";
            break;
        default:
            fail(0x05, 0x20, 0x00);
            break;
        }
        log->msg(1, "msc", "CBW tag=%08x len=%u %s op=%02x %s%s", tag_, xfer_len_, dir_in_ ? "in" : "out", cb[0],
                 name, data_in_cmd && status_ ? " (failed)" : "");

        // Map (host expectation, device intent) onto the thirteen cases of the
        // Bulk-Only Transport spec, section 6.7.
        if (out_len > 0) {
            if (dir_in_ || xfer_len_ < out_len) {
                status_ = 2;  // phase error
                residue_ = xfer_len_;
                if (dir_in_ && xfer_len_ > 0) halt_in_ = true;
                bot_ = Bot::Csw;
            } else {
                expected_out_ = out_len;
                residue_ = xfer_len_ - out_len;
                bot_ = Bot::DataOut;
            }
            return;
        }
        if (!resp.empty()) {
            if (xfer_len_ == 0 || !dir_in_) {
                status_ = 2;
                if (!dir_in_ && xfer_len_ > 0) halt_out_ = true;
                residue_ = xfer_len_;
                bot_ = Bot::Csw;
                return;
            }
            if (resp.size() > xfer_len_) {
                resp.resize(xfer_len_);
                status_ = 2;
            }
            residue_ = (uint32_t)(xfer_len_ - resp.size());
            stall_after_data_ = residue_ > 0 && resp.size() % 64 == 0;
            data_ = std::move(resp);
            bot_ = Bot::DataIn;
            return;
        }
        // No data from the device (command without data, or it failed).
        residue_ = xfer_len_;
        if (xfer_len_ > 0) {
            if (dir_in_) halt_in_ = true;
            else halt_out_ = true;
        }
        bot_ = Bot::Csw;
    }

    void finish_write() {
        const size_t n = std::min<size_t>(data_.size(), expected_out_) / 512;
        for (size_t i = 0; i < n; i++) {
            std::array<uint8_t, 512> s;
            memcpy(s.data(), &data_[i * 512], 512);
            written_[write_lba_ + (uint32_t)i] = s;
        }
        sectors_written_ += n;
        bot_ = Bot::Csw;
        naks_left_ = bulk_in_naks_;
    }

    uint64_t blocks_ = 0;
    bool write_protect_ = false, unit_attention_cfg_ = false, unit_attention_ = false;
    int bulk_in_naks_ = 0, naks_left_ = 0;
    FILE* image_ = nullptr;
    std::map<uint32_t, std::array<uint8_t, 512>> written_;

    Bot bot_ = Bot::Cbw;
    bool halt_in_ = false, halt_out_ = false;
    uint32_t tag_ = 0, xfer_len_ = 0, residue_ = 0, expected_out_ = 0, write_lba_ = 0;
    bool dir_in_ = false, stall_after_data_ = false;
    uint8_t status_ = 0, sense_key_ = 0, asc_ = 0, ascq_ = 0;
    Bytes data_;
    size_t pos_ = 0, last_n_ = 0;
    unsigned commands_ = 0;
    uint64_t sectors_read_ = 0, sectors_written_ = 0;
};

std::unique_ptr<Personality> make_personality(const std::string& kind, const json& cfg) {
    if (kind == "keyboard") return std::make_unique<Keyboard>(cfg.value("keyboard", json::object()));
    if (kind == "msc") return std::make_unique<MassStorage>(cfg.value("msc", json::object()));
    return nullptr;
}

// ===========================================================================
// Device
// ===========================================================================
Device::Device(const json& cfg, const Clock& clk, Log& log, std::mt19937& rng)
    : clk_(clk), log_(log), rng_(rng) {
    const std::string kind = cfg.value("device", std::string("keyboard"));
    fn_ = make_personality(kind, cfg);
    if (!fn_) throw std::runtime_error("usb_device: unknown device '" + kind + "' (keyboard|msc|none)");
    fn_->log = &log_;

    const std::string sp = cfg.value("speed", std::string(""));
    if (sp.empty()) spd_ = fn_->default_speed();
    else if (sp == "low") spd_ = Speed::Low;
    else if (sp == "full") spd_ = Speed::Full;
    else throw std::runtime_error("usb_device: speed must be low|full");
    if (spd_ == Speed::Low && kind == "msc")
        log_.msg(0, "dev", "warning: bulk endpoints are not allowed at low speed");

    ppm_ = cfg.value("clock_ppm", 0.0);
    bit_ = clk_.bit_cycles(spd_, ppm_);
    tx_opts_.jitter_cyc = clk_.ns(cfg.value("jitter_ns", 0.0));
    tx_opts_.skew_cyc = clk_.ns(cfg.value("skew_ns", 0.0));
    tx.setup(spd_, bit_, tx_opts_, &rng_);
    rx_.setup(spd_, bit_, se0_threshold_cycles(clk_, spd_));

    eop_bits_ = cfg.value("eop_bits", 2.0);
    resp_delay_bits_ = cfg.value("resp_delay_bits", 3.0);
    resp_delay_max_bits_ = cfg.value("resp_delay_max_bits", resp_delay_bits_);
    hs_timeout_bits_ = cfg.value("handshake_timeout_bits", 16.0);
    require_reset_ = cfg.value("require_reset", true);
    attached = cfg.value("attached", true);
    reset_detect_cyc_ = clk_.us(2.5);  // TDETRST
    suspend_cyc_ = clk_.us(3000.0);

    if (cfg.contains("faults")) {
        for (const auto& f : cfg["faults"]) {
            Fault x;
            x.kind = f.at("kind").get<std::string>();
            if (x.kind != "crc" && x.kind != "noresp" && x.kind != "stuff" && x.kind != "late")
                throw std::runtime_error("usb_device: fault kind must be crc|noresp|stuff|late");
            x.nth = f.value("nth", -1L);
            x.prob = f.value("prob", 0.0);
            x.bits = f.value("bits", 10.0);
            faults_.push_back(x);
        }
    }
    log_.msg(1, "dev", "%s, %s speed, bit=%.3f cycles (%+.0f ppm), response %.1f..%.1f bits", fn_->name(),
             speed_name(spd_), bit_, ppm_, resp_delay_bits_, std::max(resp_delay_bits_, resp_delay_max_bits_));
}

const char* Device::stage_name() const {
    switch (stage_) {
    case Stage::Idle: return "idle";
    case Stage::DataIn: return "data-in";
    case Stage::DataOut: return "data-out";
    case Stage::StatusIn: return "status-in";
    case Stage::StatusOut: return "status-out";
    }
    return "?";
}

std::string Device::status() const {
    char b[256];
    snprintf(b, sizeof b, "dev=%s speed=%s attached=%d powered=%d reset_seen=%d addr=%u config=%u ep0=%s%s",
             fn_->name(), speed_name(spd_), attached, powered, reset_seen_, addr_, config_, stage_name(),
             ctl_stalled_ ? "(stalled)" : "");
    std::string s = b;
    const std::string f = fn_->status();
    if (!f.empty()) s += " " + f;
    return s;
}

void Device::print_stats() const {
    printf("[usb] device %s: rx=%u (bad %u, ignored tokens %u) tx=%u setups=%u resets=%u sofs=%u keepalives=%u\n",
           fn_->name(), st_.pkts_rx, st_.bad_rx, st_.tokens_ignored, st_.pkts_tx, st_.setups, st_.resets, st_.sofs,
           st_.keepalives);
    printf("[usb] device: handshake timeouts=%u late=%u duplicate OUT data=%u suspends=%u\n", st_.hs_timeouts,
           st_.hs_late, st_.toggle_dups, st_.suspends);
    if (st_.host_resp_n)
        printf("[usb] host handshake response: n=%u min=%.2f max=%.2f bit times (limit 7.5)\n", st_.host_resp_n,
               st_.host_resp_min, st_.host_resp_max);
    if (st_.frame_iv_max > 0)
        printf("[usb] frame marker interval: min=%.3f max=%.3f us\n", st_.frame_iv_min, st_.frame_iv_max);
    printf("[usb] %s\n", status().c_str());
}

bool Device::command(const std::string& cmd, const std::string& rest, std::string& reply) {
    if (cmd == "stats") {
        print_stats();
        char b[256];
        snprintf(b, sizeof b, "usb ok rx=%u bad=%u ignored=%u tx=%u setups=%u resets=%u sofs=%u keepalives=%u "
                 "hs_timeouts=%u", st_.pkts_rx, st_.bad_rx, st_.tokens_ignored, st_.pkts_tx, st_.setups, st_.resets,
                 st_.sofs, st_.keepalives, st_.hs_timeouts);
        reply = b;
        return true;
    }
    if (cmd == "set") return set_param(rest, reply);
    return fn_->command(cmd, rest, reply);
}

bool Device::set_param(const std::string& rest, std::string& reply) {
    std::istringstream is(rest);
    std::string name;
    double v = 0;
    if (!(is >> name >> v)) {
        reply = "usb err set <param> <value>: clock_ppm jitter_ns skew_ns eop_bits resp_delay_bits "
                "resp_delay_max_bits handshake_timeout_bits";
        return false;
    }
    // A packet that is half sent or half received would be cut by a change
    // of timing; the caller retries after the bus has gone quiet.
    if (!tx.idle() || rx_.in_packet()) {
        reply = "usb err busy";
        return false;
    }
    if (name == "clock_ppm") {
        ppm_ = v;
        bit_ = clk_.bit_cycles(spd_, ppm_);
        tx.setup(spd_, bit_, tx_opts_, &rng_);
        rx_.set_bit(bit_);
    } else if (name == "jitter_ns" || name == "skew_ns") {
        (name == "jitter_ns" ? tx_opts_.jitter_cyc : tx_opts_.skew_cyc) = clk_.ns(v);
        tx.setup(spd_, bit_, tx_opts_, &rng_);
    } else if (name == "eop_bits") {
        eop_bits_ = v;
    } else if (name == "resp_delay_bits") {
        // a fixed delay; set resp_delay_max_bits afterwards for a random one
        resp_delay_bits_ = resp_delay_max_bits_ = v;
    } else if (name == "resp_delay_max_bits") {
        resp_delay_max_bits_ = v;
    } else if (name == "handshake_timeout_bits") {
        hs_timeout_bits_ = v;
    } else {
        reply = "usb err set: unknown parameter " + name;
        return false;
    }
    char b[160];
    snprintf(b, sizeof b, "usb ok set %s=%g", name.c_str(), v);
    reply = b;
    log_.msg(1, "dev", "set %s=%g (bit=%.3f cycles)", name.c_str(), v, bit_);
    return true;
}

void Device::power_down() {
    tx.abort();
    addr_ = pending_addr_ = config_ = 0;
    addr_pending_ = false;
    reset_seen_ = in_reset_ = suspended_ = false;
    expect_ = Expect::None;
    stage_ = Stage::Idle;
    ctl_stalled_ = false;
    for (auto& p : pend_) p = PendingIn{};
    fn_->bus_reset();
}

void Device::bus_reset() {
    st_.resets++;
    reset_seen_ = true;
    tx.abort();
    addr_ = pending_addr_ = config_ = 0;
    addr_pending_ = false;
    remote_wakeup_ = false;
    expect_ = Expect::None;
    stage_ = Stage::Idle;
    ctl_stalled_ = false;
    for (auto& p : pend_) p = PendingIn{};
    for (int i = 0; i < 16; i++) toggle_in_[i] = toggle_out_[i] = false;
    st_.have_frame = false;  // frame timing restarts after a reset
    fn_->bus_reset();
    log_.msg(1, "dev", "bus reset detected");
}

void Device::frame_marker(uint64_t t) {
    if (st_.have_frame) {
        const double iv = clk_.to_us((double)(t - st_.last_frame));
        st_.frame_iv_min = std::min(st_.frame_iv_min, iv);
        st_.frame_iv_max = std::max(st_.frame_iv_max, iv);
    }
    st_.last_frame = t;
    st_.have_frame = true;
}

void Device::check_tx_release(uint64_t now, Wire bus) {
    if (tx_was_on_ && !tx.oe) rx_.resync(now, bus);
    tx_was_on_ = tx.oe;
}

void Device::on_bus_change(uint64_t now, Wire bus) {
    if (!attached || !powered || !was_on_) return;
    check_tx_release(now, bus);
    last_activity_ = now;
    if (suspended_) {
        suspended_ = false;
        log_.msg(1, "dev", "resume (bus activity)");
    }
    if (tx.oe) return;
    rx_.feed(now, bus);
}

void Device::step(uint64_t now, Wire bus) {
    now_ = now;
    const bool on = attached && powered;
    if (!on) {
        if (was_on_) {
            was_on_ = false;
            power_down();
            log_.msg(1, "dev", "%s", attached ? "power removed" : "detached");
        }
        return;
    }
    if (!was_on_) {
        was_on_ = true;
        rx_.resync(now, bus);
        last_activity_ = now;
        log_.msg(1, "dev", "attached and powered (%s speed pull-up on D%c)", speed_name(spd_),
                 spd_ == Speed::Full ? '+' : '-');
    }
    check_tx_release(now, bus);
    rx_.poll(now);
    while (rx_.pending()) handle_packet(rx_.pop());

    if (rx_.se0() && !in_reset_ && (double)(now - rx_.se0_since()) >= reset_detect_cyc_) {
        in_reset_ = true;
        bus_reset();
    }

    if (expect_ != Expect::None && (double)now > exp_deadline_ &&
        !(rx_.in_packet() && (double)rx_.packet_start() <= exp_deadline_)) {
        if (expect_ == Expect::Handshake) {
            st_.hs_timeouts++;
            log_.msg(1, "dev", "no handshake for our DATA on EP%u within %.0f bit times; will resend", last_in_ep_,
                     hs_timeout_bits_);
        } else {
            log_.msg(1, "dev", "no DATA packet after %s token", expect_ == Expect::SetupData ? "SETUP" : "OUT");
        }
        expect_ = Expect::None;
    }

    if (!suspended_ && (double)(now - last_activity_) > suspend_cyc_) {
        suspended_ = true;
        st_.suspends++;
        log_.msg(1, "dev", "suspended (no bus activity for 3 ms)");
    }
    if ((now & 1023) == 0) fn_->tick(clk_.to_us((double)now) / 1000.0);
}

void Device::handle_packet(const RxEvent& ev) {
    if (ev.kind == RxEvent::Kind::Se0) {
        const double us = clk_.to_us((double)(ev.end - ev.eop));
        if (in_reset_) {
            in_reset_ = false;
            log_.msg(1, "dev", "bus reset ended after %.3f us", us);
        } else {
            st_.keepalives++;
            frame_marker(ev.eop);
            log_.msg(2, "dev", "keep-alive (SE0 %.3f us)", us);
        }
        last_eop_end_ = (double)ev.end;
        return;
    }
    st_.pkts_rx++;
    const double gap = ((double)ev.sop - last_eop_end_) / bit_;
    last_eop_end_ = (double)ev.end;
    if (!ev.err.empty()) {
        // Only the host transmits to us, so a packet we can't decode is the host's fault.
        st_.bad_rx++;
        log_.error("dev", "malformed host packet, ignored: %s [%s]", ev.err.c_str(), hex(ev.bytes, 16).c_str());
        return;
    }
    const uint8_t p = ev.bytes[0];
    const bool after_foreign_token = foreign_token_;
    foreign_token_ = false;
    log_.msg(2, "dev", "rx %s", describe_packet(ev.bytes).c_str());
    if (gap < 2.0 && st_.pkts_rx + st_.pkts_tx > 1)
        log_.error("dev", "inter-packet delay %.2f bit times before %s (min 2)", gap, pid_name(p));

    if (expect_ == Expect::Handshake) {
        expect_ = Expect::None;
        if (p == pid::ACK) {
            const double d = ((double)ev.sop - our_eop_end_) / bit_;
            st_.host_resp_n++;
            st_.host_resp_min = std::min(st_.host_resp_min, d);
            st_.host_resp_max = std::max(st_.host_resp_max, d);
            if (d > 7.5) log_.error("dev", "host ACK came %.2f bit times after our EOP (max 7.5)", d);
            if ((double)ev.sop > exp_deadline_) {
                st_.hs_late++;
                log_.error("dev", "host ACK started after our %.0f bit handshake timeout", hs_timeout_bits_);
                return;
            }
            acked(last_in_ep_);
            return;
        }
        log_.msg(1, "dev", "expected a handshake for our DATA, got %s", pid_name(p));
    }
    if (expect_ == Expect::SetupData || expect_ == Expect::OutData) {
        if (p == pid::DATA0 || p == pid::DATA1) {
            handle_data(ev, p, Bytes(ev.bytes.begin() + 1, ev.bytes.end() - 2));
            return;
        }
        log_.msg(1, "dev", "expected DATA after token, got %s", pid_name(p));
        expect_ = Expect::None;
    }

    switch (p) {
    case pid::SOF:
        st_.sofs++;
        frame_marker(ev.sop);
        return;
    case pid::SETUP:
    case pid::OUT:
    case pid::IN: {
        const uint8_t addr = ev.bytes[1] & 0x7F;
        const uint8_t ep = (uint8_t)((ev.bytes[1] >> 7) | ((ev.bytes[2] & 7) << 1));
        if (require_reset_ && !reset_seen_) {
            if (!warned_no_reset_) {
                warned_no_reset_ = true;
                log_.error("dev", "%s token before any bus reset; a powered device must not respond yet",
                           pid_name(p));
            }
            return;
        }
        if (addr != addr_) {
            st_.tokens_ignored++;
            foreign_token_ = true;
            log_.msg(2, "dev", "%s for address %u ignored (we are %u)", pid_name(p), addr, addr_);
            return;
        }
        handle_token(ev, p, ep);
        return;
    }
    case pid::DATA0:
    case pid::DATA1:
        if (after_foreign_token)
            log_.msg(2, "dev", "%s after a token for another address, ignored", pid_name(p));
        else
            log_.msg(1, "dev", "unexpected %s (no token before it)", pid_name(p));
        return;
    case pid::ACK:
    case pid::NAK:
    case pid::STALL:
        log_.msg(1, "dev", "unexpected %s", pid_name(p));
        return;
    default:
        log_.msg(1, "dev", "ignoring %s", pid_name(p));
        return;
    }
}

void Device::handle_token(const RxEvent& ev, uint8_t p, uint8_t ep) {
    token_end_ = ev.end;
    const double deadline = (double)ev.end + hs_timeout_bits_ * bit_;
    if (p == pid::SETUP) {
        if (ep != 0) {
            log_.msg(1, "dev", "SETUP to EP%u ignored (not a control endpoint)", ep);
            return;
        }
        expect_ = Expect::SetupData;
        exp_ep_ = 0;
        exp_deadline_ = deadline;
        return;
    }
    if (ep != 0) {
        const uint8_t ea = (p == pid::IN) ? (uint8_t)(0x80 | ep) : ep;
        if (config_ == 0 || fn_->ep_mps(ea) == 0) {
            log_.msg(1, "dev", "%s to EP%02x: no such endpoint in this configuration; no response", pid_name(p), ea);
            return;
        }
    }
    if (p == pid::OUT) {
        expect_ = Expect::OutData;
        exp_ep_ = ep;
        exp_deadline_ = deadline;
        return;
    }

    // IN
    Bytes data;
    Hs h;
    if (ep == 0) h = ctl_stalled_ ? Hs::Stall : (pend_[0].valid ? Hs::Ack : ctl_in(data));
    else if (fn_->halted((uint8_t)(0x80 | ep))) h = Hs::Stall;
    else if (pend_[ep].valid) h = Hs::Ack;
    else h = fn_->ep_in(ep, data);

    if (h == Hs::Ack) {
        if (!pend_[ep].valid) {
            pend_[ep].valid = true;
            pend_[ep].data = data;
            if (ep == 0) ctl_chunk_ = data.size();
        }
        last_in_ep_ = ep;
        respond(ev, make_data(toggle_in_[ep], pend_[ep].data), true);
    } else {
        respond(ev, make_handshake(h == Hs::Nak ? pid::NAK : pid::STALL), false);
    }
}

void Device::handle_data(const RxEvent& ev, uint8_t p, const Bytes& payload) {
    const Expect e = expect_;
    expect_ = Expect::None;
    const double gap = ((double)ev.sop - (double)token_end_) / bit_;
    if (gap > 7.5) log_.msg(1, "dev", "host DATA came %.2f bit times after its token", gap);

    if (e == Expect::SetupData) {
        if (p != pid::DATA0) {
            log_.error("dev", "SETUP data stage must be DATA0, got %s", pid_name(p));
            return;
        }
        if (payload.size() != 8) {
            log_.error("dev", "SETUP data must be 8 bytes, got %zu", payload.size());
            return;
        }
        respond(ev, make_handshake(pid::ACK), false);
        ctl_setup(payload);
        return;
    }

    const uint8_t ep = exp_ep_;
    const uint16_t mps = ep == 0 ? fn_->ep0_mps() : fn_->ep_mps(ep);
    if (payload.size() > mps) log_.error("dev", "OUT data on EP%u is %zu bytes (max packet %u)", ep, payload.size(), mps);
    if ((ep == 0 && ctl_stalled_) || (ep != 0 && fn_->halted(ep))) {
        respond(ev, make_handshake(pid::STALL), false);
        return;
    }
    const bool tog = (p == pid::DATA1);
    if (tog != toggle_out_[ep]) {
        st_.toggle_dups++;
        log_.msg(1, "dev", "EP%u OUT %s with toggle mismatch: retransmission, ACK and discard", ep, pid_name(p));
        respond(ev, make_handshake(pid::ACK), false);
        return;
    }
    const Hs h = ep == 0 ? ctl_out(payload) : fn_->ep_out(ep, payload);
    if (h == Hs::Ack) toggle_out_[ep] = !toggle_out_[ep];
    respond(ev, make_handshake(h == Hs::Ack ? pid::ACK : h == Hs::Nak ? pid::NAK : pid::STALL), false);
}

void Device::respond(const RxEvent& ev, const Bytes& pkt, bool expect_handshake) {
    resp_index_++;
    bool drop = false, corrupt = false, stuff = false;
    double extra = 0;
    for (const auto& f : faults_) {
        const bool hit = f.nth >= 0 ? f.nth == resp_index_
                                    : (f.prob > 0 && std::uniform_real_distribution<double>(0, 1)(rng_) < f.prob);
        if (!hit) continue;
        if (f.kind == "noresp") drop = true;
        else if (f.kind == "crc") corrupt = true;
        else if (f.kind == "stuff") stuff = true;
        else if (f.kind == "late") extra += f.bits;
    }
    if (drop) {
        log_.msg(1, "dev", "fault: not sending response #%ld (%s)", resp_index_, describe_packet(pkt).c_str());
        return;
    }
    Bytes b = pkt;
    if (corrupt) {
        if (b.size() > 1) b.back() ^= 0x01;
        else b[0] ^= 0x10;
        log_.msg(1, "dev", "fault: corrupting response #%ld", resp_index_);
    }
    if (stuff) log_.msg(1, "dev", "fault: bit stuffing error in response #%ld", resp_index_);
    double d = resp_delay_bits_;
    if (resp_delay_max_bits_ > d) d += std::uniform_real_distribution<double>(0, resp_delay_max_bits_ - d)(rng_);
    if (extra > 0) log_.msg(1, "dev", "fault: response #%ld %.1f bit times late", resp_index_, extra);
    d += extra;
    const Transmitter::Result r = tx.send((double)ev.end + d * bit_, b, eop_bits_, stuff);
    our_eop_end_ = r.eop_end;
    last_eop_end_ = r.eop_end;
    st_.pkts_tx++;
    log_.msg(2, "dev", "tx %s (after %.2f bit times)", describe_packet(b).c_str(), d);
    if (expect_handshake) {
        expect_ = Expect::Handshake;
        exp_deadline_ = r.eop_end + hs_timeout_bits_ * bit_;
    }
}

void Device::acked(uint8_t ep) {
    pend_[ep].valid = false;
    toggle_in_[ep] = !toggle_in_[ep];
    if (ep == 0) ctl_in_acked();
    else fn_->ep_in_acked(ep);
}

// ---- control endpoint -------------------------------------------------------
bool Device::request(const Setup& s, Bytes& in) {
    const int type = (s.bmRequestType >> 5) & 3;
    return type == 0 ? std_request(s, in) : fn_->class_request(s, in);
}

bool Device::std_request(const Setup& s, Bytes& in) {
    const uint8_t rcpt = s.bmRequestType & 0x1F;
    const uint8_t ea = (uint8_t)(s.wIndex & 0x8F);
    switch (s.bRequest) {
    case 0x00:  // GET_STATUS
        if (rcpt == 0) in = {(uint8_t)(remote_wakeup_ ? 2 : 0), 0};
        else if (rcpt == 1) in = {0, 0};
        else if (rcpt == 2) in = {(uint8_t)(fn_->halted(ea) ? 1 : 0), 0};
        else return false;
        return true;
    case 0x01:  // CLEAR_FEATURE
    case 0x03:  // SET_FEATURE
        if (rcpt == 0 && s.wValue == 1) {
            remote_wakeup_ = s.bRequest == 0x03;
            return true;
        }
        if (rcpt == 2 && s.wValue == 0) {
            if ((ea & 0x0F) == 0) return true;
            if (fn_->ep_mps(ea) == 0) return false;
            if (s.bRequest == 0x03) {
                fn_->set_halt(ea);
            } else {
                // Clearing ENDPOINT_HALT always resets the data toggle to DATA0.
                fn_->clear_halt(ea);
                if (ea & 0x80) {
                    toggle_in_[ea & 0x0F] = false;
                    pend_[ea & 0x0F] = PendingIn{};
                } else {
                    toggle_out_[ea & 0x0F] = false;
                }
            }
            log_.msg(1, "dev", "%s ENDPOINT_HALT EP%02x", s.bRequest == 0x03 ? "set" : "clear", ea);
            return true;
        }
        return false;
    case 0x05:  // SET_ADDRESS, applied after the status stage
        if (s.wValue > 127) return false;
        pending_addr_ = (uint8_t)s.wValue;
        addr_pending_ = true;
        return true;
    case 0x06:  // GET_DESCRIPTOR
        return fn_->descriptor((uint8_t)(s.wValue >> 8), (uint8_t)(s.wValue & 0xFF), s.wIndex, in);
    case 0x08:  // GET_CONFIGURATION
        in = {config_};
        return true;
    case 0x09: {  // SET_CONFIGURATION
        const uint8_t v = (uint8_t)(s.wValue & 0xFF);
        if (v > 1 || addr_ == 0) return false;
        config_ = v;
        for (int i = 1; i < 16; i++) {
            toggle_in_[i] = toggle_out_[i] = false;
            pend_[i] = PendingIn{};
        }
        fn_->configured(v, clk_.to_us((double)now_) / 1000.0);
        log_.msg(1, "dev", "configuration %u selected", v);
        return true;
    }
    case 0x0A:  // GET_INTERFACE
        if (config_ == 0) return false;
        in = {0};
        return true;
    case 0x0B:  // SET_INTERFACE
        return config_ != 0 && s.wValue == 0;
    default:
        return false;
    }
}

void Device::ctl_stall(const char* why) {
    ctl_stalled_ = true;
    log_.msg(1, "dev", "STALL %s (%s)", describe_setup(setup_).c_str(), why);
}

void Device::ctl_setup(const Bytes& payload) {
    setup_ = Setup::parse(payload);
    st_.setups++;
    log_.msg(1, "dev", "SETUP %s", describe_setup(setup_).c_str());
    stage_ = Stage::Idle;
    ctl_stalled_ = false;
    pend_[0] = PendingIn{};
    toggle_in_[0] = toggle_out_[0] = true;  // data and status stages start with DATA1
    ctl_in_.clear();
    ctl_out_.clear();
    ctl_pos_ = ctl_chunk_ = 0;
    addr_pending_ = false;

    if (setup_.wLength == 0) {
        Bytes none;
        if (!request(setup_, none)) return ctl_stall("not supported");
        stage_ = Stage::StatusIn;
        return;
    }
    if (setup_.bmRequestType & 0x80) {
        Bytes in;
        if (!request(setup_, in)) return ctl_stall("not supported");
        if (in.size() > setup_.wLength) in.resize(setup_.wLength);
        ctl_need_zlp_ = in.size() < setup_.wLength && in.size() % fn_->ep0_mps() == 0;
        ctl_in_ = std::move(in);
        stage_ = Stage::DataIn;
        return;
    }
    stage_ = Stage::DataOut;
}

Hs Device::ctl_in(Bytes& data) {
    switch (stage_) {
    case Stage::DataIn: {
        const size_t n = std::min<size_t>(fn_->ep0_mps(), ctl_in_.size() - ctl_pos_);
        data.assign(ctl_in_.begin() + (long)ctl_pos_, ctl_in_.begin() + (long)(ctl_pos_ + n));
        return Hs::Ack;
    }
    case Stage::StatusIn:
        data.clear();
        return Hs::Ack;
    case Stage::StatusOut:
        log_.error("dev", "IN after the data stage of %s completed (host asked for more than we sent)",
                   describe_setup(setup_).c_str());
        return Hs::Stall;
    case Stage::DataOut:
        log_.error("dev", "IN during the OUT data stage of %s (%zu of %u bytes received)",
                   describe_setup(setup_).c_str(), ctl_out_.size(), setup_.wLength);
        return Hs::Stall;
    default:
        log_.msg(1, "dev", "IN on EP0 with no control transfer in progress");
        return Hs::Stall;
    }
}

void Device::ctl_in_acked() {
    if (stage_ == Stage::DataIn) {
        const size_t n = ctl_chunk_;
        ctl_pos_ += n;
        if (n < fn_->ep0_mps() || (ctl_pos_ >= ctl_in_.size() && !ctl_need_zlp_)) {
            stage_ = Stage::StatusOut;
            log_.msg(2, "dev", "data stage done (%zu bytes)", ctl_pos_);
        }
    } else if (stage_ == Stage::StatusIn) {
        stage_ = Stage::Idle;
        finish_status();
    }
}

Hs Device::ctl_out(const Bytes& payload) {
    switch (stage_) {
    case Stage::DataOut:
        ctl_out_.insert(ctl_out_.end(), payload.begin(), payload.end());
        if (ctl_out_.size() >= setup_.wLength || payload.size() < fn_->ep0_mps()) {
            if (ctl_out_.size() != setup_.wLength)
                log_.error("dev", "OUT data stage carried %zu bytes, wLength %u", ctl_out_.size(), setup_.wLength);
            Bytes none;
            if (!request(setup_, none)) {
                ctl_stall("not supported");
                return Hs::Stall;
            }
            if ((setup_.bmRequestType >> 5) & 3) fn_->class_out_data(setup_, ctl_out_);
            stage_ = Stage::StatusIn;
        }
        return Hs::Ack;
    case Stage::DataIn:
    case Stage::StatusOut:
        if (!payload.empty()) log_.error("dev", "status stage OUT carried %zu bytes (must be zero length)", payload.size());
        if (stage_ == Stage::DataIn)
            log_.msg(1, "dev", "host ended the data stage after %zu of %zu bytes", ctl_pos_, ctl_in_.size());
        stage_ = Stage::Idle;
        finish_status();
        return Hs::Ack;
    case Stage::StatusIn:
        log_.error("dev", "OUT during the IN status stage of %s", describe_setup(setup_).c_str());
        return Hs::Stall;
    default:
        log_.msg(1, "dev", "OUT on EP0 with no control transfer in progress");
        return Hs::Stall;
    }
}

void Device::finish_status() {
    if (addr_pending_) {
        addr_pending_ = false;
        addr_ = pending_addr_;
        log_.msg(1, "dev", "address %u", addr_);
    }
}

// ===========================================================================
// RefHost
// ===========================================================================
RefHost::RefHost(const Clock& clk, Log& log) : clk_(clk), log_(log) { set_speed(Speed::Full); }

void RefHost::set_speed(Speed s) {
    spd_ = s;
    bit_ = clk_.bit_cycles(s);
    tx.setup(s, bit_, Transmitter::Opts{}, nullptr);
    rx_.setup(s, bit_, se0_threshold_cycles(clk_, s));
}

void RefHost::check_tx_release(uint64_t now, Wire bus) {
    if (tx_was_on_ && !tx.oe) rx_.resync(now, bus);
    tx_was_on_ = tx.oe;
}

void RefHost::on_bus_change(uint64_t now, Wire bus) {
    check_tx_release(now, bus);
    if (tx.oe) return;
    rx_.feed(now, bus);
}

void RefHost::set_sof(bool on) {
    sof_on_ = on;
    next_frame_ = (double)now_;
}

bool RefHost::start_reset(double us, std::string& reply) {
    if (busy()) {
        reply = "usb err host busy";
        return false;
    }
    op_ = Op::Reset;
    tx.send_se0((double)now_ + 1, clk_.us(us), false);
    log_.msg(1, "host", "bus reset, SE0 for %.1f us", us);
    return true;
}

bool RefHost::start_xact(const std::string& kind, uint8_t addr, uint8_t ep, int toggle, const Bytes& data,
                         std::string& reply) {
    if (busy()) {
        reply = "usb err host busy";
        return false;
    }
    if (kind != "setup" && kind != "out" && kind != "in") {
        reply = "usb err xact kind must be setup|out|in";
        return false;
    }
    if (kind == "setup" && data.size() != 8) {
        reply = "usb err setup needs 8 bytes";
        return false;
    }
    kind_ = kind;
    addr_ = addr;
    ep_ = ep;
    toggle_ = kind == "setup" ? 0 : toggle;
    data_ = data;
    step_ = Step::Token;
    op_ = Op::Xact;
    return true;
}

double RefHost::xact_estimate() const {
    // token + gap + data packet (worst case 64 bytes for IN) + gap + handshake
    // + the 18 bit time timeout, with stuffing overhead.
    const size_t n = kind_ == "in" ? 64 : data_.size();
    const double bits = 40 + 4 + (double)(n + 3) * 8 * 7 / 6 + 12 + 18 + 4 + 20 + 16;
    return bits * bit_;
}

bool RefHost::frame_allowed() const {
    if (op_ == Op::Reset) return false;
    if (op_ == Op::Xact && step_ != Step::Token) return false;
    return tx.idle();
}

void RefHost::set_timing(double ipd_bits, double timeout_bits) {
    ipd_bits_ = ipd_bits;
    timeout_bits_ = timeout_bits;
}

double RefHost::next_sop() const { return std::max((double)now_ + bit_, bus_eop_ + ipd_bits_ * bit_); }

void RefHost::send_frame() {
    if (spd_ == Speed::Full) {
        bus_eop_ = tx.send(next_sop(), make_sof(frame_)).eop_end;
        log_.msg(2, "host", "SOF %u", frame_);
        frame_ = (uint16_t)((frame_ + 1) & 0x7FF);
    } else {
        bus_eop_ = tx.send_se0(next_sop(), 2 * bit_, true).eop_end;
        log_.msg(2, "host", "keep-alive");
    }
}

void RefHost::finish(const std::string& r) {
    result_ = r;
    op_ = Op::None;
    log_.msg(2, "host", "-> %s", r.c_str());
}

void RefHost::step(uint64_t now, Wire bus) {
    now_ = now;
    check_tx_release(now, bus);
    rx_.poll(now);
    while (rx_.pending()) {
        RxEvent ev = rx_.pop();
        bus_eop_ = std::max(bus_eop_, (double)ev.end);
        if (ev.kind == RxEvent::Kind::Se0) continue;
        if (op_ == Op::Xact && step_ == Step::Wait) handle_resp(ev);
        else log_.msg(1, "host", "unexpected packet %s", ev.err.empty() ? describe_packet(ev.bytes).c_str() : ev.err.c_str());
    }
    if (sof_on_ && (double)now >= next_frame_ && frame_allowed()) {
        send_frame();
        next_frame_ += clk_.us(1000.0);
        if (next_frame_ < (double)now) next_frame_ = (double)now + clk_.us(1000.0);
    }
    switch (op_) {
    case Op::None:
        break;
    case Op::Reset:
        if (tx.idle()) {
            if (sof_on_) next_frame_ = (double)now + 20 * bit_;
            finish("usb ok reset");
        }
        break;
    case Op::Xact:
        xact_step();
        break;
    }
}

void RefHost::xact_step() {
    switch (step_) {
    case Step::Token: {
        if (!tx.idle()) return;
        if (sof_on_ && next_sop() + xact_estimate() > next_frame_) return;  // let the frame go first
        const uint8_t p = kind_ == "setup" ? pid::SETUP : kind_ == "out" ? pid::OUT : pid::IN;
        const Transmitter::Result r = tx.send(next_sop(), make_token(p, addr_, ep_));
        ref_eop_ = r.eop_end;
        if (p != pid::IN) {
            const Transmitter::Result d = tx.send(r.eop_end + ipd_bits_ * bit_, make_data(toggle_ != 0, data_));
            ref_eop_ = d.eop_end;
        }
        bus_eop_ = ref_eop_;
        wait_deadline_ = ref_eop_ + timeout_bits_ * bit_;
        step_ = Step::Wait;
        return;
    }
    case Step::Wait:
        if ((double)now_ > wait_deadline_ && !(rx_.in_packet() && (double)rx_.packet_start() <= wait_deadline_))
            finish("usb timeout");
        return;
    case Step::Ack:
        if (tx.idle()) finish(pending_result_);
        return;
    }
}

void RefHost::handle_resp(const RxEvent& ev) {
    const double d = ((double)ev.sop - ref_eop_) / bit_;
    log_.msg(2, "host", "device response after %.2f bit times", d);
    if (!ev.err.empty()) {
        finish("usb err " + ev.err);
        return;
    }
    const uint8_t p = ev.bytes[0];
    if (kind_ == "in" && (p == pid::DATA0 || p == pid::DATA1)) {
        const Bytes pl(ev.bytes.begin() + 1, ev.bytes.end() - 2);
        pending_result_ = std::string("usb ") + (p == pid::DATA1 ? "data1 " : "data0 ") + std::to_string(pl.size());
        if (!pl.empty()) pending_result_ += " " + hex(pl);
        bus_eop_ = tx.send((double)ev.end + ipd_bits_ * bit_, make_handshake(pid::ACK)).eop_end;
        step_ = Step::Ack;
        return;
    }
    if (p == pid::ACK && kind_ != "in") finish("usb ack");
    else if (p == pid::NAK) finish("usb nak");
    else if (p == pid::STALL) finish("usb stall");
    else finish(std::string("usb err unexpected ") + pid_name(p));
}

// ===========================================================================
// Vcd
// ===========================================================================
Vcd::~Vcd() { close(); }

bool Vcd::open(const std::string& path, const std::vector<std::string>& names, double fclk_hz) {
    f_ = fopen(path.c_str(), "w");
    if (!f_) return false;
    ps_per_cyc_ = 1e12 / fclk_hz;
    fprintf(f_, "$version bio-sim usb_model $end\n$timescale 1ps $end\n$scope module usb $end\n");
    for (size_t i = 0; i < names.size(); i++) fprintf(f_, "$var wire 1 %c %s $end\n", (char)('!' + i), names[i].c_str());
    fprintf(f_, "$upscope $end\n$enddefinitions $end\n#0\n$dumpvars\n");
    for (size_t i = 0; i < names.size(); i++) fprintf(f_, "0%c\n", (char)('!' + i));
    fprintf(f_, "$end\n");
    val_.assign(names.size(), 0);
    last_ps_ = 0;
    return true;
}

void Vcd::set(uint64_t cyc, size_t idx, uint8_t v) {
    if (!f_ || val_[idx] == v) return;
    val_[idx] = v;
    const uint64_t ps = (uint64_t)std::llround((double)cyc * ps_per_cyc_);
    if (ps != last_ps_) {
        fprintf(f_, "#%llu\n", (unsigned long long)ps);
        last_ps_ = ps;
    }
    fprintf(f_, "%u%c\n", v, (char)('!' + idx));
}

void Vcd::close() {
    if (f_) fclose(f_);
    f_ = nullptr;
}

// ===========================================================================
// UsbModel
// ===========================================================================
static void self_test() {
    // SETUP addr 0 ep 0 is 2D 00 10 on the wire; GET_DESCRIPTOR(DEVICE, 64)
    // as DATA0 ends with CRC16 DD 94.
    const Bytes tok = make_token(pid::SETUP, 0, 0);
    const Bytes dat = make_data(false, {0x80, 0x06, 0x00, 0x01, 0x00, 0x00, 0x40, 0x00});
    if (tok != Bytes{0x2D, 0x00, 0x10} || dat[9] != 0xDD || dat[10] != 0x94)
        throw std::runtime_error("usb_model: CRC self test failed");
}

UsbModel::UsbModel(const json& cfg, double fclk_hz) {
    self_test();
    clk_.fclk_hz = fclk_hz;
    log_.clk = &clk_;
    log_.verbose = cfg.value("verbose", 1);
    rng_.seed(cfg.value("seed", 1u));

    if (cfg.contains("pins")) {
        const json& p = cfg["pins"];
        pin_dp_ = p.value("dp", pin_dp_);
        pin_dm_ = p.value("dm", pin_dm_);
        pin_dir_ = p.value("dir", pin_dir_);
        pin_pwr_ = p.value("pwr", pin_pwr_);
    }
    if (pin_dp_ < 0 || pin_dp_ > 31 || pin_dm_ < 0 || pin_dm_ > 31 || pin_dir_ > 31 || pin_pwr_ > 31)
        throw std::runtime_error("usb_device: pins must be 0..31 (dir and pwr may be -1)");
    dir_drive_level_ = cfg.value("dir_drive_level", 0);
    pwr_on_level_ = cfg.value("pwr_on_level", 0);
    const long delay = std::max(0L, std::lround(clk_.ns(cfg.value("buffer_delay_ns", 3.0))));
    host_hist_.assign((size_t)delay + 1, HostDrive{});
    bus_hist_.assign((size_t)delay + 1, Wire{});

    const std::string kind = cfg.value("device", std::string("keyboard"));
    if (kind != "none") dev_ = std::make_unique<Device>(cfg, clk_, log_, rng_);

    host_ipd_bits_ = cfg.value("refhost_ipd_bits", host_ipd_bits_);
    host_timeout_bits_ = cfg.value("refhost_timeout_bits", host_timeout_bits_);
    if (cfg.value("refhost", false)) {
        host_ = std::make_unique<RefHost>(clk_, log_);
        host_->set_speed(dev_ ? dev_->speed() : Speed::Full);
        host_->set_timing(host_ipd_bits_, host_timeout_bits_);
    }

    const std::string trace = cfg.value("trace", std::string(""));
    if (!trace.empty()) {
        if (!vcd_.open(trace, {"dp", "dm", "host_oe", "dev_oe", "dir", "pwr"}, fclk_hz))
            throw std::runtime_error("usb_device: cannot open trace " + trace);
        tracing_ = true;
    }
    printf("[usb] model: D+=BIO%d D-=BIO%d DIR=BIO%d (drive level %d) PWR=BIO%d (on level %d) shifter delay %ld cyc%s%s%s\n",
           pin_dp_, pin_dm_, pin_dir_, dir_drive_level_, pin_pwr_, pwr_on_level_, delay,
           host_ ? ", reference host on" : "", tracing_ ? ", trace " : "", tracing_ ? trace.c_str() : "");
}

UsbModel::~UsbModel() { vcd_.close(); }

uint8_t UsbModel::pin_level(uint32_t out, uint32_t dir, int pin) const {
    if (pin < 0) return 1;
    if ((dir >> pin) & 1) return (out >> pin) & 1;
    return 1;  // BIO pads have weak pull-ups
}

void UsbModel::episode(Episode& e, bool cond) {
    if (cond) {
        e.cycles++;
        if (!e.active) {
            e.active = true;
            e.count++;
            log_.error("bus", "%s", e.what);
        }
    } else if (e.active) {
        e.active = false;
        log_.msg(1, "bus", "%s: ended", e.what);
    }
}

uint32_t UsbModel::step(uint64_t cycle, uint32_t out, uint32_t dir, uint32_t in) {
    now_ = cycle;
    log_.now = cycle;

    // BIO side of the level shifter. With no DIR pin the BIO pins drive the
    // bus directly whenever D+ is an output.
    const uint8_t dir_lvl = pin_level(out, dir, pin_dir_);
    const bool a_to_b = pin_dir_ >= 0 ? (dir_lvl == dir_drive_level_) : (((dir >> pin_dp_) & 1) != 0);
    HostDrive bio;
    bio.oe = a_to_b;
    bio.w = Wire{pin_level(out, dir, pin_dp_), pin_level(out, dir, pin_dm_)};
    const size_t n = host_hist_.size();
    host_hist_[hist_pos_] = bio;
    HostDrive h = host_hist_[(hist_pos_ + 1) % n];

    if (host_) {
        host_->tx.step(now_);
        h.oe = host_->tx.oe;
        h.w = host_->tx.out;
    }
    const bool powered = power_override_ >= 0
        ? (power_override_ != 0)
        : (pin_pwr_ < 0 || pin_level(out, dir, pin_pwr_) == pwr_on_level_);
    uint8_t d_oe = 0;
    if (dev_) {
        dev_->powered = powered;
        dev_->tx.step(now_);
        d_oe = dev_->tx.oe;
    }

    Wire bus;
    if (h.oe) bus = h.w;
    else if (d_oe) bus = dev_->tx.out;
    else if (dev_ && dev_->pulled_up()) bus = sym_wire(Sym::J, dev_->speed());
    else bus = Wire{0, 0};  // 15k pull-downs

    episode(bus_fight_, h.oe && d_oe);
    episode(se1_drive_, h.oe && h.w.dp && h.w.dm);
    episode(bside_fight_, !host_ && pin_dir_ >= 0 && !a_to_b && (((dir >> pin_dp_) | (dir >> pin_dm_)) & 1));

    bus_hist_[hist_pos_] = bus;
    const Wire seen = bus_hist_[(hist_pos_ + 1) % n];
    hist_pos_ = (hist_pos_ + 1) % n;

    if (first_ || bus != bus_) {
        first_ = false;
        bus_ = bus;
        if (dev_) dev_->on_bus_change(now_, bus);
        if (host_) host_->on_bus_change(now_, bus);
        if (tracing_) {
            vcd_.set(now_, 0, bus.dp);
            vcd_.set(now_, 1, bus.dm);
        }
    }
    if (dev_) dev_->step(now_, bus);
    if (host_) host_->step(now_, bus);
    if (tracing_) {
        vcd_.set(now_, 2, h.oe);
        vcd_.set(now_, 3, d_oe);
        vcd_.set(now_, 4, dir_lvl);
        vcd_.set(now_, 5, powered ? 1 : 0);
    }

    // What the BIO reads back on D+/D-.
    uint8_t in_dp, in_dm;
    if (a_to_b) {
        in_dp = pin_level(out, dir, pin_dp_);
        in_dm = pin_level(out, dir, pin_dm_);
    } else {
        in_dp = seen.dp;
        in_dm = seen.dm;
    }
    in = (in & ~(1u << pin_dp_)) | ((uint32_t)in_dp << pin_dp_);
    in = (in & ~(1u << pin_dm_)) | ((uint32_t)in_dm << pin_dm_);
    return in;
}

UsbModel::CmdResult UsbModel::command(const std::string& line) {
    CmdResult res;
    std::istringstream is(line);
    std::string cmd;
    is >> cmd;
    if (cmd == "usb") is >> cmd;
    std::string rest;
    std::getline(is, rest);
    const size_t b = rest.find_first_not_of(" \t");
    rest = b == std::string::npos ? "" : rest.substr(b);
    std::istringstream rs(rest);

    auto need_host = [&]() {
        if (host_) return true;
        res.reply = "usb err reference host is off (usb host on)";
        return false;
    };

    if (cmd.empty()) {
        res.reply = "usb err empty command";
    } else if (cmd == "power") {
        std::string state;
        rs >> state;
        if (state == "on") power_override_ = 1;
        else if (state == "off") power_override_ = 0;
        else if (state == "pin") power_override_ = -1;
        else {
            res.reply = "usb err power on|off|pin";
            return res;
        }
        if (dev_ && power_override_ >= 0) dev_->powered = (power_override_ != 0);
        res.reply = "usb ok power " + state;
    } else if (cmd == "attach" || cmd == "detach") {
        if (!dev_) res.reply = "usb err no device";
        else {
            dev_->attached = cmd == "attach";
            res.reply = "usb ok " + cmd + "ed";
        }
    } else if (cmd == "status") {
        res.reply = "usb ok " + (dev_ ? dev_->status() : std::string("no device"));
        if (host_) res.reply += std::string(" host=") + speed_name(host_->speed());
    } else if (cmd == "host") {
        std::string onoff, spd;
        rs >> onoff >> spd;
        if (onoff == "on") {
            if (!host_) {
                host_ = std::make_unique<RefHost>(clk_, log_);
                // Start its clock now: until its first step it would schedule
                // a reset or packet at cycle 0, which has long passed.
                host_->step(now_, bus_);
            }
            host_->set_timing(host_ipd_bits_, host_timeout_bits_);
            if (spd == "low") host_->set_speed(Speed::Low);
            else if (spd == "full") host_->set_speed(Speed::Full);
            else host_->set_speed(dev_ ? dev_->speed() : Speed::Full);
            res.reply = std::string("usb ok host on ") + speed_name(host_->speed());
        } else if (onoff == "off") {
            if (host_ && host_->busy()) res.reply = "usb err host busy";
            else {
                host_.reset();
                res.reply = "usb ok host off";
            }
        } else {
            res.reply = "usb err host on [low|full] | host off";
        }
    } else if (cmd == "sof") {
        std::string onoff;
        rs >> onoff;
        if (need_host()) {
            host_->set_sof(onoff == "on");
            res.reply = "usb ok sof " + std::string(onoff == "on" ? "on" : "off");
        }
    } else if (cmd == "reset") {
        double us = 20.0;
        rs >> us;
        if (need_host() && host_->start_reset(us, res.reply)) res.wait = host_cmd_ = true;
    } else if (cmd == "xact") {
        std::string kind, hexs;
        int addr = -1, ep = -1, toggle = 0;
        rs >> kind >> addr >> ep;
        if (kind == "out") rs >> toggle;
        std::getline(rs, hexs);
        Bytes data;
        if (addr < 0 || addr > 127 || ep < 0 || ep > 15 || !parse_hex(hexs, data)) {
            res.reply = "usb err xact setup <addr> <ep> <hex8> | out <addr> <ep> <toggle> [hex] | in <addr> <ep>";
        } else if (need_host() && host_->start_xact(kind, (uint8_t)addr, (uint8_t)ep, toggle, data, res.reply)) {
            res.wait = host_cmd_ = true;
        }
    } else if (cmd == "wait") {
        double us = 0;
        rs >> us;
        wait_end_ = now_ + (uint64_t)std::llround(clk_.us(us));
        res.wait = true;
        host_cmd_ = false;
    } else if (dev_) {
        try {
            dev_->command(cmd, rest, res.reply);
        } catch (const std::exception& e) {
            res.reply = std::string("usb err ") + e.what();
        }
    } else {
        res.reply = "usb err unknown command " + cmd;
    }
    return res;
}

bool UsbModel::command_done() const { return now_ >= wait_end_ && (!host_ || !host_->busy()); }

std::string UsbModel::command_result() const {
    if (host_cmd_ && host_) return host_->result();
    return "usb ok";
}

void UsbModel::summary() const {
    if (dev_) dev_->print_stats();
    for (const Episode* e : {&bus_fight_, &bside_fight_, &se1_drive_})
        if (e->count)
            printf("[usb] %s: %u episode(s), %llu cycles\n", e->what, e->count, (unsigned long long)e->cycles);
    printf("[usb] errors=%u\n", log_.errors);
}

}  // namespace usbsim
