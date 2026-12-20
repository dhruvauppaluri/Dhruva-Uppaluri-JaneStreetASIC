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
committed. Each was written by a fresh author who had only the documents and tools.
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
  its bit engine around between receive and transmit and answers 3 to 6 bit
  times after the host's end of packet; another parses each SETUP from the
  tape. sigrok's USB decoders read the whole enumeration back.
* **The chip becomes the device**, served from the tape with no host: a
  1-Wire device in the ROM search, a SPI flash, an MDIO PHY, an I²C EEPROM, a
  DHT22, an SSI encoder, a smart card's ATR, a LIN responder that re-learns the
  bit rate from every header; it can also learn an I²C device by listening and
  then become it.
* **Eight protocols at once**, bridged on chip by links (UART into I²C with
  no host in the data path).
* **Counters without counters**: the per-lane CRC unit doubles as a parity
  LFSR, an XOR accumulator, a byte-boundary ring and an LFSR whose residue ends
  a DMX512 frame or an I²S loop of any length ([README](../README.md)).

## 4. How it was designed and verified

* An executable specification first: the cycle-accurate golden model
  (`tools/setl/model.py`), compared with the RTL on **every clock of every
  test**, every lane and engine register, not just the pins.
* Tests written once, run on the model (seconds) and on the RTL, again with
  the IHP SRAM macro models (all 67 protocol tests), and on the **routed
  gate-level netlist** (the 40 protocol tests written before the blind trial).
* Exact timing read off the records: `asm -t` lists every state's duration,
  checked against the model to the clock (`test/test_timing_model.py`).
* Stress: every receiver swept against a sender with a clock error
  ([STRESS.md](STRESS.md); the sweep found and fixed a weak MIL-STD-1553
  receiver, ±1.5 % to ±8.5 %), and eight protocols at once.
* Constrained-random co-simulation (80 seeds, about 11 million clocks, zero
  mismatches), formal proofs that the barrel never
  stalls a lane and of the UART/SPI/I²C programs ([VERIFICATION.md](VERIFICATION.md)),
  and an instruction-set coverage report ([COVERAGE.md](COVERAGE.md)).
* Physical design closed in the full 8×4 slot: 38.6k cells and two SRAMs at
  65 % utilization, zero DRC, LVS clean, timing met at all corners at 48 MHz,
  Tiny Tapeout precheck passing in CI ([HANDOFF.md](HANDOFF.md)).

## 5. Tools and AI use

Verilog, Python (model, assembler, tests, cocotb), Icarus, SymbiYosys,
LibreLane/OpenROAD, KLayout, sigrok. The design, programs, tests and
documents were developed with Claude (Anthropic) as an AI assistant under the
author's direction; every result here is reproduced by the scripts in the
repository and by CI.

## What it is not (yet)

Not fabricated. The blind trial is 18 protocols; the leading entry ran 34
([COMPETITION.md](COMPETITION.md)). Formal
equivalence of the RTL to the model is not proved; the evidence is lockstep
simulation and random co-simulation.
