# Handoff: SETL 2 physical design (2026-12-18)

Where SETL 2 (branch `setl-x`) stands, and what the next person (or agent)
should do. Design and rationale: [SETL2.md](SETL2.md).

## State in one paragraph

The RTL is verified: the cocotb suite passes (31 tests, plus 16 random
lockstep co-simulation seeds, 1.97M cycles, zero mismatches against
`tools/setl/model.py`), the same suite passes on the IHP SRAM macro models
(`make SETL_MEM=ihp`), and the formal checks pass (bounded proofs of three
programs, unbounded barrel proof). **The layout used to fail detailed routing
(86k violations on the first pass, ~7k still left after 48 passes); the
changes below cut global-route overflow from 16,046 to 1,305 with no feature
removed.** In the first full local flow with these
changes (before the fan-out libraries) detailed routing went 45,589 ->
24,046 -> 21,475 -> 2,689 -> 892 -> 697 -> 628 -> 589 violations in its first
eight passes (about 6 minutes a pass at the end), where the old layout was
still at ~7,000 after 48. The fan-out libraries (below) cut first-pass
global-route overflow by another ~35 %; a full flow with them is the current
candidate.

## What made it routable

IHP CMOS5L in the Tiny Tapeout tile gives signal routing three layers: Metal2
(vertical), Metal3 (horizontal), Metal4 (vertical). Metal3 is the only
horizontal layer and was over capacity across the whole logic area. Every
change below was measured on the first-pass global route (30 % derating,
`physical/analysis/grtmap.tcl`), then confirmed by a full flow:

| Change | Why it helps | Effect |
| --- | --- | --- |
| Configuration registers are `setl_cfg` latches (1,304 bits): one integrated clock gate per register, latches instead of flip-flops plus hold muxes | the registers were 44 % of the logic area | cell area 526k -> 457k µm² |
| `setl.sdc`: the latch D pins are false paths | a transparent latch reports zero slack; the resizer looped on all 1,304 of them | flow completes |
| `setl.sdc`: hold clock uncertainty 0.05 ns (setup keeps 0.25 ns) | 0.25 ns on hold made the resizer add ~4,700 hold buffers (~70k µm²); jitter cannot affect a hold check, OCV is in the ±5 % derate, and the 0.1 ns hold margin stays | 4,702 -> 70 hold buffers |
| `SYNTH_HIERARCHY_MODE: deferred_flatten` | flattening first lets ABC merge logic across lane boundaries, which smears the lanes | overflow 28k -> 19k for +5 % area |
| One 512x64 record SRAM instead of two 512x32 | all 348 pins on one face, no channel between two facing pin rows | cleaner floorplan |
| Lane-local readback (each lane forms its own read byte) | the core no longer muxes every readable bit of every lane | fewer long wires |
| `src/lib`: liberty copies with `default_max_fanout` 32 instead of 8 | the resizer ignores `set_max_fanout` and added ~4,150 fan-out buffers | 4,150 -> 2,800 buffers, overflow 17k -> 11.5k |

What did **not** help, so nobody has to try it again:

* Moving the SRAMs around (all three in a row; record SRAMs stacked): same
  overflow within placement noise.
* Fencing each lane into its own region (`create_voltage_domain`-style
  power-domain groups, `physical/analysis/regplace.py`): lanes became compact
  but overflow went up (32k vs 8k), because the regions are dense.
* Raising `MAX_FANOUT_CONSTRAINT`: the IHP library has `default_max_fanout : 8`,
  and OpenSTA ignores `set_max_fanout` (hence the patched libraries).
* Placement density 0.60 instead of 0.68: no clear change.
* Giving the reset-less flip-flops (FIFO storage, record registers) a reset to
  save their 1,280 tie cells: the tie cells are local, a reset tree to 2,500
  more pins is not.

Where the horizontal wiring goes (`physical/analysis/spans.py`): nets spanning
100-700 µm carry ~60 % of it; truly local nets (< 25 µm) only ~13 %.

## Power grid warnings are benign

LibreLane reports `PSM-0069` (power grid connectivity) because step 21 runs
the check before `Project.ExtendPowerStripes` (step 22,
`librelane_plugin_setl_pdn.py`) rebuilds the stripes over the SRAMs. After
step 22 there are no unconnected shapes; what remains is Metal4 stripes
overlapping the `ROUTING_OBSTRUCTIONS` over the macros and the SRAM's own VDD
band (where VPWR is meant to connect). `physical/analysis/pgcheck.tcl`
re-runs the check on any step's `.odb`. The submitted SETL 1 uses the same
obstruction scheme and passed GDS.

## If it needs more margin

In order of cost (each measured or estimated with `hier.ys`-style Yosys runs):

1. Light-lane CRC off on lanes 4-7 (~8k µm² per lane with its configuration).
2. Light-lane FIFOs 4 -> 2 deep (~1.5k µm² per FIFO).
3. Eight lanes to six (~100k µm²; measured: first-pass overflow 13.7k vs 31k).

## How to iterate fast (locally, not on GitHub Actions)

Locally (8-core M1 Pro, OrbStack Docker, 8 GB for the VM) the flow reaches
global routing in about 15 minutes:

    physical/analysis/local_gds.sh          # see the script for setup

Then, on any step's database (paths under `runs/wokwi/`):

    # first-pass congestion map in ~2 minutes, no repair iterations
    docker run --rm -e ODB=<step>/tt_um_dhruvauppaluri_setl.odb -e ADJ=0.3 -e ITERS=0 \
      -e RPT=/tmp/cong.rpt -v /tmp:/tmp -v $PWD:$PWD ghcr.io/librelane/librelane:3.1.0rc1 \
      openroad -exit -no_init physical/analysis/grtmap.tcl
    python3 physical/analysis/congmap.py /tmp/cong.rpt

Use the post-CTS database (`38-openroad-resizertimingpostcts`) to compare
variants. `netlab.py` and `spans.py` run with `openroad -python` and the same
`ODB` variable.

## Other open items

* Barrel formal proof: the 8-lane non-vacuity witness (lane 7 fetching in
  8-lane mode) did not finish (BMC depth 92 of 160 in 25 minutes).
* Gate-level simulation of SETL 2 (CI `gl_test`) runs on the routed netlist,
  which is the first check of the latch configuration registers with the real
  cell models.
