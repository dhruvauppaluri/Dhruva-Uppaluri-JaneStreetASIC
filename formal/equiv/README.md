# Routed netlist vs RTL: equivalence (partial)

`./run.sh` asks Yosys to prove that the routed gate-level netlist computes the
same thing as the RTL, register by register:

* both designs are flattened; the netlist's cells get their functions from the
  IHP liberty file, and the two cells it describes with a state table (the
  clock gate and the latch) get the same small models on both sides
  (`cells.v`);
* the two SRAM macros are cut identically on both sides (`sram_cut.v`): their
  read data becomes a free input shared by both designs, so the proof holds for
  any memory contents, and everything the logic drives into a macro is captured
  in a register, so the proof covers that too;
* `equiv_make` pairs the designs' state by name (every flip-flop in the routed
  netlist kept its RTL name on its output), then `clk2fflogic`,
  `equiv_simple -seq 4` and `equiv_induct -seq 4` prove the pairs.

**Result: 3,607 of 6,852 correspondence points proven; 3,245 open.** The open
points are the latch-based configuration registers (one clock gate and up to
eight latches per register, `src/setl_cfg.v`) and the logic they feed, plus a
handful of host-shell flops that the induction cannot separate from them. This
is not a proof that the netlist equals the RTL, and the project does not claim
one; the evidence for the whole chip remains the gate-level simulations (the
directed tests and 40 protocol tests on the routed netlist) and the lockstep
model. Making the latch registers inductive (or abstracting each clock gate and
its latches as one enabled register on both sides) is the open item.
