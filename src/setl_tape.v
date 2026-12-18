/*
 * Tape: the core's 2 KB data memory, 512 x 32 with a bit mask, one access per
 * cycle, registered read data -- the same IHP 1P SRAM macro as the records.
 *
 * `define SETL_IHP_SRAM -> one RM_IHPSG13_1P_512x32_c2_bm_bist macro
 * otherwise            -> 512-word behavioural array (simulation, FPGA)
 * SPDX-License-Identifier: MIT
 */
`default_nettype none

module setl_tape (
    input  wire        clk,
    input  wire        en,
    input  wire        we,
    input  wire [8:0]  addr,
    input  wire [31:0] wdata,
    input  wire [31:0] bmask,
    output wire [31:0] rdata
);
`ifdef SETL_FORMAL_ANY_MEM
    (* anyseq *) wire [31:0] any_data;
    assign rdata = any_data;
    wire _unused_fm = &{clk, en, we, addr, wdata, bmask, 1'b0};
`elsif SETL_IHP_SRAM
    RM_IHPSG13_1P_512x32_c2_bm_bist sram (
        .A_CLK(clk),
        .A_MEN(en),
        .A_WEN(we),
        .A_REN(~we),
        .A_ADDR(addr),
        .A_DIN(wdata),
        .A_DLY(1'b1),
        .A_DOUT(rdata),
        .A_BM(bmask),
        .A_BIST_CLK(1'b0),
        .A_BIST_EN(1'b0),
        .A_BIST_MEN(1'b0),
        .A_BIST_WEN(1'b0),
        .A_BIST_REN(1'b0),
        .A_BIST_ADDR(9'd0),
        .A_BIST_DIN(32'd0),
        .A_BIST_BM(32'd0)
    );
`else
    reg [31:0] ram [0:511];
    reg [31:0] q;
    assign rdata = q;
    integer i;
    initial for (i = 0; i < 512; i = i + 1) ram[i] = 32'd0;
    always @(posedge clk) begin
        if (en) begin
            if (we)
                ram[addr] <= (ram[addr] & ~bmask) | (wdata & bmask);
            else
                q <= ram[addr];
        end
    end
`endif
endmodule
