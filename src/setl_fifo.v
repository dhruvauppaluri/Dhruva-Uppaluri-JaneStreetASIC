/*
 * DEPTH-entry byte FIFO (DEPTH = 16, 8 or 4). A push when full is dropped unless a pop happens in the
 * same cycle. A pop when empty does nothing.
 * SPDX-License-Identifier: MIT
 */
`default_nettype none

module setl_fifo #(
    parameter DEPTH = 16
) (
    input  wire       clk,
    input  wire       rst_n,
    input  wire       push,
    input  wire [7:0] wdata,
    input  wire       pop,
    output wire [7:0] head,
    output reg  [4:0] level
);
    localparam AW = (DEPTH == 16) ? 4 : (DEPTH == 8) ? 3 : 2;
    reg [7:0] mem [0:DEPTH-1];
    reg [AW-1:0] rp, wp;
    wire do_pop  = pop & (level != 5'd0);
    wire do_push = push & ((level != DEPTH) | do_pop);
    assign head = mem[rp];

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            rp <= {AW{1'b0}}; wp <= {AW{1'b0}}; level <= 5'd0;
        end else begin
            if (do_pop) rp <= rp + 1'b1;
            if (do_push) wp <= wp + 1'b1;
            level <= level + {4'd0, do_push} - {4'd0, do_pop};
        end
    end

    always @(posedge clk)
        if (do_push) mem[wp] <= wdata;
endmodule
