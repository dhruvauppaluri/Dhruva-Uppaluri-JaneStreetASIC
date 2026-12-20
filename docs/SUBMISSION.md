# Splice in five minutes (for the judges)

In the order the competition weighs things. Every claim links to its evidence.

## 1. Flexibility: protocols it was not designed for

Splice has no fixed protocol logic and no CPU. A protocol is a state graph in
SRAM (one 64-bit record per state) that one of eight lanes executes; loading
a different graph makes it a different protocol. Most of the 90 programs in
[PROTOCOLS.md](PROTOCOLS.md) were written after the layout closed, and none
of them changed a gate. Examples of protocols with nothing built for them: DMX512, LIN with auto-baud, 1-Wire
(both sides), HDMI-CEC, ARINC 429, MIL-STD-1553, DALI, SENT, Qi, USB Power
Delivery (both ways), ISO 7816, NMEA 0183, DCC. How a protocol is written:
[TUTORIAL.md](TUTORIAL.md); the instruction set: [ARCHITECTURE.md](ARCHITECTURE.md).

**Tested blind.** A public random beacon (drand) drew six protocols from sigrok's
catalogue after the pool and the rules were committed: EM4100 RFID, the RFM12 and
nRF24L01 radios, the DS1307 and RTC-8564 clocks, and PT2262 remote codes. Each was
written by a fresh author who had only the documents and tools. **All six pass** the
golden model, sigrok's own decoder and the RTL in lockstep ([blind/RESULTS.md](blind/RESULTS.md)).
Several are the device itself, not a controller: the DS1307 keeps time on a second lane.

## 2. Protocols demonstrated

90 programs, 51 families, each with a test that drives the chip only through
its host port and pins and checks the pins with an independent decoder or
device model ([VERIFICATION.md](VERIFICATION.md)). Twenty-seven of those waveforms
are also judged by **sigrok's own protocol decoders**, which this project did
not write: 27 of 27 pass ([SIGROK.md](SIGROK.md)). The stretch goals are all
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
  the IHP SRAM macro models (all 48 protocol tests pass), and on the **routed
  gate-level netlist** (all 40 protocol tests written before the blind trial pass).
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

Not fabricated. The blind trial is six protocols; the leading entries ran
14 and 34 ([COMPETITION.md](COMPETITION.md)). Formal
equivalence of the RTL to the model is not proved; the evidence is lockstep
simulation and random co-simulation.
