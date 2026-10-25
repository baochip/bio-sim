/*
A few notes on things to double-check when you integrate this:

    dmaclk — The RTL has a dmaclk input but the netlist doesn't expose it. If the netlist internally uses hclk for the AHB domain (which it appears to, given hclk is the only AHB-domain clock on the netlist port list), then dmaclk is simply unused in the adapter. If it should drive something, you'll need to know what the netlister mapped it to.

    rbif instances 2 and 3 — The netlist has no ramclk port for those two (only ramcen, ramaddr, ramwen, ramgwen, ramwdata, ramrdata, ramtrm). The RTL interface declares ramclk on all four. The adapter simply doesn't drive it for instances 2/3, which matches the netlist.

    ahbm_hresp — The netlist declares it as a 1-bit input, while the AHB spec typically uses a 2-bit response. The adapter passes it through as-is; if the RTL internally expects 2 bits you may need to widen it.

    axim_awid / axim_arid width — The netlist uses [5:0] (6 bits), which matches IDW=6 in the flattened name. The RTL axiif default is IDW=8, so the instantiation must use #(.IDW(6)) or the interface must be parameterized accordingly. Since the adapter just wires the interface signals through, the interface instantiation at the caller level needs the right parameters.

13,366 tokens · 69.5 tok/s
*/

module bio_bdma #(
    parameter APW = 12,
    parameter DW = 32,
    parameter CHNLC = 8,
    parameter EVC = 192,
    parameter AHBMID4 = 4'h0  // daric_cfg::AMBAID4_MDMA
)
(
    input  logic         aclk,
    input  logic         pclk,
    input  logic         hclk,
    input  logic         dmaclk,
    input  logic         reset_n,
    input  logic         cmatpg,
    input  logic         cmbist,
    input  logic [2:0]   sramtrm,
    rbif.slave           rbif_bioram1kx32[0:3],

    ioif.drive           bio_gpio[0:31],

    output logic   [3:0] irq,
    input  logic [EVC-1:0] dmareq,

    apbif.slavein        apbs,
    apbif.slave          apbx,

    apbif.slavein        apbs_imem[0:3],
    apbif.slave          apbx_imem[0:3],

    apbif.slavein        apbs_fifo[0:3],
    apbif.slave          apbx_fifo[0:3],

    axiif.master         axim,
    ahbif.master         ahbm
);

    // =========================================================================
    // Internal wires for the netlist module
    // =========================================================================

    // --- rbif_bioram1kx32 ---
    wire        rbif_bioram1kx32_0__ramclk;
    wire        rbif_bioram1kx32_0__ramcen;
    wire [9:0]  rbif_bioram1kx32_0__ramaddr;
    wire [31:0] rbif_bioram1kx32_0__ramwen;
    wire        rbif_bioram1kx32_0__ramgwen;
    wire [31:0] rbif_bioram1kx32_0__ramwdata;
    wire [31:0] rbif_bioram1kx32_0__ramrdata;
    wire [15:0] rbif_bioram1kx32_0__ramtrm;

    wire        rbif_bioram1kx32_1__ramclk;
    wire        rbif_bioram1kx32_1__ramcen;
    wire [9:0]  rbif_bioram1kx32_1__ramaddr;
    wire [31:0] rbif_bioram1kx32_1__ramwen;
    wire        rbif_bioram1kx32_1__ramgwen;
    wire [31:0] rbif_bioram1kx32_1__ramwdata;
    wire [31:0] rbif_bioram1kx32_1__ramrdata;
    wire [15:0] rbif_bioram1kx32_1__ramtrm;

    wire        rbif_bioram1kx32_2__ramcen;
    wire [9:0]  rbif_bioram1kx32_2__ramaddr;
    wire [31:0] rbif_bioram1kx32_2__ramwen;
    wire        rbif_bioram1kx32_2__ramgwen;
    wire [31:0] rbif_bioram1kx32_2__ramwdata;
    wire [31:0] rbif_bioram1kx32_2__ramrdata;
    wire [15:0] rbif_bioram1kx32_2__ramtrm;

    wire        rbif_bioram1kx32_3__ramcen;
    wire [9:0]  rbif_bioram1kx32_3__ramaddr;
    wire [31:0] rbif_bioram1kx32_3__ramwen;
    wire        rbif_bioram1kx32_3__ramgwen;
    wire [31:0] rbif_bioram1kx32_3__ramwdata;
    wire [31:0] rbif_bioram1kx32_3__ramrdata;
    wire [15:0] rbif_bioram1kx32_3__ramtrm;

    // --- bio_gpio (generate will declare per-instance wires) ---
    wire        bio_gpio_0__po,  bio_gpio_0__oe,  bio_gpio_0__pu,  bio_gpio_0__pi;
    wire        bio_gpio_1__po,  bio_gpio_1__oe,  bio_gpio_1__pu,  bio_gpio_1__pi;
    wire        bio_gpio_2__po,  bio_gpio_2__oe,  bio_gpio_2__pu,  bio_gpio_2__pi;
    wire        bio_gpio_3__po,  bio_gpio_3__oe,  bio_gpio_3__pu,  bio_gpio_3__pi;
    wire        bio_gpio_4__po,  bio_gpio_4__oe,  bio_gpio_4__pu,  bio_gpio_4__pi;
    wire        bio_gpio_5__po,  bio_gpio_5__oe,  bio_gpio_5__pu,  bio_gpio_5__pi;
    wire        bio_gpio_6__po,  bio_gpio_6__oe,  bio_gpio_6__pu,  bio_gpio_6__pi;
    wire        bio_gpio_7__po,  bio_gpio_7__oe,  bio_gpio_7__pu,  bio_gpio_7__pi;
    wire        bio_gpio_8__po,  bio_gpio_8__oe,  bio_gpio_8__pu,  bio_gpio_8__pi;
    wire        bio_gpio_9__po,  bio_gpio_9__oe,  bio_gpio_9__pu,  bio_gpio_9__pi;
    wire        bio_gpio_10__po, bio_gpio_10__oe, bio_gpio_10__pu, bio_gpio_10__pi;
    wire        bio_gpio_11__po, bio_gpio_11__oe, bio_gpio_11__pu, bio_gpio_11__pi;
    wire        bio_gpio_12__po, bio_gpio_12__oe, bio_gpio_12__pu, bio_gpio_12__pi;
    wire        bio_gpio_13__po, bio_gpio_13__oe, bio_gpio_13__pu, bio_gpio_13__pi;
    wire        bio_gpio_14__po, bio_gpio_14__oe, bio_gpio_14__pu, bio_gpio_14__pi;
    wire        bio_gpio_15__po, bio_gpio_15__oe, bio_gpio_15__pu, bio_gpio_15__pi;
    wire        bio_gpio_16__po, bio_gpio_16__oe, bio_gpio_16__pu, bio_gpio_16__pi;
    wire        bio_gpio_17__po, bio_gpio_17__oe, bio_gpio_17__pu, bio_gpio_17__pi;
    wire        bio_gpio_18__po, bio_gpio_18__oe, bio_gpio_18__pu, bio_gpio_18__pi;
    wire        bio_gpio_19__po, bio_gpio_19__oe, bio_gpio_19__pu, bio_gpio_19__pi;
    wire        bio_gpio_20__po, bio_gpio_20__oe, bio_gpio_20__pu, bio_gpio_20__pi;
    wire        bio_gpio_21__po, bio_gpio_21__oe, bio_gpio_21__pu, bio_gpio_21__pi;
    wire        bio_gpio_22__po, bio_gpio_22__oe, bio_gpio_22__pu, bio_gpio_22__pi;
    wire        bio_gpio_23__po, bio_gpio_23__oe, bio_gpio_23__pu, bio_gpio_23__pi;
    wire        bio_gpio_24__po, bio_gpio_24__oe, bio_gpio_24__pu, bio_gpio_24__pi;
    wire        bio_gpio_25__po, bio_gpio_25__oe, bio_gpio_25__pu, bio_gpio_25__pi;
    wire        bio_gpio_26__po, bio_gpio_26__oe, bio_gpio_26__pu, bio_gpio_26__pi;
    wire        bio_gpio_27__po, bio_gpio_27__oe, bio_gpio_27__pu, bio_gpio_27__pi;
    wire        bio_gpio_28__po, bio_gpio_28__oe, bio_gpio_28__pu, bio_gpio_28__pi;
    wire        bio_gpio_29__po, bio_gpio_29__oe, bio_gpio_29__pu, bio_gpio_29__pi;
    wire        bio_gpio_30__po, bio_gpio_30__oe, bio_gpio_30__pu, bio_gpio_30__pi;
    wire        bio_gpio_31__po, bio_gpio_31__oe, bio_gpio_31__pu, bio_gpio_31__pi;

    // --- apbs (slavein: all inputs) ---
    wire        apbs_apbactive;
    wire [11:0] apbs_paddr;
    wire        apbs_penable;
    wire [2:0]  apbs_pprot;
    wire [31:0] apbs_prdata;
    wire        apbs_pready;
    wire        apbs_psel;
    wire        apbs_pslverr;
    wire [3:0]  apbs_pstrb;
    wire [31:0] apbs_pwdata;
    wire        apbs_pwrite;

    // --- apbx (slave: req in, rsp out) ---
    wire        apbx_apbactive;
    wire [11:0] apbx_paddr;
    wire        apbx_penable;
    wire [2:0]  apbx_pprot;
    wire [31:0] apbx_prdata;
    wire        apbx_pready;
    wire        apbx_psel;
    wire        apbx_pslverr;
    wire [3:0]  apbx_pstrb;
    wire [31:0] apbx_pwdata;
    wire        apbx_pwrite;

    // --- apbs_imem[0:3] (slavein: all inputs) ---
    wire        apbs_imem_0__apbactive, apbs_imem_0__penable, apbs_imem_0__psel, apbs_imem_0__pready, apbs_imem_0__pslverr, apbs_imem_0__pwrite;
    wire [11:0] apbs_imem_0__paddr;
    wire [2:0]  apbs_imem_0__pprot;
    wire [31:0] apbs_imem_0__prdata, apbs_imem_0__pwdata;
    wire [3:0]  apbs_imem_0__pstrb;

    wire        apbs_imem_1__apbactive, apbs_imem_1__penable, apbs_imem_1__psel, apbs_imem_1__pready, apbs_imem_1__pslverr, apbs_imem_1__pwrite;
    wire [11:0] apbs_imem_1__paddr;
    wire [2:0]  apbs_imem_1__pprot;
    wire [31:0] apbs_imem_1__prdata, apbs_imem_1__pwdata;
    wire [3:0]  apbs_imem_1__pstrb;

    wire        apbs_imem_2__apbactive, apbs_imem_2__penable, apbs_imem_2__psel, apbs_imem_2__pready, apbs_imem_2__pslverr, apbs_imem_2__pwrite;
    wire [11:0] apbs_imem_2__paddr;
    wire [2:0]  apbs_imem_2__pprot;
    wire [31:0] apbs_imem_2__prdata, apbs_imem_2__pwdata;
    wire [3:0]  apbs_imem_2__pstrb;

    wire        apbs_imem_3__apbactive, apbs_imem_3__penable, apbs_imem_3__psel, apbs_imem_3__pready, apbs_imem_3__pslverr, apbs_imem_3__pwrite;
    wire [11:0] apbs_imem_3__paddr;
    wire [2:0]  apbs_imem_3__pprot;
    wire [31:0] apbs_imem_3__prdata, apbs_imem_3__pwdata;
    wire [3:0]  apbs_imem_3__pstrb;

    // --- apbx_imem[0:3] (slave: req in, rsp out) ---
    wire        apbx_imem_0__apbactive, apbx_imem_0__penable, apbx_imem_0__psel, apbx_imem_0__pready, apbx_imem_0__pslverr, apbx_imem_0__pwrite;
    wire [11:0] apbx_imem_0__paddr;
    wire [2:0]  apbx_imem_0__pprot;
    wire [31:0] apbx_imem_0__prdata, apbx_imem_0__pwdata;
    wire [3:0]  apbx_imem_0__pstrb;

    wire        apbx_imem_1__apbactive, apbx_imem_1__penable, apbx_imem_1__psel, apbx_imem_1__pready, apbx_imem_1__pslverr, apbx_imem_1__pwrite;
    wire [11:0] apbx_imem_1__paddr;
    wire [2:0]  apbx_imem_1__pprot;
    wire [31:0] apbx_imem_1__prdata, apbx_imem_1__pwdata;
    wire [3:0]  apbx_imem_1__pstrb;

    wire        apbx_imem_2__apbactive, apbx_imem_2__penable, apbx_imem_2__psel, apbx_imem_2__pready, apbx_imem_2__pslverr, apbx_imem_2__pwrite;
    wire [11:0] apbx_imem_2__paddr;
    wire [2:0]  apbx_imem_2__pprot;
    wire [31:0] apbx_imem_2__prdata, apbx_imem_2__pwdata;
    wire [3:0]  apbx_imem_2__pstrb;

    wire        apbx_imem_3__apbactive, apbx_imem_3__penable, apbx_imem_3__psel, apbx_imem_3__pready, apbx_imem_3__pslverr, apbx_imem_3__pwrite;
    wire [11:0] apbx_imem_3__paddr;
    wire [2:0]  apbx_imem_3__pprot;
    wire [31:0] apbx_imem_3__prdata, apbx_imem_3__pwdata;
    wire [3:0]  apbx_imem_3__pstrb;

    // --- apbs_fifo[0:3] (slavein: all inputs) ---
    wire        apbs_fifo_0__apbactive, apbs_fifo_0__penable, apbs_fifo_0__psel, apbs_fifo_0__pready, apbs_fifo_0__pslverr, apbs_fifo_0__pwrite;
    wire [11:0] apbs_fifo_0__paddr;
    wire [2:0]  apbs_fifo_0__pprot;
    wire [31:0] apbs_fifo_0__prdata, apbs_fifo_0__pwdata;
    wire [3:0]  apbs_fifo_0__pstrb;

    wire        apbs_fifo_1__apbactive, apbs_fifo_1__penable, apbs_fifo_1__psel, apbs_fifo_1__pready, apbs_fifo_1__pslverr, apbs_fifo_1__pwrite;
    wire [11:0] apbs_fifo_1__paddr;
    wire [2:0]  apbs_fifo_1__pprot;
    wire [31:0] apbs_fifo_1__prdata, apbs_fifo_1__pwdata;
    wire [3:0]  apbs_fifo_1__pstrb;

    wire        apbs_fifo_2__apbactive, apbs_fifo_2__penable, apbs_fifo_2__psel, apbs_fifo_2__pready, apbs_fifo_2__pslverr, apbs_fifo_2__pwrite;
    wire [11:0] apbs_fifo_2__paddr;
    wire [2:0]  apbs_fifo_2__pprot;
    wire [31:0] apbs_fifo_2__prdata, apbs_fifo_2__pwdata;
    wire [3:0]  apbs_fifo_2__pstrb;

    wire        apbs_fifo_3__apbactive, apbs_fifo_3__penable, apbs_fifo_3__psel, apbs_fifo_3__pready, apbs_fifo_3__pslverr, apbs_fifo_3__pwrite;
    wire [11:0] apbs_fifo_3__paddr;
    wire [2:0]  apbs_fifo_3__pprot;
    wire [31:0] apbs_fifo_3__prdata, apbs_fifo_3__pwdata;
    wire [3:0]  apbs_fifo_3__pstrb;

    // --- apbx_fifo[0:3] (slave: req in, rsp out) ---
    wire        apbx_fifo_0__apbactive, apbx_fifo_0__penable, apbx_fifo_0__psel, apbx_fifo_0__pready, apbx_fifo_0__pslverr, apbx_fifo_0__pwrite;
    wire [11:0] apbx_fifo_0__paddr;
    wire [2:0]  apbx_fifo_0__pprot;
    wire [31:0] apbx_fifo_0__prdata, apbx_fifo_0__pwdata;
    wire [3:0]  apbx_fifo_0__pstrb;

    wire        apbx_fifo_1__apbactive, apbx_fifo_1__penable, apbx_fifo_1__psel, apbx_fifo_1__pready, apbx_fifo_1__pslverr, apbx_fifo_1__pwrite;
    wire [11:0] apbx_fifo_1__paddr;
    wire [2:0]  apbx_fifo_1__pprot;
    wire [31:0] apbx_fifo_1__prdata, apbx_fifo_1__pwdata;
    wire [3:0]  apbx_fifo_1__pstrb;

    wire        apbx_fifo_2__apbactive, apbx_fifo_2__penable, apbx_fifo_2__psel, apbx_fifo_2__pready, apbx_fifo_2__pslverr, apbx_fifo_2__pwrite;
    wire [11:0] apbx_fifo_2__paddr;
    wire [2:0]  apbx_fifo_2__pprot;
    wire [31:0] apbx_fifo_2__prdata, apbx_fifo_2__pwdata;
    wire [3:0]  apbx_fifo_2__pstrb;

    wire        apbx_fifo_3__apbactive, apbx_fifo_3__penable, apbx_fifo_3__psel, apbx_fifo_3__pready, apbx_fifo_3__pslverr, apbx_fifo_3__pwrite;
    wire [11:0] apbx_fifo_3__paddr;
    wire [2:0]  apbx_fifo_3__pprot;
    wire [31:0] apbx_fifo_3__prdata, apbx_fifo_3__pwdata;
    wire [3:0]  apbx_fifo_3__pstrb;

    // --- axim (master) ---
    wire        axim_arvalid;   wire        axim_arready;
    wire [31:0] axim_araddr;   wire [5:0]  axim_arid;
    wire [1:0]  axim_arburst;  wire [7:0]  axim_arlen;
    wire [2:0]  axim_arsize;   wire        axim_arlock;
    wire [3:0]  axim_arcache;  wire [2:0]  axim_arprot;
    wire        axim_armaster; wire [3:0]  axim_arinner;
    wire        axim_arshare;  wire [7:0]  axim_aruser;

    wire        axim_awvalid;  wire        axim_awready;
    wire [31:0] axim_awaddr;   wire [5:0]  axim_awid;
    wire [1:0]  axim_awburst;  wire [7:0]  axim_awlen;
    wire [2:0]  axim_awsize;   wire        axim_awlock;
    wire [3:0]  axim_awcache;  wire [2:0]  axim_awprot;
    wire        axim_awmaster; wire [3:0]  axim_awinner;
    wire        axim_awshare;  wire        axim_awsparse;
    wire [7:0]  axim_awuser;

    wire        axim_rvalid;   wire        axim_rready;
    wire [5:0]  axim_rid;      wire        axim_rlast;
    wire [1:0]  axim_rresp;    wire [31:0] axim_rdata;
    wire [7:0]  axim_ruser;

    wire        axim_wvalid;   wire        axim_wready;
    wire [5:0]  axim_wid;      wire        axim_wlast;
    wire [3:0]  axim_wstrb;    wire [31:0] axim_wdata;
    wire [7:0]  axim_wuser;

    wire        axim_bvalid;   wire        axim_bready;
    wire [5:0]  axim_bid;      wire [1:0]  axim_bresp;
    wire [7:0]  axim_buser;

    // --- ahbm (master) ---
    wire        ahbm_hsel;
    wire [31:0] ahbm_haddr;
    wire [1:0]  ahbm_htrans;
    wire        ahbm_hwrite;
    wire [2:0]  ahbm_hsize;
    wire [2:0]  ahbm_hburst;
    wire [3:0]  ahbm_hprot;
    wire [3:0]  ahbm_hmaster;
    wire [31:0] ahbm_hwdata;
    wire        ahbm_hmasterlock;
    wire        ahbm_hreadym;
    wire [3:0]  ahbm_hauser;
    wire [3:0]  ahbm_hwuser;
    wire [31:0] ahbm_hrdata;
    wire        ahbm_hready;
    wire        ahbm_hresp;
    wire [3:0]  ahbm_hruser;

    // --- test / scan / clock-gating (tied off) ---
    wire        test_se;
    wire        Internal_scan_in;
    wire        ScanCompression_mode_in;
    wire        clock_opt_cts_func1_ZCTSNET_7;
    wire        clock_opt_cts_func1_ctosc_gls_5;

    wire        test_si1,  test_si4,  test_si5,  test_si7,  test_si8;
    wire        test_si12, test_si13, test_si17, test_si18;
    wire        test_si21, test_si22, test_si23, test_si24, test_si25, test_si26, test_si27, test_si28, test_si29, test_si30;
    wire        test_si31, test_si32, test_si33, test_si34, test_si35, test_si36, test_si37, test_si38, test_si39, test_si40;
    wire        test_si41, test_si42, test_si43, test_si44, test_si45, test_si46, test_si47, test_si48, test_si49, test_si50;
    wire        test_si51, test_si52, test_si53, test_si54, test_si55, test_si56, test_si57, test_si58, test_si59, test_si60;
    wire        test_si61, test_si62, test_si63, test_si64, test_si65, test_si66, test_si67, test_si68, test_si69, test_si70;
    wire        test_si71, test_si72, test_si73, test_si74, test_si75, test_si76, test_si77, test_si78, test_si79, test_si80;
    wire        test_si81, test_si82, test_si83, test_si84, test_si85, test_si86, test_si87, test_si88;

    wire        test_so1,  test_so2,  test_so3,  test_so4,  test_so6,  test_so8;
    wire        test_so13, test_so15, test_so16, test_so18;
    wire        test_so26, test_so27, test_so28, test_so29, test_so30, test_so31, test_so32, test_so33, test_so34, test_so35;
    wire        test_so36, test_so37, test_so38, test_so39, test_so40, test_so41, test_so42, test_so43, test_so44, test_so45;
    wire        test_so46, test_so47, test_so48, test_so49, test_so50, test_so51, test_so52, test_so53, test_so54, test_so55;
    wire        test_so56, test_so57, test_so58, test_so59, test_so60, test_so61, test_so62;
    wire        test_so63, test_so64, test_so65, test_so66, test_so67, test_so68, test_so69, test_so70, test_so71, test_so72;
    wire        test_so73, test_so74, test_so75, test_so76, test_so77, test_so78, test_so79, test_so80, test_so81, test_so82;

    // =========================================================================
    // Interface-to-wire assignments (input side of netlist)
    // =========================================================================

    // rbif
    assign rbif_bioram1kx32_0__ramclk   = rbif_bioram1kx32[0].ramclk;
    assign rbif_bioram1kx32_0__ramcen   = rbif_bioram1kx32[0].ramcen;
    assign rbif_bioram1kx32_0__ramaddr  = rbif_bioram1kx32[0].ramaddr;
    assign rbif_bioram1kx32_0__ramwen   = rbif_bioram1kx32[0].ramwen;
    assign rbif_bioram1kx32_0__ramgwen  = rbif_bioram1kx32[0].ramgwen;
    assign rbif_bioram1kx32_0__ramwdata = rbif_bioram1kx32[0].ramwdata;
    assign rbif_bioram1kx32_0__ramtrm   = rbif_bioram1kx32[0].ramtrm;
    assign rbif_bioram1kx32[0].ramrdata = rbif_bioram1kx32_0__ramrdata;

    assign rbif_bioram1kx32_1__ramclk   = rbif_bioram1kx32[1].ramclk;
    assign rbif_bioram1kx32_1__ramcen   = rbif_bioram1kx32[1].ramcen;
    assign rbif_bioram1kx32_1__ramaddr  = rbif_bioram1kx32[1].ramaddr;
    assign rbif_bioram1kx32_1__ramwen   = rbif_bioram1kx32[1].ramwen;
    assign rbif_bioram1kx32_1__ramgwen  = rbif_bioram1kx32[1].ramgwen;
    assign rbif_bioram1kx32_1__ramwdata = rbif_bioram1kx32[1].ramwdata;
    assign rbif_bioram1kx32_1__ramtrm   = rbif_bioram1kx32[1].ramtrm;
    assign rbif_bioram1kx32[1].ramrdata = rbif_bioram1kx32_1__ramrdata;

    // instances 2 and 3 have no ramclk in the netlist
    assign rbif_bioram1kx32_2__ramcen   = rbif_bioram1kx32[2].ramcen;
    assign rbif_bioram1kx32_2__ramaddr  = rbif_bioram1kx32[2].ramaddr;
    assign rbif_bioram1kx32_2__ramwen   = rbif_bioram1kx32[2].ramwen;
    assign rbif_bioram1kx32_2__ramgwen  = rbif_bioram1kx32[2].ramgwen;
    assign rbif_bioram1kx32_2__ramwdata = rbif_bioram1kx32[2].ramwdata;
    assign rbif_bioram1kx32_2__ramtrm   = rbif_bioram1kx32[2].ramtrm;
    assign rbif_bioram1kx32[2].ramrdata = rbif_bioram1kx32_2__ramrdata;

    assign rbif_bioram1kx32_3__ramcen   = rbif_bioram1kx32[3].ramcen;
    assign rbif_bioram1kx32_3__ramaddr  = rbif_bioram1kx32[3].ramaddr;
    assign rbif_bioram1kx32_3__ramwen   = rbif_bioram1kx32[3].ramwen;
    assign rbif_bioram1kx32_3__ramgwen  = rbif_bioram1kx32[3].ramgwen;
    assign rbif_bioram1kx32_3__ramwdata = rbif_bioram1kx32[3].ramwdata;
    assign rbif_bioram1kx32_3__ramtrm   = rbif_bioram1kx32[3].ramtrm;
    assign rbif_bioram1kx32[3].ramrdata = rbif_bioram1kx32_3__ramrdata;

    // bio_gpio
    assign bio_gpio[0].po  = bio_gpio_0__po;   assign bio_gpio[0].oe  = bio_gpio_0__oe;
    assign bio_gpio[0].pu  = bio_gpio_0__pu;   assign bio_gpio_0__pi  = bio_gpio[0].pi;
    assign bio_gpio[1].po  = bio_gpio_1__po;   assign bio_gpio[1].oe  = bio_gpio_1__oe;
    assign bio_gpio[1].pu  = bio_gpio_1__pu;   assign bio_gpio_1__pi  = bio_gpio[1].pi;
    assign bio_gpio[2].po  = bio_gpio_2__po;   assign bio_gpio[2].oe  = bio_gpio_2__oe;
    assign bio_gpio[2].pu  = bio_gpio_2__pu;   assign bio_gpio_2__pi  = bio_gpio[2].pi;
    assign bio_gpio[3].po  = bio_gpio_3__po;   assign bio_gpio[3].oe  = bio_gpio_3__oe;
    assign bio_gpio[3].pu  = bio_gpio_3__pu;   assign bio_gpio_3__pi  = bio_gpio[3].pi;
    assign bio_gpio[4].po  = bio_gpio_4__po;   assign bio_gpio[4].oe  = bio_gpio_4__oe;
    assign bio_gpio[4].pu  = bio_gpio_4__pu;   assign bio_gpio_4__pi  = bio_gpio[4].pi;
    assign bio_gpio[5].po  = bio_gpio_5__po;   assign bio_gpio[5].oe  = bio_gpio_5__oe;
    assign bio_gpio[5].pu  = bio_gpio_5__pu;   assign bio_gpio_5__pi  = bio_gpio[5].pi;
    assign bio_gpio[6].po  = bio_gpio_6__po;   assign bio_gpio[6].oe  = bio_gpio_6__oe;
    assign bio_gpio[6].pu  = bio_gpio_6__pu;   assign bio_gpio_6__pi  = bio_gpio[6].pi;
    assign bio_gpio[7].po  = bio_gpio_7__po;   assign bio_gpio[7].oe  = bio_gpio_7__oe;
    assign bio_gpio[7].pu  = bio_gpio_7__pu;   assign bio_gpio_7__pi  = bio_gpio[7].pi;
    assign bio_gpio[8].po  = bio_gpio_8__po;   assign bio_gpio[8].oe  = bio_gpio_8__oe;
    assign bio_gpio[8].pu  = bio_gpio_8__pu;   assign bio_gpio_8__pi  = bio_gpio[8].pi;
    assign bio_gpio[9].po  = bio_gpio_9__po;   assign bio_gpio[9].oe  = bio_gpio_9__oe;
    assign bio_gpio[9].pu  = bio_gpio_9__pu;   assign bio_gpio_9__pi  = bio_gpio[9].pi;
    assign bio_gpio[10].po = bio_gpio_10__po;  assign bio_gpio[10].oe = bio_gpio_10__oe;
    assign bio_gpio[10].pu = bio_gpio_10__pu;  assign bio_gpio_10__pi = bio_gpio[10].pi;
    assign bio_gpio[11].po = bio_gpio_11__po;  assign bio_gpio[11].oe = bio_gpio_11__oe;
    assign bio_gpio[11].pu = bio_gpio_11__pu;  assign bio_gpio_11__pi = bio_gpio[11].pi;
    assign bio_gpio[12].po = bio_gpio_12__po;  assign bio_gpio[12].oe = bio_gpio_12__oe;
    assign bio_gpio[12].pu = bio_gpio_12__pu;  assign bio_gpio_12__pi = bio_gpio[12].pi;
    assign bio_gpio[13].po = bio_gpio_13__po;  assign bio_gpio[13].oe = bio_gpio_13__oe;
    assign bio_gpio[13].pu = bio_gpio_13__pu;  assign bio_gpio_13__pi = bio_gpio[13].pi;
    assign bio_gpio[14].po = bio_gpio_14__po;  assign bio_gpio[14].oe = bio_gpio_14__oe;
    assign bio_gpio[14].pu = bio_gpio_14__pu;  assign bio_gpio_14__pi = bio_gpio[14].pi;
    assign bio_gpio[15].po = bio_gpio_15__po;  assign bio_gpio[15].oe = bio_gpio_15__oe;
    assign bio_gpio[15].pu = bio_gpio_15__pu;  assign bio_gpio_15__pi = bio_gpio[15].pi;
    assign bio_gpio[16].po = bio_gpio_16__po;  assign bio_gpio[16].oe = bio_gpio_16__oe;
    assign bio_gpio[16].pu = bio_gpio_16__pu;  assign bio_gpio_16__pi = bio_gpio[16].pi;
    assign bio_gpio[17].po = bio_gpio_17__po;  assign bio_gpio[17].oe = bio_gpio_17__oe;
    assign bio_gpio[17].pu = bio_gpio_17__pu;  assign bio_gpio_17__pi = bio_gpio[17].pi;
    assign bio_gpio[18].po = bio_gpio_18__po;  assign bio_gpio[18].oe = bio_gpio_18__oe;
    assign bio_gpio[18].pu = bio_gpio_18__pu;  assign bio_gpio_18__pi = bio_gpio[18].pi;
    assign bio_gpio[19].po = bio_gpio_19__po;  assign bio_gpio[19].oe = bio_gpio_19__oe;
    assign bio_gpio[19].pu = bio_gpio_19__pu;  assign bio_gpio_19__pi = bio_gpio[19].pi;
    assign bio_gpio[20].po = bio_gpio_20__po;  assign bio_gpio[20].oe = bio_gpio_20__oe;
    assign bio_gpio[20].pu = bio_gpio_20__pu;  assign bio_gpio_20__pi = bio_gpio[20].pi;
    assign bio_gpio[21].po = bio_gpio_21__po;  assign bio_gpio[21].oe = bio_gpio_21__oe;
    assign bio_gpio[21].pu = bio_gpio_21__pu;  assign bio_gpio_21__pi = bio_gpio[21].pi;
    assign bio_gpio[22].po = bio_gpio_22__po;  assign bio_gpio[22].oe = bio_gpio_22__oe;
    assign bio_gpio[22].pu = bio_gpio_22__pu;  assign bio_gpio_22__pi = bio_gpio[22].pi;
    assign bio_gpio[23].po = bio_gpio_23__po;  assign bio_gpio[23].oe = bio_gpio_23__oe;
    assign bio_gpio[23].pu = bio_gpio_23__pu;  assign bio_gpio_23__pi = bio_gpio[23].pi;
    assign bio_gpio[24].po = bio_gpio_24__po;  assign bio_gpio[24].oe = bio_gpio_24__oe;
    assign bio_gpio[24].pu = bio_gpio_24__pu;  assign bio_gpio_24__pi = bio_gpio[24].pi;
    assign bio_gpio[25].po = bio_gpio_25__po;  assign bio_gpio[25].oe = bio_gpio_25__oe;
    assign bio_gpio[25].pu = bio_gpio_25__pu;  assign bio_gpio_25__pi = bio_gpio[25].pi;
    assign bio_gpio[26].po = bio_gpio_26__po;  assign bio_gpio[26].oe = bio_gpio_26__oe;
    assign bio_gpio[26].pu = bio_gpio_26__pu;  assign bio_gpio_26__pi = bio_gpio[26].pi;
    assign bio_gpio[27].po = bio_gpio_27__po;  assign bio_gpio[27].oe = bio_gpio_27__oe;
    assign bio_gpio[27].pu = bio_gpio_27__pu;  assign bio_gpio_27__pi = bio_gpio[27].pi;
    assign bio_gpio[28].po = bio_gpio_28__po;  assign bio_gpio[28].oe = bio_gpio_28__oe;
    assign bio_gpio[28].pu = bio_gpio_28__pu;  assign bio_gpio_28__pi = bio_gpio[28].pi;
    assign bio_gpio[29].po = bio_gpio_29__po;  assign bio_gpio[29].oe = bio_gpio_29__oe;
    assign bio_gpio[29].pu = bio_gpio_29__pu;  assign bio_gpio_29__pi = bio_gpio[29].pi;
    assign bio_gpio[30].po = bio_gpio_30__po;  assign bio_gpio[30].oe = bio_gpio_30__oe;
    assign bio_gpio[30].pu = bio_gpio_30__pu;  assign bio_gpio_30__pi = bio_gpio[30].pi;
    assign bio_gpio[31].po = bio_gpio_31__po;  assign bio_gpio[31].oe = bio_gpio_31__oe;
    assign bio_gpio[31].pu = bio_gpio_31__pu;  assign bio_gpio_31__pi = bio_gpio[31].pi;

    // apbs (slavein – all signals are inputs to the netlist)
    assign apbs_psel      = apbs.psel;
    assign apbs_paddr     = apbs.paddr;
    assign apbs_penable   = apbs.penable;
    assign apbs_pwrite    = apbs.pwrite;
    assign apbs_pstrb     = apbs.pstrb;
    assign apbs_pprot     = apbs.pprot;
    assign apbs_pwdata    = apbs.pwdata;
    assign apbs_apbactive = apbs.apbactive;
    assign apbs_prdata    = apbs.prdata;
    assign apbs_pready    = apbs.pready;
    assign apbs_pslverr   = apbs.pslverr;

    // apbx (slave – request in, response out)
    assign apbx_psel      = apbx.psel;
    assign apbx_paddr     = apbx.paddr;
    assign apbx_penable   = apbx.penable;
    assign apbx_pwrite    = apbx.pwrite;
    assign apbx_pstrb     = apbx.pstrb;
    assign apbx_pprot     = apbx.pprot;
    assign apbx_pwdata    = apbx.pwdata;
    assign apbx_apbactive = apbx.apbactive;
    assign apbx.prdata    = apbx_prdata;
    assign apbx.pready    = apbx_pready;
    assign apbx.pslverr   = apbx_pslverr;

    // apbs_imem[0:3] (slavein – all inputs)
    assign apbs_imem_0__psel      = apbs_imem[0].psel;
    assign apbs_imem_0__paddr     = apbs_imem[0].paddr;
    assign apbs_imem_0__penable   = apbs_imem[0].penable;
    assign apbs_imem_0__pwrite    = apbs_imem[0].pwrite;
    assign apbs_imem_0__pstrb     = apbs_imem[0].pstrb;
    assign apbs_imem_0__pprot     = apbs_imem[0].pprot;
    assign apbs_imem_0__pwdata    = apbs_imem[0].pwdata;
    assign apbs_imem_0__apbactive = apbs_imem[0].apbactive;
    assign apbs_imem_0__prdata    = apbs_imem[0].prdata;
    assign apbs_imem_0__pready    = apbs_imem[0].pready;
    assign apbs_imem_0__pslverr   = apbs_imem[0].pslverr;

    assign apbs_imem_1__psel      = apbs_imem[1].psel;
    assign apbs_imem_1__paddr     = apbs_imem[1].paddr;
    assign apbs_imem_1__penable   = apbs_imem[1].penable;
    assign apbs_imem_1__pwrite    = apbs_imem[1].pwrite;
    assign apbs_imem_1__pstrb     = apbs_imem[1].pstrb;
    assign apbs_imem_1__pprot     = apbs_imem[1].pprot;
    assign apbs_imem_1__pwdata    = apbs_imem[1].pwdata;
    assign apbs_imem_1__apbactive = apbs_imem[1].apbactive;
    assign apbs_imem_1__prdata    = apbs_imem[1].prdata;
    assign apbs_imem_1__pready    = apbs_imem[1].pready;
    assign apbs_imem_1__pslverr   = apbs_imem[1].pslverr;

    assign apbs_imem_2__psel      = apbs_imem[2].psel;
    assign apbs_imem_2__paddr     = apbs_imem[2].paddr;
    assign apbs_imem_2__penable   = apbs_imem[2].penable;
    assign apbs_imem_2__pwrite    = apbs_imem[2].pwrite;
    assign apbs_imem_2__pstrb     = apbs_imem[2].pstrb;
    assign apbs_imem_2__pprot     = apbs_imem[2].pprot;
    assign apbs_imem_2__pwdata    = apbs_imem[2].pwdata;
    assign apbs_imem_2__apbactive = apbs_imem[2].apbactive;
    assign apbs_imem_2__prdata    = apbs_imem[2].prdata;
    assign apbs_imem_2__pready    = apbs_imem[2].pready;
    assign apbs_imem_2__pslverr   = apbs_imem[2].pslverr;

    assign apbs_imem_3__psel      = apbs_imem[3].psel;
    assign apbs_imem_3__paddr     = apbs_imem[3].paddr;
    assign apbs_imem_3__penable   = apbs_imem[3].penable;
    assign apbs_imem_3__pwrite    = apbs_imem[3].pwrite;
    assign apbs_imem_3__pstrb     = apbs_imem[3].pstrb;
    assign apbs_imem_3__pprot     = apbs_imem[3].pprot;
    assign apbs_imem_3__pwdata    = apbs_imem[3].pwdata;
    assign apbs_imem_3__apbactive = apbs_imem[3].apbactive;
    assign apbs_imem_3__prdata    = apbs_imem[3].prdata;
    assign apbs_imem_3__pready    = apbs_imem[3].pready;
    assign apbs_imem_3__pslverr   = apbs_imem[3].pslverr;

    // apbx_imem[0:3] (slave – request in, response out)
    assign apbx_imem_0__psel      = apbx_imem[0].psel;
    assign apbx_imem_0__paddr     = apbx_imem[0].paddr;
    assign apbx_imem_0__penable   = apbx_imem[0].penable;
    assign apbx_imem_0__pwrite    = apbx_imem[0].pwrite;
    assign apbx_imem_0__pstrb     = apbx_imem[0].pstrb;
    assign apbx_imem_0__pprot     = apbx_imem[0].pprot;
    assign apbx_imem_0__pwdata    = apbx_imem[0].pwdata;
    assign apbx_imem_0__apbactive = apbx_imem[0].apbactive;
    assign apbx_imem[0].prdata    = apbx_imem_0__prdata;
    assign apbx_imem[0].pready    = apbx_imem_0__pready;
    assign apbx_imem[0].pslverr   = apbx_imem_0__pslverr;

    assign apbx_imem_1__psel      = apbx_imem[1].psel;
    assign apbx_imem_1__paddr     = apbx_imem[1].paddr;
    assign apbx_imem_1__penable   = apbx_imem[1].penable;
    assign apbx_imem_1__pwrite    = apbx_imem[1].pwrite;
    assign apbx_imem_1__pstrb     = apbx_imem[1].pstrb;
    assign apbx_imem_1__pprot     = apbx_imem[1].pprot;
    assign apbx_imem_1__pwdata    = apbx_imem[1].pwdata;
    assign apbx_imem_1__apbactive = apbx_imem[1].apbactive;
    assign apbx_imem[1].prdata    = apbx_imem_1__prdata;
    assign apbx_imem[1].pready    = apbx_imem_1__pready;
    assign apbx_imem[1].pslverr   = apbx_imem_1__pslverr;

    assign apbx_imem_2__psel      = apbx_imem[2].psel;
    assign apbx_imem_2__paddr     = apbx_imem[2].paddr;
    assign apbx_imem_2__penable   = apbx_imem[2].penable;
    assign apbx_imem_2__pwrite    = apbx_imem[2].pwrite;
    assign apbx_imem_2__pstrb     = apbx_imem[2].pstrb;
    assign apbx_imem_2__pprot     = apbx_imem[2].pprot;
    assign apbx_imem_2__pwdata    = apbx_imem[2].pwdata;
    assign apbx_imem_2__apbactive = apbx_imem[2].apbactive;
    assign apbx_imem[2].prdata    = apbx_imem_2__prdata;
    assign apbx_imem[2].pready    = apbx_imem_2__pready;
    assign apbx_imem[2].pslverr   = apbx_imem_2__pslverr;

    assign apbx_imem_3__psel      = apbx_imem[3].psel;
    assign apbx_imem_3__paddr     = apbx_imem[3].paddr;
    assign apbx_imem_3__penable   = apbx_imem[3].penable;
    assign apbx_imem_3__pwrite    = apbx_imem[3].pwrite;
    assign apbx_imem_3__pstrb     = apbx_imem[3].pstrb;
    assign apbx_imem_3__pprot     = apbx_imem[3].pprot;
    assign apbx_imem_3__pwdata    = apbx_imem[3].pwdata;
    assign apbx_imem_3__apbactive = apbx_imem[3].apbactive;
    assign apbx_imem[3].prdata    = apbx_imem_3__prdata;
    assign apbx_imem[3].pready    = apbx_imem_3__pready;
    assign apbx_imem[3].pslverr   = apbx_imem_3__pslverr;

    // apbs_fifo[0:3] (slavein – all inputs)
    assign apbs_fifo_0__psel      = apbs_fifo[0].psel;
    assign apbs_fifo_0__paddr     = apbs_fifo[0].paddr;
    assign apbs_fifo_0__penable   = apbs_fifo[0].penable;
    assign apbs_fifo_0__pwrite    = apbs_fifo[0].pwrite;
    assign apbs_fifo_0__pstrb     = apbs_fifo[0].pstrb;
    assign apbs_fifo_0__pprot     = apbs_fifo[0].pprot;
    assign apbs_fifo_0__pwdata    = apbs_fifo[0].pwdata;
    assign apbs_fifo_0__apbactive = apbs_fifo[0].apbactive;
    assign apbs_fifo_0__prdata    = apbs_fifo[0].prdata;
    assign apbs_fifo_0__pready    = apbs_fifo[0].pready;
    assign apbs_fifo_0__pslverr   = apbs_fifo[0].pslverr;

    assign apbs_fifo_1__psel      = apbs_fifo[1].psel;
    assign apbs_fifo_1__paddr     = apbs_fifo[1].paddr;
    assign apbs_fifo_1__penable   = apbs_fifo[1].penable;
    assign apbs_fifo_1__pwrite    = apbs_fifo[1].pwrite;
    assign apbs_fifo_1__pstrb     = apbs_fifo[1].pstrb;
    assign apbs_fifo_1__pprot     = apbs_fifo[1].pprot;
    assign apbs_fifo_1__pwdata    = apbs_fifo[1].pwdata;
    assign apbs_fifo_1__apbactive = apbs_fifo[1].apbactive;
    assign apbs_fifo_1__prdata    = apbs_fifo[1].prdata;
    assign apbs_fifo_1__pready    = apbs_fifo[1].pready;
    assign apbs_fifo_1__pslverr   = apbs_fifo[1].pslverr;

    assign apbs_fifo_2__psel      = apbs_fifo[2].psel;
    assign apbs_fifo_2__paddr     = apbs_fifo[2].paddr;
    assign apbs_fifo_2__penable   = apbs_fifo[2].penable;
    assign apbs_fifo_2__pwrite    = apbs_fifo[2].pwrite;
    assign apbs_fifo_2__pstrb     = apbs_fifo[2].pstrb;
    assign apbs_fifo_2__pprot     = apbs_fifo[2].pprot;
    assign apbs_fifo_2__pwdata    = apbs_fifo[2].pwdata;
    assign apbs_fifo_2__apbactive = apbs_fifo[2].apbactive;
    assign apbs_fifo_2__prdata    = apbs_fifo[2].prdata;
    assign apbs_fifo_2__pready    = apbs_fifo[2].pready;
    assign apbs_fifo_2__pslverr   = apbs_fifo[2].pslverr;

    assign apbs_fifo_3__psel      = apbs_fifo[3].psel;
    assign apbs_fifo_3__paddr     = apbs_fifo[3].paddr;
    assign apbs_fifo_3__penable   = apbs_fifo[3].penable;
    assign apbs_fifo_3__pwrite    = apbs_fifo[3].pwrite;
    assign apbs_fifo_3__pstrb     = apbs_fifo[3].pstrb;
    assign apbs_fifo_3__pprot     = apbs_fifo[3].pprot;
    assign apbs_fifo_3__pwdata    = apbs_fifo[3].pwdata;
    assign apbs_fifo_3__apbactive = apbs_fifo[3].apbactive;
    assign apbs_fifo_3__prdata    = apbs_fifo[3].prdata;
    assign apbs_fifo_3__pready    = apbs_fifo[3].pready;
    assign apbs_fifo_3__pslverr   = apbs_fifo[3].pslverr;

    // apbx_fifo[0:3] (slave – request in, response out)
    assign apbx_fifo_0__psel      = apbx_fifo[0].psel;
    assign apbx_fifo_0__paddr     = apbx_fifo[0].paddr;
    assign apbx_fifo_0__penable   = apbx_fifo[0].penable;
    assign apbx_fifo_0__pwrite    = apbx_fifo[0].pwrite;
    assign apbx_fifo_0__pstrb     = apbx_fifo[0].pstrb;
    assign apbx_fifo_0__pprot     = apbx_fifo[0].pprot;
    assign apbx_fifo_0__pwdata    = apbx_fifo[0].pwdata;
    assign apbx_fifo_0__apbactive = apbx_fifo[0].apbactive;
    assign apbx_fifo[0].prdata    = apbx_fifo_0__prdata;
    assign apbx_fifo[0].pready    = apbx_fifo_0__pready;
    assign apbx_fifo[0].pslverr   = apbx_fifo_0__pslverr;

    assign apbx_fifo_1__psel      = apbx_fifo[1].psel;
    assign apbx_fifo_1__paddr     = apbx_fifo[1].paddr;
    assign apbx_fifo_1__penable   = apbx_fifo[1].penable;
    assign apbx_fifo_1__pwrite    = apbx_fifo[1].pwrite;
    assign apbx_fifo_1__pstrb     = apbx_fifo[1].pstrb;
    assign apbx_fifo_1__pprot     = apbx_fifo[1].pprot;
    assign apbx_fifo_1__pwdata    = apbx_fifo[1].pwdata;
    assign apbx_fifo_1__apbactive = apbx_fifo[1].apbactive;
    assign apbx_fifo[1].prdata    = apbx_fifo_1__prdata;
    assign apbx_fifo[1].pready    = apbx_fifo_1__pready;
    assign apbx_fifo[1].pslverr   = apbx_fifo_1__pslverr;

    assign apbx_fifo_2__psel      = apbx_fifo[2].psel;
    assign apbx_fifo_2__paddr     = apbx_fifo[2].paddr;
    assign apbx_fifo_2__penable   = apbx_fifo[2].penable;
    assign apbx_fifo_2__pwrite    = apbx_fifo[2].pwrite;
    assign apbx_fifo_2__pstrb     = apbx_fifo[2].pstrb;
    assign apbx_fifo_2__pprot     = apbx_fifo[2].pprot;
    assign apbx_fifo_2__pwdata    = apbx_fifo[2].pwdata;
    assign apbx_fifo_2__apbactive = apbx_fifo[2].apbactive;
    assign apbx_fifo[2].prdata    = apbx_fifo_2__prdata;
    assign apbx_fifo[2].pready    = apbx_fifo_2__pready;
    assign apbx_fifo[2].pslverr   = apbx_fifo_2__pslverr;

    assign apbx_fifo_3__psel      = apbx_fifo[3].psel;
    assign apbx_fifo_3__paddr     = apbx_fifo[3].paddr;
    assign apbx_fifo_3__penable   = apbx_fifo[3].penable;
    assign apbx_fifo_3__pwrite    = apbx_fifo[3].pwrite;
    assign apbx_fifo_3__pstrb     = apbx_fifo[3].pstrb;
    assign apbx_fifo_3__pprot     = apbx_fifo[3].pprot;
    assign apbx_fifo_3__pwdata    = apbx_fifo[3].pwdata;
    assign apbx_fifo_3__apbactive = apbx_fifo[3].apbactive;
    assign apbx_fifo[3].prdata    = apbx_fifo_3__prdata;
    assign apbx_fifo[3].pready    = apbx_fifo_3__pready;
    assign apbx_fifo[3].pslverr   = apbx_fifo_3__pslverr;

    // axim (master – outputs from module, inputs to module)
    assign axim_arvalid = axim.arvalid;
    assign axim_araddr  = axim.araddr;
    assign axim_arid    = axim.arid;
    assign axim_arburst = axim.arburst;
    assign axim_arlen   = axim.arlen;
    assign axim_arsize  = axim.arsize;
    assign axim_arlock  = axim.arlock;
    assign axim_arcache = axim.arcache;
    assign axim_arprot  = axim.arprot;
    assign axim_armaster= axim.armaster;
    assign axim_arinner = axim.arinner;
    assign axim_arshare = axim.arshare;
    assign axim_aruser  = axim.aruser;

    assign axim_awvalid = axim.awvalid;
    assign axim_awaddr  = axim.awaddr;
    assign axim_awid    = axim.awid;
    assign axim_awburst = axim.awburst;
    assign axim_awlen   = axim.awlen;
    assign axim_awsize  = axim.awsize;
    assign axim_awlock  = axim.awlock;
    assign axim_awcache = axim.awcache;
    assign axim_awprot  = axim.awprot;
    assign axim_awmaster= axim.awmaster;
    assign axim_awinner = axim.awinner;
    assign axim_awshare = axim.awshare;
    assign axim_awsparse= axim.awsparse;
    assign axim_awuser  = axim.awuser;

    assign axim_rready  = axim.rready;
    assign axim_wvalid  = axim.wvalid;
    assign axim_wid     = axim.wid;
    assign axim_wlast   = axim.wlast;
    assign axim_wstrb   = axim.wstrb;
    assign axim_wdata   = axim.wdata;
    assign axim_wuser   = axim.wuser;
    assign axim_bready  = axim.bready;

    assign axim_arready = axim.arready;
    assign axim_rvalid  = axim.rvalid;
    assign axim_rid     = axim.rid;
    assign axim_rlast   = axim.rlast;
    assign axim_rresp   = axim.rresp;
    assign axim_rdata   = axim.rdata;
    assign axim_ruser   = axim.ruser;
    assign axim_wready  = axim.wready;
    assign axim_bvalid  = axim.bvalid;
    assign axim_bid     = axim.bid;
    assign axim_bresp   = axim.bresp;
    assign axim_buser   = axim.buser;

    // ahbm (master – outputs from module, inputs to module)
    assign ahbm_hsel        = ahbm.hsel;
    assign ahbm_haddr       = ahbm.haddr;
    assign ahbm_htrans      = ahbm.htrans;
    assign ahbm_hwrite      = ahbm.hwrite;
    assign ahbm_hsize       = ahbm.hsize;
    assign ahbm_hburst      = ahbm.hburst;
    assign ahbm_hprot       = ahbm.hprot;
    assign ahbm_hmaster     = ahbm.hmaster;
    assign ahbm_hwdata      = ahbm.hwdata;
    assign ahbm_hmasterlock = ahbm.hmasterlock;
    assign ahbm_hreadym     = ahbm.hreadym;
    assign ahbm_hauser      = ahbm.hauser;
    assign ahbm_hwuser      = ahbm.hwuser;

    assign ahbm_hrdata  = ahbm.hrdata;
    assign ahbm_hready  = ahbm.hready;
    assign ahbm_hresp   = ahbm.hresp;
    assign ahbm_hruser  = ahbm.hruser;

    // =========================================================================
    // Tie-off of test / scan / clock-gating signals
    // =========================================================================
    assign test_se                          = 1'b0;
    assign Internal_scan_in                 = 1'b0;
    assign ScanCompression_mode_in          = 1'b0;
    assign clock_opt_cts_func1_ZCTSNET_7    = 1'b0;
    assign clock_opt_cts_func1_ctosc_gls_5  = 1'b0;

    assign test_si1  = 1'b0;  assign test_si4  = 1'b0;  assign test_si5  = 1'b0;
    assign test_si7  = 1'b0;  assign test_si8  = 1'b0;
    assign test_si12 = 1'b0;  assign test_si13 = 1'b0;  assign test_si17 = 1'b0;
    assign test_si18 = 1'b0;
    assign test_si21 = 1'b0;  assign test_si22 = 1'b0;  assign test_si23 = 1'b0;
    assign test_si24 = 1'b0;  assign test_si25 = 1'b0;  assign test_si26 = 1'b0;
    assign test_si27 = 1'b0;  assign test_si28 = 1'b0;  assign test_si29 = 1'b0;
    assign test_si30 = 1'b0;  assign test_si31 = 1'b0;  assign test_si32 = 1'b0;
    assign test_si33 = 1'b0;  assign test_si34 = 1'b0;  assign test_si35 = 1'b0;
    assign test_si36 = 1'b0;  assign test_si37 = 1'b0;  assign test_si38 = 1'b0;
    assign test_si39 = 1'b0;  assign test_si40 = 1'b0;  assign test_si41 = 1'b0;
    assign test_si42 = 1'b0;  assign test_si43 = 1'b0;  assign test_si44 = 1'b0;
    assign test_si45 = 1'b0;  assign test_si46 = 1'b0;  assign test_si47 = 1'b0;
    assign test_si48 = 1'b0;  assign test_si49 = 1'b0;  assign test_si50 = 1'b0;
    assign test_si51 = 1'b0;  assign test_si52 = 1'b0;  assign test_si53 = 1'b0;
    assign test_si54 = 1'b0;  assign test_si55 = 1'b0;  assign test_si56 = 1'b0;
    assign test_si57 = 1'b0;  assign test_si58 = 1'b0;  assign test_si59 = 1'b0;
    assign test_si60 = 1'b0;  assign test_si61 = 1'b0;  assign test_si62 = 1'b0;
    assign test_si63 = 1'b0;  assign test_si64 = 1'b0;  assign test_si65 = 1'b0;
    assign test_si66 = 1'b0;  assign test_si67 = 1'b0;  assign test_si68 = 1'b0;
    assign test_si69 = 1'b0;  assign test_si70 = 1'b0;  assign test_si71 = 1'b0;
    assign test_si72 = 1'b0;  assign test_si73 = 1'b0;  assign test_si74 = 1'b0;
    assign test_si75 = 1'b0;  assign test_si76 = 1'b0;  assign test_si77 = 1'b0;
    assign test_si78 = 1'b0;  assign test_si79 = 1'b0;  assign test_si80 = 1'b0;
    assign test_si81 = 1'b0;  assign test_si82 = 1'b0;  assign test_si83 = 1'b0;
    assign test_si84 = 1'b0;  assign test_si85 = 1'b0;  assign test_si86 = 1'b0;
    assign test_si87 = 1'b0;  assign test_si88 = 1'b0;

    // =========================================================================
    // Netlist instantiation
    // =========================================================================
    bio_bdma_I_rbif_bioram1kx32_rbif_slave_AW_10_DW_32I_bio_gpio_ioif__I_apbs_apbif__PAW_12I_apbx_apbif__PAW_12I_apbs_imem_apbif__PAW_12I_apbx_imem_apbif__PAW_12I_apbs_fifo_apbif__PAW_12I_apbx_fifo_apbif__PAW_12I_axim_axiif__AW_32_DW_32_IDW_6I_ahbm_ahbif_master_AW_32_DW_32_IDW_4_UW_4
    u_netlist (
        .aclk                            (aclk),
        .pclk                            (pclk),
        .hclk                            (hclk),
        .reset_n                         (reset_n),
        .cmatpg                          (cmatpg),
        .cmbist                          (cmbist),
        .sramtrm                         (sramtrm),

        // rbif_bioram1kx32_0
        .rbif_bioram1kx32_0__ramclk      (rbif_bioram1kx32_0__ramclk),
        .rbif_bioram1kx32_0__ramcen      (rbif_bioram1kx32_0__ramcen),
        .rbif_bioram1kx32_0__ramaddr     (rbif_bioram1kx32_0__ramaddr),
        .rbif_bioram1kx32_0__ramwen      (rbif_bioram1kx32_0__ramwen),
        .rbif_bioram1kx32_0__ramgwen     (rbif_bioram1kx32_0__ramgwen),
        .rbif_bioram1kx32_0__ramwdata    (rbif_bioram1kx32_0__ramwdata),
        .rbif_bioram1kx32_0__ramrdata    (rbif_bioram1kx32_0__ramrdata),
        .rbif_bioram1kx32_0__ramtrm      (rbif_bioram1kx32_0__ramtrm),

        // rbif_bioram1kx32_1
        .rbif_bioram1kx32_1__ramclk      (rbif_bioram1kx32_1__ramclk),
        .rbif_bioram1kx32_1__ramcen      (rbif_bioram1kx32_1__ramcen),
        .rbif_bioram1kx32_1__ramaddr     (rbif_bioram1kx32_1__ramaddr),
        .rbif_bioram1kx32_1__ramwen      (rbif_bioram1kx32_1__ramwen),
        .rbif_bioram1kx32_1__ramgwen     (rbif_bioram1kx32_1__ramgwen),
        .rbif_bioram1kx32_1__ramwdata    (rbif_bioram1kx32_1__ramwdata),
        .rbif_bioram1kx32_1__ramrdata    (rbif_bioram1kx32_1__ramrdata),
        .rbif_bioram1kx32_1__ramtrm      (rbif_bioram1kx32_1__ramtrm),

        // rbif_bioram1kx32_2 (no ramclk)
        .rbif_bioram1kx32_2__ramcen      (rbif_bioram1kx32_2__ramcen),
        .rbif_bioram1kx32_2__ramaddr     (rbif_bioram1kx32_2__ramaddr),
        .rbif_bioram1kx32_2__ramwen      (rbif_bioram1kx32_2__ramwen),
        .rbif_bioram1kx32_2__ramgwen     (rbif_bioram1kx32_2__ramgwen),
        .rbif_bioram1kx32_2__ramwdata    (rbif_bioram1kx32_2__ramwdata),
        .rbif_bioram1kx32_2__ramrdata    (rbif_bioram1kx32_2__ramrdata),
        .rbif_bioram1kx32_2__ramtrm      (rbif_bioram1kx32_2__ramtrm),

        // rbif_bioram1kx32_3 (no ramclk)
        .rbif_bioram1kx32_3__ramcen      (rbif_bioram1kx32_3__ramcen),
        .rbif_bioram1kx32_3__ramaddr     (rbif_bioram1kx32_3__ramaddr),
        .rbif_bioram1kx32_3__ramwen      (rbif_bioram1kx32_3__ramwen),
        .rbif_bioram1kx32_3__ramgwen     (rbif_bioram1kx32_3__ramgwen),
        .rbif_bioram1kx32_3__ramwdata    (rbif_bioram1kx32_3__ramwdata),
        .rbif_bioram1kx32_3__ramrdata    (rbif_bioram1kx32_3__ramrdata),
        .rbif_bioram1kx32_3__ramtrm      (rbif_bioram1kx32_3__ramtrm),

        // bio_gpio[0:31]
        .bio_gpio_0__po                  (bio_gpio_0__po),
        .bio_gpio_0__oe                  (bio_gpio_0__oe),
        .bio_gpio_0__pu                  (bio_gpio_0__pu),
        .bio_gpio_0__pi                  (bio_gpio_0__pi),
        .bio_gpio_1__po                  (bio_gpio_1__po),
        .bio_gpio_1__oe                  (bio_gpio_1__oe),
        .bio_gpio_1__pu                  (bio_gpio_1__pu),
        .bio_gpio_1__pi                  (bio_gpio_1__pi),
        .bio_gpio_2__po                  (bio_gpio_2__po),
        .bio_gpio_2__oe                  (bio_gpio_2__oe),
        .bio_gpio_2__pu                  (bio_gpio_2__pu),
        .bio_gpio_2__pi                  (bio_gpio_2__pi),
        .bio_gpio_3__po                  (bio_gpio_3__po),
        .bio_gpio_3__oe                  (bio_gpio_3__oe),
        .bio_gpio_3__pu                  (bio_gpio_3__pu),
        .bio_gpio_3__pi                  (bio_gpio_3__pi),
        .bio_gpio_4__po                  (bio_gpio_4__po),
        .bio_gpio_4__oe                  (bio_gpio_4__oe),
        .bio_gpio_4__pu                  (bio_gpio_4__pu),
        .bio_gpio_4__pi                  (bio_gpio_4__pi),
        .bio_gpio_5__po                  (bio_gpio_5__po),
        .bio_gpio_5__oe                  (bio_gpio_5__oe),
        .bio_gpio_5__pu                  (bio_gpio_5__pu),
        .bio_gpio_5__pi                  (bio_gpio_5__pi),
        .bio_gpio_6__po                  (bio_gpio_6__po),
        .bio_gpio_6__oe                  (bio_gpio_6__oe),
        .bio_gpio_6__pu                  (bio_gpio_6__pu),
        .bio_gpio_6__pi                  (bio_gpio_6__pi),
        .bio_gpio_7__po                  (bio_gpio_7__po),
        .bio_gpio_7__oe                  (bio_gpio_7__oe),
        .bio_gpio_7__pu                  (bio_gpio_7__pu),
        .bio_gpio_7__pi                  (bio_gpio_7__pi),
        .bio_gpio_8__po                  (bio_gpio_8__po),
        .bio_gpio_8__oe                  (bio_gpio_8__oe),
        .bio_gpio_8__pu                  (bio_gpio_8__pu),
        .bio_gpio_8__pi                  (bio_gpio_8__pi),
        .bio_gpio_9__po                  (bio_gpio_9__po),
        .bio_gpio_9__oe                  (bio_gpio_9__oe),
        .bio_gpio_9__pu                  (bio_gpio_9__pu),
        .bio_gpio_9__pi                  (bio_gpio_9__pi),
        .bio_gpio_10__po                 (bio_gpio_10__po),
        .bio_gpio_10__oe                 (bio_gpio_10__oe),
        .bio_gpio_10__pu                 (bio_gpio_10__pu),
        .bio_gpio_10__pi                 (bio_gpio_10__pi),
        .bio_gpio_11__po                 (bio_gpio_11__po),
        .bio_gpio_11__oe                 (bio_gpio_11__oe),
        .bio_gpio_11__pu                 (bio_gpio_11__pu),
        .bio_gpio_11__pi                 (bio_gpio_11__pi),
        .bio_gpio_12__po                 (bio_gpio_12__po),
        .bio_gpio_12__oe                 (bio_gpio_12__oe),
        .bio_gpio_12__pu                 (bio_gpio_12__pu),
        .bio_gpio_12__pi                 (bio_gpio_12__pi),
        .bio_gpio_13__po                 (bio_gpio_13__po),
        .bio_gpio_13__oe                 (bio_gpio_13__oe),
        .bio_gpio_13__pu                 (bio_gpio_13__pu),
        .bio_gpio_13__pi                 (bio_gpio_13__pi),
        .bio_gpio_14__po                 (bio_gpio_14__po),
        .bio_gpio_14__oe                 (bio_gpio_14__oe),
        .bio_gpio_14__pu                 (bio_gpio_14__pu),
        .bio_gpio_14__pi                 (bio_gpio_14__pi),
        .bio_gpio_15__po                 (bio_gpio_15__po),
        .bio_gpio_15__oe                 (bio_gpio_15__oe),
        .bio_gpio_15__pu                 (bio_gpio_15__pu),
        .bio_gpio_15__pi                 (bio_gpio_15__pi),
        .bio_gpio_16__po                 (bio_gpio_16__po),
        .bio_gpio_16__oe                 (bio_gpio_16__oe),
        .bio_gpio_16__pu                 (bio_gpio_16__pu),
        .bio_gpio_16__pi                 (bio_gpio_16__pi),
        .bio_gpio_17__po                 (bio_gpio_17__po),
        .bio_gpio_17__oe                 (bio_gpio_17__oe),
        .bio_gpio_17__pu                 (bio_gpio_17__pu),
        .bio_gpio_17__pi                 (bio_gpio_17__pi),
        .bio_gpio_18__po                 (bio_gpio_18__po),
        .bio_gpio_18__oe                 (bio_gpio_18__oe),
        .bio_gpio_18__pu                 (bio_gpio_18__pu),
        .bio_gpio_18__pi                 (bio_gpio_18__pi),
        .bio_gpio_19__po                 (bio_gpio_19__po),
        .bio_gpio_19__oe                 (bio_gpio_19__oe),
        .bio_gpio_19__pu                 (bio_gpio_19__pu),
        .bio_gpio_19__pi                 (bio_gpio_19__pi),
        .bio_gpio_20__po                 (bio_gpio_20__po),
        .bio_gpio_20__oe                 (bio_gpio_20__oe),
        .bio_gpio_20__pu                 (bio_gpio_20__pu),
        .bio_gpio_20__pi                 (bio_gpio_20__pi),
        .bio_gpio_21__po                 (bio_gpio_21__po),
        .bio_gpio_21__oe                 (bio_gpio_21__oe),
        .bio_gpio_21__pu                 (bio_gpio_21__pu),
        .bio_gpio_21__pi                 (bio_gpio_21__pi),
        .bio_gpio_22__po                 (bio_gpio_22__po),
        .bio_gpio_22__oe                 (bio_gpio_22__oe),
        .bio_gpio_22__pu                 (bio_gpio_22__pu),
        .bio_gpio_22__pi                 (bio_gpio_22__pi),
        .bio_gpio_23__po                 (bio_gpio_23__po),
        .bio_gpio_23__oe                 (bio_gpio_23__oe),
        .bio_gpio_23__pu                 (bio_gpio_23__pu),
        .bio_gpio_23__pi                 (bio_gpio_23__pi),
        .bio_gpio_24__po                 (bio_gpio_24__po),
        .bio_gpio_24__oe                 (bio_gpio_24__oe),
        .bio_gpio_24__pu                 (bio_gpio_24__pu),
        .bio_gpio_24__pi                 (bio_gpio_24__pi),
        .bio_gpio_25__po                 (bio_gpio_25__po),
        .bio_gpio_25__oe                 (bio_gpio_25__oe),
        .bio_gpio_25__pu                 (bio_gpio_25__pu),
        .bio_gpio_25__pi                 (bio_gpio_25__pi),
        .bio_gpio_26__po                 (bio_gpio_26__po),
        .bio_gpio_26__oe                 (bio_gpio_26__oe),
        .bio_gpio_26__pu                 (bio_gpio_26__pu),
        .bio_gpio_26__pi                 (bio_gpio_26__pi),
        .bio_gpio_27__po                 (bio_gpio_27__po),
        .bio_gpio_27__oe                 (bio_gpio_27__oe),
        .bio_gpio_27__pu                 (bio_gpio_27__pu),
        .bio_gpio_27__pi                 (bio_gpio_27__pi),
        .bio_gpio_28__po                 (bio_gpio_28__po),
        .bio_gpio_28__oe                 (bio_gpio_28__oe),
        .bio_gpio_28__pu                 (bio_gpio_28__pu),
        .bio_gpio_28__pi                 (bio_gpio_28__pi),
        .bio_gpio_29__po                 (bio_gpio_29__po),
        .bio_gpio_29__oe                 (bio_gpio_29__oe),
        .bio_gpio_29__pu                 (bio_gpio_29__pu),
        .bio_gpio_29__pi                 (bio_gpio_29__pi),
        .bio_gpio_30__po                 (bio_gpio_30__po),
        .bio_gpio_30__oe                 (bio_gpio_30__oe),
        .bio_gpio_30__pu                 (bio_gpio_30__pu),
        .bio_gpio_30__pi                 (bio_gpio_30__pi),
        .bio_gpio_31__po                 (bio_gpio_31__po),
        .bio_gpio_31__oe                 (bio_gpio_31__oe),
        .bio_gpio_31__pu                 (bio_gpio_31__pu),
        .bio_gpio_31__pi                 (bio_gpio_31__pi),

        // irq, dmareq
        .irq                             (irq),
        .dmareq                          (dmareq),

        // apbs
        .apbs_psel                       (apbs_psel),
        .apbs_paddr                      (apbs_paddr),
        .apbs_penable                    (apbs_penable),
        .apbs_pwrite                     (apbs_pwrite),
        .apbs_pstrb                      (apbs_pstrb),
        .apbs_pprot                      (apbs_pprot),
        .apbs_pwdata                     (apbs_pwdata),
        .apbs_apbactive                  (apbs_apbactive),
        .apbs_prdata                     (apbs_prdata),
        .apbs_pready                     (apbs_pready),
        .apbs_pslverr                    (apbs_pslverr),

        // apbx
        .apbx_psel                       (apbx_psel),
        .apbx_paddr                      (apbx_paddr),
        .apbx_penable                    (apbx_penable),
        .apbx_pwrite                     (apbx_pwrite),
        .apbx_pstrb                      (apbx_pstrb),
        .apbx_pprot                      (apbx_pprot),
        .apbx_pwdata                     (apbx_pwdata),
        .apbx_apbactive                  (apbx_apbactive),
        .apbx_prdata                     (apbx_prdata),
        .apbx_pready                     (apbx_pready),
        .apbx_pslverr                    (apbx_pslverr),

        // apbs_imem[0]
        .apbs_imem_0__psel               (apbs_imem_0__psel),
        .apbs_imem_0__paddr              (apbs_imem_0__paddr),
        .apbs_imem_0__penable            (apbs_imem_0__penable),
        .apbs_imem_0__pwrite             (apbs_imem_0__pwrite),
        .apbs_imem_0__pstrb              (apbs_imem_0__pstrb),
        .apbs_imem_0__pprot              (apbs_imem_0__pprot),
        .apbs_imem_0__pwdata             (apbs_imem_0__pwdata),
        .apbs_imem_0__apbactive          (apbs_imem_0__apbactive),
        .apbs_imem_0__prdata             (apbs_imem_0__prdata),
        .apbs_imem_0__pready             (apbs_imem_0__pready),
        .apbs_imem_0__pslverr            (apbs_imem_0__pslverr),

        // apbs_imem[1]
        .apbs_imem_1__psel               (apbs_imem_1__psel),
        .apbs_imem_1__paddr              (apbs_imem_1__paddr),
        .apbs_imem_1__penable            (apbs_imem_1__penable),
        .apbs_imem_1__pwrite             (apbs_imem_1__pwrite),
        .apbs_imem_1__pstrb              (apbs_imem_1__pstrb),
        .apbs_imem_1__pprot              (apbs_imem_1__pprot),
        .apbs_imem_1__pwdata             (apbs_imem_1__pwdata),
        .apbs_imem_1__apbactive          (apbs_imem_1__apbactive),
        .apbs_imem_1__prdata             (apbs_imem_1__prdata),
        .apbs_imem_1__pready             (apbs_imem_1__pready),
        .apbs_imem_1__pslverr            (apbs_imem_1__pslverr),

        // apbs_imem[2]
        .apbs_imem_2__psel               (apbs_imem_2__psel),
        .apbs_imem_2__paddr              (apbs_imem_2__paddr),
        .apbs_imem_2__penable            (apbs_imem_2__penable),
        .apbs_imem_2__pwrite             (apbs_imem_2__pwrite),
        .apbs_imem_2__pstrb              (apbs_imem_2__pstrb),
        .apbs_imem_2__pprot              (apbs_imem_2__pprot),
        .apbs_imem_2__pwdata             (apbs_imem_2__pwdata),
        .apbs_imem_2__apbactive          (apbs_imem_2__apbactive),
        .apbs_imem_2__prdata             (apbs_imem_2__prdata),
        .apbs_imem_2__pready             (apbs_imem_2__pready),
        .apbs_imem_2__pslverr            (apbs_imem_2__pslverr),

        // apbs_imem[3]
        .apbs_imem_3__psel               (apbs_imem_3__psel),
        .apbs_imem_3__paddr              (apbs_imem_3__paddr),
        .apbs_imem_3__penable            (apbs_imem_3__penable),
        .apbs_imem_3__pwrite             (apbs_imem_3__pwrite),
        .apbs_imem_3__pstrb              (apbs_imem_3__pstrb),
        .apbs_imem_3__pprot              (apbs_imem_3__pprot),
        .apbs_imem_3__pwdata             (apbs_imem_3__pwdata),
        .apbs_imem_3__apbactive          (apbs_imem_3__apbactive),
        .apbs_imem_3__prdata             (apbs_imem_3__prdata),
        .apbs_imem_3__pready             (apbs_imem_3__pready),
        .apbs_imem_3__pslverr            (apbs_imem_3__pslverr),

        // apbx_imem[0]
        .apbx_imem_0__psel               (apbx_imem_0__psel),
        .apbx_imem_0__paddr              (apbx_imem_0__paddr),
        .apbx_imem_0__penable            (apbx_imem_0__penable),
        .apbx_imem_0__pwrite             (apbx_imem_0__pwrite),
        .apbx_imem_0__pstrb              (apbx_imem_0__pstrb),
        .apbx_imem_0__pprot              (apbx_imem_0__pprot),
        .apbx_imem_0__pwdata             (apbx_imem_0__pwdata),
        .apbx_imem_0__apbactive          (apbx_imem_0__apbactive),
        .apbx_imem_0__prdata             (apbx_imem_0__prdata),
        .apbx_imem_0__pready             (apbx_imem_0__pready),
        .apbx_imem_0__pslverr            (apbx_imem_0__pslverr),

        // apbx_imem[1]
        .apbx_imem_1__psel               (apbx_imem_1__psel),
        .apbx_imem_1__paddr              (apbx_imem_1__paddr),
        .apbx_imem_1__penable            (apbx_imem_1__penable),
        .apbx_imem_1__pwrite             (apbx_imem_1__pwrite),
        .apbx_imem_1__pstrb              (apbx_imem_1__pstrb),
        .apbx_imem_1__pprot              (apbx_imem_1__pprot),
        .apbx_imem_1__pwdata             (apbx_imem_1__pwdata),
        .apbx_imem_1__apbactive          (apbx_imem_1__apbactive),
        .apbx_imem_1__prdata             (apbx_imem_1__prdata),
        .apbx_imem_1__pready             (apbx_imem_1__pready),
        .apbx_imem_1__pslverr            (apbx_imem_1__pslverr),

        // apbx_imem[2]
        .apbx_imem_2__psel               (apbx_imem_2__psel),
        .apbx_imem_2__paddr              (apbx_imem_2__paddr),
        .apbx_imem_2__penable            (apbx_imem_2__penable),
        .apbx_imem_2__pwrite             (apbx_imem_2__pwrite),
        .apbx_imem_2__pstrb              (apbx_imem_2__pstrb),
        .apbx_imem_2__pprot              (apbx_imem_2__pprot),
        .apbx_imem_2__pwdata             (apbx_imem_2__pwdata),
        .apbx_imem_2__apbactive          (apbx_imem_2__apbactive),
        .apbx_imem_2__prdata             (apbx_imem_2__prdata),
        .apbx_imem_2__pready             (apbx_imem_2__pready),
        .apbx_imem_2__pslverr            (apbx_imem_2__pslverr),

        // apbx_imem[3]
        .apbx_imem_3__psel               (apbx_imem_3__psel),
        .apbx_imem_3__paddr              (apbx_imem_3__paddr),
        .apbx_imem_3__penable            (apbx_imem_3__penable),
        .apbx_imem_3__pwrite             (apbx_imem_3__pwrite),
        .apbx_imem_3__pstrb              (apbx_imem_3__pstrb),
        .apbx_imem_3__pprot              (apbx_imem_3__pprot),
        .apbx_imem_3__pwdata             (apbx_imem_3__pwdata),
        .apbx_imem_3__apbactive          (apbx_imem_3__apbactive),
        .apbx_imem_3__prdata             (apbx_imem_3__prdata),
        .apbx_imem_3__pready             (apbx_imem_3__pready),
        .apbx_imem_3__pslverr            (apbx_imem_3__pslverr),

        // apbs_fifo[0]
        .apbs_fifo_0__psel               (apbs_fifo_0__psel),
        .apbs_fifo_0__paddr              (apbs_fifo_0__paddr),
        .apbs_fifo_0__penable            (apbs_fifo_0__penable),
        .apbs_fifo_0__pwrite             (apbs_fifo_0__pwrite),
        .apbs_fifo_0__pstrb              (apbs_fifo_0__pstrb),
        .apbs_fifo_0__pprot              (apbs_fifo_0__pprot),
        .apbs_fifo_0__pwdata             (apbs_fifo_0__pwdata),
        .apbs_fifo_0__apbactive          (apbs_fifo_0__apbactive),
        .apbs_fifo_0__prdata             (apbs_fifo_0__prdata),
        .apbs_fifo_0__pready             (apbs_fifo_0__pready),
        .apbs_fifo_0__pslverr            (apbs_fifo_0__pslverr),

        // apbs_fifo[1]
        .apbs_fifo_1__psel               (apbs_fifo_1__psel),
        .apbs_fifo_1__paddr              (apbs_fifo_1__paddr),
        .apbs_fifo_1__penable            (apbs_fifo_1__penable),
        .apbs_fifo_1__pwrite             (apbs_fifo_1__pwrite),
        .apbs_fifo_1__pstrb              (apbs_fifo_1__pstrb),
        .apbs_fifo_1__pprot              (apbs_fifo_1__pprot),
        .apbs_fifo_1__pwdata             (apbs_fifo_1__pwdata),
        .apbs_fifo_1__apbactive          (apbs_fifo_1__apbactive),
        .apbs_fifo_1__prdata             (apbs_fifo_1__prdata),
        .apbs_fifo_1__pready             (apbs_fifo_1__pready),
        .apbs_fifo_1__pslverr            (apbs_fifo_1__pslverr),

        // apbs_fifo[2]
        .apbs_fifo_2__psel               (apbs_fifo_2__psel),
        .apbs_fifo_2__paddr              (apbs_fifo_2__paddr),
        .apbs_fifo_2__penable            (apbs_fifo_2__penable),
        .apbs_fifo_2__pwrite             (apbs_fifo_2__pwrite),
        .apbs_fifo_2__pstrb              (apbs_fifo_2__pstrb),
        .apbs_fifo_2__pprot              (apbs_fifo_2__pprot),
        .apbs_fifo_2__pwdata             (apbs_fifo_2__pwdata),
        .apbs_fifo_2__apbactive          (apbs_fifo_2__apbactive),
        .apbs_fifo_2__prdata             (apbs_fifo_2__prdata),
        .apbs_fifo_2__pready             (apbs_fifo_2__pready),
        .apbs_fifo_2__pslverr            (apbs_fifo_2__pslverr),

        // apbs_fifo[3]
        .apbs_fifo_3__psel               (apbs_fifo_3__psel),
        .apbs_fifo_3__paddr              (apbs_fifo_3__paddr),
        .apbs_fifo_3__penable            (apbs_fifo_3__penable),
        .apbs_fifo_3__pwrite             (apbs_fifo_3__pwrite),
        .apbs_fifo_3__pstrb              (apbs_fifo_3__pstrb),
        .apbs_fifo_3__pprot              (apbs_fifo_3__pprot),
        .apbs_fifo_3__pwdata             (apbs_fifo_3__pwdata),
        .apbs_fifo_3__apbactive          (apbs_fifo_3__apbactive),
        .apbs_fifo_3__prdata             (apbs_fifo_3__prdata),
        .apbs_fifo_3__pready             (apbs_fifo_3__pready),
        .apbs_fifo_3__pslverr            (apbs_fifo_3__pslverr),

        // apbx_fifo[0]
        .apbx_fifo_0__psel               (apbx_fifo_0__psel),
        .apbx_fifo_0__paddr              (apbx_fifo_0__paddr),
        .apbx_fifo_0__penable            (apbx_fifo_0__penable),
        .apbx_fifo_0__pwrite             (apbx_fifo_0__pwrite),
        .apbx_fifo_0__pstrb              (apbx_fifo_0__pstrb),
        .apbx_fifo_0__pprot              (apbx_fifo_0__pprot),
        .apbx_fifo_0__pwdata             (apbx_fifo_0__pwdata),
        .apbx_fifo_0__apbactive          (apbx_fifo_0__apbactive),
        .apbx_fifo_0__prdata             (apbx_fifo_0__prdata),
        .apbx_fifo_0__pready             (apbx_fifo_0__pready),
        .apbx_fifo_0__pslverr            (apbx_fifo_0__pslverr),

        // apbx_fifo[1]
        .apbx_fifo_1__psel               (apbx_fifo_1__psel),
        .apbx_fifo_1__paddr              (apbx_fifo_1__paddr),
        .apbx_fifo_1__penable            (apbx_fifo_1__penable),
        .apbx_fifo_1__pwrite             (apbx_fifo_1__pwrite),
        .apbx_fifo_1__pstrb              (apbx_fifo_1__pstrb),
        .apbx_fifo_1__pprot              (apbx_fifo_1__pprot),
        .apbx_fifo_1__pwdata             (apbx_fifo_1__pwdata),
        .apbx_fifo_1__apbactive          (apbx_fifo_1__apbactive),
        .apbx_fifo_1__prdata             (apbx_fifo_1__prdata),
        .apbx_fifo_1__pready             (apbx_fifo_1__pready),
        .apbx_fifo_1__pslverr            (apbx_fifo_1__pslverr),

        // apbx_fifo[2]
        .apbx_fifo_2__psel               (apbx_fifo_2__psel),
        .apbx_fifo_2__paddr              (apbx_fifo_2__paddr),
        .apbx_fifo_2__penable            (apbx_fifo_2__penable),
        .apbx_fifo_2__pwrite             (apbx_fifo_2__pwrite),
        .apbx_fifo_2__pstrb              (apbx_fifo_2__pstrb),
        .apbx_fifo_2__pprot              (apbx_fifo_2__pprot),
        .apbx_fifo_2__pwdata             (apbx_fifo_2__pwdata),
        .apbx_fifo_2__apbactive          (apbx_fifo_2__apbactive),
        .apbx_fifo_2__prdata             (apbx_fifo_2__prdata),
        .apbx_fifo_2__pready             (apbx_fifo_2__pready),
        .apbx_fifo_2__pslverr            (apbx_fifo_2__pslverr),

        // apbx_fifo[3]
        .apbx_fifo_3__psel               (apbx_fifo_3__psel),
        .apbx_fifo_3__paddr              (apbx_fifo_3__paddr),
        .apbx_fifo_3__penable            (apbx_fifo_3__penable),
        .apbx_fifo_3__pwrite             (apbx_fifo_3__pwrite),
        .apbx_fifo_3__pstrb              (apbx_fifo_3__pstrb),
        .apbx_fifo_3__pprot              (apbx_fifo_3__pprot),
        .apbx_fifo_3__pwdata             (apbx_fifo_3__pwdata),
        .apbx_fifo_3__apbactive          (apbx_fifo_3__apbactive),
        .apbx_fifo_3__prdata             (apbx_fifo_3__prdata),
        .apbx_fifo_3__pready             (apbx_fifo_3__pready),
        .apbx_fifo_3__pslverr            (apbx_fifo_3__pslverr),

        // AXI master
        .axim_arvalid                    (axim_arvalid),
        .axim_arready                    (axim_arready),
        .axim_araddr                     (axim_araddr),
        .axim_arid                       (axim_arid),
        .axim_arburst                    (axim_arburst),
        .axim_arlen                      (axim_arlen),
        .axim_arsize                     (axim_arsize),
        .axim_arlock                     (axim_arlock),
        .axim_arcache                    (axim_arcache),
        .axim_arprot                     (axim_arprot),
        .axim_armaster                   (axim_armaster),
        .axim_arinner                    (axim_arinner),
        .axim_arshare                    (axim_arshare),
        .axim_aruser                     (axim_aruser),

        .axim_awvalid                    (axim_awvalid),
        .axim_awready                    (axim_awready),
        .axim_awaddr                     (axim_awaddr),
        .axim_awid                       (axim_awid),
        .axim_awburst                    (axim_awburst),
        .axim_awlen                      (axim_awlen),
        .axim_awsize                     (axim_awsize),
        .axim_awlock                     (axim_awlock),
        .axim_awcache                    (axim_awcache),
        .axim_awprot                     (axim_awprot),
        .axim_awmaster                   (axim_awmaster),
        .axim_awinner                    (axim_awinner),
        .axim_awshare                    (axim_awshare),
        .axim_awsparse                   (axim_awsparse),
        .axim_awuser                     (axim_awuser),

        .axim_rvalid                     (axim_rvalid),
        .axim_rready                     (axim_rready),
        .axim_rid                        (axim_rid),
        .axim_rlast                      (axim_rlast),
        .axim_rresp                      (axim_rresp),
        .axim_rdata                      (axim_rdata),
        .axim_ruser                      (axim_ruser),

        .axim_wvalid                     (axim_wvalid),
        .axim_wready                     (axim_wready),
        .axim_wid                        (axim_wid),
        .axim_wlast                      (axim_wlast),
        .axim_wstrb                      (axim_wstrb),
        .axim_wdata                      (axim_wdata),
        .axim_wuser                      (axim_wuser),

        .axim_bvalid                     (axim_bvalid),
        .axim_bready                     (axim_bready),
        .axim_bid                        (axim_bid),
        .axim_bresp                      (axim_bresp),
        .axim_buser                      (axim_buser),

        // AHB master
        .ahbm_hsel                       (ahbm_hsel),
        .ahbm_haddr                      (ahbm_haddr),
        .ahbm_htrans                     (ahbm_htrans),
        .ahbm_hwrite                     (ahbm_hwrite),
        .ahbm_hsize                      (ahbm_hsize),
        .ahbm_hburst                     (ahbm_hburst),
        .ahbm_hprot                      (ahbm_hprot),
        .ahbm_hmaster                    (ahbm_hmaster),
        .ahbm_hwdata                     (ahbm_hwdata),
        .ahbm_hmasterlock                (ahbm_hmasterlock),
        .ahbm_hreadym                    (ahbm_hreadym),
        .ahbm_hauser                     (ahbm_hauser),
        .ahbm_hwuser                     (ahbm_hwuser),
        .ahbm_hrdata                     (ahbm_hrdata),
        .ahbm_hready                     (ahbm_hready),
        .ahbm_hresp                      (ahbm_hresp),
        .ahbm_hruser                     (ahbm_hruser),

        // Test scan inputs (tied to 0)
        .test_si62                       (test_si62),
        .test_si61                       (test_si61),
        .test_si60                       (test_si60),
        .test_si59                       (test_si59),
        .test_si58                       (test_si58),
        .test_si57                       (test_si57),
        .test_si56                       (test_si56),
        .test_si55                       (test_si55),
        .test_si54                       (test_si54),
        .test_si53                       (test_si53),
        .test_si52                       (test_si52),
        .test_si51                       (test_si51),
        .test_si50                       (test_si50),
        .test_si49                       (test_si49),
        .test_si48                       (test_si48),
        .test_si47                       (test_si47),
        .test_si46                       (test_si46),
        .test_si45                       (test_si45),
        .test_si44                       (test_si44),
        .test_si43                       (test_si43),
        .test_si42                       (test_si42),
        .test_si41                       (test_si41),
        .test_si40                       (test_si40),
        .test_si39                       (test_si39),
        .test_si38                       (test_si38),
        .test_si37                       (test_si37),
        .test_si36                       (test_si36),
        .test_si35                       (test_si35),
        .test_si34                       (test_si34),
        .test_si33                       (test_si33),
        .test_si32                       (test_si32),
        .test_si31                       (test_si31),
        .test_si30                       (test_si30),
        .test_si29                       (test_si29),
        .test_si28                       (test_si28),
        .test_si27                       (test_si27),
        .test_si26                       (test_si26),
        .test_si25                       (test_si25),
        .test_si24                       (test_si24),
        .test_si23                       (test_si23),
        .test_si22                       (test_si22),
        .test_si21                       (test_si21),
        .test_si18                       (test_si18),
        .test_si17                       (test_si17),
        .test_si13                       (test_si13),
        .test_si12                       (test_si12),
        .test_si8                        (test_si8),
        .test_si7                        (test_si7),
        .test_si5                        (test_si5),
        .test_si4                        (test_si4),
        .test_si1                        (test_si1),

        // Test scan outputs (left unconnected)
        .test_so53                       (test_so53),
        .test_so52                       (test_so52),
        .test_so51                       (test_so51),
        .test_so50                       (test_so50),
        .test_so49                       (test_so49),
        .test_so48                       (test_so48),
        .test_so47                       (test_so47),
        .test_so46                       (test_so46),
        .test_so45                       (test_so45),
        .test_so44                       (test_so44),
        .test_so43                       (test_so43),
        .test_so42                       (test_so42),
        .test_so41                       (test_so41),
        .test_so40                       (test_so40),
        .test_so39                       (test_so39),
        .test_so38                       (test_so38),
        .test_so37                       (test_so37),
        .test_so36                       (test_so36),
        .test_so35                       (test_so35),
        .test_so34                       (test_so34),
        .test_so33                       (test_so33),
        .test_so32                       (test_so32),
        .test_so31                       (test_so31),
        .test_so30                       (test_so30),
        .test_so29                       (test_so29),
        .test_so28                       (test_so28),
        .test_so27                       (test_so27),
        .test_so26                       (test_so26),
        .test_so18                       (test_so18),
        .test_so16                       (test_so16),
        .test_so15                       (test_so15),
        .test_so13                       (test_so13),
        .test_so8                        (test_so8),
        .test_so6                        (test_so6),
        .test_so4                        (test_so4),
        .test_so3                        (test_so3),
        .test_so2                        (test_so2),
        .test_so1                        (test_so1),

        // Scan / clock control
        .test_se                         (test_se),
        .Internal_scan_in                (Internal_scan_in),
        .ScanCompression_mode_in         (ScanCompression_mode_in),

        // Second scan chain
        .test_si88                       (test_si88),
        .test_si87                       (test_si87),
        .test_si86                       (test_si86),
        .test_si85                       (test_si85),
        .test_si84                       (test_si84),
        .test_si83                       (test_si83),
        .test_si82                       (test_si82),
        .test_si81                       (test_si81),
        .test_si80                       (test_si80),
        .test_si79                       (test_si79),
        .test_si78                       (test_si78),
        .test_si77                       (test_si77),
        .test_si76                       (test_si76),
        .test_si75                       (test_si75),
        .test_si74                       (test_si74),
        .test_si73                       (test_si73),
        .test_si72                       (test_si72),
        .test_si71                       (test_si71),
        .test_si70                       (test_si70),
        .test_si69                       (test_si69),
        .test_si68                       (test_si68),
        .test_si67                       (test_si67),
        .test_si66                       (test_si66),
        .test_si65                       (test_si65),
        .test_si64                       (test_si64),
        .test_si63                       (test_si63),

        .test_so82                       (test_so82),
        .test_so81                       (test_so81),
        .test_so80                       (test_so80),
        .test_so79                       (test_so79),
        .test_so78                       (test_so78),
        .test_so77                       (test_so77),
        .test_so76                       (test_so76),
        .test_so75                       (test_so75),
        .test_so74                       (test_so74),
        .test_so73                       (test_so73),
        .test_so72                       (test_so72),
        .test_so71                       (test_so71),
        .test_so70                       (test_so70),
        .test_so69                       (test_so69),
        .test_so68                       (test_so68),
        .test_so67                       (test_so67),
        .test_so66                       (test_so66),
        .test_so65                       (test_so65),
        .test_so64                       (test_so64),
        .test_so63                       (test_so63),
        .test_so62                       (test_so62),
        .test_so61                       (test_so61),
        .test_so60                       (test_so60),
        .test_so59                       (test_so59),
        .test_so58                       (test_so58),
        .test_so57                       (test_so57),
        .test_so56                       (test_so56),
        .test_so55                       (test_so55),
        .test_so54                       (test_so54),

        // Clock gating / CTS nets (tied to 0)
        .clock_opt_cts_func1_ZCTSNET_7   (clock_opt_cts_func1_ZCTSNET_7),
        .clock_opt_cts_func1_ctosc_gls_5 (clock_opt_cts_func1_ctosc_gls_5)
    );

endmodule
