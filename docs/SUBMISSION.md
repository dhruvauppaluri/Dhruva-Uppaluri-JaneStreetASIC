# Splice in five minutes (for the judges)

In the order the competition weighs things. Every claim links to its evidence.

## 1. Flexibility: protocols it was not designed for

Splice has no fixed protocol logic and no CPU. A protocol is a state graph in
SRAM (one 64-bit record per state) that one of eight lanes executes; loading
a different graph makes it a different protocol. Most of the 102 programs in
[PROTOCOLS.md](PROTOCOLS.md) were written after the layout closed, and none
of them changed a gate. Examples of protocols with nothing built for them: DMX512, LIN with auto-baud, 1-Wire
(both sides), HDMI-CEC, ARINC 429, MIL-STD-1553, DALI, SENT, Qi, USB Power
Delivery (both ways), ISO 7816, NMEA 0183, DCC. How a protocol is written:
[TUTORIAL.md](TUTORIAL.md); the instruction set: [ARCHITECTURE.md](ARCHITECTURE.md).

**Tested blind, twice.** In two rounds a public random beacon (drand) drew 18
protocols from sigrok's catalogue, each round after its pool, count and rule were
committed. Each was written by a fresh AI agent that had only the documents and
tools.
**All 18 pass** the golden model, sigrok's own decoder and the RTL in lockstep
([blind/RESULTS.md](blind/RESULTS.md)). Most make the chip the device itself: a
DS1307 that keeps time, an AC'97 controller at the real 12.288 MHz bit clock, a
Dreamcast Maple Bus host and controller sharing one bus, an ATSHA204A, a Wii
Nunchuk. What the authors had to discover went back into the documents between
rounds, and round 2's authors had fewer surprises.

## 2. Protocols demonstrated

102 programs, 63 families, each with a test that drives the chip only through
its host port and pins and checks the pins with an independent decoder or
device model ([VERIFICATION.md](VERIFICATION.md)). Sixty-two of those waveforms
are also judged by **50 of sigrok's own protocol decoders**, which this project
did not write: 62 of 62 pass ([SIGROK.md](SIGROK.md)). The stretch goals are all
there: USB low and full speed (TX, RX, and a full device), 10BASE-T (TX, RX,
link pulses), plus JTAG, SWD, PS/2 and CAN (TX, RX and ACK).

## 3. What the architecture makes possible

* **It enumerates as a USB device with no CPU** (`usb_device`): one lane turns
  its bit engine around between receive and transmit and answers within 2 to 6.5
  bit times of the host's end of packet; another parses each SETUP from the tape.
  An independent host model enumerates it in Linux's request order. sigrok's
  `usb_request` decoder reads the requests back up to the string descriptors (it
  stops at the device-qualifier STALL); its `usb_packet` decoder shows the STALL and
  SET_CONFIGURATION that follow ([WRITEUP.md](WRITEUP.md#3-the-headline-a-usb-device-with-no-cpu)).
* **The chip becomes the device**, served from the tape with no host: a
  1-Wire device in the ROM search, a SPI flash, an MDIO PHY, an I²C EEPROM, a
  DHT22, an SSI encoder, a smart card's ATR, a LIN responder that re-learns the
  bit rate from every header; it can also learn an I²C device by listening and
  then become it.
* **Eight protocols at once**, one per lane, each decoded independently
  (`eight_at_once`); and, separately, **bridges on chip** through links (UART into
  I²C with no host in the data path, `bridge_uart_i2c`).
* **Counters without counters**: the per-lane CRC unit doubles as a parity
  LFSR, an XOR accumulator, a byte-boundary ring and an LFSR whose residue ends
  a DMX512 frame or an I²S loop of any length ([README](../README.md)).

## 4. How it was designed and verified

* An executable specification first: the cycle-accurate golden model
  (`tools/setl/model.py`), compared with the RTL on **every clock of every
  test**, every lane and engine register, not just the pins.
* Tests written once, run on the model and on the RTL, again with the IHP SRAM
  macro models (all 67 protocol tests), and on the **routed gate-level netlist**
  (all 31 directed and all 67 protocol tests, in CI). The evidence table below links the CI runs.
* Exact timing read off the records: `asm -t` lists every state's duration,
  checked against the model to the clock (`test/test_timing_model.py`).
* Stress: seven receivers swept against a sender with a clock error
  ([STRESS.md](STRESS.md); the sweep found and fixed a weak MIL-STD-1553
  receiver, ±1.5 % to ±8.5 %), and eight protocols at once.
* Constrained-random co-simulation (80 seeds, about 11 million clocks, zero
  mismatches), formal proofs that the barrel never stalls a lane (with an
  8-lane witness that the proof is not vacuous) and of the UART/SPI/I²C programs (bounded)
  ([VERIFICATION.md](VERIFICATION.md)), an equivalence check of the routed netlist
  against the RTL (partial: 5,111 of 6,852 points proven, [formal/equiv](../formal/equiv/README.md)), and an instruction-set coverage report
  ([COVERAGE.md](COVERAGE.md)).
* Physical design closed in the full 8×4 slot: 42.6k cells and two SRAMs at
  71 % utilization, zero DRC, LVS clean, Tiny Tapeout precheck passing in CI,
  one antenna violation left ([PHYSICAL.md](PHYSICAL.md#other-open-items));
  timing at 48 MHz: setup +1.178 ns at the slow corner (1.08 V, 125 °C; +3.34 ns typical), hold +0.205 ns at the fast corner ([PHYSICAL.md](PHYSICAL.md)).

**Evidence.** Every row is a CI job on commit [`56a48c3`](https://github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC/commit/56a48c3).
Later commits change no RTL, layout setting or test:

| what | where it runs | result | run |
|---|---|---|---|
| 31 directed tests, RTL + model in lockstep | `test` / rtl (directed) | 31 / 31 (+ random co-simulation) | [50794675257](https://github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC/actions/runs/50794675257) |
| 48 library tests, RTL + model in lockstep | `test` / rtl (protocols) | 48 / 48 | [50794675257](https://github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC/actions/runs/50794675257) |
| 19 blind-trial tests, RTL + model in lockstep | `test` / rtl (blind) | 19 / 19 | [50794675257](https://github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC/actions/runs/50794675257) |
| the same 67 on the IHP SRAM macro models | `test` / rtl (ihp-protocols, ihp-blind) | 67 / 67 | [50794675257](https://github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC/actions/runs/50794675257) |
| directed tests on the 64-word fallback memory | `test` / rtl (small-mem) | 18 / 18 (5 need 512 words) | [50794675257](https://github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC/actions/runs/50794675257) |
| the library on the golden model; timing listings | `test` / model | 83 / 83 | [50794675257](https://github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC/actions/runs/50794675257) |
| 62 waveforms judged by 50 sigrok decoders | `test` / model | 62 / 62 | [50794675257](https://github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC/actions/runs/50794675257) |
| GDS, precheck, timing at three corners | `gds` / gds, precheck, timing | setup +1.178 / hold +0.205 ns | [50794675365](https://github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC/actions/runs/50794675365) |
| gate level: directed tests, routed netlist | `gds` / gl_test | 31 / 31 | [50794675365](https://github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC/actions/runs/50794675365) |
| gate level: the protocol library | `gds` / gl_protocols | 67 / 67 | [50794675365](https://github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC/actions/runs/50794675365) |
| formal (barrel and program proofs) | `formal` | pass | [50794675397](https://github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC/actions/runs/50794675397) |

## 5. Tools and AI use

Verilog, Python (model, assembler, tests, cocotb), Icarus, SymbiYosys,
LibreLane/OpenROAD, KLayout, sigrok. How AI tools were used is described in the
[write-up](WRITEUP.md#8-tools-and-ai-use). Every result here is reproduced by the
scripts in the repository and by CI.

## What it is not (yet)

* **Not fabricated, and not run on an FPGA.** Everything is simulation of the RTL, its
  model and the routed layout.
* **Timing margin**: met at 48 MHz at every corner, with +1.178 ns of setup slack at the slow
  corner (MarcosAsh reports +1.998 ns at the same clock); 19 cell inputs and 34 tape-SRAM
  input pins are above their transition limits there.
* **The blind trial is 18 protocols**; the leading entry ran 34
  ([COMPETITION.md](COMPETITION.md)), and eleven of Splice's 18 are register-map
  devices on I²C, SPI, Microwire or a 3-wire bus.
* **Proofs**: equivalence of the RTL to the Python model is not proved (the evidence
  is lockstep simulation and random co-simulation); the routed netlist against the RTL:
  partial (5,111 of 6,852 points proven); the open points are latch D inputs and lane and
  host control state that four-step induction does not close.
