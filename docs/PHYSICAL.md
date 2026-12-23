# Physical design: Splice

How the layout was closed and how to rerun it. Design and rationale:
[DESIGN.md](DESIGN.md). The top module is `tt_um_dhruvauppaluri_splice`; the engine and
its tools keep the SETL name.

## Result

**Splice routes.** The full Tiny Tapeout flow (LibreLane 3.1.0rc1, the same
`tt_tool.py --harden` the GDS action runs) completes with zero
detailed-routing violations, LVS clean ("Circuits match uniquely"), no
antenna violations, and timing met at all three corners at 48 MHz (setup +1.178 ns at the slow corner (1.08 V, 125 °C; +3.34 ns typical), hold +0.205 ns at the fast corner): 42.6k standard
cells, 71 % utilization, ~13.5 mW. Nothing was cut: eight lanes, two bit
engines, CRC on every lane, links, the 512 x 64 record memory and the 2 KB
tape are all there. The RTL is verified: 31 cocotb tests (RTL, on the IHP
SRAM models, and on the gate-level netlist with the real latch and clock-gate
cells), the 67-test protocol library, random lockstep co-simulation (80 seeds,
about 11 million clocks, zero mismatches against `tools/setl/model.py`), and the
formal proofs.
Checked on the final GDS: the PDK's KLayout DRC deck (the one the Tiny
Tapeout precheck runs, 333 rules) and the precheck's zero-area check report
no errors, and the 31 directed and 67 protocol tests pass on the routed gate-level netlist.
The CI runs are listed in [SUBMISSION.md](SUBMISSION.md).

## What made it routable

IHP CMOS5L in the Tiny Tapeout tile gives signal routing three layers: Metal2
(vertical), Metal3 (horizontal), Metal4 (vertical). Metal3 is the only
horizontal layer. The old layout started detailed routing at 86k violations
and was still at ~7k after 48 passes. Each change below was measured
(first-pass global route with `physical/analysis/grtmap.tcl`, then full flows):

| Change | Why | Effect |
| --- | --- | --- |
| Configuration registers are `setl_cfg` latches (1,304 bits): one integrated clock gate per register, latches instead of flip-flops plus hold muxes | flip-flops were 44 % of the logic area | cell area 526k -> 457k µm² |
| `setl.sdc`: the latch D pins are false paths | a transparent latch reports zero slack; the resizer looped on all 1,304 | flow completes |
| `setl.sdc`: hold clock uncertainty 0.05 ns (setup keeps 0.25 ns) | 0.25 ns on hold added ~4,700 hold buffers (~70k µm²); jitter cannot affect a hold check, OCV is in the ±5 % derate, the 0.1 ns hold margin stays | 4,702 -> ~70 hold buffers |
| `SYNTH_HIERARCHY_MODE: deferred_flatten` | flattening first lets ABC merge logic across lane boundaries | overflow 28k -> 19k for +5 % area |
| `src/lib`: liberty copies with `default_max_fanout` 32 instead of 8 | the resizer ignores `set_max_fanout` and added ~4,150 fan-out buffers | 4,150 -> 2,800 buffers, overflow -35 % |
| One 512x64 record SRAM instead of two 512x32 | all 348 pins on one face, no channel between two facing pin rows | cleaner floorplan |
| Tape SRAM in the top-right corner (was bottom right) | the logic between two bottom macros was a pocket open only upwards | no pocket |
| No extra SRAM-array stripe pairs (`EXTEND_STRIPES_SRAM_ARRAY_EVERY_OTHER: false`) | the SRAM column stripes run the full tile height (they are the tile's power pins), so the extra pairs put ~25 % of Metal4 and a via stack per row into the logic above the macros | +10 % Metal4, +6 % Metal2 capacity |
| `GRT_ADJUSTMENT` 0.15 (was 0.3) | at 0.3 the global router never reached zero overflow, and `GRT_ALLOW_CONGESTION` (tile template) parks the leftover nets anywhere, **including straight through the SRAMs**: those were the ~300-1,000 Metal4 shorts every earlier layout ended with | zero global-route overflow; detailed routing 44.5k -> 29.2k -> 26.8k -> 1,883 -> 256 -> 45 -> 31 -> 31 -> **0** |
| Lane-local readback (each lane forms its own read byte) | the core no longer muxes every readable bit of every lane | fewer long wires |

What did **not** help, for the record:

* Moving the SRAMs around within the bottom edge, or stacking them: same
  overflow within placement noise.
* Fencing each lane into its own region (power-domain groups,
  `physical/analysis/regplace.py`): lanes became compact but overflow went up
  (32k vs 8k), because the regions are dense.
* `MAX_FANOUT_CONSTRAINT`: OpenSTA ignores `set_max_fanout`; the library's
  `default_max_fanout : 8` is what counts (hence the patched copies).
* Placement density 0.60 instead of 0.68: no clear change.
* Giving the reset-less flip-flops (FIFO storage, records) a reset to save
  their 1,280 tie cells: the tie cells are local, a reset tree is not.

Where the horizontal wiring goes (`physical/analysis/spans.py`): nets spanning
100-700 µm carry ~60 % of it, truly local nets (< 25 µm) ~13 %.
`physical/analysis/drcsum.py` summarizes a detailed-routing DRC report by
type, nets and location; that is how the through-the-SRAM routes were found.

## Power grid: the IR-drop report is off, on purpose

OpenROAD's power-grid check reports `PSM-0069` on VPWR because every VPWR
stripe over an SRAM crosses the 6 µm gap between the macro's VDD! and
VDDARRAY! Metal4 columns, where the LEF has an obstruction. The GDS has no
Metal4 in that gap (only Metal3; checked with KLayout), so the stripe only
joins VDD! to VDDARRAY!, which are both VPWR by design. VGND checks clean.
`RUN_IRDROP_REPORT` is false because that step stops the flow on `PSM-0069`
(it also needs `VSRC_LOC_FILES` to mean anything in a tile).
`physical/analysis/pgcheck.tcl` re-runs the check on any `.odb`.

## Timing margin and slew

Four margin experiments on the routed layout, each a full CI run from the same RTL
(slew counted at the slow corner against the libraries' own limits, which is what
LibreLane reports when no cap is set):

| config | setup (slow) | hold (fast) | cell inputs over the slew limit | max-cap | result |
|---|---|---|---|---|---|
| A: stock margins (hold 0.1/0.05, setup 0.25/0.025) | +0.131 ns | +0.035 ns | 695 | 95 | met |
| B: setup margin 1.0, hold 0.25/0.2 | -0.073 ns | | | | missed setup |
| C: B plus `RUN_POST_GRT_DESIGN_REPAIR` (20 % slew/cap margin) | +0.099 ns | +0.235 ns | 647 | 97 | met |
| D: C plus `MAX_TRANSITION_CONSTRAINT` 1.2 ns | **+1.178 ns** | +0.205 ns | **19** | 50 | met, **used** |

(A 0.75 ns cap did not finish in CI.) The libraries' slow-corner transition limit is
2.5 ns, and nothing asked the resizer to stay far below it: the worst path (the host's
register-write address through the RUN decode into a lane's `start`, then through the
lane's next-state logic) was a chain of size-1 buffers each driving 2 to 3 ns
transitions. The 1.2 ns cap makes the repair upsize and split them, for about 4,000
repair buffers in all (42.6k cells, 71 % utilization). LibreLane now counts 2,742
"violations" because it measures against the 1.2 ns cap; against the libraries' limits
19 cell inputs and 34 pins of the tape SRAM (its inputs have a 0.6 ns limit; worst 1.56
ns) remain. Recount with OpenSTA, `report_check_types -max_slew -violators`, on the
submission's netlist and SPEF at the slow corner.

Earlier, tighter repair targets without the post-route repair (1.2 ns / 0.2 pF, 30 %
margins, buffered wires over 500 µm) cost 0.76 ns of setup instead; the post-route
repair is what makes the cap pay. Registering the host's write bus would take the
worst path out entirely, at the cost of one clock of write latency that the model and
the timing listings would have to follow.

## If it ever needs more margin

1. Light-lane CRC off on lanes 4-7 (~8k µm² per lane with its configuration).
2. Light-lane FIFOs 4 -> 2 deep (~1.5k µm² per FIFO).
3. Eight lanes to six (~100k µm²).

## Running the flow locally

Locally (8-core M1 Pro, OrbStack Docker, 8 GB for the VM) the whole flow
takes about two hours, half of it detailed routing:

    physical/analysis/local_gds.sh          # see the script for setup

A finished run can be resumed from any step, e.g. after a signoff-only
config change: `python -m librelane ... --run-tag wokwi --force-run-dir
runs/wokwi --from Magic.StreamOut src/config_merged.json`.

On any step's database (paths under `runs/wokwi/`):

    # first-pass congestion map in ~2 minutes (ITERS=50 for a full global route)
    docker run --rm -e ODB=<step>/tt_um_dhruvauppaluri_splice.odb -e ADJ=0.15 -e ITERS=0 \
      -e RPT=/tmp/cong.rpt -v /tmp:/tmp -v $PWD:$PWD ghcr.io/librelane/librelane:3.1.0rc1 \
      openroad -exit -no_init physical/analysis/grtmap.tcl
    python3 physical/analysis/congmap.py /tmp/cong.rpt

`netlab.py` and `spans.py` run with `openroad -python` and the same `ODB`
variable.

## Antennas

The routed layout has no antenna violations. With the 1.2 ns transition cap,
LibreLane's default of three post-route repair rounds stopped one net short
(84 -> 10 -> 2 -> 1 violating nets: the input of a hold buffer, 287 against a limit of
200 on Metal3). `DRT_ANTENNA_REPAIR_ITERS` 10 lets it finish, and the fourth round clears
it. The netlist differs from the three-round one by a single diode, with the same slacks.

LibreLane only reports antenna violations, and the KLayout deck in the Tiny Tapeout
precheck has no antenna rules, so the `timing` job in `gds.yaml` fails if the final
metrics count any.
