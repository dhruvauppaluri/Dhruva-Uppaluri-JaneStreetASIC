# Splice: a protocol emulator chip with no CPU

Splice is my entry to the Jane Street protocol emulator ASIC competition: IHP 130 nm
through Tiny Tapeout, in an 8×4 tile.

![Splice block diagram](docs/img/splice.svg)

The competition asks for a chip that speaks serial protocols, including ones it was not
designed for. Most entries put small CPUs or PIO-style threads on the chip and spend
instructions on every bit. Splice has no CPU. A protocol is a **state graph** in SRAM, one
64-bit record per state, and eight hardware lanes execute those graphs directly on a
barrel that never stalls. Two lanes add a **bit engine** (a programmable SERDES at the
clock rate: NRZ/NRZI/Manchester, bit stuffing, CRC up to 32 bits, clock recovery), all
lanes share a 2 KB **tape** (tables, register maps, frames, captures), and **links** let
any lane feed another, so protocols are bridged on chip. Adding a protocol means writing
a program, not changing the silicon.

## What it does

- **102 programs in 63 protocol families**, catalogued in
  [docs/PROTOCOLS.md](docs/PROTOCOLS.md): UART (8N1, parity, auto-baud), Modbus RTU,
  MIDI, IrDA SIR, DMX512, LIN, SPI, I²C, SMBus/PMBus with PEC on chip, 1-Wire, USB low and full speed, 10BASE-T (with link pulses),
  CAN (a full node: frames out, and in with de-stuffing, CRC-15 and the ACK), JTAG, SWD, PS/2, WS2812, Manchester, NEC and RC-5 infrared, DCC, Wiegand, ARINC 429,
  MIL-STD-1553, HDMI-CEC, MDIO, I²S, SENT, DHT22, HDLC/AX.25, NMEA 0183 (checksum on
  chip), USB Power Delivery (BMC, 4b5b, both ways), Qi wireless power, ISO 7816 smart card,
  74HC595/165 shift registers, TM1637, RC servo and PPM, stepper STEP/DIR, quadrature, HX711, SSI and DALI;
  and, written blind, EM4100 and EM4305 RFID, RFM12 and nRF24L01 radios, DS1307 and RTC-8564 clocks,
  PT2262 remotes, an ADF435x synthesizer, the AC'97 audio link, an ADE7758 energy meter, ATSHA204A,
  TCA6408A, MXC6225XU, a Wii Nunchuk, AVR PDI programming, a 93xx EEPROM, the Dreamcast Maple Bus
  and a seven-segment display.
- **New protocols can be written from the documents alone.** In a [blind trial](docs/blind/RESULTS.md)
  of two rounds, a public random beacon drew 18 protocols from sigrok's catalogue after each pool and
  its rules were committed. Each was written by a fresh author who had only these documents and the
  tools. **All 18 pass** the golden model, sigrok's own decoder and the RTL in lockstep. Among them is
  a DS1307 that keeps time on a second lane. What the authors had to discover is now in the
  [architecture guide](docs/ARCHITECTURE.md#programming-patterns-and-pitfalls).
- **It enumerates as a USB device with no CPU.** Two lanes run USB full speed's
  chapter 9 as state graphs: one turns its bit engine around between receive and
  transmit and answers tokens 3 to 6 bit times after the host's end of packet; the
  other parses each SETUP from the tape and prepares the answer (GET_DESCRIPTOR
  with min(wLength, length) from a single table lookup, SET_ADDRESS,
  SET_CONFIGURATION, STALL). An independent USB host model enumerates it the way
  Linux does, on the RTL.
- **The chip becomes the device, with no host in the loop.** Served from the tape: a
  1-Wire device that takes part in the ROM search, a SPI NOR flash (JEDEC ID, READ,
  FAST READ), an Ethernet PHY's MDIO registers, an I²C EEPROM, a DHT22 sensor, an SSI
  absolute encoder, a LIN responder that re-learns the bit rate from every sync field, a
  DMX512 universe refreshed forever, an I²S sample loop, HDLC and 10BASE-T frames. It
  can also learn an I²C device by listening and then become it.
- **Counters without counters.** The per-lane CRC unit doubles as a 1-bit parity LFSR
  (parity UART, ARINC 429, PS/2, MIL-STD-1553), an SMBus PEC, a running XOR (DCC's error byte), an
  8-step ring that marks byte boundaries, and a free-running LFSR whose residue ends a
  DMX512 frame or an I²S loop after any length, so the lane's one counter stays free.
- **Verified the same way every time.** Each protocol test drives the chip only through
  its host port and pins, checks the pins with an independent decoder or device model,
  and runs on the RTL with the golden model compared on every clock (every lane and
  engine register): 31 directed tests, 67 protocol-library tests including the 19 from the
  blind trial (all run on the IHP SRAM models too, the first 40 on the routed gate-level
  netlist, and **62 waveforms judged by 50 of sigrok's own decoders**), constrained-random
  co-simulation (80 seeds, about 11 million clocks on all eight lanes, zero mismatches),
  [stress sweeps](docs/STRESS.md) of every receiver's tolerance to clock error, and formal
  proofs that the barrel never stalls a lane.
- **Timing you can read off a listing.** `python3 -m setl.asm prog.setl -t` prints every
  state's exact duration, read off its 64-bit record (ticks, clocks and time at a given clock),
  and `--path` totals a bit or a frame; a test checks the listing against the model to the clock.
- **Try it in a browser.** The [playground](https://dhruvauppaluri.github.io/Dhruva-Uppaluri-JaneStreetASIC/playground/) ([source](docs/playground/index.html)) runs the golden model in
  the page (Pyodide): pick a protocol, edit its state graph, data or timers, and see the pins, an
  independent decode and the timing listing.
- **It fits.** The full Tiny Tapeout flow completes in the 8×4 tile: zero DRC errors
  (detailed router and the PDK's KLayout deck), LVS clean, timing met at all three corners
  at 48 MHz, 38.6k cells at 65 % utilization beside two SRAM macros, and the routed
  netlist passes the directed tests at gate level. How it was made routable:
  [docs/HANDOFF.md](docs/HANDOFF.md).

The chip has not been fabricated; nothing here has run on silicon yet. The
[bring-up plan](docs/BRINGUP.md) says how it will be tested when it returns.

## Documents

| | |
|-|-|
| **Judges: start here** (five minutes, in the competition's order) | [docs/SUBMISSION.md](docs/SUBMISSION.md) |
| Protocol library (every program, its size, its tests) | [docs/PROTOCOLS.md](docs/PROTOCOLS.md) |
| Waveforms judged by sigrok's own decoders | [docs/SIGROK.md](docs/SIGROK.md) |
| Blind trial: 18 protocols written from the documents alone | [docs/blind/RESULTS.md](docs/blind/RESULTS.md) |
| **Playground: run the chip's model in your browser** | [dhruvauppaluri.github.io/Dhruva-Uppaluri-JaneStreetASIC/playground/](https://dhruvauppaluri.github.io/Dhruva-Uppaluri-JaneStreetASIC/playground/) |
| Stress: tolerance to clock error, eight protocols at once | [docs/STRESS.md](docs/STRESS.md) |
| Instruction-set coverage of the library | [docs/COVERAGE.md](docs/COVERAGE.md) |
| How it compares with the other entries | [docs/COMPETITION.md](docs/COMPETITION.md) |
| Why this design, and the field it competes in | [docs/SETL2.md](docs/SETL2.md) |
| Architecture and the state-record format | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Add a protocol in 15 minutes | [docs/TUTORIAL.md](docs/TUTORIAL.md) |
| Verification | [docs/VERIFICATION.md](docs/VERIFICATION.md) |
| Physical design, and how to rerun it | [docs/HANDOFF.md](docs/HANDOFF.md) |
| Learn-and-impersonate demo | [docs/DEMO.md](docs/DEMO.md) |
| Hardware bring-up plan | [docs/BRINGUP.md](docs/BRINGUP.md) |
| Status and run history | [docs/STATUS.md](docs/STATUS.md) |
| The first generation (SETL 1, submitted on `main`) | [docs/WRITEUP.md](docs/WRITEUP.md) |

Code: assembler, golden model and host driver in `tools/setl/` (the state-graph engine
keeps the name SETL); programs in `programs/`; RTL in `src/`; tests in `test/`; formal
proofs in `formal/`.

## Running the tests

```sh
cd test && make                          # all directed and protocol tests, RTL + model in lockstep
python -m pytest test_protocols_model.py # the protocol library on the golden model alone (fast)
make COCOTB_TEST_MODULES=test_random     # constrained-random co-simulation
PYTHONPATH=../tools python3 -m setl.catalog > ../docs/PROTOCOLS.md   # regenerate the catalogue
```

## License

Built from the [Tiny Tapeout IHP Verilog template](https://github.com/TinyTapeout/ttihp-verilog-template);
template files keep their Apache-2.0 notices. The IHP SRAM simulation models in
`test/ihp_sram/` are copies of the IHP Open PDK models (Apache-2.0, © IHP PDK Authors).
Everything else is MIT; see `LICENSE`.
