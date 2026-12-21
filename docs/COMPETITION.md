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
| **Splice** (this) | no CPU: 8 lanes execute protocol state graphs from SRAM; 2 clock-rate bit engines, a 2 KB tape, lane links | 102 programs, 63 families ([PROTOCOLS.md](PROTOCOLS.md)) | every test against an independent decoder or device model, on the RTL with the golden model compared every clock; all 67 protocol tests run again on the IHP SRAM models and on the routed gate-level netlist (31 + 67 of 31 + 67, in CI); **62 waveforms judged by 50 of sigrok's own decoders** ([SIGROK.md](SIGROK.md)); **18 of 18 protocols written blind pass**, in two rounds ([blind trial](blind/RESULTS.md)); exact per-state timing listings checked against the model; a browser playground on the model ([playground](https://dhruvauppaluri.github.io/Dhruva-Uppaluri-JaneStreetASIC/playground/)) and a 94-second video; constrained-random co-simulation (80 seeds, about 11 million clocks); [stress sweeps](STRESS.md); formal barrel and program proofs | **enumerates as a USB device with no CPU**; a CAN node that ACKs; devices served from the tape with no host (1-Wire in the ROM search, SPI flash, MDIO PHY, DHT22, SSI, LIN responder with auto-baud, DMX512, smart-card ATR); 48 MHz, 42.6k cells at 71 %, setup +1.178 ns at the slow corner |
| Wirelingo | 3 deterministic 32-bit timing cores, private SRAM each | 96 programs: USB, 10BASE-T, 100 Mb/s RMII matching, I²C, SWD, UART, SPI, CAN, I²S, SENT, DShot, WS2812 | 288 Lean 4 theorems on the RTL, 35 SymbiYosys tasks, a Hardcaml twin | hot-swap of one core while two keep running; learn-by-example; a browser lab and 3D die |
| tavelarocque | 4-thread PIO-style CPU (Hardcaml) | 113 programs; all 68 pin-level protocols in sigrok's and DSView's catalogues | each catalogue protocol judged by the catalogue's own decoder; 34 written blind; RTL equal to an ISA spec on every clock (SAT), netlist equal to RTL | catalogue completeness; timing read off listings; 40 MHz (setup +3.73 ns, hold +0.060 ns); 168 of 168 tests at gate level; a browser playground |
| MarcosAsh | 2 PIO-like cores with deadline registers (Hardcaml) | USB FS RX, 10BASE-T and others; 14 protocols drawn by a public random beacon and written blind | the chip checks a timing certificate before it runs a program, proved; the RTL on an ECP5 FPGA board at 48 MHz, 42 recorded runs | proof-carrying firmware; 48 MHz, 48.9k cells at 66.7 % (setup +1.998 ns, hold +0.053 ns); a 7-minute video and a browser playground |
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
## Where others are ahead, and what to do about it

| gap | who | next step |
|---|---|---|
| protocols written **blind**, by an author who had never seen the chip | tavelarocque (34), MarcosAsh (14) | **18, in two rounds** ([blind/RESULTS.md](blind/RESULTS.md)): drawn from sigrok's catalogue by a public random beacon after each pool was committed, each written by a fresh agent from the docs alone; all 18 pass the model, sigrok and the RTL. Ahead of MarcosAsh, behind tavelarocque |
| **catalogue completeness** (68 of 68) | tavelarocque | 50 of sigrok's decoders now judge 62 waveforms (from 20); the rest of the pin-level catalogue is the next draw's pool |
| **machine-checked equivalence** of the RTL to the ISA (Lean, SAT) | Wirelingo, tavelarocque | the routed netlist against the RTL: partial, 5,111 of 6,852 points proven (75%) ([formal/equiv](../formal/equiv/README.md)); the RTL against the Python model is checked by lockstep simulation, not proved |
| a **live demo** (web lab, video, FPGA board) | Wirelingo, MarcosAsh, tavelarocque | a browser playground runs the golden model in the page ([playground](https://dhruvauppaluri.github.io/Dhruva-Uppaluri-JaneStreetASIC/playground/)) and a [94-second video](https://dhruvauppaluri.github.io/Dhruva-Uppaluri-JaneStreetASIC/playground/splice-demo.mp4) shows USB enumeration decoded by sigrok; **no FPGA run** (MarcosAsh runs its RTL on an ECP5 board) |
| more programs | Wirelingo (96), tavelarocque (113) | the library grows by programs, not silicon: 102 today |
| **timing margin** | MarcosAsh (+1.998 ns at 48 MHz), tavelarocque (+3.73 ns at 40 MHz) | +1.178 ns setup at 48 MHz, slow corner: behind both; hold +0.205 ns, the widest of the three |
| **gate-level coverage** | tavelarocque (168 of 168 in CI) | 98 of 98 in CI: the 31 directed tests and all 67 protocol tests |

## Sources

Repositories (READMEs read 2026-12-20; MarcosAsh and tavelarocque read again that evening): `josusanmartin/wirelingo`,
`tavelarocque/protocol-emulator`, `MarcosAsh/protocol-emulator`,
`dwan-ith/wirespec`. Competition rules:
<https://blog.janestreet.com/protocol-emulator-asic-competition/>.
