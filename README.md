# Splice: a protocol emulator chip with no CPU

Splice is my entry to the Jane Street protocol emulator ASIC competition: IHP 130 nm
through Tiny Tapeout, in an 8×4 tile, at 48 MHz.

![The routed Splice layout](docs/img/layout.jpg)

**Watch** the [94-second demo](https://dhruvauppaluri.github.io/Dhruva-Uppaluri-JaneStreetASIC/playground/splice-demo.mp4) ·
**try** the chip's model in your browser ([playground](https://dhruvauppaluri.github.io/Dhruva-Uppaluri-JaneStreetASIC/playground/)) ·
**judges**: start with [docs/SUBMISSION.md](docs/SUBMISSION.md), then the
[write-up](docs/WRITEUP.md).

The competition asks for a chip that speaks serial protocols, including ones it was not
designed for. Most entries put small CPUs or PIO-style threads on the chip and spend
instructions on every bit. Splice has no CPU. **A protocol is a state graph in SRAM, one
64-bit record per state, and eight hardware lanes execute those graphs directly.**
Adding a protocol means writing a program, not changing the silicon.

![Splice block diagram](docs/img/splice.svg)

| word | meaning |
|---|---|
| record | one state, 64 bits: what to do on entry, what to wait for, which of two states is next |
| lane | a hardware thread that runs one state graph; there are eight |
| barrel | how the lanes share the record memory: lane *i* owns the clocks where a slot counter equals *i* (2, 4 or 8 slots), so no lane can stall another |
| tick | one lane step: clk / slots / (DIV+1) |
| bit engine | a serializer at the clock rate on lanes 0-1: NRZ/NRZI/Manchester, bit stuffing, CRC up to 32 bits |
| tape | a shared 2 KB memory for tables, register maps, descriptors and frames |
| link | moves bytes from one lane's RX FIFO into another lane's TX FIFO |

## A UART is four states

```
tx_idle:  wait txready                                goto tx_start
tx_start: pop set 0=0 cnt=8 timer=TA wait timer       goto tx_bit
tx_bit:   out 0 shift dec timer=TA wait timer         if cnt0 goto tx_stop else tx_bit
tx_stop:  set 0=1 timer=TA wait timer                 if txready goto tx_start else tx_idle
```

The baud rate is the `TA` register. The same lane runs CAN (89 records), an AC'97 link
or a USB device by loading another graph. `python3 -m setl.asm prog.setl -t` prints
every state's exact duration, read off its record.

## What it does

- **102 programs in 63 protocol families** ([docs/PROTOCOLS.md](docs/PROTOCOLS.md)): UART
  with auto-baud, SPI, I²C, 1-Wire, CAN, LIN, USB low and full speed, 10BASE-T, JTAG, SWD,
  DMX512, MIDI, ARINC 429, MIL-STD-1553, HDMI-CEC, USB Power Delivery, WS2812, infrared
  and more. Most were written after the layout closed; none changed a gate.
- **It enumerates as a USB device with no CPU.** Two lanes run USB full speed's chapter 9
  as state graphs: one answers tokens on its bit engine, the other parses each SETUP
  from the tape. An independent USB host model enumerates it in Linux's request order,
  and sigrok's decoders read the packets back.
- **The chip is the device, with no host in the loop.** From the tape: a 1-Wire device
  in the ROM search, a SPI NOR flash, an Ethernet PHY's MDIO registers, an I²C EEPROM, a
  DHT22, an SSI encoder, a LIN responder that relearns the bit rate from every header,
  a DMX512 universe refreshed forever. It can also learn an I²C device by listening and
  then become it.
- **Eight protocols at once**, one per lane, timing unaffected by the others; and
  separately, **bridges on chip** through links (UART into I²C with no host in the data
  path).
- **Written blind.** In two rounds, a public random beacon drew 18 protocols from
  sigrok's catalogue after each pool and its rules were committed; each was written by a
  fresh AI agent that had only these documents and the tools. **All 18 pass**
  ([docs/blind/RESULTS.md](docs/blind/RESULTS.md)).

![USB enumeration decoded by sigrok](docs/img/usb.png)

## How it is checked

Every test drives the chip only through its host port and pins and checks the pins with
a decoder or device model written separately. On the RTL, the cycle-accurate golden
model (`tools/setl/model.py`) runs alongside and **every lane and engine register is
compared on every clock**.

| | result |
|---|---|
| directed tests | 31 / 31 on the RTL in lockstep |
| protocol library (67 tests, 19 from the blind trial) | 67 / 67 on the RTL in lockstep, and again on the IHP SRAM models |
| sigrok's own decoders | 62 waveforms judged by 50 decoders: 62 / 62 |
| gate level (routed netlist) | 31 / 31 directed tests and 67 / 67 protocol tests, in CI |
| constrained-random co-simulation | 80 seeds, about 11 million clocks, zero mismatches |
| formal | the barrel never stalls a lane: unbounded proof, with an 8-lane witness that it is not vacuous |

Details and the CI runs: [docs/SUBMISSION.md](docs/SUBMISSION.md) and
[docs/VERIFICATION.md](docs/VERIFICATION.md).

## It fits

The full Tiny Tapeout flow completes in the 8×4 tile: 42.6k cells at 71 % utilization
beside two SRAM macros, zero DRC (detailed router and the PDK's KLayout deck), LVS clean,
the precheck passing; one antenna violation is left
([docs/PHYSICAL.md](docs/PHYSICAL.md#other-open-items)). Timing at 48 MHz: setup +1.178 ns at the slow corner (1.08 V, 125 °C; +3.34 ns typical), hold +0.205 ns at the fast corner. How it was made routable:
[docs/PHYSICAL.md](docs/PHYSICAL.md).

The chip has not been fabricated; nothing here has run on silicon or an FPGA yet. The
[bring-up plan](docs/BRINGUP.md) says how it will be tested.

## Documents

| | |
|-|-|
| **Judges: start here** (five minutes, in the competition's order) | [docs/SUBMISSION.md](docs/SUBMISSION.md) |
| **The write-up** | [docs/WRITEUP.md](docs/WRITEUP.md) |
| Protocol library (every program, its size, its tests) | [docs/PROTOCOLS.md](docs/PROTOCOLS.md) |
| Blind trial: 18 protocols written from the documents alone | [docs/blind/RESULTS.md](docs/blind/RESULTS.md) |
| Architecture and the state-record format | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Add a protocol | [docs/TUTORIAL.md](docs/TUTORIAL.md) |
| Verification; waveforms judged by sigrok; stress | [VERIFICATION](docs/VERIFICATION.md) · [SIGROK](docs/SIGROK.md) · [STRESS](docs/STRESS.md) |
| Why this design; how it compares | [docs/DESIGN.md](docs/DESIGN.md) · [docs/COMPETITION.md](docs/COMPETITION.md) |
| Physical design, and how to rerun it | [docs/PHYSICAL.md](docs/PHYSICAL.md) |
| Bring-up plan; learn-and-impersonate demo | [docs/BRINGUP.md](docs/BRINGUP.md) · [docs/DEMO.md](docs/DEMO.md) |
| Status and run history | [docs/STATUS.md](docs/STATUS.md) |
| The first generation, SETL 1 (history) | [docs/WRITEUP_SETL1.md](docs/WRITEUP_SETL1.md) |

Code: the assembler, golden model and host driver are in `tools/setl/` (the toolchain
keeps the first generation's name, `setl`); programs in `programs/`; RTL in `src/`;
tests in `test/`; formal proofs in `formal/`.

## Running the tests

```sh
cd test && make                          # all directed and protocol tests, RTL + model in lockstep
python -m pytest test_protocols_model.py # the protocol library on the golden model alone (about 5 minutes)
make COCOTB_TEST_MODULES=test_random     # constrained-random co-simulation
python sigrok_judge.py                   # the library's waveforms judged by sigrok (needs sigrok-cli or Docker)
PYTHONPATH=../tools python3 -m setl.catalog > ../docs/PROTOCOLS.md   # regenerate the catalogue
```

## License

Built from the [Tiny Tapeout IHP Verilog template](https://github.com/TinyTapeout/ttihp-verilog-template);
template files keep their Apache-2.0 notices. The IHP SRAM simulation models in
`test/ihp_sram/` are copies of the IHP Open PDK models (Apache-2.0, © IHP PDK Authors).
Everything else is MIT; see `LICENSE`.
