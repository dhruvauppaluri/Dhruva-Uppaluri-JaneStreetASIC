/*
 * SETL 2 -- Sparse Event-Transition Lanes
 * A post-fabrication reprogrammable protocol emulator for Tiny Tapeout / IHP SG13CMOS5L.
 *
 * Two SETL cores (core A: lanes 0-3, core B: lanes 4-7), each with its own
 * record memory and tape, share the host port and the pins.  Every lane has a
 * bit engine (a programmable SERDES at the clock rate) and a link (its TX FIFO
 * can be fed by any lane's RX FIFO, so lanes can bridge protocols on chip).
 *
 * Pins
 *   ui[7] host SCK, ui[6] host MOSI, ui[5] host CS_n, uo[7] host MISO
 *   all other pins belong to the lanes (outputs through OMAP registers,
 *   inputs through the per-state ISEL field and the bit engines' ISEL/CSEL)
 *
 * SPDX-License-Identifier: MIT
 */
`default_nettype none

module tt_um_dhruvauppaluri_setl (
    input  wire [7:0] ui_in,
    output wire [7:0] uo_out,
    input  wire [7:0] uio_in,
    output wire [7:0] uio_out,
    output wire [7:0] uio_oe,
    input  wire       ena,
    input  wire       clk,
    input  wire       rst_n
);
    // ------------------------------------------------------------ sync
    reg [15:0] s1, s2;
    always @(posedge clk or negedge rst_n)
        if (!rst_n) begin s1 <= 16'd0; s2 <= 16'd0; end
        else begin s1 <= {uio_in, ui_in}; s2 <= s1; end

    // ------------------------------------------------------- host
    wire       reg_we, reg_commit, reg_rside;
    wire [1:0] reg_wpage, reg_rpage, reg_cpage;
    wire [7:0] reg_waddr, reg_wdata, reg_raddr, reg_caddr;
    reg  [7:0] reg_rdata;
    wire       hmem_req, hmem_we;
    wire [1:0] hmem_page;
    wire [11:0] hmem_baddr;
    wire [7:0] hmem_wbyte;
    wire       hmem_gnt;
    wire       hmem_rvalid;
    wire       miso;
    wire       hmem_lost, hrd_late;
    wire [63:0] hmem_rdata;

    setl_host host (
        .clk(clk), .rst_n(rst_n),
        .sck(s2[7]), .mosi(s2[6]), .csn(s2[5]), .miso(miso),
        .reg_we(reg_we), .reg_waddr(reg_waddr), .reg_wpage(reg_wpage), .reg_rpage(reg_rpage),
        .reg_cpage(reg_cpage), .reg_wdata(reg_wdata),
        .reg_raddr(reg_raddr), .reg_rdata(reg_rdata), .reg_rside(reg_rside),
        .reg_commit(reg_commit), .reg_caddr(reg_caddr),
        .mem_req(hmem_req), .mem_we(hmem_we), .mem_baddr(hmem_baddr), .mem_page(hmem_page),
        .mem_wbyte(hmem_wbyte),
        .mem_gnt(hmem_gnt), .mem_rvalid(hmem_rvalid), .mem_rdata(hmem_rdata),
        .mem_lost(hmem_lost), .rd_late(hrd_late)
    );
    // sticky: [0] a memory write/read request was lost, [1] read data late
    reg [1:0] hosterr;
    always @(posedge clk or negedge rst_n)
        if (!rst_n) hosterr <= 2'd0;
        else if (reg_we && reg_wpage[1] == 1'b0 && reg_waddr == 8'h86)
            hosterr <= (hosterr & ~reg_wdata[1:0]) | {hrd_late, hmem_lost};
        else
            hosterr <= hosterr | {hrd_late, hmem_lost};

    // global extended registers (page 2, 0xC0-)
    wire xg_we = reg_we && reg_wpage == 2'd2 && reg_waddr[7:6] == 2'b11;
    wire x_run_we  = xg_we && reg_waddr == 8'hC0;
    wire x_mode_we = xg_we && reg_waddr == 8'hC4;

    // ------------------------------------------------------- cores
    reg  [6:0]  uo_q;            // registered pins: uo is also read back into the lanes
    reg  [7:0]  uio_q, oe_q;
    wire [7:0]  flag, ev, run;
    wire [1:0]  mode4;
    wire [31:0] slot_eff;
    wire [255:0] omap;
    wire [7:0]  host_push, host_pop, link_push, link_pop;
    wire [63:0] rx_head, link_data;
    wire [39:0] rx_level, tx_level;
    wire [31:0] link_cfg;
    wire [7:0]  rdata_core [0:1];
    wire [7:0]  rdata_x [0:1];
    wire [1:0]  rside, gnt, rvalid;
    wire [63:0] hrd [0:1];

    genvar c;
    generate
        for (c = 0; c < 2; c = c + 1) begin : g_core
            setl_core #(.CID(c)) core (
                .clk(clk), .rst_n(rst_n),
                .reg_we(reg_we), .reg_wpage(reg_wpage), .reg_waddr(reg_waddr), .reg_wdata(reg_wdata),
                .reg_rpage(reg_rpage), .reg_raddr(reg_raddr),
                .rdata_core(rdata_core[c]), .rdata_x(rdata_x[c]), .rside(rside[c]),
                .reg_commit(reg_commit), .reg_cpage(reg_cpage), .reg_caddr(reg_caddr),
                .x_run_we(x_run_we), .x_run_val(reg_wdata[4*c +: 4]),
                .x_mode_we(x_mode_we), .x_mode_val(reg_wdata[c]),
                .hmem_req(hmem_req), .hmem_we(hmem_we), .hmem_page(hmem_page),
                .hmem_baddr(hmem_baddr), .hmem_wbyte(hmem_wbyte),
                .hmem_gnt(gnt[c]), .hmem_rvalid(rvalid[c]), .hmem_rdata(hrd[c]),
                .hosterr_in({hmem_req, hosterr}),
                .s2(s2), .uo_q(uo_q), .partner_flag(flag[4*(1-c) +: 4]),
                .flag(flag[4*c +: 4]), .slot_eff(slot_eff[16*c +: 16]), .omap_flat(omap[128*c +: 128]),
                .link_push(link_push[4*c +: 4]), .link_data(link_data[32*c +: 32]),
                .link_pop(link_pop[4*c +: 4]),
                .host_push_v(host_push[4*c +: 4]), .host_pop_v(host_pop[4*c +: 4]),
                .rx_head_v(rx_head[32*c +: 32]), .rx_level_v(rx_level[20*c +: 20]),
                .tx_level_v(tx_level[20*c +: 20]), .link_cfg(link_cfg[16*c +: 16]),
                .ev_o(ev[4*c +: 4]), .run_o(run[4*c +: 4]), .mode4_o(mode4[c])
            );
        end
    endgenerate
    assign hmem_gnt = |gnt;
    assign hmem_rvalid = |rvalid;
    assign hmem_rdata = rvalid[1] ? hrd[1] : hrd[0];
    assign reg_rside = |rside;

    // ------------------------------------------------------- links
    // Lane g's TX FIFO takes a byte from its source lane's RX FIFO when there is
    // one and room for it, unless the host pushes g or pops the source in this
    // clock.  If several lanes name one source, the lowest-numbered one gets it.
    reg [7:0] lpush, lpop;
    reg [63:0] ldata;
    integer g, sl;
    always @(*) begin
        lpush = 8'd0; lpop = 8'd0; ldata = 64'd0;
        for (g = 0; g < 8; g = g + 1) begin
            sl = link_cfg[4*g +: 3];
            if (link_cfg[4*g + 3] && !lpop[sl] && rx_level[5*sl +: 5] != 5'd0 &&
                tx_level[5*g +: 5] != 5'd16 && !host_push[g] && !host_pop[sl]) begin
                lpush[g] = 1'b1;
                lpop[sl] = 1'b1;
                ldata[8*g +: 8] = rx_head[8*sl +: 8];
            end
        end
    end
    assign link_push = lpush;
    assign link_pop = lpop;
    assign link_data = ldata;

    // ------------------------------------------------------- registers
    always @(*) begin
        case (reg_rpage)
            2'd0: reg_rdata = rdata_core[0];
            2'd1: reg_rdata = rdata_core[1];
            2'd2: begin
                if (reg_raddr[7] == 1'b0)
                    reg_rdata = rdata_x[reg_raddr[6]];
                else if (reg_raddr[6] == 1'b0)
                    reg_rdata = rdata_x[reg_raddr[5]];
                else case (reg_raddr)
                    8'hC0: reg_rdata = run;
                    8'hC1: reg_rdata = 8'h52;
                    8'hC2: reg_rdata = ev;
                    8'hC3: reg_rdata = flag;
                    8'hC4: reg_rdata = {6'd0, mode4};
                    default: reg_rdata = 8'h00;
                endcase
            end
            default: reg_rdata = 8'h00;
        endcase
    end

    // ------------------------------------------------------- pins
    reg [6:0] uo_r;
    reg [7:0] uio_o, uio_e;
    integer s;
    always @(*) begin
        uo_r = 7'd0; uio_o = 8'd0; uio_e = 8'd0;
        for (s = 0; s < 32; s = s + 1) begin : pinmux
            reg [7:0] m;
            reg v, en;
            m = omap[8*s +: 8];
            v = slot_eff[s] ^ m[6];
            // tri-state enable: the lane's next slot, or slot 3 when OD is also set
            en = m[5] ? slot_eff[(s & ~3) + 3] : slot_eff[(s & ~3) + ((s + 1) & 3)];
            if (m[4:0] <= 5'd6)
                uo_r[m[2:0]] = uo_r[m[2:0]] | v;
            else if (m[4:3] == 2'b01) begin
                if (m[7]) begin
                    uio_o[m[2:0]] = uio_o[m[2:0]] | v;
                    uio_e[m[2:0]] = uio_e[m[2:0]] | en;
                end else if (m[5]) uio_e[m[2:0]] = uio_e[m[2:0]] | ~v;
                else begin
                    uio_o[m[2:0]] = uio_o[m[2:0]] | v;
                    uio_e[m[2:0]] = 1'b1;
                end
            end
        end
    end
    // every lane output leaves the chip through a flip-flop: glitch-free pins and
    // no pin-router logic in the pad timing paths
    always @(posedge clk or negedge rst_n)
        if (!rst_n) begin
            uo_q <= 7'd0; uio_q <= 8'd0; oe_q <= 8'd0;
        end else begin
            uo_q <= uo_r; uio_q <= uio_o; oe_q <= uio_e;
        end
    assign uo_out  = {miso, uo_q};
    assign uio_out = uio_q;
    assign uio_oe  = oe_q;

    wire _unused = &{ena, 1'b0};
endmodule
