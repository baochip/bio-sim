// =============================================================================
// CM7AAB_DW_640  (open-source replacement)
//
// Drop-in port-compatible replacement for the proprietary ARM CM7AAB
// netlist top-level.  Internally instantiates the open-source axi2ahb
// bridge (PULP axi2ahb).
//
// Width / feature differences handled:
//   - AWID/ARID: 16-bit → 4-bit (tie upper bits)
//   - AWLEN/ARLEN: 8-bit → 4-bit (single-beat, tie to 0)
//   - HSIZE: 2-bit → 3-bit (pad MSB with 0)
//   - RID/BID: 4-bit → 16-bit (zero-extend)
//   - WLAST: tied to 1 (single-beat transactions)
//   - AWBURST, ARBURST, AWLOCK, AWPROT, AWCACHE, AWUSER, AWSPARSE,
//     ARLOCK, ARPROT, ARCACHE, ARUSER, WUSER, RUSER,
//     HPROT, HMASTLOCK, EXREQ, EXRESP, HAUSER, HWUSER, HRUSER:
//     not supported by axi2ahb → tied off or ignored
// =============================================================================

module CM7AAB_DW_640 (
    // ---- Clock & Reset ----
    input                    CLK,
    input                    nSYSRESET,

    // ---- AXI Write Address ----
    input  [31:0]            AWADDR,
    input  [1:0]             AWBURST,
    input  [15:0]            AWID,
    input  [7:0]             AWLEN,
    input  [1:0]             AWSIZE,
    input                    AWLOCK,
    input  [2:0]             AWPROT,
    input  [3:0]             AWCACHE,
    input  [15:0]            AWUSER,
    input                    AWSPARSE,
    input                    AWVALID,
    output                   AWREADY,

    // ---- AXI Read Address ----
    input  [31:0]            ARADDR,
    input  [1:0]             ARBURST,
    input  [3:0]             ARCACHE,
    input  [15:0]            ARID,
    input  [7:0]             ARLEN,
    input                    ARLOCK,
    input  [2:0]             ARPROT,
    output                   ARREADY,
    input  [1:0]             ARSIZE,
    input  [15:0]            ARUSER,
    input                    ARVALID,

    // ---- AXI Write Data ----
    input                    WLAST,
    input  [3:0]             WSTRB,
    input  [31:0]            WDATA,
    input  [15:0]            WUSER,
    input                    WVALID,
    output                   WREADY,

    // ---- AXI Read Data ----
    input                    RREADY,
    output                   RVALID,
    output [15:0]            RID,
    output                   RLAST,
    output [31:0]            RDATA,
    output [15:0]            RUSER,
    output [1:0]             RRESP,

    // ---- AXI Write Response ----
    input                    BREADY,
    output                   BVALID,
    output [15:0]            BID,
    output [1:0]             BRESP,

    // ---- AHB-Lite Master ----
    output [1:0]             HTRANS,
    output [2:0]             HBURST,
    output [31:0]            HADDR,
    output                   HWRITE,
    output [2:0]             HSIZE,
    output [31:0]            HWDATA,
    output [3:0]             HPROT,
    output                   HMASTLOCK,

    // ---- AHB-Lite Slave Response ----
    input                    HREADY,
    input  [31:0]            HRDATA,
    input                    HRESP,

    // ---- Exclusive Access ----
    output                   EXREQ,
    input                    EXRESP,

    // ---- AHB Sideband USER ----
    output [15:0]            HAUSER,
    output [15:0]            HWUSER,
    input  [15:0]            HRUSER,

    // ---- DFT / Scan (tied off) ----
    input                    test_se,
    input                    test_si2,
    input                    test_si4,
    input                    test_si5,
    input                    test_si8,
    input                    test_si12,
    input                    test_si15,
    input                    test_si16,
    input                    test_si17,
    input                    test_si18,
    input                    test_si19,
    input                    test_si23,
    input                    test_si26,
    input                    test_si27,
    input                    test_si28,
    input                    test_si29,
    input                    test_si30,
    input                    test_si31,
    input                    test_si32,
    input                    test_si33,
    input                    test_si34,
    input                    test_si35,
    input                    test_si36,
    input                    test_si37,
    input                    test_si38,
    output                   test_so1,
    output                   test_so2,
    output                   test_so3,
    output                   test_so6,
    output                   test_so9,
    output                   test_so14,
    output                   test_so15,
    output                   test_so16,
    output                   test_so17,
    output                   test_so20,
    output                   test_so21,
    output                   test_so24,
    output                   test_so25,
    output                   test_so26,
    output                   test_so27,
    output                   test_so28,
    output                   test_so29,
    output                   test_so30,
    output                   test_so31,
    output                   test_so32,

    // ---- CTS / Clock-tree artefacts (ignore) ----
    input                    clock_opt_cts_func1_ZCTSNET_0,
    input                    clock_opt_cts_func1_ZCTSNET_1,
    input                    clock_opt_cts_func1_ctosc_gls_5,
    input                    clock_opt_cts_func1_ctosc_gls_14,
    input                    clock_opt_cts_func1_ctosc_gls_62
);

// =============================================================================
// Internal wires for the open-source bridge
// =============================================================================

// axi2ahb uses active-HIGH reset
wire oss_reset = ~nSYSRESET;

// Width-adapted AXI signals
wire [3:0]  oss_awid;
wire [3:0]  oss_arid;
wire [3:0]  oss_bid;
wire [3:0]  oss_rid;

// axi2ahb AHB outputs (2-bit HSIZE → pad to 3-bit)
wire [1:0]  oss_hsize;

// Unused bridge outputs (silence linters)
wire        oss_rlast;
wire [3:0]  _oss_wid_unused;

// =============================================================================
// Open-source AXI-to-AHB bridge instantiation
// =============================================================================
axi2ahb u_axi2ahb (
    .clk        (CLK),
    .reset      (oss_reset),

    // ---- Write Address ----
    .AWID       (oss_awid),
    .AWADDR     (AWADDR),
    .AWLEN      (4'b0),              // single-beat
    .AWSIZE     (AWSIZE),
    .AWVALID    (AWVALID),
    .AWREADY    (AWREADY),

    // ---- Write Data ----
    .WID        (_oss_wid_unused),
    .WDATA      (WDATA),
    .WSTRB      (WSTRB),
    .WLAST      (1'b1),              // single-beat
    .WVALID     (WVALID),
    .WREADY     (WREADY),

    // ---- Write Response ----
    .BID        (oss_bid),
    .BRESP      (BRESP),
    .BVALID     (BVALID),
    .BREADY     (BREADY),

    // ---- Read Address ----
    .ARID       (oss_arid),
    .ARADDR     (ARADDR),
    .ARLEN      (4'b0),              // single-beat
    .ARSIZE     (ARSIZE),
    .ARVALID    (ARVALID),
    .ARREADY    (ARREADY),

    // ---- Read Data ----
    .RID        (oss_rid),
    .RDATA      (RDATA),
    .RRESP      (RRESP),
    .RLAST      (oss_rlast),
    .RVALID     (RVALID),
    .RREADY     (RREADY),

    // ---- AHB-Lite Master ----
    .HADDR      (HADDR),
    .HBURST     (HBURST),
    .HSIZE      (oss_hsize),
    .HTRANS     (HTRANS),
    .HWRITE     (HWRITE),
    .HWDATA     (HWDATA),
    .HRDATA     (HRDATA),
    .HREADY     (HREADY),
    .HRESP      (HRESP)
);

// =============================================================================
// Port adaptations
// =============================================================================

// HSIZE: 2-bit → 3-bit (MSB always 0 for 32-bit data path)
assign HSIZE = {1'b0, oss_hsize};

// RID / BID: 4-bit → 16-bit zero-extend
assign RID = {12'b0, oss_rid};
assign BID = {12'b0, oss_bid};

// RLAST: single-beat → always 1
assign RLAST = 1'b1;

// =============================================================================
// Features not supported by axi2ahb – tie off
// =============================================================================
assign HPROT     = 4'b0;
assign HMASTLOCK = 1'b0;
assign EXREQ     = 1'b0;
assign HAUSER    = 16'b0;
assign HWUSER    = 16'b0;
assign RUSER     = 16'b0;

// =============================================================================
// DFT / Scan – ground inputs, float outputs
// =============================================================================
assign test_so1  = 1'bz;
assign test_so2  = 1'bz;
assign test_so3  = 1'bz;
assign test_so6  = 1'bz;
assign test_so9  = 1'bz;
assign test_so14 = 1'bz;
assign test_so15 = 1'bz;
assign test_so16 = 1'bz;
assign test_so17 = 1'bz;
assign test_so20 = 1'bz;
assign test_so21 = 1'bz;
assign test_so24 = 1'bz;
assign test_so25 = 1'bz;
assign test_so26 = 1'bz;
assign test_so27 = 1'bz;
assign test_so28 = 1'bz;
assign test_so29 = 1'bz;
assign test_so30 = 1'bz;
assign test_so31 = 1'bz;
assign test_so32 = 1'bz;

// =============================================================================
// Silence unused-input lint warnings
// =============================================================================
// The following inputs are intentionally unconnected:
//   AWBURST, AWID, AWLEN, AWLOCK, AWPROT, AWCACHE, AWUSER, AWSPARSE,
//   ARBURST, ARID, ARCACHE, ARLEN, ARLOCK, ARPROT, ARUSER,
//   WLAST, WUSER, EXRESP, HRUSER,
//   test_se, test_si*, clock_opt_cts_func1_*
//
// Lint suppression (pick whichever your flow honours):
/* verilator lint_off UNUSEDSIGNAL */
// synthesis translate_off
logic [0:0] _lint_unused;
assign _lint_unused = 1'b0
    ^ AWBURST[0] ^ AWID[0] ^ AWLEN[0] ^ AWLOCK ^ AWPROT[0] ^ AWCACHE[0]
    ^ AWUSER[0] ^ AWSPARSE
    ^ ARBURST[0] ^ ARID[0] ^ ARCACHE[0] ^ ARLEN[0] ^ ARLOCK ^ ARPROT[0] ^ ARUSER[0]
    ^ WLAST ^ WUSER[0] ^ EXRESP ^ HRUSER[0]
    ^ test_se ^ test_si2 ^ test_si4 ^ test_si5 ^ test_si8 ^ test_si12
    ^ test_si15 ^ test_si16 ^ test_si17 ^ test_si18 ^ test_si19 ^ test_si23
    ^ test_si26 ^ test_si27 ^ test_si28 ^ test_si29 ^ test_si30 ^ test_si31
    ^ test_si32 ^ test_si33 ^ test_si34 ^ test_si35 ^ test_si36 ^ test_si37
    ^ test_si38
    ^ clock_opt_cts_func1_ZCTSNET_0 ^ clock_opt_cts_func1_ZCTSNET_1
    ^ clock_opt_cts_func1_ctosc_gls_5 ^ clock_opt_cts_func1_ctosc_gls_14
    ^ clock_opt_cts_func1_ctosc_gls_62
    ^ oss_rlast ^ oss_awid[0] ^ oss_arid[0];
// synthesis translate_on
/* verilator lint_on UNUSEDSIGNAL */

endmodule