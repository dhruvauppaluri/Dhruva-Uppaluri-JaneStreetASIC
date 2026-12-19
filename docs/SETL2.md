# Splice (SETL 2): why it changed, and what changed

Splice is the submission's name; SETL 2 is the second generation of its state-graph
engine.  The protocol library that runs on it is catalogued in [PROTOCOLS.md](PROTOCOLS.md).

SETL 1 was a good architecture with a weak hand: 4 lanes, 17 programs, about a
quarter of the slot used, and no USB full speed or 10BASE-T.
SETL 2 keeps the idea (protocols are state graphs, executed natively, on a
barrel that never stalls) and adds three things that only a state-graph machine
gets cheaply.

## 1. Where the competition is (December 2026)

About 60 public entries target the same 8x4 CMOS5L slot. The strongest ones:

| entry | approach | headline |
|---|---|---|
| Wirelingo | 3 timing cores, private SRAM each | 96 programs, USB 12 and 1.5 Mb/s, 100 Mb/s RMII matching, hot-swap of one core, 288 Lean theorems, browser IDE |
| Nuntius | 2 engines + "lane" helpers (encoding table, CRC, bit timer) | 50 protocol families, a blind drand-drawn trial (Qi, HDMI-CEC, SD), Linux enumerates it as a USB device in simulation, OpenOCD drives it as JTAG |
| MarcosAsh (Hardcaml) | 2 PIO-like cores with deadline registers | proof-carrying firmware: the chip checks each program's timing certificate before it runs; 48.9k cells at 66.7 % utilisation; USB FS RX, 10BASE-T |
| tavelarocque, Chronium | PIO-style threads | 68 of 68 sigrok decoders as firmware; blind agent rounds |
| WireSpec | deterministic core + recorder | rr-style reverse debugging of the firmware from a hardware record |
| Polyglot, Rishadd, mrnathan... | PIO/PRU variants with line coders | USB LS, CAN, 10BASE-T TX; EDF scheduling of lanes |

What the field has converged on: *a small CPU or PIO thread per lane, plus a
line coder*. What it has not built:

* **Nobody executes protocols as automata.** Every other entry spends
  instructions per bit. That is SETL's real edge, and SETL 1 under-used it.
* **Nobody separates framing from the wire at the clock rate.** Line coders exist,
  but they hang off an instruction stream that still has to feed them on time.
* **Nobody makes the chip a device on its own.** Every "impersonation" demo keeps
  a host in the loop (Nuntius, Wirelingo's Pulse-Teach, SETL 1's learn demo).
* **Nobody asks the chip what protocol is on a wire.** Entries are told what to
  speak.
* **Nobody uses the area.** Most entries sit at 20-40 % of the slot; Jane Street
  says each winner takes a whole 8x4 slot, so they "favor designs that make the
  most of the area".

## 2. What SETL 2 is

```
            host SPI (pages: 0 lanes 0-3, 1 lanes 4-7, 2 SETL 2 registers)
                │
   record memory 512 x 64 (2 SRAM)      tape 2 KB (1 SRAM): frames, register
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
happens in the next 20 ns). SETL 2 gives each of lanes 0-1 a small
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

| | SETL 1 | SETL 2 |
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

The first SETL 2 build was two SETL cores with six SRAMs, and it did not fit:
synthesis put it at 0.71-0.89 mm² of cells against about 0.43 mm² of room. The
measurement showed that per-lane logic, not memory, was the limit, so SETL 2
became one 8-lane core with three SRAMs, which frees 0.24 mm² for logic, with
the bit engines carrying the line rate so the slower tick of 8-lane mode costs little:

| | SETL 1 (submitted) | SETL 2 |
|---|---|---|
| lanes | 4 | 8 (2 with bit engines) |
| SRAM macros | 2 | 3 (records + tape) |
| cells (same Yosys script, CMOS5L typical library) | 15.8k cells, 272k µm² | 42.2k cells, 632k µm² |
| share of the core area left by the macros | ~26 % (CI reported 24.7 %) | ~66 % |
| longest logic path, slow corner (ABC, no wires) | 16.7 ns | 12.5 ns |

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
* `test/test.py`: the 23 SETL 1 directed tests still pass on the SETL 2 RTL
  (31 of 31 directed tests in all).
* Random co-simulation (`test/test_random.py`), extended to all eight lanes, all
  three barrel widths, random bit-engine configurations, tape traffic, links and
  host writes to engines and the tape while lanes run: 32 seeds, about 4.2
  million clocks, zero mismatches. Half the seeds weight the random records
  towards the SETL 2 ops; together they hit every new op.
* Formal: the bounded UART, SPI and I2C program proofs pass on the new lane RTL
  (their reachability checks fail, as they must). The unbounded barrel proof
  (PDR, whole chip, free host and pins, arbitrary memory contents) passes in
  44 s and now also covers the tape port. Its non-vacuity witness (lane 7
  fetching in 8-lane mode) did not finish within a 25-minute run (BMC depth 92 of
  160). That is still open.

## 5. What is not done (honest list)

* **Physical design**: SETL 2 now routes (zero DRC, LVS clean, timing met at
  all corners in the local flow; [HANDOFF.md](HANDOFF.md)). The GitHub GDS job
  and the Tiny Tapeout precheck on it are the remaining confirmation.
* **Gate-level simulation**: the 31 directed tests pass on the synthesized
  netlist (real latch and clock-gate cell models, IHP SRAM models); the CI
  `gl_test` job runs them on the routed netlist.
* Timing after place and route (extracted parasitics, three corners) closes at
  20.8 ns with +0.13 ns of setup slack at the slow corner (1.08 V, 125 °C) and
  +2.6 ns at the typical corner; hold +0.035 ns at the fast corner.
* USB: the chip now enumerates as a full-speed device with no CPU and no host
  in the loop (`usb_dev.setl` + `usb_ctl.setl`, 211 records; test
  `usb_device`): control endpoint 0 only, single-packet data stages (64-byte
  EP0, descriptors under 64 bytes), no retransmission when the host's ACK is
  lost, and bmRequestType is not checked.
* 10BASE-T: frames and normal link pulses (`eth_link.setl`); auto-negotiation
  fast link pulses are not written.
* MSB-first CRC tokens take the top byte of an 8/16/24/32-bit register, so CRC-15
  (CAN) and CRC-5 tokens go through the state graph as before.
