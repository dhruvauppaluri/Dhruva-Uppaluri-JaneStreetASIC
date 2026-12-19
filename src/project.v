/*
 * Splice -- a CPU-less protocol emulator (the SETL state-graph engine, second generation)
 * A post-fabrication reprogrammable protocol emulator for Tiny Tapeout / IHP SG13CMOS5L.
 *
 * Eight lanes run state graphs from one record memory on a deterministic
 * barrel and share a 2 KB tape.  Lanes 0-1 each have a bit engine (a
 * programmable SERDES at the clock rate); every lane has a link (its TX FIFO
 * can be fed by any lane's RX FIFO, so lanes bridge protocols on chip).
 *
 * Pins
 *   ui[7] host SCK, ui[6] host MOSI, ui[5] host CS_n, uo[7] host MISO
 *   all other pins belong to the lanes (outputs through OMAP registers,
 *   inputs through the per-state ISEL field and the bit engines' ISEL/CSEL)
 *
 * SPDX-License-Identifier: MIT
 */
`default_nettype none

module tt_um_dhruvauppaluri_splice (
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
    wire [7:0] reg_rdata;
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

    // ------------------------------------------------------- core
    reg  [6:0]  uo_q;            // registered pins: uo is also read back into the lanes
    reg  [7:0]  uio_q, oe_q;
    wire [31:0] slot_eff;
    wire [255:0] omap;

    setl_core core (
        .clk(clk), .rst_n(rst_n),
        .reg_we(reg_we), .reg_wpage(reg_wpage), .reg_waddr(reg_waddr), .reg_wdata(reg_wdata),
        .reg_rpage(reg_rpage), .reg_raddr(reg_raddr), .rdata(reg_rdata), .rside(reg_rside),
        .reg_commit(reg_commit), .reg_cpage(reg_cpage), .reg_caddr(reg_caddr),
        .hosterr_in({hmem_req, hosterr}),
        .hmem_req(hmem_req), .hmem_we(hmem_we), .hmem_page(hmem_page),
        .hmem_baddr(hmem_baddr), .hmem_wbyte(hmem_wbyte),
        .hmem_gnt(hmem_gnt), .hmem_rvalid(hmem_rvalid), .hmem_rdata(hmem_rdata),
        .s2(s2), .uo_q(uo_q), .slot_eff(slot_eff), .omap_flat(omap)
    );

    // ------------------------------------------------------- pins
    // For every pin, the OR of the slots mapped to it (a decoded select per slot
    // and pin, so each pin is a balanced OR tree rather than a mux chain).
    reg [6:0] uo_r;
    reg [7:0] uio_o, uio_e;
    integer s, p;
    reg [7:0] m;
    reg v, en;
    always @(*) begin
        uo_r = 7'd0; uio_o = 8'd0; uio_e = 8'd0;
        m = 8'd0; v = 1'b0; en = 1'b0;
        for (s = 0; s < 32; s = s + 1) begin
            m = omap[8*s +: 8];
            v = slot_eff[s] ^ m[6];
            // tri-state enable: the lane's next slot, or slot 3 when OD is also set
            en = m[5] ? slot_eff[(s & ~3) + 3] : slot_eff[(s & ~3) + ((s + 1) & 3)];
            for (p = 0; p < 7; p = p + 1)
                if ({27'd0, m[4:0]} == p) uo_r[p] = uo_r[p] | v;
            for (p = 0; p < 8; p = p + 1)
                if ({27'd0, m[4:0]} == 8 + p) begin
                    if (m[7]) begin
                        uio_o[p] = uio_o[p] | v;
                        uio_e[p] = uio_e[p] | en;
                    end else if (m[5]) uio_e[p] = uio_e[p] | ~v;
                    else begin
                        uio_o[p] = uio_o[p] | v;
                        uio_e[p] = 1'b1;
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
