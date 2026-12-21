# Routed netlist vs RTL: equivalence (partial)

`./run.sh` asks Yosys to prove that the routed gate-level netlist computes the
same thing as the RTL, register by register:

* both designs are flattened; the netlist's cells get their functions from the
  IHP liberty file. The two cells it describes with a state table get the same
  small models on both sides (`cells.v`). The clock gate is modelled exactly.
  The configuration latch is modelled as a flop that captures on the rising
  edge of its enable. That rests on one stated assumption: every latch sits
  behind a clock gate and its D (the host's write data) is stable while the
  gate is open, which is also why `src/setl.sdc` makes the latch D pins false
  paths;
* the two SRAM macros are cut identically on both sides (`sram_cut.v`): their
  read data becomes a free input shared by both designs, so the proof holds for
  any memory contents, and everything the logic drives into a macro is captured
  in a register, so the proof covers that too;
* `equiv_make` pairs the designs' state by name (every flip-flop in the routed
  netlist kept its RTL name on its output), then `clk2fflogic`,
  `equiv_simple -seq 4` and `equiv_induct -seq 4` prove the pairs.

**Result: 5,111 of 6,852 correspondence points proven (75%); 1,741 open**
(`unproven.txt`, about an hour on a laptop). With the latches modelled exactly,
the same script proved 3,607; the flop model lets the induction step through
the 1,300-odd configuration registers.

* Every configuration register's *output* is proven equal. 1,304 of the open
  points are the latches' *D inputs*: the write-data value presented to a
  closed latch, which the outputs do not depend on.
* 398 open points are lane control and bit-engine state (`run`, `act`,
  `pending`, the `e_*` engine flags and the like, eight or two of each), and
  39 are host-shell and top-level flops and the output pins they drive. These
  depend on the barrel's slot counter and the host's handshake state in ways
  that four-step induction does not separate; they need invariants (or a
  deeper `-seq`) that the script does not supply.

This is not a proof that the netlist equals the RTL, and the project does not
claim one. Three quarters of the state is proven by induction; the evidence for
the rest is the gate-level simulation of the same routed netlist (the 31
directed tests and the 67 protocol tests, all in CI) and the lockstep model.
