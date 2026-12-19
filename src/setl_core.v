/*
 * The SETL 2 core: eight lanes on a deterministic barrel (2, 4 or 8 slots),
 * a 512 x 64 record memory and a 2 KB tape.  Lanes 0-1 are full lanes (bit
 * engine, CRC up to 32 bits, 8-deep TX and 16-deep RX FIFOs); lanes 2-7 are
 * light lanes (state graph, tape and links; 16-bit CRC; 4-deep FIFOs).  Configuration registers that software never needs to read
 * back are write-only (the read mux would cost more than it is worth).
 * Mirrors tools/setl/model.py (class Core).
 * SPDX-License-Identifier: MIT
 */
`default_nettype none

module setl_core (
    input  wire        clk,
    input  wire        rst_n,
    // host register port
    input  wire        reg_we,
    input  wire [1:0]  reg_wpage,
    input  wire [7:0]  reg_waddr,
    input  wire [7:0]  reg_wdata,
    input  wire [1:0]  reg_rpage,
    input  wire [7:0]  reg_raddr,
    output reg  [7:0]  rdata,
    output wire        rside,         // reading reg_raddr pops an RX FIFO
    input  wire        reg_commit,
    input  wire [1:0]  reg_cpage,
    input  wire [7:0]  reg_caddr,
    input  wire [2:0]  hosterr_in,    // HOSTERR (kept in the top level), for reading
    // host memory port
    input  wire        hmem_req,
    input  wire        hmem_we,
    input  wire [1:0]  hmem_page,
    input  wire [11:0] hmem_baddr,
    input  wire [7:0]  hmem_wbyte,
    output wire        hmem_gnt,
    output reg         hmem_rvalid,
    output wire [63:0] hmem_rdata,
    // pins
    input  wire [15:0] s2,            // synchronised {uio, ui}
    input  wire [6:0]  uo_q,          // registered outputs, read back
    output wire [31:0] slot_eff,
    output wire [255:0] omap_flat
);
    localparam NL = 8;
    localparam NFULL = 2;      // lanes with bit engines (tools/setl/isa.py NFULL)

    // ------------------------------------------------------- globals
    reg        mode4, mode8;
    reg [7:0]  run;
    reg [7:0]  hflag;
    reg [2:0]  slot;
    reg [7:0]  ev, ovf;
    wire [7:0] flag;

    // per-lane configuration: setl_cfg registers (latches in the chip), except
    // TA / TB, which the lane also writes (timing learning)
    wire  [7:0] c_ctrl  [0:NL-1];
    wire [31:0] c_poly  [0:NL-1];
    wire [31:0] c_cinit [0:NL-1];
    wire [31:0] c_cres  [0:NL-1];
    wire [8:0]  c_start [0:NL-1];
    wire [7:0]  c_div   [0:NL-1];
    reg [15:0] c_ta    [0:NL-1];
    reg [15:0] c_tb    [0:NL-1];
    wire [7:0]  c_omap  [0:4*NL-1];
    wire [3:0]  c_oinit [0:NL-1];
    wire [7:0]  c_match [0:NL-1];
    wire [7:0]  c_mask  [0:NL-1];
    wire [3:0]  c_link  [0:NL-1];
    wire [2:0]  c_pbase [0:NL-1];
    wire [2:0]  c_lbase [0:NL-1];
    // bit engine configuration (full lanes)
    wire  [4:0] c_crcw  [0:NFULL-1];
    wire [7:0]  c_bec2  [0:NFULL-1];
    wire [15:0] c_per   [0:NFULL-1];
    wire [4:0]  c_isel  [0:NFULL-1];
    wire [4:0]  c_csel  [0:NFULL-1];
    wire [7:0]  c_sync  [0:NFULL-1];
    wire [7:0]  c_smask [0:NFULL-1];
    wire [3:0]  c_cskip [0:NFULL-1];
    wire [7:0]  c_idle  [0:NFULL-1];

    // host write decode: pages 0 and 1 are the legacy map of lanes 0-3 and 4-7
    wire       we_leg = reg_we && reg_wpage[1] == 1'b0;
    wire       wg     = reg_wpage[0];                         // lane group
    wire [2:0] wl     = {wg, reg_waddr[5:4]};                 // lane of a legacy lane register
    wire [2:0] wcl    = {wg, reg_waddr[4:3]};                 // lane of a legacy CRC register
    wire       we_lane = we_leg && reg_waddr < 8'h40;
    wire       we_lcrc = we_leg && reg_waddr[7:5] == 3'b101;
    wire       we_xl  = reg_we && reg_wpage == 2'd2 && reg_waddr[7] == 1'b0;
    wire       we_xc  = reg_we && reg_wpage == 2'd2 && reg_waddr[7:6] == 2'b10;
    wire       we_xg  = reg_we && reg_wpage == 2'd2 && reg_waddr[7:6] == 2'b11;
    wire [2:0] xl     = reg_waddr[6:4];                       // lane of an extended lane register
    wire [2:0] xc     = reg_waddr[5:3];                       // lane of an extended CRC register

    // ------------------------------------------------------- lanes
    wire [NL-1:0] ev_set, ovf_set, fetch_req, tape_req, tape_we;
    wire [9*NL-1:0] fetch_addr_v, pc_v;
    wire [8*NL-1:0] sr_v, cnt_v, tape_wdata_v, bectrl_v;
    wire [11*NL-1:0] tape_addr_v, ptr_v;
    wire [5*NL-1:0] bstat_v;
    wire [NL-1:0] ta_we, tb_we, brdy, bend;
    wire [32*NL-1:0] crc_v;
    wire [16*NL-1:0] t_wdata_v;
    wire [4*NL-1:0] slot_val_v;
    wire [8*NL-1:0] rx_head_v;
    wire [5*NL-1:0] rx_level_v, tx_level_v;
    wire [NL-1:0] host_push_v, host_pop_v;
    wire [NL-1:0] rxne_v, rs_v, pc8;      // RX FIFO not empty; read pops RX; PC bit 8
    wire [8*NL-1:0] lrd_v;                // each lane's read byte
    reg  [NL-1:0] link_push, link_pop;
    reg  [8*NL-1:0] link_data;
    wire [63:0] mem_rdata;
    reg         rd_valid, t_valid;
    reg  [2:0]  rd_lane, t_lane;
    reg  [1:0]  t_byte;
    wire [31:0] tape_rdata;
    // RUN written through page 0 (lanes 0-3), page 1 (lanes 4-7) or RUNALL
    wire        run_we_g = we_leg && reg_waddr == 8'h81;
    wire        run_we_x = we_xg && reg_waddr == 8'hC0;
    wire [7:0]  run_new  = run_we_x ? reg_wdata :
                           run_we_g ? (wg ? {reg_wdata[3:0], run[3:0]} : {run[7:4], reg_wdata[3:0]}) : run;
    wire [7:0]  start = run_new & ~run;
    wire [7:0]  t_byte_data = tape_rdata[8*t_byte +: 8];

    genvar i;
    generate
        for (i = 0; i < NL; i = i + 1) begin : g_lane
            localparam FULL = (i < NFULL) ? 1 : 0;
            localparam integer FI = i % NFULL;
            // ---- this lane's configuration registers (host writes; same decode as the
            // register map in tools/setl/isa.py)
            localparam [2:0] WI = i;
            wire       wl_me = we_lane && wl == WI;     // legacy lane registers 0x00-0x3F
            wire       wc_me = we_lcrc && wcl == WI;    // legacy CRC registers 0xA0-0xBF
            wire       wx_me = we_xl && xl == WI;       // page 2 lane registers
            wire       wh_me = we_xc && xc == WI;       // page 2 CRC upper halves
            wire [3:0] wa = reg_waddr[3:0];
            wire [7:0] wd = reg_wdata;
            wire [7:0] st_lo;
            wire       st_hi;
            wire [15:0] poly_lo, cinit_lo, cres_lo;
            wire [15:0] poly_hi, cinit_hi, cres_hi;
            setl_cfg #(.W(8)) r_ctrl  (.clk(clk), .rst_n(rst_n), .we(wl_me && wa == 4'h0), .d(wd), .q(c_ctrl[i]));
            setl_cfg #(.W(8)) r_st0   (.clk(clk), .rst_n(rst_n), .we(wl_me && wa == 4'h1), .d(wd), .q(st_lo));
            setl_cfg #(.W(1)) r_st1   (.clk(clk), .rst_n(rst_n), .we(wl_me && wa == 4'h2), .d(wd[0]), .q(st_hi));
            setl_cfg #(.W(8)) r_div   (.clk(clk), .rst_n(rst_n), .we(wl_me && wa == 4'h3), .d(wd), .q(c_div[i]));
            setl_cfg #(.W(4), .RST(4'hF)) r_oinit
                                      (.clk(clk), .rst_n(rst_n), .we(wl_me && wa == 4'hC), .d(wd[3:0]), .q(c_oinit[i]));
            setl_cfg #(.W(8)) r_match (.clk(clk), .rst_n(rst_n), .we(wl_me && wa == 4'hD), .d(wd), .q(c_match[i]));
            setl_cfg #(.W(8)) r_mask  (.clk(clk), .rst_n(rst_n), .we(wl_me && wa == 4'hE), .d(wd), .q(c_mask[i]));
            setl_cfg #(.W(8)) r_pl0 (.clk(clk), .rst_n(rst_n), .we(wc_me && reg_waddr[2:0] == 3'd0), .d(wd), .q(poly_lo[7:0]));
            setl_cfg #(.W(8)) r_pl1 (.clk(clk), .rst_n(rst_n), .we(wc_me && reg_waddr[2:0] == 3'd1), .d(wd), .q(poly_lo[15:8]));
            setl_cfg #(.W(8)) r_il0 (.clk(clk), .rst_n(rst_n), .we(wc_me && reg_waddr[2:0] == 3'd2), .d(wd), .q(cinit_lo[7:0]));
            setl_cfg #(.W(8)) r_il1 (.clk(clk), .rst_n(rst_n), .we(wc_me && reg_waddr[2:0] == 3'd3), .d(wd), .q(cinit_lo[15:8]));
            setl_cfg #(.W(8)) r_rl0 (.clk(clk), .rst_n(rst_n), .we(wc_me && reg_waddr[2:0] == 3'd4), .d(wd), .q(cres_lo[7:0]));
            setl_cfg #(.W(8)) r_rl1 (.clk(clk), .rst_n(rst_n), .we(wc_me && reg_waddr[2:0] == 3'd5), .d(wd), .q(cres_lo[15:8]));
            setl_cfg #(.W(4)) r_link  (.clk(clk), .rst_n(rst_n), .we(wx_me && wa == 4'hA), .d(wd[3:0]), .q(c_link[i]));
            setl_cfg #(.W(3)) r_pbase (.clk(clk), .rst_n(rst_n), .we(wx_me && wa == 4'hB), .d(wd[2:0]), .q(c_pbase[i]));
            setl_cfg #(.W(3)) r_lbase (.clk(clk), .rst_n(rst_n), .we(wx_me && wa == 4'hB), .d(wd[6:4]), .q(c_lbase[i]));
            genvar m;
            for (m = 0; m < 4; m = m + 1) begin : g_omap
                setl_cfg #(.W(8), .RST(8'h1F)) r_omap
                    (.clk(clk), .rst_n(rst_n), .we(wl_me && wa == 4'h8 + m), .d(wd), .q(c_omap[4*i + m]));
            end
            if (FULL) begin : g_full_cfg
                // CRC upper halves and the bit engine: full lanes only
                setl_cfg #(.W(8)) r_ph0 (.clk(clk), .rst_n(rst_n), .we(wh_me && reg_waddr[2:0] == 3'd0), .d(wd), .q(poly_hi[7:0]));
                setl_cfg #(.W(8)) r_ph1 (.clk(clk), .rst_n(rst_n), .we(wh_me && reg_waddr[2:0] == 3'd1), .d(wd), .q(poly_hi[15:8]));
                setl_cfg #(.W(8)) r_ih0 (.clk(clk), .rst_n(rst_n), .we(wh_me && reg_waddr[2:0] == 3'd2), .d(wd), .q(cinit_hi[7:0]));
                setl_cfg #(.W(8)) r_ih1 (.clk(clk), .rst_n(rst_n), .we(wh_me && reg_waddr[2:0] == 3'd3), .d(wd), .q(cinit_hi[15:8]));
                setl_cfg #(.W(8)) r_rh0 (.clk(clk), .rst_n(rst_n), .we(wh_me && reg_waddr[2:0] == 3'd4), .d(wd), .q(cres_hi[7:0]));
                setl_cfg #(.W(8)) r_rh1 (.clk(clk), .rst_n(rst_n), .we(wh_me && reg_waddr[2:0] == 3'd5), .d(wd), .q(cres_hi[15:8]));
                setl_cfg #(.W(8)) r_bec2 (.clk(clk), .rst_n(rst_n), .we(wx_me && wa == 4'h1), .d(wd), .q(c_bec2[FI]));
                setl_cfg #(.W(8)) r_per0 (.clk(clk), .rst_n(rst_n), .we(wx_me && wa == 4'h2), .d(wd), .q(c_per[FI][7:0]));
                setl_cfg #(.W(8)) r_per1 (.clk(clk), .rst_n(rst_n), .we(wx_me && wa == 4'h3), .d(wd), .q(c_per[FI][15:8]));
                setl_cfg #(.W(5)) r_isel (.clk(clk), .rst_n(rst_n), .we(wx_me && wa == 4'h4), .d(wd[4:0]), .q(c_isel[FI]));
                setl_cfg #(.W(5)) r_csel (.clk(clk), .rst_n(rst_n), .we(wx_me && wa == 4'h5), .d(wd[4:0]), .q(c_csel[FI]));
                setl_cfg #(.W(8)) r_sync (.clk(clk), .rst_n(rst_n), .we(wx_me && wa == 4'h6), .d(wd), .q(c_sync[FI]));
                setl_cfg #(.W(8)) r_smsk (.clk(clk), .rst_n(rst_n), .we(wx_me && wa == 4'h7), .d(wd), .q(c_smask[FI]));
                setl_cfg #(.W(4)) r_cskp (.clk(clk), .rst_n(rst_n), .we(wx_me && wa == 4'h8), .d(wd[3:0]), .q(c_cskip[FI]));
                setl_cfg #(.W(8)) r_idle (.clk(clk), .rst_n(rst_n), .we(wx_me && wa == 4'h9), .d(wd), .q(c_idle[FI]));
                setl_cfg #(.W(5), .RST(5'd15)) r_crcw
                                         (.clk(clk), .rst_n(rst_n), .we(wx_me && wa == 4'hE), .d(wd[4:0]), .q(c_crcw[FI]));
            end else begin : g_light_cfg
                assign poly_hi = 16'd0; assign cinit_hi = 16'd0; assign cres_hi = 16'd0;
            end
            assign c_start[i] = {st_hi, st_lo};
            assign c_poly[i]  = {poly_hi, poly_lo};
            assign c_cinit[i] = {cinit_hi, cinit_lo};
            assign c_cres[i]  = {cres_hi, cres_lo};
            wire slot_me = (slot == i) && (mode8 || (mode4 && i < 4) || i < 2);
            wire [3:0] grp_flags = flag[(i & 4) +: 4];
            wire [31:0] in_vec = {1'b1, 1'b0, bend[i], brdy[i], grp_flags, flag[i ^ 4], uo_q, s2};
            wire [7:0]  my_bec2  = FULL ? c_bec2[FI]  : 8'd0;
            wire [15:0] my_per   = FULL ? c_per[FI]   : 16'd0;
            wire [4:0]  my_isel  = FULL ? c_isel[FI]  : 5'd0;
            wire [4:0]  my_csel  = FULL ? c_csel[FI]  : 5'd0;
            wire [7:0]  my_sync  = FULL ? c_sync[FI]  : 8'd0;
            wire [7:0]  my_smask = FULL ? c_smask[FI] : 8'd0;
            wire [3:0]  my_cskip = FULL ? c_cskip[FI] : 4'd0;
            wire [7:0]  my_idle  = FULL ? c_idle[FI]  : 8'd0;
            wire [4:0]  my_crcw  = FULL ? c_crcw[FI]  : 5'd15;
            setl_lane #(.IDX(i), .FULL(FULL)) lane (
                .clk(clk), .rst_n(rst_n),
                .start(start[i]), .run(run[i]), .slot_me(slot_me),
                .in_vec(in_vec), .hflag(hflag[i]),
                .cfg_msb(c_ctrl[i][0]), .cfg_ctrl(c_ctrl[i][7:1]),
                .cfg_poly(c_poly[i]), .cfg_crc_init(c_cinit[i]), .cfg_crc_res(c_cres[i]),
                .cfg_crcw(my_crcw),
                .host_crc_we({we_xc && xc == i && reg_waddr[2:0] == 3'd7,
                              we_xc && xc == i && reg_waddr[2:0] == 3'd6,
                              we_lcrc && wcl == i && reg_waddr[2:0] == 3'd7,
                              we_lcrc && wcl == i && reg_waddr[2:0] == 3'd6}),
                .crc_o(crc_v[32*i +: 32]),
                .cfg_start(c_start[i]), .cfg_div(c_div[i]),
                .cfg_ta(c_ta[i]), .cfg_tb(c_tb[i]), .cfg_match(c_match[i]), .cfg_mask(c_mask[i]),
                .cfg_outinit(c_oinit[i]),
                .cfg_pbase(c_pbase[i]), .cfg_lbase(c_lbase[i]),
                .host_ptr_we_lo(we_xl && xl == i && reg_waddr[3:0] == 4'hC),
                .host_ptr_we_hi(we_xl && xl == i && reg_waddr[3:0] == 4'hD),
                .ptr_o(ptr_v[11*i +: 11]),
                .tape_req(tape_req[i]), .tape_we(tape_we[i]), .tape_addr(tape_addr_v[11*i +: 11]),
                .tape_wdata(tape_wdata_v[8*i +: 8]),
                .t_rd_me(t_valid && t_lane == i), .t_rdata(t_byte_data),
                .fetch_req(fetch_req[i]), .fetch_addr(fetch_addr_v[9*i +: 9]),
                .rd_me(rd_valid && rd_lane == i), .rd_data(mem_rdata),
                .tx_push(host_push_v[i] | link_push[i]),
                .tx_wdata(host_push_v[i] ? reg_wdata : link_data[8*i +: 8]),
                .rx_pop(host_pop_v[i] | link_pop[i]),
                .host_wdata(reg_wdata),
                .host_oinit_we(we_lane && wl == i && reg_waddr[3:0] == 4'hC),
                .rx_head(rx_head_v[8*i +: 8]), .tx_level(tx_level_v[5*i +: 5]),
                .rx_level(rx_level_v[5*i +: 5]),
                .host_bectrl_we(we_xl && xl == i && reg_waddr[3:0] == 4'h0),
                .cfg_bectrl2(my_bec2), .cfg_per(my_per), .cfg_isel(my_isel),
                .cfg_csel(my_csel), .cfg_sync(my_sync), .cfg_smask(my_smask),
                .cfg_crcskip(my_cskip), .cfg_idle(my_idle),
                .host_bstat_we(we_xl && xl == i && reg_waddr[3:0] == 4'hF),
                .bectrl_o(bectrl_v[8*i +: 8]), .brdy(brdy[i]), .bend(bend[i]),
                .bstat_o(bstat_v[5*i +: 5]),
                .slot_val(slot_val_v[4*i +: 4]), .slot_eff(slot_eff[4*i +: 4]), .flag(flag[i]),
                .event_set(ev_set[i]), .ovf_set(ovf_set[i]),
                .pc_o(pc_v[9*i +: 9]), .sr_o(sr_v[8*i +: 8]), .cnt_o(cnt_v[8*i +: 8]),
                .ta_we(ta_we[i]), .tb_we(tb_we[i]), .t_wdata(t_wdata_v[16*i +: 16])
            );
            assign host_push_v[i] = we_lane && wl == i && reg_waddr[3:0] == 4'hF;
            assign host_pop_v[i]  = reg_commit && reg_cpage[1] == 1'b0 && {reg_cpage[0], reg_caddr[5:4]} == i &&
                                    reg_caddr < 8'h40 && reg_caddr[3:0] == 4'hF;

            // ---- this lane's read byte: zero unless the read address names this lane
            localparam [2:0] LI = i;
            wire [4:0] rxl = rx_level_v[5*i +: 5];
            wire [4:0] txl = tx_level_v[5*i +: 5];
            wire [2:0] rx7 = (rxl > 5'd7) ? 3'd7 : rxl[2:0];
            wire [2:0] tx7 = (txl > 5'd7) ? 3'd7 : txl[2:0];
            wire [31:0] lcrc = crc_v[32*i +: 32];
            wire [10:0] lptr = ptr_v[11*i +: 11];
            wire        grp = reg_rpage[1] == 1'b0 && reg_rpage[0] == LI[2];
            wire        lsel = grp && reg_raddr < 8'h40 && reg_raddr[5:4] == LI[1:0];
            reg  [7:0]  lrd;
            assign rxne_v[i] = rxl != 5'd0;
            assign rs_v[i]   = lsel && reg_raddr[3:0] == 4'hF && rxne_v[i];
            assign pc8[i]    = pc_v[9*i + 8];
            always @(*) begin
                lrd = 8'h00;
                if (lsel) begin
                    case (reg_raddr[3:0])
                        4'h1: lrd = c_start[i][7:0];
                        4'h2: lrd = {7'd0, c_start[i][8]};
                        4'h3: lrd = c_div[i];
                        4'h4: lrd = c_ta[i][7:0];
                        4'h5: lrd = c_ta[i][15:8];
                        4'h6: lrd = c_tb[i][7:0];
                        4'h7: lrd = c_tb[i][15:8];
                        4'hF: lrd = rxne_v[i] ? rx_head_v[8*i +: 8] : 8'h00;
                        default: lrd = 8'h00;   // CTRL, OMAP, OUTINIT, MATCH, MASK: write-only
                    endcase
                end else if (grp && reg_raddr[1:0] == LI[1:0] && reg_raddr[7:4] == 4'h8 && reg_raddr[3]) begin
                    lrd = reg_raddr[2] ? pc_v[9*i +: 8]                          // 0x8C-0x8F
                                       : {ovf[i], ev[i], rx7, tx7};             // 0x88-0x8B
                end else if (grp && reg_raddr[1:0] == LI[1:0] && reg_raddr[7:3] == 5'b10010) begin
                    lrd = reg_raddr[2] ? cnt_v[8*i +: 8] : sr_v[8*i +: 8];      // 0x94 / 0x90
                end else if (grp && reg_raddr[7:3] == 5'b11000 && reg_raddr[2:1] == LI[1:0]) begin
                    lrd = reg_raddr[0] ? {3'd0, rxl} : {ovf[i], ev[i], 1'b0, txl};   // 0xC0-0xC7
                end else if (grp && reg_raddr[7:5] == 3'b101 && reg_raddr[2:1] == 2'b11 &&
                             reg_raddr[4:3] == LI[1:0]) begin
                    lrd = reg_raddr[0] ? lcrc[15:8] : lcrc[7:0];                   // 0xA6 ... 0xBF
                end else if (reg_rpage == 2'd2 && reg_raddr[7] == 1'b0 && reg_raddr[6:4] == LI) begin
                    case (reg_raddr[3:0])
                        4'h0: lrd = bectrl_v[8*i +: 8];
                        4'hA: lrd = {4'd0, c_link[i]};
                        4'hB: lrd = {1'b0, c_lbase[i], 1'b0, c_pbase[i]};
                        4'hC: lrd = lptr[7:0];
                        4'hD: lrd = {5'd0, lptr[10:8]};
                        4'hF: lrd = {3'd0, bstat_v[5*i +: 5]};
                        default: lrd = 8'h00;   // engine configuration: write-only
                    endcase
                end else if (reg_rpage == 2'd2 && reg_raddr[7:6] == 2'b10 && reg_raddr[5:3] == LI &&
                             reg_raddr[2:1] == 2'b11) begin
                    lrd = reg_raddr[0] ? lcrc[31:24] : lcrc[23:16];
                end
            end
            assign lrd_v[8*i +: 8] = lrd;
        end
    endgenerate

    // ------------------------------------------------------- links
    // Lane g's TX FIFO takes a byte from its source lane's RX FIFO when there is
    // one and room for it, unless the host pushes g or pops the source in this
    // clock.  If several lanes name one source, the lowest-numbered one gets it.
    // (Computed in parallel: every lane's request is formed independently, and
    // a request is granted unless a lower-numbered lane asks the same source.)
    reg [NL-1:0] lok;
    integer g, g2;
    reg [2:0] sl;
    always @(*) begin
        lok = 8'd0; sl = 3'd0;
        for (g = 0; g < NL; g = g + 1) begin
            sl = c_link[g][2:0];
            lok[g] = c_link[g][3] && rxne_v[sl] &&
                     tx_level_v[5*g +: 5] != ((g < NFULL) ? 5'd8 : 5'd4) &&
                     !host_push_v[g] && !host_pop_v[sl];
        end
        link_push = lok;
        for (g = 1; g < NL; g = g + 1)
            for (g2 = 0; g2 < g; g2 = g2 + 1)
                if (lok[g2] && c_link[g2][2:0] == c_link[g][2:0]) link_push[g] = 1'b0;
        link_pop = 8'd0; link_data = 64'd0;
        for (g = 0; g < NL; g = g + 1) begin
            link_data[8*g +: 8] = rx_head_v[8*c_link[g][2:0] +: 8];
            if (link_push[g]) link_pop[c_link[g][2:0]] = 1'b1;
        end
    end

    // ------------------------------------------------------- record memory
    wire        hrec  = hmem_page == 2'd0;
    wire        htape = hmem_page == 2'd2;
    wire        lane_req = |fetch_req;
    wire [8:0]  lane_addr = fetch_addr_v[9*slot +: 9];
    wire        hrec_gnt  = hmem_req & hrec & ~lane_req;
    wire        mem_en = lane_req | hrec_gnt;
    wire        mem_we = ~lane_req & hmem_we;
    wire [8:0]  mem_addr = lane_req ? lane_addr : hmem_baddr[11:3];
    wire [5:0]  bsh = {3'd7 - hmem_baddr[2:0], 3'd0};
    wire [63:0] mem_wdata = {56'd0, hmem_wbyte} << bsh;
    wire [63:0] mem_bmask = {56'd0, 8'hFF} << bsh;

    setl_mem #(.BACKDOOR(1)) mem (
        .clk(clk), .en(mem_en), .we(mem_we), .addr(mem_addr),
        .wdata(mem_wdata), .bmask(mem_bmask), .rdata(mem_rdata)
    );

    // ------------------------------------------------------- tape
    wire        lane_treq = |tape_req;
    wire        ltwe   = tape_we[slot];
    wire [10:0] ltaddr = tape_addr_v[11*slot +: 11];
    wire [7:0]  ltdata = tape_wdata_v[8*slot +: 8];
    wire        htape_gnt = hmem_req & htape & ~lane_treq;
    wire        t_en   = lane_treq | htape_gnt;
    wire        t_we   = lane_treq ? ltwe : hmem_we;
    wire [10:0] t_ba   = lane_treq ? ltaddr : hmem_baddr[10:0];
    wire [7:0]  t_wb   = lane_treq ? ltdata : hmem_wbyte;
    wire [4:0]  t_sh   = {t_ba[1:0], 3'd0};
    setl_tape tape (
        .clk(clk), .en(t_en), .we(t_we), .addr(t_ba[10:2]),
        .wdata({4{t_wb}}), .bmask(32'hFF << t_sh), .rdata(tape_rdata)
    );
    // host read data: the host takes byte (address & 7) of a 64-bit word, MSB first
    wire [31:0] tswap = {tape_rdata[7:0], tape_rdata[15:8], tape_rdata[23:16], tape_rdata[31:24]};
    reg         h_was_tape;
    assign hmem_rdata = h_was_tape ? {tswap, tswap} : mem_rdata;
    assign hmem_gnt = hrec_gnt | htape_gnt;

    always @(posedge clk or negedge rst_n)
        if (!rst_n) begin
            rd_valid <= 1'b0; rd_lane <= 3'd0; hmem_rvalid <= 1'b0;
            t_valid <= 1'b0; t_lane <= 3'd0; t_byte <= 2'd0; h_was_tape <= 1'b0;
        end else begin
            rd_valid <= lane_req;
            rd_lane <= slot;
            t_valid <= lane_treq & ~ltwe;
            t_lane <= slot;
            t_byte <= t_ba[1:0];
            hmem_rvalid <= (hrec_gnt | htape_gnt) & ~hmem_we;
            if (hrec_gnt | htape_gnt) h_was_tape <= htape_gnt;
        end

    // ------------------------------------------------------- registers
    integer k;
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            mode4 <= 1'b0; mode8 <= 1'b0; run <= 8'd0; hflag <= 8'd0; slot <= 3'd0;
            ev <= 8'd0; ovf <= 8'd0;
            for (k = 0; k < NL; k = k + 1) begin
                c_ta[k] <= 16'd0; c_tb[k] <= 16'd0;
            end
        end else begin
            slot <= mode8 ? slot + 3'd1 : mode4 ? {1'b0, slot[1:0] + 2'd1} : {2'd0, ~slot[0]};
            ev  <= ev | ev_set;
            ovf <= ovf | ovf_set;
            run <= run_new;
            if (we_xg && reg_waddr == 8'hC4) begin
                mode4 <= reg_wdata[0]; mode8 <= reg_wdata[1];
            end
            if (we_lane) begin
                case (reg_waddr[3:0])
                    4'h4: c_ta[wl][7:0] <= reg_wdata;
                    4'h5: c_ta[wl][15:8] <= reg_wdata;
                    4'h6: c_tb[wl][7:0] <= reg_wdata;
                    4'h7: c_tb[wl][15:8] <= reg_wdata;
                    default: ;  // the other lane registers are setl_cfg; 4'hF: TX FIFO push
                endcase
            end
            if (we_leg && reg_waddr == 8'h80 && !wg) begin
                mode4 <= reg_wdata[0]; mode8 <= reg_wdata[1];
            end
            if (we_leg && reg_waddr == 8'h85) begin
                if (wg) hflag[7:4] <= reg_wdata[3:0]; else hflag[3:0] <= reg_wdata[3:0];
            end
            if (we_leg && reg_waddr[7:2] == 6'b100010) begin          // 0x88-0x8B STATUS
                if (reg_wdata[6]) ev[{wg, reg_waddr[1:0]}] <= ev_set[{wg, reg_waddr[1:0]}];
                if (reg_wdata[7]) ovf[{wg, reg_waddr[1:0]}] <= ovf_set[{wg, reg_waddr[1:0]}];
            end
            for (k = 0; k < NL; k = k + 1) begin
                if (ta_we[k]) c_ta[k] <= t_wdata_v[16*k +: 16];
                if (tb_we[k]) c_tb[k] <= t_wdata_v[16*k +: 16];
            end
        end
    end

    // register read: every lane forms its own read byte from its own registers
    // (lrd_v, in the lane loop above), so the read path gathers one byte per lane
    // rather than every readable bit of every lane into a central mux
    wire       rg = reg_rpage[0];
    reg  [7:0] lrd_or;
    integer q;
    always @(*) begin
        lrd_or = 8'h00;
        for (q = 0; q < NL; q = q + 1) lrd_or = lrd_or | lrd_v[8*q +: 8];
    end
    assign rside = |rs_v;
    always @(*) begin
        rdata = 8'h00;
        if (reg_rpage[1] == 1'b0) begin
            case (reg_raddr)
                8'h80: rdata = {6'd0, mode8, mode4};
                8'h81: rdata = {4'd0, run[4*rg +: 4]};
                8'h82: rdata = 8'h5E;
                8'h83: rdata = 8'h02;
                8'h84: rdata = {flag[4*rg +: 4], ev[4*rg +: 4]};
                8'h85: rdata = {4'd0, hflag[4*rg +: 4]};
                8'h86: rdata = {5'd0, hosterr_in};
                8'h98: rdata = {4'd0, pc8[4*rg +: 4]};
                default: rdata = 8'h00;
            endcase
        end else if (reg_rpage == 2'd2) begin
            case (reg_raddr)
                8'hC0: rdata = run;
                8'hC1: rdata = 8'h52;
                8'hC2: rdata = ev;
                8'hC3: rdata = flag;
                8'hC4: rdata = {6'd0, mode8, mode4};
                default: rdata = 8'h00;
            endcase
        end
        rdata = rdata | lrd_or;
    end

    // output-map registers for the pin router
    genvar o;
    generate
        for (o = 0; o < 4 * NL; o = o + 1) begin : g_omap
            assign omap_flat[8*o +: 8] = c_omap[o];
        end
    endgenerate

    wire _unused = &{hmem_baddr[11], slot_val_v, 1'b0};

`ifdef FORMAL
    // Barrel properties (formal/barrel.sby proves them for any program and any
    // host behaviour): at most one lane fetches per clock, every fetch is
    // answered on the very next clock, and the same holds for the tape.
    reg f_past = 1'b0;
    reg [NL-1:0] f_req_q, f_treq_q;
    always @(posedge clk) begin
        f_past <= 1'b1;
        f_req_q <= fetch_req;
        f_treq_q <= tape_req & ~tape_we;
    end
    always @(*) if (rst_n) assert((fetch_req & (fetch_req - 1'b1)) == 0);
    always @(*) if (rst_n) assert((tape_req & (tape_req - 1'b1)) == 0);
    always @(posedge clk) if (f_past && rst_n && $past(rst_n) && f_req_q != 0) begin
        assert(rd_valid);
        assert(f_req_q[rd_lane]);
    end
    always @(posedge clk) if (f_past && rst_n && $past(rst_n) && f_treq_q != 0) begin
        assert(t_valid);
        assert(f_treq_q[t_lane]);
    end
`ifdef FORMAL_REACH
    // must FAIL: lane 7 gets a record in 8-lane mode (the proof is not vacuous)
    always @(*) assert(!(mode8 && rd_valid && rd_lane == 3'd7 && fetch_req == 0));
`endif
`endif
endmodule
