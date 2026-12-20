# Where Splice stands (2026-12-20)

The competition asks, first, whether the chip can be reprogrammed for
protocols it was not designed for; then which protocols it shows, what its
architecture makes possible that others' does not, how it was designed and
verified, and how clearly the write-up explains it. About four designs will be
fabricated; each takes a full 8×4 slot, and designs that use the area are
favoured (Jane Street's announcement).

About 60 public repositories target this competition. The ones below are the
strongest by what their READMEs claim today; their numbers are theirs, not
re-measured here.

| entry | architecture | protocols | verification and evidence | standout |
|---|---|---|---|---|
| **Splice** (this) | no CPU: 8 lanes execute protocol state graphs from SRAM; 2 clock-rate bit engines, a 2 KB tape, lane links | 90 programs, 51 families ([PROTOCOLS.md](PROTOCOLS.md)) | every test against an independent decoder or device model, on the RTL with the golden model compared every clock; all 48 protocol tests pass again on the IHP SRAM models, 40 on the routed gate-level netlist; **27 test waveforms judged by sigrok's own decoders** ([SIGROK.md](SIGROK.md)); **6 of 6 protocols written blind pass** ([blind trial](blind/RESULTS.md)); constrained-random co-simulation (80 seeds, about 11 million clocks); [stress sweeps](STRESS.md); formal barrel and program proofs | **enumerates as a USB device with no CPU**; a CAN node that ACKs; devices served from the tape with no host (1-Wire in the ROM search, SPI flash, MDIO PHY, DHT22, SSI, LIN responder with auto-baud, DMX512, smart-card ATR); 38.6k cells at 65 % |
| Wirelingo | 3 deterministic 32-bit timing cores, private SRAM each | 96 programs: USB, 10BASE-T, 100 Mb/s RMII matching, I²C, SWD, UART, SPI, CAN, I²S, SENT, DShot, WS2812 | 288 Lean 4 theorems on the RTL, 35 SymbiYosys tasks, a Hardcaml twin | hot-swap of one core while two keep running; learn-by-example; a browser lab and 3D die |
| tavelarocque | 4-thread PIO-style CPU (Hardcaml) | 113 programs; all 68 pin-level protocols in sigrok's and DSView's catalogues | each catalogue protocol judged by the catalogue's own decoder; 34 written blind; RTL equal to an ISA spec on every clock (SAT), netlist equal to RTL | catalogue completeness; timing read off listings |
| MarcosAsh | 2 PIO-like cores with deadline registers (Hardcaml) | USB FS RX, 10BASE-T and others; 14 protocols drawn by a public random beacon and written blind | the chip checks a timing certificate before it runs a program, proved | proof-carrying firmware; an FPGA board and a video |
| WireSpec | deterministic core + recorder | UART, SPI, I²C, 1-Wire as firmware | record and replay of every cycle from the recorded inputs | reverse debugging of firmware |

## What only Splice does

* **The chip is the device, with no processor anywhere.** USB enumeration
  (chapter 9 as two state graphs, descriptors in the tape), a CAN node, a
  1-Wire device that takes part in the ROM search, a SPI flash, an Ethernet
  PHY's management registers: other entries emulate devices with firmware on
  a CPU, usually with the host in the loop.
* **Eight independent lanes at once**, each a protocol, bridged on chip by
  links (UART into I²C with no host in the data path, `bridge_uart_i2c`).
* **No instruction stream to schedule.** A protocol's timing is its state
  graph's timers; the barrel never stalls a lane (proved), so timing does not
  depend on what the other lanes do.
* **It fills the slot**: 38.6k cells and two SRAMs at 65 % utilization,
  timing met at 48 MHz, zero DRC, LVS clean, gate-level tests passing on the
  routed netlist.

## Where others are ahead, and what to do about it

| gap | who | next step |
|---|---|---|
| protocols written **blind**, by an author who had never seen the chip | tavelarocque (34), MarcosAsh (14) | **done for 6** ([blind/RESULTS.md](blind/RESULTS.md)): drawn from sigrok's catalogue by a public random beacon after the pool was committed, each written by a fresh agent from the docs alone; all 6 pass the model, sigrok and the RTL. Next: a larger draw |
| **catalogue completeness** (68 of 68) | tavelarocque | extend the sigrok judging from 20 to every pin-level decoder that fits the pins |
| **machine-checked equivalence** of the RTL to the ISA (Lean, SAT) | Wirelingo, tavelarocque | today: the golden model in lockstep on every clock of every test plus random co-simulation, and bounded/unbounded SymbiYosys proofs; an RTL-vs-model equivalence proof is the open item |
| a **live demo** (web lab, video, FPGA board) | Wirelingo, MarcosAsh | a browser playground on the golden model (it is pure Python) and a short video of USB enumeration |
| more programs | Wirelingo (96), tavelarocque (113) | the library grows by programs, not silicon: 90 today |

## Sources

Repositories (READMEs read 2026-12-20): `josusanmartin/wirelingo`,
`tavelarocque/protocol-emulator`, `MarcosAsh/protocol-emulator`,
`dwan-ith/wirespec`. Competition rules:
<https://blog.janestreet.com/protocol-emulator-asic-competition/>.
