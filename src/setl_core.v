/*
 * One SETL core: four lanes on a deterministic barrel, a 512 x 64 record
 * memory and a 2 KB tape.  SETL 2 instantiates two of them (core A: lanes 0-3,
 * core B: lanes 4-7).  Mirrors tools/setl/model.py (class Core).
 * SPDX-License-Identifier: MIT
 */
`default_nettype none

module setl_core #(
    parameter CID = 0
) (
    input  wire        clk,
    input  wire        rst_n,
    // host register port
    input  wire        reg_we,
    input  wire [1:0]  reg_wpage,
    input  wire [7:0]  reg_waddr,
    input  wire [7:0]  reg_wdata,
    input  wire [1:0]  reg_rpage,
    input  wire [7:0]  reg_raddr,
    output reg  [7:0]  rdata_core,    // page CID (legacy map)
    output reg  [7:0]  rdata_x,       // page 2, addresses of this core's lanes
    output wire        rside,         // reading reg_raddr pops an RX FIFO
    input  wire        reg_commit,
    input  wire [1:0]  reg_cpage,
    input  wire [7:0]  reg_caddr,
    input  wire        x_run_we,      // RUNALL
    input  wire [3:0]  x_run_val,
    input  wire        x_mode_we,     // MODE
    input  wire        x_mode_val,
    // host memory port
    input  wire        hmem_req,
    input  wire        hmem_we,
    input  wire [1:0]  hmem_page,
    input  wire [11:0] hmem_baddr,
    input  wire [7:0]  hmem_wbyte,
    output wire        hmem_gnt,
    output reg         hmem_rvalid,
    output wire [63:0] hmem_rdata,
    input  wire [2:0]  hosterr_in,    // HOSTERR (kept in the top level), for reading
    // pins and lane links
    input  wire [15:0] s2,            // synchronised {uio, ui}
    input  wire [6:0]  uo_q,          // registered outputs, read back
    input  wire [3:0]  partner_flag,  // flags of the other core's lanes
    output wire [3:0]  flag,
    output wire [15:0] slot_eff,
    output wire [127:0] omap_flat,
    input  wire [3:0]  link_push,
    input  wire [31:0] link_data,
    input  wire [3:0]  link_pop,
    output wire [3:0]  host_push_v,
    output wire [3:0]  host_pop_v,
    output wire [31:0] rx_head_v,
    output wire [19:0] rx_level_v,
    output wire [19:0] tx_level_v,
    output wire [15:0] link_cfg,
    output wire [3:0]  ev_o,
    output wire [3:0]  run_o,
    output wire        mode4_o
);
    localparam NL = 4;

    // ------------------------------------------------------- globals
    reg        mode4;
    reg [3:0]  run;
    reg [3:0]  hflag;
    reg [1:0]  slot;
    reg [3:0]  ev, ovf;
    assign ev_o = ev;
    assign run_o = run;
    assign mode4_o = mode4;

    // per-lane configuration
    reg  [7:0] c_ctrl  [0:NL-1];
    reg [31:0] c_poly  [0:NL-1];
    reg [31:0] c_cinit [0:NL-1];
    reg [31:0] c_cres  [0:NL-1];
    reg  [4:0] c_crcw  [0:NL-1];
    reg [8:0]  c_start [0:NL-1];
    reg [7:0]  c_div   [0:NL-1];
    reg [15:0] c_ta    [0:NL-1];
    reg [15:0] c_tb    [0:NL-1];
    reg [7:0]  c_omap  [0:4*NL-1];
    reg [3:0]  c_oinit [0:NL-1];
    reg [7:0]  c_match [0:NL-1];
    reg [7:0]  c_mask  [0:NL-1];
    // bit engine and SETL 2 configuration
    reg [7:0]  c_bec2  [0:NL-1];
    reg [15:0] c_per   [0:NL-1];
    reg [4:0]  c_isel  [0:NL-1];
    reg [4:0]  c_csel  [0:NL-1];
    reg [7:0]  c_sync  [0:NL-1];
    reg [7:0]  c_smask [0:NL-1];
    reg [3:0]  c_cskip [0:NL-1];
    reg [7:0]  c_idle  [0:NL-1];
    reg [3:0]  c_link  [0:NL-1];
    reg [2:0]  c_pbase [0:NL-1];
    reg [2:0]  c_lbase [0:NL-1];

    // host write decode
    wire we_core = reg_we && reg_wpage == CID[1:0];
    wire we_xl   = reg_we && reg_wpage == 2'd2 && reg_waddr[7] == 1'b0 && reg_waddr[6] == CID[0];
    wire we_xc   = reg_we && reg_wpage == 2'd2 && reg_waddr[7:6] == 2'b10 && reg_waddr[5] == CID[0];
    wire [1:0] xl = reg_waddr[5:4];   // lane of an extended lane register
    wire [1:0] xc = reg_waddr[4:3];   // lane of an extended CRC register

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
    wire [63:0] mem_rdata;
    reg         rd_valid, t_valid;
    reg  [1:0]  rd_lane, t_lane;
    reg  [1:0]  t_byte;
    wire [31:0] tape_rdata;
    wire [3:0]  start = (we_core && reg_waddr == 8'h81) ? (reg_wdata[3:0] & ~run) :
                        x_run_we ? (x_run_val & ~run) : 4'd0;
    wire [31:0] in_common = {1'b1, 1'b0, 2'b00, flag, 1'b0, uo_q, s2};
    wire [7:0]  t_byte_data = tape_rdata[8*t_byte +: 8];

    genvar i;
    generate
        for (i = 0; i < NL; i = i + 1) begin : g_lane
            wire slot_me = (slot == i) && (mode4 || i < 2);
            wire [31:0] in_vec = {in_common[31:30], bend[i], brdy[i], in_common[27:24],
                                  partner_flag[i], in_common[22:0]};
            setl_lane #(.IDX(4 * CID + i)) lane (
                .clk(clk), .rst_n(rst_n),
                .start(start[i]), .run(run[i]), .slot_me(slot_me),
                .in_vec(in_vec), .hflag(hflag[i]),
                .cfg_msb(c_ctrl[i][0]), .cfg_ctrl(c_ctrl[i][7:1]),
                .cfg_poly(c_poly[i]), .cfg_crc_init(c_cinit[i]), .cfg_crc_res(c_cres[i]),
                .cfg_crcw(c_crcw[i]),
                .host_crc_we({we_xc && xc == i && reg_waddr[2:0] == 3'd7,
                              we_xc && xc == i && reg_waddr[2:0] == 3'd6,
                              we_core && reg_waddr == (8'hA7 + 8 * i),
                              we_core && reg_waddr == (8'hA6 + 8 * i)}),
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
                .host_oinit_we(we_core && reg_waddr == (i * 16 + 12)),
                .rx_head(rx_head_v[8*i +: 8]), .tx_level(tx_level_v[5*i +: 5]),
                .rx_level(rx_level_v[5*i +: 5]),
                .host_bectrl_we(we_xl && xl == i && reg_waddr[3:0] == 4'h0),
                .cfg_bectrl2(c_bec2[i]), .cfg_per(c_per[i]), .cfg_isel(c_isel[i]),
                .cfg_csel(c_csel[i]), .cfg_sync(c_sync[i]), .cfg_smask(c_smask[i]),
                .cfg_crcskip(c_cskip[i]), .cfg_idle(c_idle[i]),
                .host_bstat_we(we_xl && xl == i && reg_waddr[3:0] == 4'hF),
                .bectrl_o(bectrl_v[8*i +: 8]), .brdy(brdy[i]), .bend(bend[i]),
                .bstat_o(bstat_v[5*i +: 5]),
                .slot_val(slot_val_v[4*i +: 4]), .slot_eff(slot_eff[4*i +: 4]), .flag(flag[i]),
                .event_set(ev_set[i]), .ovf_set(ovf_set[i]),
                .pc_o(pc_v[9*i +: 9]), .sr_o(sr_v[8*i +: 8]), .cnt_o(cnt_v[8*i +: 8]),
                .ta_we(ta_we[i]), .tb_we(tb_we[i]), .t_wdata(t_wdata_v[16*i +: 16])
            );
            assign host_push_v[i] = we_core && reg_waddr == (i * 16 + 15);
            assign host_pop_v[i]  = reg_commit && reg_cpage == CID[1:0] && reg_caddr == (i * 16 + 15);
            assign link_cfg[4*i +: 4] = c_link[i];
        end
    endgenerate

    // ------------------------------------------------------- record memory
    wire        hrec  = hmem_page == CID[1:0];
    wire        htape = hmem_page == (2'd2 + CID[1:0]);
    wire        lane_req = |fetch_req;
    wire [8:0]  lane_addr = fetch_addr_v[9*slot +: 9];
    wire        hrec_gnt  = hmem_req & hrec & ~lane_req;
    wire        mem_en = lane_req | hrec_gnt;
    wire        mem_we = ~lane_req & hmem_we;
    wire [8:0]  mem_addr = lane_req ? lane_addr : hmem_baddr[11:3];
    wire [5:0]  bsh = {3'd7 - hmem_baddr[2:0], 3'd0};
    wire [63:0] mem_wdata = {56'd0, hmem_wbyte} << bsh;
    wire [63:0] mem_bmask = {56'd0, 8'hFF} << bsh;

    setl_mem #(.BACKDOOR(CID == 0)) mem (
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
            rd_valid <= 1'b0; rd_lane <= 2'd0; hmem_rvalid <= 1'b0;
            t_valid <= 1'b0; t_lane <= 2'd0; t_byte <= 2'd0; h_was_tape <= 1'b0;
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
            mode4 <= 1'b0; run <= 4'd0; hflag <= 4'd0; slot <= 2'd0;
            ev <= 4'd0; ovf <= 4'd0;
            for (k = 0; k < NL; k = k + 1) begin
                c_ctrl[k] <= 8'd0; c_start[k] <= 9'd0; c_div[k] <= 8'd0;
                c_poly[k] <= 32'd0; c_cinit[k] <= 32'd0; c_cres[k] <= 32'd0; c_crcw[k] <= 5'd15;
                c_ta[k] <= 16'd0; c_tb[k] <= 16'd0; c_oinit[k] <= 4'hF;
                c_match[k] <= 8'd0; c_mask[k] <= 8'd0;
                c_bec2[k] <= 8'd0; c_per[k] <= 16'd0; c_isel[k] <= 5'd0; c_csel[k] <= 5'd0;
                c_sync[k] <= 8'd0; c_smask[k] <= 8'd0; c_cskip[k] <= 4'd0; c_idle[k] <= 8'd0;
                c_link[k] <= 4'd0; c_pbase[k] <= 3'd0; c_lbase[k] <= 3'd0;
            end
            for (k = 0; k < 4 * NL; k = k + 1) c_omap[k] <= 8'h1F;
        end else begin
            slot <= mode4 ? slot + 2'd1 : {1'b0, ~slot[0]};
            ev  <= ev | ev_set;
            ovf <= ovf | ovf_set;
            if (x_mode_we) mode4 <= x_mode_val;
            if (x_run_we) run <= x_run_val;
            if (we_core) begin
                if (reg_waddr < 8'h40) begin
                    case (reg_waddr[3:0])
                        4'h0: c_ctrl[reg_waddr[5:4]] <= reg_wdata;
                        4'h1: c_start[reg_waddr[5:4]][7:0] <= reg_wdata;
                        4'h2: c_start[reg_waddr[5:4]][8] <= reg_wdata[0];
                        4'h3: c_div[reg_waddr[5:4]] <= reg_wdata;
                        4'h4: c_ta[reg_waddr[5:4]][7:0] <= reg_wdata;
                        4'h5: c_ta[reg_waddr[5:4]][15:8] <= reg_wdata;
                        4'h6: c_tb[reg_waddr[5:4]][7:0] <= reg_wdata;
                        4'h7: c_tb[reg_waddr[5:4]][15:8] <= reg_wdata;
                        4'h8, 4'h9, 4'hA, 4'hB:
                              c_omap[{reg_waddr[5:4], reg_waddr[1:0]}] <= reg_wdata;
                        4'hC: c_oinit[reg_waddr[5:4]] <= reg_wdata[3:0];
                        4'hD: c_match[reg_waddr[5:4]] <= reg_wdata;
                        4'hE: c_mask[reg_waddr[5:4]] <= reg_wdata;
                        default: ;  // 4'hF: TX FIFO push (inside the lane)
                    endcase
                end else begin
                    case (reg_waddr)
                        8'h80: mode4 <= reg_wdata[0];
                        8'h81: run <= reg_wdata[3:0];
                        8'h85: hflag <= reg_wdata[3:0];
                        8'hA0, 8'hA8, 8'hB0, 8'hB8: c_poly[reg_waddr[4:3]][7:0]   <= reg_wdata;
                        8'hA1, 8'hA9, 8'hB1, 8'hB9: c_poly[reg_waddr[4:3]][15:8]  <= reg_wdata;
                        8'hA2, 8'hAA, 8'hB2, 8'hBA: c_cinit[reg_waddr[4:3]][7:0]  <= reg_wdata;
                        8'hA3, 8'hAB, 8'hB3, 8'hBB: c_cinit[reg_waddr[4:3]][15:8] <= reg_wdata;
                        8'hA4, 8'hAC, 8'hB4, 8'hBC: c_cres[reg_waddr[4:3]][7:0]   <= reg_wdata;
                        8'hA5, 8'hAD, 8'hB5, 8'hBD: c_cres[reg_waddr[4:3]][15:8]  <= reg_wdata;
                        8'h88, 8'h89, 8'h8A, 8'h8B: begin
                            if (reg_wdata[6]) ev[reg_waddr[1:0]] <= ev_set[reg_waddr[1:0]];
                            if (reg_wdata[7]) ovf[reg_waddr[1:0]] <= ovf_set[reg_waddr[1:0]];
                        end
                        default: ;
                    endcase
                end
            end
            if (we_xl) begin
                case (reg_waddr[3:0])
                    4'h1: c_bec2[xl]  <= reg_wdata;
                    4'h2: c_per[xl][7:0]  <= reg_wdata;
                    4'h3: c_per[xl][15:8] <= reg_wdata;
                    4'h4: c_isel[xl]  <= reg_wdata[4:0];
                    4'h5: c_csel[xl]  <= reg_wdata[4:0];
                    4'h6: c_sync[xl]  <= reg_wdata;
                    4'h7: c_smask[xl] <= reg_wdata;
                    4'h8: c_cskip[xl] <= reg_wdata[3:0];
                    4'h9: c_idle[xl]  <= reg_wdata;
                    4'hA: c_link[xl]  <= reg_wdata[3:0];
                    4'hB: begin c_pbase[xl] <= reg_wdata[2:0]; c_lbase[xl] <= reg_wdata[6:4]; end
                    4'hE: c_crcw[xl]  <= reg_wdata[4:0];
                    default: ;      // 0 BE_CTRL, C/D PTR, F BE_STAT live in the lane
                endcase
            end
            if (we_xc) begin
                case (reg_waddr[2:0])
                    3'd0: c_poly[xc][23:16]  <= reg_wdata;
                    3'd1: c_poly[xc][31:24]  <= reg_wdata;
                    3'd2: c_cinit[xc][23:16] <= reg_wdata;
                    3'd3: c_cinit[xc][31:24] <= reg_wdata;
                    3'd4: c_cres[xc][23:16]  <= reg_wdata;
                    3'd5: c_cres[xc][31:24]  <= reg_wdata;
                    default: ;
                endcase
            end
            for (k = 0; k < NL; k = k + 1) begin
                if (ta_we[k]) c_ta[k] <= t_wdata_v[16*k +: 16];
                if (tb_we[k]) c_tb[k] <= t_wdata_v[16*k +: 16];
            end
        end
    end

    function [2:0] sat7;
        input [4:0] lv;
        sat7 = (lv > 5'd7) ? 3'd7 : lv[2:0];
    endfunction

    // legacy register read mux (this core's page)
    wire [1:0] rl = reg_raddr[5:4];
    wire [1:0] gl = reg_raddr[1:0];
    assign rside = (reg_rpage == CID[1:0]) && (reg_raddr < 8'h40) && (reg_raddr[3:0] == 4'hF) &&
                   (rx_level_v[5*rl +: 5] != 5'd0);
    always @(*) begin
        rdata_core = 8'h00;
        if (reg_raddr < 8'h40) begin
            case (reg_raddr[3:0])
                4'h0: rdata_core = c_ctrl[rl];
                4'h1: rdata_core = c_start[rl][7:0];
                4'h2: rdata_core = {7'd0, c_start[rl][8]};
                4'h3: rdata_core = c_div[rl];
                4'h4: rdata_core = c_ta[rl][7:0];
                4'h5: rdata_core = c_ta[rl][15:8];
                4'h6: rdata_core = c_tb[rl][7:0];
                4'h7: rdata_core = c_tb[rl][15:8];
                4'h8, 4'h9, 4'hA, 4'hB: rdata_core = c_omap[{rl, reg_raddr[1:0]}];
                4'hC: rdata_core = {4'd0, c_oinit[rl]};
                4'hD: rdata_core = c_match[rl];
                4'hE: rdata_core = c_mask[rl];
                4'hF: rdata_core = (rx_level_v[5*rl +: 5] != 5'd0) ? rx_head_v[8*rl +: 8] : 8'h00;
            endcase
        end else begin
            case (reg_raddr)
                8'h80: rdata_core = {7'd0, mode4};
                8'h81: rdata_core = {4'd0, run};
                8'h82: rdata_core = 8'h5E;
                8'h83: rdata_core = 8'h02;
                8'h84: rdata_core = {flag, ev};
                8'h85: rdata_core = {4'd0, hflag};
                8'h86: rdata_core = {5'd0, hosterr_in};
                8'h88, 8'h89, 8'h8A, 8'h8B:
                       rdata_core = {ovf[gl], ev[gl], sat7(rx_level_v[5*gl +: 5]), sat7(tx_level_v[5*gl +: 5])};
                8'hC0, 8'hC2, 8'hC4, 8'hC6:
                       rdata_core = {ovf[reg_raddr[2:1]], ev[reg_raddr[2:1]], 1'b0, tx_level_v[5*reg_raddr[2:1] +: 5]};
                8'hC1, 8'hC3, 8'hC5, 8'hC7:
                       rdata_core = {3'd0, rx_level_v[5*reg_raddr[2:1] +: 5]};
                8'h8C, 8'h8D, 8'h8E, 8'h8F: rdata_core = pc_v[9*gl +: 8];
                8'h90, 8'h91, 8'h92, 8'h93: rdata_core = sr_v[8*gl +: 8];
                8'h94, 8'h95, 8'h96, 8'h97: rdata_core = cnt_v[8*gl +: 8];
                8'h98: rdata_core = {4'd0, pc_v[35], pc_v[26], pc_v[17], pc_v[8]};
                8'hA0, 8'hA8, 8'hB0, 8'hB8: rdata_core = c_poly[reg_raddr[4:3]][7:0];
                8'hA1, 8'hA9, 8'hB1, 8'hB9: rdata_core = c_poly[reg_raddr[4:3]][15:8];
                8'hA2, 8'hAA, 8'hB2, 8'hBA: rdata_core = c_cinit[reg_raddr[4:3]][7:0];
                8'hA3, 8'hAB, 8'hB3, 8'hBB: rdata_core = c_cinit[reg_raddr[4:3]][15:8];
                8'hA4, 8'hAC, 8'hB4, 8'hBC: rdata_core = c_cres[reg_raddr[4:3]][7:0];
                8'hA5, 8'hAD, 8'hB5, 8'hBD: rdata_core = c_cres[reg_raddr[4:3]][15:8];
                8'hA6, 8'hAE, 8'hB6, 8'hBE: rdata_core = crc_v[32*reg_raddr[4:3] +: 8];
                8'hA7, 8'hAF, 8'hB7, 8'hBF: rdata_core = crc_v[32*reg_raddr[4:3] + 8 +: 8];
                default: rdata_core = 8'h00;
            endcase
        end
    end

    // extended register read mux (page 2, this core's lanes)
    wire [1:0] rxl = reg_raddr[5:4];
    wire [1:0] rxc = reg_raddr[4:3];
    always @(*) begin
        rdata_x = 8'h00;
        if (reg_raddr[7] == 1'b0) begin
            case (reg_raddr[3:0])
                4'h0: rdata_x = bectrl_v[8*rxl +: 8];
                4'h1: rdata_x = c_bec2[rxl];
                4'h2: rdata_x = c_per[rxl][7:0];
                4'h3: rdata_x = c_per[rxl][15:8];
                4'h4: rdata_x = {3'd0, c_isel[rxl]};
                4'h5: rdata_x = {3'd0, c_csel[rxl]};
                4'h6: rdata_x = c_sync[rxl];
                4'h7: rdata_x = c_smask[rxl];
                4'h8: rdata_x = {4'd0, c_cskip[rxl]};
                4'h9: rdata_x = c_idle[rxl];
                4'hA: rdata_x = {4'd0, c_link[rxl]};
                4'hB: rdata_x = {1'b0, c_lbase[rxl], 1'b0, c_pbase[rxl]};
                4'hC: rdata_x = ptr_v[11*rxl +: 8];
                4'hD: rdata_x = {5'd0, ptr_v[11*rxl + 8 +: 3]};
                4'hE: rdata_x = {3'd0, c_crcw[rxl]};
                4'hF: rdata_x = {3'd0, bstat_v[5*rxl +: 5]};
            endcase
        end else begin
            case (reg_raddr[2:0])
                3'd0: rdata_x = c_poly[rxc][23:16];
                3'd1: rdata_x = c_poly[rxc][31:24];
                3'd2: rdata_x = c_cinit[rxc][23:16];
                3'd3: rdata_x = c_cinit[rxc][31:24];
                3'd4: rdata_x = c_cres[rxc][23:16];
                3'd5: rdata_x = c_cres[rxc][31:24];
                3'd6: rdata_x = crc_v[32*rxc + 16 +: 8];
                default: rdata_x = crc_v[32*rxc + 24 +: 8];
            endcase
        end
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
    // must FAIL: lane 3 gets a record in 4-lane mode (the proof is not vacuous)
    always @(*) assert(!(mode4 && rd_valid && rd_lane == 2'd3 && fetch_req == 0));
`endif
`endif
endmodule
