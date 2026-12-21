# Splice: why it is built this way

Splice is the second generation of a state-graph protocol engine. The first, SETL 1
(November 2026: 4 lanes, 17 programs, about a quarter of the slot), is described in
[WRITEUP_SETL1.md](WRITEUP_SETL1.md); the protocol library that runs on Splice is
catalogued in [PROTOCOLS.md](PROTOCOLS.md). The toolchain package and RTL modules keep
the first generation's name, `setl`.

Splice keeps SETL 1's idea (protocols are state graphs, executed natively, on a barrel
that never stalls) and adds three things a state-graph machine gets cheaply: bit
engines, a tape, and links across eight lanes.

## 1. The field, and the bets

About 60 public entries target the same 8×4 CMOS5L slot; the strongest are compared in
[COMPETITION.md](COMPETITION.md). Most converge on *a small CPU or PIO thread per lane,
plus a line coder*, and spend instructions on every bit. Splice bets on the other
corner of the design space:

* **Execute protocols as automata.** A protocol step is a state change, not a few
  instructions, and the barrel guarantees every lane its step on every tick.
* **Separate framing from the wire.** The state graph handles framing; a bit engine
  runs the wire at the clock rate (NRZI, stuffing, CRC, Manchester), so the graph
  never has to feed a line coder on time.
* **Let the chip be a device on its own.** With tables and descriptors in the tape,
  the chip answers a host by itself: USB enumeration, a 1-Wire ROM search, a SPI flash.
* **Ask the chip what protocol is on a wire.** Eight lanes can test eight hypotheses
  at once (`test_identify_protocol`).
* **Use the whole slot.** Jane Street says each winner takes a full 8×4 slot and favours
  designs that use the area; Splice routes at 71 % utilization.

## 2. What Splice is

```
            host SPI (pages: 0 lanes 0-3, 1 lanes 4-7, 2 engines, links and tape)
                │
   record memory 512 x 64 (1 SRAM)      tape 2 KB (1 SRAM): frames, register
                │                        maps, lookup tables, captures
   barrel: 2, 4 or 8 slots; a lane touches records and tape only in its own slot
   ┌────────────┬────────────┐  ┌──────────────────────────────────────────┐
   │ lane 0     │ lane 1     │  │ lanes 2-7 (light)                        │
   │ +bit engine│ +bit engine│  │ state graph, tape, links, 16-bit CRC,    │
   │ +CRC-32    │ +CRC-32    │  │ 4-deep FIFOs                             │
   └────────────┴────────────┘  └──────────────────────────────────────────┘
         links: any lane's RX FIFO can feed any lane's TX FIFO
                │
   pin router (32 slots → 15 pins; push-pull, open-drain, tri-state, invert)
```

### The bit engine: framing in the graph, the wire at the clock rate

A state graph is good at framing (what comes next) and bad at the wire (what
happens in the next 20 ns). Splice gives each of lanes 0-1 a small
programmable SERDES that runs every clock:

* TX and RX; NRZ, NRZI, Manchester; bit stuffing after N ones or N identical bits
  (USB, CAN, HDLC); CRC of any width up to 32 bits at the bit rate;
* RX clock recovery (a DPLL that resynchronises on every edge), sync-pattern
  hunt, SE0 or line-idle end of frame, and a CRC window that opens a set
  number of bytes after sync (so USB's PID is skipped exactly);
* external-clock mode (SPI target, QSPI-style) and a clock output (SPI controller);
* byte tags: `ser raw`, `ser clr` (raw, and the CRC restarts after this byte),
  `ser crc` (send the next CRC byte, taken when the byte starts, so the CRC is
  always the CRC of what is actually on the wire).

The graph only moves bytes. The result:

| | SETL 1 | Splice |
|---|---|---|
| USB low-speed TX | 181 generated records, 1.5 Mb/s | — |
| **USB full-speed TX** | impossible | **15 records, 12 Mb/s** at 48 MHz (4 clocks a bit) |
| **USB full-speed RX** | impossible | **11 records**, DPLL, SYNC hunt, CRC check |
| **10BASE-T TX + RX** | impossible | **23 + 11 records**, CRC-32 FCS on chip, frame streamed from / captured to the tape |
| finest event | 1 tick = 2 clocks | 1 clock |

### The tape: the chip becomes a device

A 2 KB SRAM that lanes read and write in their own slot (so tape access is as
deterministic as a record fetch). Ops: `tape rd`, `tape wr`, `tape lut` (SR ←
table[SR]), `ptr sr` (pointer from data: register maps), `cnt sr` (lengths from
data), `des tape` (an engine writes a frame straight into the tape at the line rate).

This is what makes **learn, then become** run with no host:

1. `i2c_learn` (59 records) listens to a controller talking to a real device. A
   tape lookup classifies each address byte (write to us / read from us / someone
   else); pointer writes set PTR; every data byte in either direction is stored.
2. The device is unplugged. `i2c_eeprom` (58 records) serves the same tape page as
   an I2C target. The controller gets identical answers, and a held-out access
   pattern works too. The host only started two lanes.

### Links and eight lanes: protocol bridges and hypotheses

Any lane's RX FIFO can feed any lane's TX FIFO, one byte a clock, arbitrated in
parallel. A UART-at-one-rate to UART-at-another bridge runs with no host in the
data path (`test_link_bridge_hostless`).

Eight lanes on one wire make **protocol identification** possible: four light
lanes are UART receivers at four bit rates and lane 0's engine is a Manchester
receiver hunting a sync byte. A UART stream leaves exactly one hypothesis clean;
a Manchester frame wakes only the Manchester lane (`test_identify_protocol`).
Identify, learn timing (SETL's on-chip auto-baud), become: all on chip.

## 3. Using the area

The first eight-lane build was two SETL 1 cores with six SRAMs, and it did not fit:
synthesis put it at 0.71-0.89 mm² of cells against about 0.43 mm² of room. The
measurement showed that per-lane logic, not memory, was the limit, so Splice became
one 8-lane core, with the bit engines carrying the line rate so the slower tick of
8-lane mode costs little. Later, the two 512×32 record SRAMs became one 512×64 macro
(one pin face toward the logic), and the configuration registers became clock-gated
latches, which is what let eight lanes route in the tile ([HANDOFF.md](HANDOFF.md)).

| | SETL 1 | Splice at the decision (synthesis) | Splice as routed |
|---|---|---|---|
| lanes | 4 | 8 (2 with bit engines) | 8 (2 with bit engines) |
| SRAM macros | 2 (records) | 3 (records ×2, tape) | 2 (records 512×64, tape 512×32) |
| cells | 15.8k, 272k µm² | 42.2k, 632k µm² | 42.6k after timing repair |
| utilization | 24.7 % | ~66 % (estimate) | 71 % |
| longest logic path, slow corner (ABC, no wires) | 16.7 ns | 12.5 ns | see the timing in §5 |

Two timing fixes made that possible. The pin router and the link arbiter
were written as loops that synthesise into chains (34 ns of logic). Both are now
parallel OR / priority trees. The engine's period-derived constants are registered.

## 4. Verification

Every directed and random test runs the golden model (`tools/setl/model.py`,
now including the bit engines, tape and links) in lockstep with the RTL. Every
lane register and every engine register is compared on every clock. The lockstep
was checked by planting a one-clock DPLL change in the model: 1,203 mismatches,
test failed.

* `test/test_setl2.py`: 8 tests: registers and tape; eight lanes started in one
  clock; USB FS TX and RX at 4 clocks a bit against an independent decoder; the
  USB FS receiver against a testbench transmitter with ±1-clock bit jitter and a
  corrupted packet; 10BASE-T TX/RX against an independent Manchester decoder and
  `zlib.crc32`; the hostless bridge; learn-and-become; protocol identification.
* `test/test.py`: the 23 directed tests of the first generation still pass on the
  Splice RTL (31 of 31 directed tests in all).
* Random co-simulation (`test/test_random.py`), extended to all eight lanes, all
  three barrel widths, random bit-engine configurations, tape traffic, links and
  host writes to engines and the tape while lanes run: 80 seeds and about 11
  million clocks in all (a first run of 32 seeds and 4.2 million clocks, then 48 seeds
  and 6.9 million), zero mismatches. Half the seeds weight the random records towards
  the extended ops; together they hit every new op.
* The protocol library: 67 tests, each against an independent decoder or device model,
  on the RTL in lockstep and again on the IHP SRAM models; 62 of their waveforms judged
  by 50 of sigrok's own decoders; 18 protocols written blind ([blind/RESULTS.md](blind/RESULTS.md)).
* Formal: the bounded UART, SPI and I2C program proofs pass on the new lane RTL
  (their reachability checks fail, as they must). The unbounded barrel proof
  (PDR, whole chip, free host and pins, arbitrary memory contents) passes in
  44 s and now also covers the tape port. Its non-vacuity witness (lane 7
  fetching in 8-lane mode) did not finish within a 25-minute run (BMC depth 92 of
  160). That is still open.

## 5. What is not done (honest list)

* **Physical design**: Splice routes in CI: zero DRC, LVS clean, the Tiny Tapeout
  precheck passes ([HANDOFF.md](HANDOFF.md), [SUBMISSION.md](SUBMISSION.md) for the run).
  Timing is met at 48 MHz at all three corners: +1.178 ns setup at the slow corner, +0.205 ns
  hold at the fast one; 19 cell inputs and 34 tape-SRAM pins stay above their transition limits.
* **Gate-level simulation**: 31 / 31 directed tests and all 67 protocol tests (48 library, 19 blind) on the routed netlist, in CI. Gate level has no lockstep model; the tests check the
  pins with their own decoders.
* **Equivalence**: the routed netlist is proven equal to the RTL at 5,111 of 6,852 points (75%, [formal/equiv](../formal/equiv/README.md)); the open points are latch D inputs and lane and host control state that four-step induction does not close.
* **Formal**: the barrel proof's non-vacuity witness in 8-lane mode (lane 7 fetching)
  did not finish within a 25-minute run (BMC depth 92 of 160). The program proofs are
  bounded and cover the UART, SPI and I²C programs only.
* USB: the chip now enumerates as a full-speed device with no CPU and no host
  in the loop (`usb_dev.setl` + `usb_ctl.setl`, 211 records; test
  `usb_device`): control endpoint 0 only, single-packet data stages (64-byte
  EP0, descriptors under 64 bytes), no retransmission when the host's ACK is
  lost, and bmRequestType is not checked.
* 10BASE-T: frames and normal link pulses (`eth_link.setl`); auto-negotiation
  fast link pulses are not written.
* MSB-first CRC tokens take the top byte of an 8/16/24/32-bit register, so CRC-15
  (CAN) and CRC-5 tokens go through the state graph as before.
