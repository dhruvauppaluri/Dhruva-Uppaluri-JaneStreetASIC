// Models of the two IHP cells the liberty file describes with a statetable
// (yosys cannot read those).  The same models are used on both sides of the
// proof (RTL with SETL_CFG_LATCH, and the routed netlist).
//
// The clock gate is modelled exactly.  The latch is modelled as a flop that
// captures D on the rising edge of its enable: every latch in Splice sits
// behind one of these clock gates (src/setl_cfg.v), its D is the host write
// data, held stable while the enable is high, and src/setl.sdc declares the
// latch D pins false paths on that basis.  Under that assumption the latch
// and the flop hold the same value at every clock edge, and induction can
// reason about the flop (a transparent latch gives it nothing to step on).
module sg13cmos5l_lgcp_1 (input CLK, input GATE, output GCLK);
    reg en;
    always @* if (!CLK) en = GATE;          // latch, transparent while CLK is low
    assign GCLK = CLK & en;
endmodule

module sg13cmos5l_dlhrq_1 (input D, input GATE, input RESET_B, output reg Q);
    always @(posedge GATE or negedge RESET_B)
        if (!RESET_B) Q <= 1'b0; else Q <= D;
endmodule
