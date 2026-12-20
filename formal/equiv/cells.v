// Behavioural models of the two IHP cells the liberty file describes with a
// statetable (yosys cannot read those).  Used for both sides of the proof.
module sg13cmos5l_lgcp_1 (input CLK, input GATE, output GCLK);
    reg en;
    always @* if (!CLK) en = GATE;          // latch, transparent while CLK is low
    assign GCLK = CLK & en;
endmodule

module sg13cmos5l_dlhrq_1 (input D, input GATE, input RESET_B, output reg Q);
    always @* if (!RESET_B) Q = 1'b0; else if (GATE) Q = D;
endmodule
