# Handoff: SETL 2 physical design (2026-12-18)

Where SETL 2 (branch `setl-x`) stands, and what the next person (or agent)
should do. Design and rationale: [SETL2.md](SETL2.md).

## State in one paragraph

The RTL is done and verified: 32/32 cocotb tests pass under Icarus 12 and 13
(including 16 random lockstep co-sim seeds, zero mismatches), the board
self-test dry run passes 5/5, and the formal checks pass in CI. **The layout
does not route.** With `NFULL = 2` and area-oriented synthesis the design
synthesizes to 34.4k cells / 528k µm² and places at 61.6 % utilization with
+10.3 ns setup slack (typical corner, 48 MHz, mid-flow), but global routing
ends with 16k overflows and detailed routing starts at **86,422 violations**
(first pass) and 50,185 after the second, at about 20 minutes a pass on 8 cores.
It is converging, but from far too high a start to finish inside the GitHub
job's 6-hour limit, if at all. The logic has to shrink (or its wiring change) before
SETL 2 can tape out.

## Why it does not route

* IHP CMOS5L in the Tiny Tapeout tile gives signal routing three layers:
  Metal2 (vertical), Metal3 (horizontal), Metal4 (vertical). Metal3 is the
  only horizontal layer and is the bottleneck: global-route demand 97.7 %
  (Metal2 90 %, Metal4 51 %).
* The congestion is spread over the whole logic area, not one hotspot
  (`physical/analysis/congmap.py` prints a 100 µm map). Moving the upper
  record SRAM to the top edge is impossible (all 43 tile signal pins are on
  the top edge at x = 30-191 µm), and putting all three SRAMs in a row along
  the bottom edge gave the same total overflow (28.9k vs 28.1k first-pass, 30 %
  derating), so this is not a floorplan problem.
* Every lane talks to the record SRAMs (bottom left), the tape (bottom
  right) and the pins (top left), so the placer smears each lane over about
  1000 µm of the die width (`netlab.py` prints each block's cell spread and
  which blocks own the long wires). The core's own logic (configuration
  registers, link crossbar, readback) owns the largest share of long wires.
* Area by block (Yosys, hierarchy kept, typical lib, SRAMs excluded):
  `setl_core` own logic 162k µm², six light lanes 159k, two full lanes 110k,
  FIFOs 74k, top/pin router/host 28k.

## Power grid warnings are benign

LibreLane reports `PSM-0069` (power grid connectivity) because step 21 runs
the check before `Project.ExtendPowerStripes` (step 22,
`librelane_plugin_setl_pdn.py`) rebuilds the stripes over the SRAMs. After
step 22 there are no unconnected shapes; what remains is Metal4 stripes
overlapping the `ROUTING_OBSTRUCTIONS` over the macros and the SRAM's own VDD
band (where VPWR is meant to connect). `physical/analysis/pgcheck.tcl`
re-runs the check on any step's `.odb`. The submitted SETL 1 uses the same
obstruction scheme and passed GDS.

## Options, roughly in order

1. **Remove the CRC from the six light lanes** (≈30k µm², 6 %): their poly,
   init and residue registers plus the 16-bit stepper. Check which tests use
   CRC on lanes 2-7 (`test/test.py` SETL 1 tests on lanes 2-3,
   `test_random.py`) and update the model (`tools/setl/model.py`) in step.
2. **Shrink light-lane FIFOs from 4 to 2 deep** (≈10k µm²).
3. **Localize the wiring**: keep each lane's configuration inside the lane
   (written over a narrow serial or byte bus) instead of in `setl_core`
   arrays, and narrow the link crossbar (for example lane i to lane i^1 and
   i^4 only). No feature loss, more RTL work.
4. **Eight lanes to six** (≈90k µm², 17 %): loses the 8-lane headline and
   two identification hypotheses.
5. Fall back to the submitted SETL 1 on `main` if nothing above closes in
   time (deadline 2027-01-18).

Probably 1 + 2 + part of 3 is needed: aim for first-pass detailed-routing
violations in the low thousands, and global-route overflow near zero at the
flow's 30 % derating.

## How to iterate fast (locally, not on GitHub Actions)

The GitHub GDS job takes over 5 hours on this design. Locally (8-core M1
Pro, OrbStack Docker, 8 GB for the VM) the flow reaches global routing in
about 13 minutes:

    physical/analysis/local_gds.sh          # see the script for setup

Then, on any step's database (paths under `runs/wokwi/`):

    # first-pass congestion map in ~2 minutes, no repair iterations
    docker run --rm -e ODB=<step>/tt_um_dhruvauppaluri_setl.odb -e ADJ=0.3 -e ITERS=0 \
      -e RPT=/tmp/cong.rpt -v /tmp:/tmp -v $PWD:$PWD ghcr.io/librelane/librelane:3.1.0rc1 \
      openroad -exit -no_init physical/analysis/grtmap.tcl
    python3 physical/analysis/congmap.py /tmp/cong.rpt

Use the post-CTS database (`38-openroad-resizertimingpostcts`) to compare
variants: it exists 6-7 minutes into the flow. `netlab.py` runs with
`openroad -python` and the same `ODB` variable.

## Other open items

* Barrel formal proof: the 8-lane non-vacuity witness (lane 7 fetching in
  8-lane mode) did not finish (BMC depth 92 of 160 in 25 minutes).
* Gate-level simulation of SETL 2 needs a routed GDS.
* Two GitHub GDS runs on `setl-x` (50379725865, 50398385307) were still
  running when this was written; expect them to fail or time out in
  detailed routing.
