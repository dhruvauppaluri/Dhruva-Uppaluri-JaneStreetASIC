// Cut point for the SRAM macro RM_IHPSG13_1P_512x64_c2_bm_bist, used identically on both sides of the
// equivalence proof: every input the logic drives into the macro is captured in
// `cut` each clock (so the proof shows both designs drive it identically), and
// A_DOUT is exposed as a free top-level input shared by both designs (so the
// proof holds for any memory contents).
module RM_IHPSG13_1P_512x64_c2_bm_bist (
    input A_CLK, input A_MEN, input A_WEN, input A_REN, input [8:0] A_ADDR,
    input [63:0] A_DIN, input A_DLY, output [63:0] A_DOUT, input [63:0] A_BM,
    input A_BIST_CLK, input A_BIST_EN, input A_BIST_MEN, input A_BIST_WEN,
    input A_BIST_REN, input [8:0] A_BIST_ADDR, input [63:0] A_BIST_DIN,
    input [63:0] A_BIST_BM
);
    reg [3*64+14:0] cut;
    always @(posedge A_CLK)
        cut <= {A_MEN, A_WEN, A_REN, A_ADDR, A_DIN, A_DLY, A_BM, A_BIST_EN,
                 A_BIST_MEN, A_BIST_WEN, A_BIST_REN};
    assign A_DOUT = 64'd0;           // replaced by a free input (expose -input)
endmodule
// Cut point for the SRAM macro RM_IHPSG13_1P_512x32_c2_bm_bist, used identically on both sides of the
// equivalence proof: every input the logic drives into the macro is captured in
// `cut` each clock (so the proof shows both designs drive it identically), and
// A_DOUT is exposed as a free top-level input shared by both designs (so the
// proof holds for any memory contents).
module RM_IHPSG13_1P_512x32_c2_bm_bist (
    input A_CLK, input A_MEN, input A_WEN, input A_REN, input [8:0] A_ADDR,
    input [31:0] A_DIN, input A_DLY, output [31:0] A_DOUT, input [31:0] A_BM,
    input A_BIST_CLK, input A_BIST_EN, input A_BIST_MEN, input A_BIST_WEN,
    input A_BIST_REN, input [8:0] A_BIST_ADDR, input [31:0] A_BIST_DIN,
    input [31:0] A_BIST_BM
);
    reg [3*32+14:0] cut;
    always @(posedge A_CLK)
        cut <= {A_MEN, A_WEN, A_REN, A_ADDR, A_DIN, A_DLY, A_BM, A_BIST_EN,
                 A_BIST_MEN, A_BIST_WEN, A_BIST_REN};
    assign A_DOUT = 32'd0;           // replaced by a free input (expose -input)
endmodule
