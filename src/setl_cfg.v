/*
 * A host-written configuration register: W bits, reset value RST, written
 * with `d` in the clock after `we` (exactly like a flip-flop with an enable).
 *
 * In the chip (SETL_CFG_LATCH) the register is one integrated clock gate and
 * W latches instead of W flip-flops and W hold multiplexers: the gate opens
 * the latches for the high phase of the clock that follows `we`, so the
 * value changes in the same clock as a flip-flop's would.  This is safe
 * because the host's write data and address are registers that hold their
 * value for many clocks after the write strobe (setl_host.v), so `d` is
 * stable for the whole time the latches are open.  It halves the area of the
 * ~1,600 configuration bits, which is what lets eight lanes route in the tile.
 * Bits that reset to 1 are stored inverted (the latch resets to 0).
 *
 * Simulation and formal use the flip-flop form, which behaves identically
 * clock for clock; the gate-level simulation checks the latch form.
 * SPDX-License-Identifier: MIT
 */
`default_nettype none

module setl_cfg #(
    parameter integer W = 8,
    parameter [W-1:0] RST = {W{1'b0}}
) (
    input  wire         clk,
    input  wire         rst_n,
    input  wire         we,
    input  wire [W-1:0] d,
    output wire [W-1:0] q
);
`ifdef SETL_CFG_LATCH
    wire gclk;
    sg13cmos5l_lgcp_1 icg (.CLK(clk), .GATE(we), .GCLK(gclk));
    genvar b;
    generate
        for (b = 0; b < W; b = b + 1) begin : g_bit
            if (RST[b]) begin : g_one
                wire qn;
                sg13cmos5l_dlhrq_1 l (.D(~d[b]), .GATE(gclk), .RESET_B(rst_n), .Q(qn));
                assign q[b] = ~qn;
            end else begin : g_zero
                sg13cmos5l_dlhrq_1 l (.D(d[b]), .GATE(gclk), .RESET_B(rst_n), .Q(q[b]));
            end
        end
    endgenerate
`else
    reg [W-1:0] r;
    always @(posedge clk or negedge rst_n)
        if (!rst_n) r <= RST;
        else if (we) r <= d;
    assign q = r;
`endif
endmodule
