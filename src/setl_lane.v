/*
 * SETL lane: executes one 64-bit state record at a time, plus the lane's bit
 * engine (a programmable serializer / deserializer running at the clock rate).
 * Mirrors tools/setl/model.py (Chip._tick and Chip._engine); that file is the
 * specification.
 * SPDX-License-Identifier: MIT
 */
`default_nettype none

/* verilator lint_off UNUSEDPARAM */
module setl_lane #(
    parameter IDX = 0,
    parameter FULL = 1          // 1: bit engine, CRC up to 32 bits, TX/RX FIFOs 8/16 deep
                                // 0: light lane (state graph and tape only, 16-bit CRC, 4/4)
/* verilator lint_on UNUSEDPARAM */
) (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        start,       // run 0->1: restart at cfg_start
    input  wire        run,
    input  wire        slot_me,     // this cycle belongs to this lane
    input  wire [31:0] in_vec,
    input  wire        hflag,
    // configuration
    input  wire        cfg_msb,
    input  wire [7:1]  cfg_ctrl,      // [1] crc en, [2] crc bit = input, [3] crc left, [7:4] ones run
    input  wire [31:0] cfg_poly,
    input  wire [31:0] cfg_crc_init,
    input  wire [31:0] cfg_crc_res,
    input  wire [4:0]  cfg_crcw,      // CRC width - 1
    input  wire [3:0]  host_crc_we,   // host writes CRC byte k
    output wire [31:0] crc_o,
    input  wire [8:0]  cfg_start,
    input  wire [7:0]  cfg_div,
    input  wire [15:0] cfg_ta,
    input  wire [15:0] cfg_tb,
    input  wire [7:0]  cfg_match,
    input  wire [7:0]  cfg_mask,
    input  wire [3:0]  cfg_outinit,
    // tape (the core's data SRAM): one access per tick, in the lane's slot
    input  wire [2:0]  cfg_pbase,
    input  wire [2:0]  cfg_lbase,
    input  wire        host_ptr_we_lo,
    input  wire        host_ptr_we_hi,
    output wire [10:0] ptr_o,
    output wire        tape_req,
    output wire        tape_we,
    output wire [10:0] tape_addr,
    output wire [7:0]  tape_wdata,
    input  wire        t_rd_me,      // tape read data for this lane, this clock
    input  wire [7:0]  t_rdata,
    // record memory
    output wire        fetch_req,
    output wire [8:0]  fetch_addr,
    input  wire        rd_me,
    input  wire [63:0] rd_data,
    // FIFOs: the host or a link pushes TX and pops RX
    input  wire        tx_push,
    input  wire [7:0]  tx_wdata,
    input  wire        rx_pop,
    input  wire [7:0]  host_wdata,
    input  wire        host_oinit_we,   // OUTINIT written: a stopped lane takes it at once
    output wire [7:0]  rx_head,
    output wire [4:0]  tx_level,
    output wire [4:0]  rx_level,
    // bit engine configuration
    input  wire        host_bectrl_we,
    input  wire [7:0]  cfg_bectrl2,
    input  wire [15:0] cfg_per,
    input  wire [4:0]  cfg_isel,
    input  wire [4:0]  cfg_csel,
    input  wire [7:0]  cfg_sync,
    input  wire [7:0]  cfg_smask,
    input  wire [3:0]  cfg_crcskip,
    input  wire [7:0]  cfg_idle,
    input  wire        host_bstat_we,
    output wire [7:0]  bectrl_o,
    output wire        brdy,
    output wire        bend,
    output wire [4:0]  bstat_o,
    // results
    output reg  [3:0]  slot_val,
    output wire [3:0]  slot_eff,      // slots after the bit engine (to the pin router)
    output reg         flag,
    output wire        event_set,
    output wire        ovf_set,
    output wire [8:0]  pc_o,
    output wire [7:0]  sr_o,
    output wire [7:0]  cnt_o,
    // timing learning: the lane writes its own TA / TB from the stopwatch
    output wire        ta_we,
    output wire        tb_we,
    output wire [15:0] t_wdata
);
    reg [63:0] rec;
    reg [8:0]  pc;
    reg        valid, pending, first, last;
    reg [15:0] timer;
    reg [7:0]  cnt, sr, dcnt;
    reg [15:0] sw;          // stopwatch: lane ticks, saturating
    reg        dz;          // dcnt == 0, kept as a flag so a tick needs no compare
    reg [31:0] crc;
    reg [3:0]  ones;
    reg        crc_hold;    // set by crc nlo/nhi, cleared by crc clr
    reg        run_bit;     // polarity of the current run (CTRL[7] mode)
    reg [10:0] ptr;
    reg [7:0]  tdat;
    reg        tload;
    assign crc_o = crc;
    assign ptr_o = ptr;

    assign pc_o  = pc;
    assign sr_o  = sr;
    assign cnt_o = cnt;

    localparam [4:0] FDEPTH = FULL ? 5'd16 : 5'd4;     // RX FIFO depth
    // ---- CRC with a programmable width (1-32 bits; 16 on a light lane) ----
    wire [4:0]  crcw     = FULL ? cfg_crcw : 5'd15;
    wire [31:0] crc_mask = FULL ? (32'hFFFFFFFF >> (5'd31 - cfg_crcw)) : 32'h0000FFFF;
    function [31:0] crc_step;
        input [31:0] c;
        input        b;
        input [31:0] poly;
        input        left;
        input [4:0]  w1;
        input [31:0] mask;
        reg fb;
        begin
            fb = left ? (c[w1] ^ b) : (c[0] ^ b);
            crc_step = ((left ? {c[30:0], 1'b0} : {1'b0, c[31:1]}) ^ (fb ? poly : 32'd0)) & mask;
        end
    endfunction

    // ---- record fields (see tools/setl/isa.py) ----
    wire [8:0] f_t1    = rec[63:55];
    wire [8:0] f_t0    = rec[54:46];
    wire       f_winv  = rec[45];
    wire [3:0] f_wsel  = rec[44:41];
    wire       f_binv  = rec[40];
    wire [3:0] f_bsel  = rec[39:36];
    wire [4:0] f_isel  = rec[35:31];
    wire [3:0] f_omask = rec[30:27];
    wire [3:0] f_oval  = rec[26:23];
    wire       f_souten= rec[22];
    wire [1:0] f_sout  = rec[21:20];
    wire       f_sh    = rec[19];
    wire [1:0] f_fifo  = rec[18:17];
    wire [1:0] f_cnt   = rec[16:15];
    wire [1:0] f_tmr   = rec[14:13];
    wire [1:0] f_flag  = rec[12:11];
    wire [1:0] f_xop   = rec[10:9];
    wire [8:0] f_imm   = rec[8:0];

    // ---- bit engine registers (declared early: the tick uses them) ----
    reg [7:0]  be_ctrl;
    reg        e_active, e_hv, e_dhv, e_eop, e_synced, e_crc_on, e_mbit, e_line, e_prevlvl;
    reg [15:0] e_ph;
    reg [7:0]  e_S, e_H, e_D, e_DH, e_W;
    reg [3:0]  e_sc, e_dc, e_bytecnt;
    reg [1:0]  e_stag, e_htag, e_eopph;
    reg [11:0] e_qc;
    reg        e_rlast, e_clast, e_ovr, e_serr;
    wire be_en = be_ctrl[0];
    wire be_rx = be_ctrl[1];
    assign bectrl_o = be_ctrl;

    // ---- FIFOs ----
    wire [7:0] tx_head;
    wire       lane_pop, lane_push;
    wire [7:0] push_data;

    setl_fifo #(.DEPTH(FULL ? 8 : 4)) txf (
        .clk(clk), .rst_n(rst_n),
        .push(tx_push), .wdata(tx_wdata), .pop(lane_pop),
        .head(tx_head), .level(tx_level)
    );
    setl_fifo #(.DEPTH(FULL ? 16 : 4)) rxf (
        .clk(clk), .rst_n(rst_n),
        .push(lane_push), .wdata(push_data), .pop(rx_pop),
        .head(rx_head), .level(rx_level)
    );

    // ---- tick qualification ----
    wire eligible = slot_me & run & valid & ~pending;
    wire tick     = eligible & dz;
    wire act      = first;

    wire cur = in_vec[f_isel];

    // special ops: `ld` with IMM[8] set, IMM[7:0] selects the op
    wire tx_avail = (tx_level != 5'd0);
    wire ld      = act & (f_fifo == 2'd3);
    wire special = ld & f_imm[8];
    wire [7:0] sp = f_imm[7:0];
    wire sp_crcclr = special & (sp == 8'h02);
    wire sp_onesclr= special & (sp == 8'h03);
    wire sp_crcrd  = special & ((sp == 8'h00) | (sp == 8'h01) | (sp == 8'h06) | (sp == 8'h07));
    wire sp_crcnrd = special & ((sp == 8'h04) | (sp == 8'h05) | (sp == 8'h0E) | (sp == 8'h0F));
    wire sp_trd    = special & (sp == 8'h10);
    wire sp_twr    = special & (sp == 8'h11);
    wire sp_ptrsr  = special & (sp == 8'h12);
    wire sp_ptrclr = special & (sp == 8'h13);
    wire sp_lut    = special & (sp == 8'h14);
    wire sp_cntsr  = special & (sp == 8'h15);
    wire sp_srcnt  = special & (sp == 8'h16);
    wire sp_ser    = special & (sp[7:3] == 5'b00100) & (sp[2:0] <= 3'd6);
    wire sp_serpop = special & ((sp == 8'h24) | (sp == 8'h25) | (sp == 8'h26));
    wire sp_des    = special & (sp == 8'h28);
    wire sp_despush= special & (sp == 8'h29);
    wire sp_destape= special & (sp == 8'h2A);
    wire sp_bectl  = special & (sp[7:3] == 5'b00110) & (sp[2:0] <= 3'd5);
    wire [1:0] ser_tag = (sp[2:0] == 3'd4) ? 2'd0 : (sp[2:0] == 3'd5) ? 2'd1 :
                         (sp[2:0] == 3'd6) ? 2'd2 : sp[1:0];

    wire ser_ok   = sp_ser & be_en & ~be_rx & ~e_hv & (tx_avail | ~sp_serpop);
    wire do_pop   = (act & (f_fifo == 2'd1) & tx_avail) | (sp_serpop & ser_ok);
    wire push_req = (act & (f_fifo == 2'd2)) | sp_despush;
    wire push_ok  = push_req & (rx_level != FDEPTH);

    // SR pipeline: (tape data) -> load -> out bit -> shift
    wire [1:0] cbyte = sp[1:0];
    wire [7:0] crc_b8 = crc[8*cbyte +: 8];
    wire [7:0] sr0 = (act & (f_fifo == 2'd1) & tx_avail) ? tx_head :
                     (ld & ~special) ? f_imm[7:0] :
                     sp_crcrd  ? crc_b8 :
                     sp_crcnrd ? ~crc_b8 :
                     sp_srcnt  ? cnt :
                     sp_des    ? e_DH :
                     tload     ? tdat : sr;
    wire outbit = cfg_msb ? sr0[7] : sr0[0];
    wire [7:0] shifted = cfg_msb ? {sr0[6:0], cur} : {cur, sr0[7:1]};
    wire [7:0] sr_n = (act & f_sh) ? shifted : sr0;
    assign push_data = sp_despush ? e_DH : sr_n;

    // ---- CRC / ones-run assist (the bit engine owns them while it is on) ----
    wire        crc_b    = cfg_ctrl[2] ? cur : outbit;
    wire        did_sh   = act & f_sh & ~be_en;
    wire [31:0] crc_pre  = sp_crcclr ? cfg_crc_init : crc;
    wire        hold_n   = sp_crcclr ? 1'b0 : sp_crcnrd ? 1'b1 : crc_hold;
    wire        upd_en   = did_sh & cfg_ctrl[1] & ~hold_n;
    wire [31:0] crcu0    = crc_step(crc_pre, 1'b0, cfg_poly, cfg_ctrl[3], crcw, crc_mask);
    // the other input bit only flips the feedback, i.e. XORs in the (masked) poly
    wire [31:0] crcu1    = crcu0 ^ (cfg_poly & crc_mask);
    wire [31:0] crc_n    = upd_en ? (crc_b ? crcu1 : crcu0) : crc_pre;
    // run counter: `ones clr` accounts for an inserted stuff bit of opposite polarity
    wire [2:0]  runlen   = cfg_ctrl[6:4];
    wire        any_pol  = cfg_ctrl[7];
    wire [3:0]  ones_pre = sp_onesclr ? {3'd0, any_pol} : ones;
    wire        rb_pre   = sp_onesclr ? ~run_bit : run_bit;
    wire [3:0]  ones_inc = (ones_pre == 4'd15) ? 4'd15 : ones_pre + 4'd1;
    wire        new_run  = (ones_pre == 4'd0) | (crc_b != rb_pre);
    wire        run_sh   = did_sh && runlen != 3'd0;
    wire [3:0]  ones_n   = !run_sh ? ones_pre :
                           any_pol ? (new_run ? 4'd1 : ones_inc) :
                           (crc_b ? ones_inc : 4'd0);
    wire        rb_n     = (run_sh && any_pol && new_run) ? crc_b : rb_pre;
    wire c_crcok = (crc_n == cfg_crc_res);
    wire c_ones  = (runlen != 3'd0) && (ones_n == {1'b0, runlen});

    assign lane_pop  = tick & do_pop;
    assign lane_push = tick & push_ok;
    assign ovf_set   = tick & push_req & ~push_ok;
    assign event_set = tick & act & (f_flag == 2'd3);

    reg [7:0] cnt_n;
    always @(*) begin
        cnt_n = cnt;
        if (act) case (f_cnt)
            2'd1: cnt_n = cnt - 8'd1;
            2'd2: cnt_n = f_imm[7:0];
            2'd3: cnt_n = cnt + 8'd1;
            default: cnt_n = cnt;
        endcase
        if (sp_cntsr) cnt_n = sr_n;
    end

    reg [15:0] timer_n;
    always @(*) begin
        if (act && f_tmr != 2'd0)
            timer_n = (f_tmr == 2'd1) ? cfg_ta : (f_tmr == 2'd2) ? cfg_tb : {7'd0, f_imm};
        else
            timer_n = (timer != 16'd0) ? timer - 16'd1 : 16'd0;
    end

    reg [3:0] slot_n;
    always @(*) begin
        slot_n = slot_val;
        if (act) begin
            slot_n = (slot_val & ~f_omask) | (f_oval & f_omask);
            if (f_souten) slot_n[f_sout] = outbit;
        end
    end

    wire flag_n = (act && f_flag == 2'd1) ? 1'b1 :
                  (act && f_flag == 2'd2) ? 1'b0 : flag;

    // ---- stopwatch / timing learning ----
    wire [15:0] sw_n = (act && f_xop == 2'd1) ? 16'd0 :
                       (sw == 16'hFFFF) ? sw : sw + 16'd1;
    assign ta_we   = tick & act & (f_xop == 2'd2);
    assign tb_we   = tick & act & (f_xop == 2'd3);
    assign t_wdata = (f_xop == 2'd2) ? sw : sw + {1'b0, sw[15:1]};

    // ---- tape access ----
    assign tape_req   = tick & (sp_trd | sp_twr | sp_lut | sp_destape);
    assign tape_we    = sp_twr | sp_destape;
    assign tape_addr  = sp_lut ? {cfg_lbase, sr_n} : ptr;
    assign tape_wdata = sp_destape ? e_DH : sr_n;

    // ---- conditions (post-action values) ----
    wire c_timer0 = (timer_n == 16'd0);
    wire c_cnt0   = (cnt_n == 8'd0);
    wire c_txrdy  = ((tx_level - {4'd0, do_pop}) != 5'd0);
    wire c_rxfull = ((rx_level + {4'd0, push_ok}) == FDEPTH);
    wire c_rise   = ~first & ~last & cur;
    wire c_fall   = ~first & last & ~cur;
    wire c_match  = (((sr_n ^ cfg_match) & cfg_mask) == 8'd0);
    wire c_bit    = cfg_msb ? sr_n[7] : sr_n[0];

    wire [15:0] conds = {
        1'b0,                         // 15 reserved
        c_ones,                       // 14
        c_crcok,                      // 13
        hflag,                        // 12
        c_bit,                        // 11
        c_match,                      // 10
        c_rise | c_fall | c_timer0,   // 9
        c_rise | c_fall,              // 8
        c_fall,                       // 7
        c_rise,                       // 6
        cur,                          // 5
        c_rxfull,                     // 4
        c_txrdy,                      // 3
        c_cnt0,                       // 2
        c_timer0,                     // 1
        1'b1                          // 0
    };
    // ---- fast conditions for the branch / fetch path ----
    // Same values as `conds` (proved equal under FORMAL below), but computed
    // straight from registered state: no adder before a compare, and the input
    // bit (`cur`) selects between precomputed results at the very end.
    wire ld_zero   = (f_tmr == 2'd1) ? (cfg_ta == 16'd0) :
                     (f_tmr == 2'd2) ? (cfg_tb == 16'd0) : (f_imm == 9'd0);
    wire q_timer0  = (act && f_tmr != 2'd0) ? ld_zero : (timer[15:1] == 15'd0);
    reg  q_cnt0;
    always @(*) begin
        q_cnt0 = (cnt == 8'd0);
        if (act) case (f_cnt)
            2'd1: q_cnt0 = (cnt == 8'd1);
            2'd2: q_cnt0 = (f_imm[7:0] == 8'd0);
            2'd3: q_cnt0 = (cnt == 8'hFF);
            default: ;
        endcase
    end
    wire q_txrdy   = do_pop ? (tx_level[4:1] != 4'd0) : tx_avail;
    wire q_rxfull  = push_ok ? (rx_level == FDEPTH - 5'd1) : (rx_level == FDEPTH);
    // shift register after the action, for either input bit
    wire [7:0] srn0 = (act & f_sh) ? (cfg_msb ? {sr0[6:0], 1'b0} : {1'b0, sr0[7:1]}) : sr0;
    wire [7:0] srn1 = (act & f_sh) ? (cfg_msb ? {sr0[6:0], 1'b1} : {1'b1, sr0[7:1]}) : sr0;
    wire q_match0  = (((srn0 ^ cfg_match) & cfg_mask) == 8'd0);
    wire q_match1  = (((srn1 ^ cfg_match) & cfg_mask) == 8'd0);
    wire q_bit     = cfg_msb ? srn0[7] : srn0[0];          // the in-bit never lands at the out end
    wire q_cnt0_0  = sp_cntsr ? (srn0 == 8'd0) : q_cnt0;
    wire q_cnt0_1  = sp_cntsr ? (srn1 == 8'd0) : q_cnt0;
    // CRC and run counter after the action, for either CRC/run bit
    wire q_crcok0  = ((upd_en ? crcu0 : crc_pre) == cfg_crc_res);
    wire q_crcok1  = ((upd_en ? crcu1 : crc_pre) == cfg_crc_res);
    wire [3:0] on0 = !run_sh ? ones_pre : any_pol ? (((ones_pre == 4'd0) | rb_pre) ? 4'd1 : ones_inc) : 4'd0;
    wire [3:0] on1 = !run_sh ? ones_pre : any_pol ? (((ones_pre == 4'd0) | ~rb_pre) ? 4'd1 : ones_inc) : ones_inc;
    wire q_ones0   = (runlen != 3'd0) && (on0 == {1'b0, runlen});
    wire q_ones1   = (runlen != 3'd0) && (on1 == {1'b0, runlen});
    wire q_rise    = ~first & ~last;                        // ... and cur
    wire q_fall    = ~first & last;                         // ... and ~cur
    // the conditions with cur = 0 and cur = 1; the CRC/run bit is cur or outbit
    wire cb0 = cfg_ctrl[2] ? 1'b0 : outbit;
    wire cb1 = cfg_ctrl[2] ? 1'b1 : outbit;
    wire [15:0] qc0 = {1'b0, cb0 ? q_ones1 : q_ones0, cb0 ? q_crcok1 : q_crcok0, hflag, q_bit,
                       q_match0, q_fall | q_timer0, q_fall, q_fall, 1'b0, 1'b0,
                       q_rxfull, q_txrdy, q_cnt0_0, q_timer0, 1'b1};
    wire [15:0] qc1 = {1'b0, cb1 ? q_ones1 : q_ones0, cb1 ? q_crcok1 : q_crcok0, hflag, q_bit,
                       q_match1, q_rise | q_timer0, q_rise, 1'b0, q_rise, 1'b1,
                       q_rxfull, q_txrdy, q_cnt0_1, q_timer0, 1'b1};
    wire w_ok0 = qc0[f_wsel] ^ f_winv, w_ok1 = qc1[f_wsel] ^ f_winv;
    wire br0   = qc0[f_bsel] ^ f_binv, br1   = qc1[f_bsel] ^ f_binv;
    wire w_ok  = cur ? w_ok1 : w_ok0;
    wire br    = cur ? br1 : br0;
`ifdef FORMAL
    // the fast network is exactly the specification's condition vector
    always @(*) begin
        assert(w_ok == (conds[f_wsel] ^ f_winv));
        assert(br   == (conds[f_bsel] ^ f_binv));
        assert(dz   == (dcnt == 8'd0));
        assert(crcu1 == crc_step(crc_pre, 1'b1, cfg_poly, cfg_ctrl[3], crcw, crc_mask));
    end
`endif
    wire [8:0] nxt = br ? f_t1 : f_t0;
    wire leave  = tick & w_ok;
    wire refetch = leave;   // every exit fetches (no next-state compare on this path)

    wire init_fetch = slot_me & run & ~valid & ~pending;
    assign fetch_req  = init_fetch | refetch;
    assign fetch_addr = leave ? nxt : pc;

    // =================================================================
    // Bit engine
    // =================================================================
    wire [1:0] e_code   = be_ctrl[3:2];
    wire       e_stuffc = be_ctrl[4] & (runlen != 3'd0);
    wire       e_diff   = be_ctrl[5];
    wire       e_se0m   = be_ctrl[6];
    wire       e_hunt   = be_ctrl[7];
    wire [1:0] e_clkm   = cfg_bectrl2[1:0];
    wire       e_clkout = cfg_bectrl2[2];
    wire       e_idle   = cfg_bectrl2[3];
    wire       e_crcinv = cfg_bectrl2[4];
    wire       crc_en   = cfg_ctrl[1];
    wire       crc_left = cfg_ctrl[3];

    wire inb  = in_vec[cfg_isel];
    wire inb2 = in_vec[cfg_isel + 5'd1];
    wire cin  = in_vec[cfg_csel];
    wire cedge = (e_clkm == 2'd1) ? (cin & ~e_clast) : (~cin & e_clast);
    wire stuff_due = e_stuffc & (ones == {1'b0, runlen});
    wire stuff_bit = any_pol ? ~run_bit : 1'b0;
    wire [3:0] ones_rst = {3'd0, any_pol};

    // run counter after one engine bit `eb`
    function [4:0] run_upd;      // {run_bit, ones}
        input [3:0] o;
        input       rbit;
        input       eb;
        input [2:0] rl;
        input       ap;
        reg [3:0] inc;
        begin
            inc = (o == 4'd15) ? 4'd15 : o + 4'd1;
            if (rl == 3'd0)      run_upd = {rbit, o};
            else if (ap)         run_upd = ((o == 4'd0) | (eb != rbit)) ? {eb, 4'd1} : {rbit, inc};
            else                 run_upd = {rbit, eb ? inc : 4'd0};
        end
    endfunction

    // ---- TX ----
    wire tx_strobe = (e_clkm != 2'd0) ? ((e_hv & ~e_active) | (e_active & cedge)) :
                     (~e_active ? e_hv : (e_ph == 16'd0));
    // derived from the bit period one clock late (registered: no adders on the bit path)
    reg  [15:0] mid, ign;
    wire _unused_l = &{cfg_bectrl2[7:5], conds, 1'b0};
    wire tx_load   = (e_sc == 4'd0) & e_hv;
    wire tx_data   = (e_sc != 4'd0) | e_hv;
    // CRC byte for a CRC token: the low byte (reflected CRCs) or the top byte of
    // the 8/16/24/32-bit register (MSB-first CRCs)
    wire [7:0]  crc_top = crc[8*crcw[4:3] +: 8];
    wire [7:0]  crc_tok = (crc_left ? crc_top : crc[7:0]) ^ {8{e_crcinv}};
    wire [31:0] crc_tsh = crc_left ? ((crc << 8) & crc_mask) : (crc >> 8);
    wire [7:0]  tS      = tx_load ? ((e_htag == 2'd3) ? crc_tok : e_H) : e_S;
    wire [1:0]  tstag   = tx_load ? e_htag : e_stag;
    wire        tbit    = cfg_msb ? tS[7] : tS[0];
    wire [7:0]  tS_n    = cfg_msb ? {tS[6:0], 1'b0} : {1'b0, tS[7:1]};
    wire [31:0] tcrc_pre = (tx_load && e_htag == 2'd2) ? cfg_crc_init :
                           (tx_load && e_htag == 2'd3) ? crc_tsh : crc;
    wire        tcrc_upd = (tstag == 2'd0) & crc_en & ~crc_hold;
    wire [4:0]  trun    = run_upd(ones, run_bit, tbit, runlen, any_pol);
    wire        tsym    = stuff_due ? stuff_bit : tbit;     // the symbol on the line
    wire        tline   = (e_code == 2'd0) ? tsym :
                          (e_code == 2'd1) ? (tsym ? e_line : ~e_line) : ~tsym;

    // ---- RX ----
    wire        redge   = inb ^ e_rlast;
    wire [16:0] per1    = {1'b0, cfg_per} + 17'd1;
    wire [18:0] ign3    = {1'b0, per1, 1'b0} + {2'b0, per1};
    wire [15:0] ign_n   = (ign3[18:2] == 17'd0) ? 16'd0 : ign3[17:2] - 16'd1;
    wire _unused_i = &{ign3[1:0], 1'b0};
    always @(posedge clk or negedge rst_n)
        if (!rst_n) begin mid <= 16'd0; ign <= 16'd0; end
        else begin mid <= (cfg_per >> 1) + {15'd0, cfg_per[0]}; ign <= ign_n; end
    wire        rx_se0  = e_se0m & e_active & ~inb & ~inb2;
    wire [11:0] qc_n    = redge ? 12'd0 : (e_qc == 12'hFFF) ? e_qc : e_qc + 12'd1;
    wire        rx_idle = e_active & (cfg_idle != 8'd0) & (qc_n[11:4] >= cfg_idle);
    reg         rbv_v, rbv;            // a decoded bit this clock
    always @(*) begin
        rbv_v = 1'b0; rbv = 1'b0;
        if (e_clkm != 2'd0) begin
            rbv_v = cedge; rbv = inb;
        end else if (~e_eop & ~rx_se0 & ~rx_idle) begin
            if (e_code != 2'd2) begin
                if (e_active & ~redge & (e_ph == 16'd0)) begin
                    rbv_v = 1'b1;
                    rbv = (e_code == 2'd0) ? inb : (inb == e_prevlvl);
                end
            end else begin
                if (redge & (~e_active | (e_ph == 16'd0))) begin
                    rbv_v = 1'b1; rbv = inb;
                end
            end
        end
    end
    wire        r_stuff  = e_stuffc & (ones == {1'b0, runlen});
    wire [4:0]  rrun     = run_upd(ones, run_bit, rbv, runlen, any_pol);
    wire        r_open   = e_crc_on | ~(e_hunt | (cfg_crcskip != 4'd0));
    wire [7:0]  rW_n     = cfg_msb ? {e_W[6:0], rbv} : {rbv, e_W[7:1]};
    wire [7:0]  rD_n     = cfg_msb ? {e_D[6:0], rbv} : {rbv, e_D[7:1]};
    wire        r_hunting = e_hunt & ~e_synced;
    wire        r_match  = (((rW_n ^ cfg_sync) & cfg_smask) == 8'd0);
    wire [3:0]  r_bc_inc = (e_bytecnt == 4'd15) ? 4'd15 : e_bytecnt + 4'd1;

    // one CRC stepper serves the transmitter and the receiver (never both at once)
    wire [31:0] ecrc_u  = crc_step(be_rx ? crc : tcrc_pre, be_rx ? rbv : tbit, cfg_poly, crc_left,
                                   crcw, crc_mask);
    wire [31:0] tcrc_n  = tcrc_upd ? ecrc_u : tcrc_pre;

    // engine results for the CRC and run counter (used only while the engine is on)
    reg [31:0] crc_e;
    reg [3:0]  ones_e;
    reg        rb_e;
    always @(*) begin
        crc_e = crc; ones_e = ones; rb_e = run_bit;
        if (~be_rx) begin
            if (tx_strobe && e_eopph == 2'd0) begin
                if (stuff_due) begin
                    ones_e = ones_rst; rb_e = stuff_bit;
                end else if (tx_data) begin
                    crc_e = tcrc_n; ones_e = trun[3:0]; rb_e = trun[4];
                end
            end
        end else if (rbv_v) begin
            if (r_stuff) begin
                ones_e = ones_rst; rb_e = rbv;
            end else begin
                ones_e = rrun[3:0]; rb_e = rrun[4];
                if (r_open & crc_en & ~crc_hold) crc_e = ecrc_u;
                if (r_hunting) begin
                    if (r_match && cfg_crcskip == 4'd0) crc_e = cfg_crc_init;
                end else if (e_dc == 4'd7 && ~e_crc_on && cfg_crcskip != 4'd0 && r_bc_inc == cfg_crcskip)
                    crc_e = cfg_crc_init;
            end
        end
    end

    assign brdy = be_en & (be_rx ? e_dhv : ~e_hv);
    assign bend = be_en & (be_rx ? e_eop : (~e_active & ~e_hv));
    assign bstat_o = {e_serr, e_ovr, e_synced, bend, brdy};
    wire e_se0 = (e_eopph == 2'd1) | (e_eopph == 2'd2);
    wire e_ck  = e_active & (e_clkm == 2'd0) & (e_ph <= {1'b0, cfg_per[15:1]});
    wire e_tx  = be_en & ~be_rx;
    assign slot_eff = {slot_val[3:2],
                       (e_tx & e_diff) ? (~e_se0 & ~e_line) : (e_tx & e_clkout) ? e_ck : slot_val[1],
                       e_tx ? (~e_se0 & e_line) : slot_val[0]};

    wire ser_drop = tick & sp_ser & ~ser_ok;
    wire e_ovr_set  = be_en & be_rx & rbv_v & ~r_stuff & ~r_hunting & (e_dc == 4'd7) & e_dhv & ~(tick & (sp_des | sp_despush | sp_destape));
    wire e_serr_set = be_en & be_rx & rbv_v & r_stuff & (rbv != stuff_bit);

    reg  [7:0] bectrl_n;
    always @(*) begin
        bectrl_n = be_ctrl;
        case (sp[2:0])
            3'd0: bectrl_n[0] = 1'b1;
            3'd1: bectrl_n[0] = 1'b0;
            3'd2: bectrl_n[4] = 1'b1;
            3'd3: bectrl_n[4] = 1'b0;
            3'd4: bectrl_n[1] = 1'b1;
            default: bectrl_n[1] = 1'b0;
        endcase
    end

    // ---- state ----
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            pc <= 9'd0; valid <= 1'b0; pending <= 1'b0; first <= 1'b0; last <= 1'b0;
            timer <= 16'd0; cnt <= 8'd0; sr <= 8'd0; dcnt <= 8'd0; dz <= 1'b1;
            slot_val <= 4'hF; flag <= 1'b0; sw <= 16'd0; crc <= 32'd0; ones <= 4'd0;
            crc_hold <= 1'b0; run_bit <= 1'b0; ptr <= 11'd0; tdat <= 8'd0; tload <= 1'b0;
            be_ctrl <= 8'd0; e_ovr <= 1'b0; e_serr <= 1'b0; e_rlast <= 1'b0; e_clast <= 1'b0;
        end else begin
            e_rlast <= inb;
            e_clast <= cin;
            if (start) begin
                pc <= cfg_start; valid <= 1'b0; pending <= 1'b0; first <= 1'b0; last <= 1'b0;
                timer <= 16'd0; cnt <= 8'd0; sr <= 8'd0; dcnt <= 8'd0; dz <= 1'b1;
                slot_val <= cfg_outinit; flag <= 1'b0; sw <= 16'd0; ones <= 4'd0;
                crc_hold <= 1'b0; run_bit <= 1'b0; tload <= 1'b0;
                if (be_en) crc <= crc_e;
            end else begin
                if (host_oinit_we & ~run) slot_val <= host_wdata[3:0];
                if (rd_me & pending) begin
                    valid <= 1'b1; pending <= 1'b0; first <= 1'b1;
                end
                if (t_rd_me) begin
                    tdat <= t_rdata; tload <= 1'b1;
                end
                if (init_fetch) pending <= 1'b1;
                if (eligible) begin
                    dcnt <= dz ? cfg_div : dcnt - 8'd1;
                    dz   <= dz ? (cfg_div == 8'd0) : (dcnt == 8'd1);
                end
                if (tick) begin
                    sr <= sr_n; cnt <= cnt_n; timer <= timer_n;
                    slot_val <= slot_n; flag <= flag_n; last <= cur; sw <= sw_n;
                    crc <= crc_n; ones <= ones_n; crc_hold <= hold_n; run_bit <= rb_n;
                    tload <= 1'b0;
                    if (sp_trd | sp_twr | sp_destape) ptr <= ptr + 11'd1;
                    else if (sp_ptrsr) ptr <= {cfg_pbase, sr_n};
                    else if (sp_ptrclr) ptr <= {cfg_pbase, 8'd0};
                    if (w_ok) begin
                        if (refetch) begin
                            first <= 1'b0; valid <= 1'b0; pending <= 1'b1; pc <= nxt;
                        end else
                            first <= 1'b1;
                    end else
                        first <= 1'b0;
                end
                if (be_en) begin
                    crc <= crc_e; ones <= ones_e; run_bit <= rb_e;
                end
            end
            if (host_crc_we[0]) crc[7:0]   <= host_wdata;
            if (host_crc_we[1]) crc[15:8]  <= host_wdata;
            if (host_crc_we[2] & FULL) crc[23:16] <= host_wdata;
            if (host_crc_we[3] & FULL) crc[31:24] <= host_wdata;
            if (host_ptr_we_lo) ptr[7:0]  <= host_wdata;
            if (host_ptr_we_hi) ptr[10:8] <= host_wdata[2:0];
            if (FULL) begin
                // engine control: a lane op wins over a host write in the same clock
                if (tick & sp_bectl) be_ctrl <= bectrl_n;
                else if (host_bectrl_we) be_ctrl <= host_wdata;
                // sticky engine status
                if (ser_drop | e_ovr_set) e_ovr <= 1'b1;
                else if (host_bstat_we & host_wdata[3]) e_ovr <= 1'b0;
                if (e_serr_set) e_serr <= 1'b1;
                else if (host_bstat_we & host_wdata[4]) e_serr <= 1'b0;
            end
        end
    end

    // ---- bit engine dynamic state ----
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            e_active <= 1'b0; e_ph <= 16'd0; e_S <= 8'd0; e_sc <= 4'd0; e_stag <= 2'd0;
            e_H <= 8'd0; e_hv <= 1'b0; e_htag <= 2'd0; e_line <= 1'b0; e_mbit <= 1'b0;
            e_eopph <= 2'd0; e_D <= 8'd0; e_dc <= 4'd0; e_DH <= 8'd0; e_dhv <= 1'b0;
            e_W <= 8'd0; e_synced <= 1'b0; e_prevlvl <= 1'b0; e_qc <= 12'd0;
            e_crc_on <= 1'b0; e_bytecnt <= 4'd0; e_eop <= 1'b0;
        end else if (!be_en || start) begin
            e_active <= 1'b0; e_ph <= 16'd0; e_S <= 8'd0; e_sc <= 4'd0; e_stag <= 2'd0;
            e_H <= 8'd0; e_hv <= 1'b0; e_htag <= 2'd0; e_line <= e_idle; e_mbit <= 1'b0;
            e_eopph <= 2'd0; e_D <= 8'd0; e_dc <= 4'd0; e_DH <= 8'd0; e_dhv <= 1'b0;
            e_W <= 8'd0; e_synced <= 1'b0; e_prevlvl <= 1'b0; e_qc <= 12'd0;
            e_crc_on <= 1'b0; e_bytecnt <= 4'd0; e_eop <= 1'b0;
        end else if (!be_rx) begin
            // -------- transmitter --------
            if (e_clkm == 2'd0) begin
                if (!e_active) e_ph <= 16'd0;
                else if (!tx_strobe) begin
                    e_ph <= e_ph - 16'd1;
                    if (e_code == 2'd2 && e_ph == mid) e_line <= e_mbit;
                end
            end
            if (tx_strobe) begin
                e_ph <= (e_clkm == 2'd0) ? cfg_per : 16'd0;
                if (e_eopph == 2'd1) e_eopph <= 2'd2;
                else if (e_eopph == 2'd2) begin
                    e_eopph <= 2'd3; e_line <= e_idle;
                end else if (e_eopph == 2'd3) begin
                    e_eopph <= 2'd0; e_active <= 1'b0; e_line <= e_idle;
                end else if (stuff_due | tx_data) begin
                    e_active <= 1'b1;
                    e_line <= tline;
                    e_mbit <= tsym;
                    if (!stuff_due) begin
                        e_S <= tS_n; e_sc <= (tx_load ? 4'd8 : e_sc) - 4'd1; e_stag <= tstag;
                        if (tx_load) e_hv <= 1'b0;
                    end
                end else if (e_active && e_se0m && e_clkm == 2'd0) begin
                    e_eopph <= 2'd1;
                end else begin
                    e_active <= 1'b0; e_line <= e_idle;
                end
            end
            if (tick & ser_ok) begin
                e_hv <= 1'b1; e_H <= sp_serpop ? tx_head : sr_n; e_htag <= ser_tag;
            end
        end else begin
            // -------- receiver --------
            if (tick & (sp_des | sp_despush | sp_destape)) e_dhv <= 1'b0;
            if (e_clkm != 2'd0) begin
                if (cedge) e_active <= 1'b1;
            end else if (!e_eop) begin
                if (rx_se0 | rx_idle) begin
                    e_eop <= 1'b1; e_active <= 1'b0;
                end
                if (e_active & ~rx_se0) e_qc <= qc_n;
                if (!rx_se0 && !rx_idle) begin
                    if (e_code != 2'd2) begin
                        if (!e_active) begin
                            if (redge) begin
                                e_active <= 1'b1; e_ph <= {1'b0, cfg_per[15:1]};
                                e_prevlvl <= e_rlast; e_qc <= 12'd0;
                            end
                        end else if (redge) e_ph <= {1'b0, cfg_per[15:1]};
                        else if (e_ph == 16'd0) begin
                            e_ph <= cfg_per; e_prevlvl <= inb;
                        end else e_ph <= e_ph - 16'd1;
                    end else begin
                        if (!e_active) begin
                            if (redge) begin
                                e_active <= 1'b1; e_ph <= ign; e_qc <= 12'd0;
                            end
                        end else if (redge && e_ph == 16'd0) e_ph <= ign;
                        else if (e_ph != 16'd0) e_ph <= e_ph - 16'd1;
                    end
                end
            end
            if (rbv_v & ~r_stuff) begin
                if (r_hunting) begin
                    e_W <= rW_n;
                    if (r_match) begin
                        e_synced <= 1'b1; e_dc <= 4'd0; e_bytecnt <= 4'd0;
                        if (cfg_crcskip == 4'd0) e_crc_on <= 1'b1;
                    end
                end else begin
                    e_D <= rD_n;
                    if (e_dc == 4'd7) begin
                        e_DH <= rD_n; e_dhv <= 1'b1; e_dc <= 4'd0; e_bytecnt <= r_bc_inc;
                        if (~e_crc_on && cfg_crcskip != 4'd0 && r_bc_inc == cfg_crcskip) e_crc_on <= 1'b1;
                    end else e_dc <= e_dc + 4'd1;
                end
            end
        end
    end

    // record register has no reset (always loaded before use)
    always @(posedge clk)
        if (rd_me & pending) rec <= rd_data;

`ifdef FORMAL
    // Determinism of the barrel: a lane never owns its slot while it is still
    // waiting for record data, so it never has to stall.
    always @(*) if (rst_n) assert(!(slot_me && pending));
`endif
endmodule
