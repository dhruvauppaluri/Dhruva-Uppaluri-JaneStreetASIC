# Splice: a protocol emulator chip with no CPU

*Jane Street protocol emulator ASIC competition. IHP SG13CMOS5L (130 nm) through Tiny
Tapeout, 8×4 tiles, 48 MHz. Dhruva Uppaluri.*

![The routed Splice layout](img/layout.jpg)

*The routed layout. Bottom left: the 512×64 SRAM that holds the state records. Top
right: the 512×32 SRAM that holds the 2 KB tape. The rest is 42.6k standard cells: eight
lanes, two bit engines, the pin router and the host interface.*

**Watch:** a 94-second demo ([splice-demo.mp4](https://dhruvauppaluri.github.io/Dhruva-Uppaluri-JaneStreetASIC/playground/splice-demo.mp4)).
**Try:** the chip's model runs in your browser
([playground](https://dhruvauppaluri.github.io/Dhruva-Uppaluri-JaneStreetASIC/playground/)).

## 1. The idea

The competition asks for one chip that can speak serial protocols, including ones it
was not designed for. The usual answer is a small processor, or PIO-style threads, that
spends instructions on every bit. Splice takes the other corner of the design space:
**a protocol is a state graph, and the chip executes state graphs directly.** There is
no instruction stream. Each SRAM word is one state, and a protocol step is one state
change.

A record (64 bits) says three things:

| part | fields | example |
|---|---|---|
| what to do on entering the state | drive or release up to 4 output slots, load and shift the 8-bit shift register (SR), push or pop a FIFO byte, load a timer or counter, set a flag, measure a bit time, read or write the tape | `pop set 0=0 cnt=8 timer=TA` |
| what to wait for | a timer, a pin level or edge, a FIFO state, the counter, an SR match, the CRC, another lane's flag | `wait timer` |
| where to go | two next states, chosen by a second condition | `if cnt0 goto tx_stop else tx_bit` |

A UART transmitter is four records:

```
tx_idle:  wait txready                                goto tx_start
tx_start: pop set 0=0 cnt=8 timer=TA wait timer       goto tx_bit
tx_bit:   out 0 shift dec timer=TA wait timer         if cnt0 goto tx_stop else tx_bit
tx_stop:  set 0=1 timer=TA wait timer                 if txready goto tx_start else tx_idle
```

![A UART is four states](img/uart.png)

The baud rate is the `TA` register, so the same four records run at any rate. Nothing in
the silicon knows what a UART is; the same lane runs CAN (89 records), a USB device or
an AC'97 link by loading another graph.

**Words used below.** A **lane** is a hardware thread that runs one graph. The
**barrel** shares the record memory among the lanes: lane *i* owns the clocks where a
slot counter equals *i*. A **tick** is one lane step. A **bit engine** is a lane's
clock-rate serializer. The **tape** is a shared 2 KB memory. A **link** moves bytes
from one lane to another.

## 2. The machine

```
            host SPI (ui7 SCK, ui6 MOSI, ui5 CS_n, uo7 MISO)
                 │  registers, FIFOs, records, tape
   record memory 512 x 64 (IHP SRAM)       tape 2 KB (IHP SRAM): tables, frames,
                 │                           register maps, descriptors, captures
   barrel: 2, 4 or 8 slots; a lane touches records and tape only in its own slot
   ┌────────────┬────────────┐  ┌──────────────────────────────────────────┐
   │ lane 0     │ lane 1     │  │ lanes 2-7 (light)                        │
   │ +bit engine│ +bit engine│  │ state graph, tape, links, 16-bit CRC,    │
   │ +CRC-32    │ +CRC-32    │  │ 4-deep FIFOs                             │
   └────────────┴────────────┘  └──────────────────────────────────────────┘
         links: a lane's RX FIFO can feed another lane's TX FIFO
                 │
   pin router (32 slots → 15 pins; push-pull, open-drain, tri-state, invert)
```

**The barrel never stalls a lane.** A lane reads the record memory only when it changes
state, in its own slot, and the data is back before its next slot. So every lane can
change state on every one of its ticks, whatever the other lanes do. A protocol's timing
is its graph's timers and nothing else. This is proved formally (an unbounded proof over
the whole chip, with free host traffic, pins and memory contents; `formal/`), and it is
why eight protocols can run at once without disturbing each other.

**Bit engines separate framing from the wire.** A state graph is good at framing (what
comes next) and too slow for the wire at USB full speed (12 Mb/s, four clocks a bit).
Lanes 0 and 1 each have a bit engine: a serializer and deserializer at the clock rate
with NRZ, NRZI or Manchester coding, bit stuffing, a CRC of up to 32 bits, sync-word
hunting and an NCO or external clock. The graph feeds and reads bytes; the engine does
the bits.

**The tape makes the chip a device.** A 2 KB SRAM shared by all lanes holds lookup
tables, register maps, descriptors and frames. A lane can serve a host on its own: a
1-Wire device that takes part in the ROM search, a SPI NOR flash, an Ethernet PHY's MDIO
registers, an I²C EEPROM, a DMX512 universe sent forever.

**Links bridge protocols.** A lane's RX FIFO can feed another lane's TX FIFO, one byte
a clock, so a UART can drive an I²C controller with no host in the data path.

**Timing you can read off the records.** Every state's duration follows from its
record: `timer=N … wait timer` lasts N+1 ticks. The assembler prints the exact duration
of every state at a given clock (`python3 -m setl.asm prog.setl -t`), and a test checks
the listing against the model to the clock.

## 3. The headline: a USB device with no CPU

Two lanes run USB full speed's chapter 9 as state graphs (`usb_dev.setl` and
`usb_ctl.setl`, 211 records). Lane 0 turns its bit engine around between receive and
transmit, decodes tokens and answers within 2 to 6.5 bit times of the host's end of
packet. Lane 1 parses each SETUP packet from the tape and prepares the answer:
GET_DESCRIPTOR returns min(wLength, length) bytes from a single table lookup,
SET_ADDRESS and SET_CONFIGURATION are acknowledged, and the device-qualifier request
gets the STALL a full-speed device must send.

![USB enumeration decoded by sigrok](img/usb.png)

*The chip enumerating, from the cycle-accurate model (the RTL matches it on every clock),
driven by an independent USB host model in Linux's request order. The packets are
decoded by sigrok's own `usb_packet` decoder. The product string reads "Splice".*

Limits: control endpoint 0 only, single-packet data stages (descriptors under 64
bytes), no retransmission when the host's ACK is lost, and bmRequestType is not checked.

## 4. Flexibility, tested blind

The real question is whether the chip can do protocols nobody wrote for it. 102
programs in 63 families exist ([PROTOCOLS.md](PROTOCOLS.md)), most written after the
layout closed, none needing a gate changed. But a designer writing programs for their own
chip proves little, so Splice was tested **blind**:

* In two rounds, a public random beacon (drand) drew 18 protocols from sigrok's decoder
  catalogue, each round after its pool, count and rules were committed.
* Each protocol was written by a fresh AI agent (Claude) that had only the documents and
  the tools, not the existing programs or tests.
* **All 18 pass** the golden model, sigrok's own decoder and the RTL in lockstep: EM4100
  and EM4305 RFID, RFM12 and nRF24L01 radios, DS1307 and RTC-8564 clocks, PT2262
  remotes, an ADF435x synthesizer, AC'97 at its real 12.288 MHz bit clock, an ADE7758
  meter, ATSHA204A, TCA6408A, MXC6225XU, a Wii Nunchuk, AVR PDI programming, a 93xx
  EEPROM, the Dreamcast Maple Bus and a seven-segment display.

What the authors had to discover went back into the documents between rounds
([blind/RESULTS.md](blind/RESULTS.md)).

## 5. Verification

The design started from an executable specification, a cycle-accurate Python model
(`tools/setl/model.py`). Every test is written once and runs on the model and on the
RTL; on the RTL, **every lane and engine register is compared with the model on every
clock**, not just the pins. Each test drives the chip only through its host port and
pins and checks the pins with a decoder or device model written separately.

| check | what | result |
|---|---|---|
| directed tests | 31 tests of the chip's features | 31 / 31 on the RTL in lockstep |
| protocol library | 67 tests (19 from the blind trial), each against an independent decoder or device | 67 / 67 on the RTL in lockstep; 67 / 67 on the IHP SRAM macro models |
| sigrok | 62 of the library's waveforms decoded by 50 of sigrok's own decoders | 62 / 62 |
| gate level | the routed netlist with the IHP SRAM models | 31 / 31 directed and 67 / 67 protocol tests, in CI |
| random co-simulation | random programs, pins, host traffic, all eight lanes and three barrel widths | 80 seeds, about 11 million clocks, zero mismatches |
| stress | seven receivers swept against senders with a clock error; eight protocols at once | [STRESS.md](STRESS.md) |
| formal | the barrel never stalls a lane (unbounded); UART, SPI and I²C programs (bounded) | proved; the barrel proof's 8-lane non-vacuity witness is found at depth 107 |
| equivalence | routed netlist against the RTL, register by register (Yosys) | partial: 5,111 of 6,852 points proven (75%); the rest is covered by gate-level simulation ([formal/equiv](../formal/equiv/README.md)) |

All of it runs in CI on every push; [SUBMISSION.md](SUBMISSION.md) links the runs.
Details: [VERIFICATION.md](VERIFICATION.md).

## 6. Physical design

| | |
|---|---|
| process | IHP SG13CMOS5L via Tiny Tapeout, 8×4 tiles |
| memories | IHP 512×64 SRAM (records), IHP 512×32 SRAM (tape) |
| logic | 42.6k standard cells, 71 % utilization |
| timing at 48 MHz | setup +1.178 ns at the slow corner (1.08 V, 125 °C; +3.34 ns typical), hold +0.205 ns at the fast corner; the slow corner would run to about 51 MHz |
| sign-off | zero DRC (detailed router and the PDK's KLayout deck), LVS clean, Tiny Tapeout precheck passed; one antenna violation ([PHYSICAL.md](PHYSICAL.md#other-open-items)) |

Eight lanes did not fit at first. What made them fit: one 8-lane core instead of two
cores, a single 512×64 record SRAM with its pin face toward the logic, configuration
registers as clock-gated latches (half the area of flip-flops with hold multiplexers),
hierarchy-first synthesis, and SRAM placement and power stripes that leave the router
room ([PHYSICAL.md](PHYSICAL.md)).

## 7. What it is not, yet

* **Not fabricated.** Everything here is simulation of the RTL, its model and the routed
  layout. The bring-up plan is [BRINGUP.md](BRINGUP.md).
* **No FPGA run.** At least one other entry runs its RTL on an FPGA board; Splice has not.
* **The blind trial is 18 protocols**, eleven of them register-map devices on I²C, SPI,
  Microwire or a 3-wire bus, which exercise the chip less than line codes do.
* **The equivalence proof is partial** (above), so the routed netlist is checked by
  gate-level simulation, not by proof.

## 8. Tools and AI use

Verilog, Python (model, assembler, tests, cocotb), Icarus Verilog, SymbiYosys, Yosys,
LibreLane/OpenROAD, KLayout and sigrok. The design, programs, tests and documents were
developed with Claude (Anthropic) as an AI assistant under the author's direction, and
the blind-trial authors were separate Claude agents. Every result here is reproduced by
the scripts in the repository and by CI.
