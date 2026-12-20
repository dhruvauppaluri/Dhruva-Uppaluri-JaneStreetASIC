# Blind trial: results

**Six of six pass.** The protocols were drawn by drand round 6743379 from a pool of 55
sigrok decoders that Splice had no program for ([README.md](README.md),
[DRAW.txt](DRAW.txt)); the pool, the rule and the procedure were committed before the
round existed. Each protocol was then written by a fresh author: an AI agent that had
not seen this project's development, given only the repository's documents and tools
and a short brief naming the protocol. It wrote the program and its test, and had to
pass three judges it did not control:

1. the **golden model**, with the test's own checks;
2. **sigrok's own decoder** for that protocol, reading the test's waveform (this
   project did not write those decoders);
3. the **RTL**, with the golden model compared on every clock (every lane and
   engine register; any difference fails the test).

I then re-ran all three myself. The tests now run in every CI build as part of the
protocol suite (`blind_*`): on the model, on the RTL in lockstep, on the IHP SRAM
macro models and under sigrok.

| protocol | what the chip is | records | lanes | sigrok values | RTL (simulated) |
|---|---|---:|---|---:|---|
| [EM4100](../../programs/blind/em4100.setl) | a 125 kHz RFID tag (RF/64 and RF/32, Manchester) | 5 | lane 0 + its bit engine | 2 + 3 | pass (1.8 ms + 0.8 ms) |
| [RTC-8564](../../programs/blind/rtc8564.setl) | the clock chip's I²C register interface (0xA2) | 47 | 1 | 21 | pass (2.0 ms) |
| [RFM12](../../programs/blind/rfm12.setl) | the radio module: SPI control port + FSK receiver | 51 | 2 (one with the bit engine) | 52 | pass (2.8 ms) |
| [rc_encode](../../programs/blind/rc_encode.setl) | a PT2262 remote-control encoder | 16 | 1 light lane | 30 | pass (6.4 ms) |
| [nRF24L01](../../programs/blind/nrf24l01.setl) | the radio's SPI register interface | 44 | 1 | 32 | pass (2.6 ms) |
| [DS1307](../../programs/blind/ds1307.setl) | the clock chip itself, **keeping time** | 92 | 2 | 25 | pass (8.6 ms) |

Every author made the chip *be the device*, not a controller talking to one. Two
authors also tested the tests: the RTC-8564 author ran three deliberately broken
programs and saw each fail, and the rc_encode author changed one expected value and
saw the sigrok judge fail.

## What each author built

**EM4100.** The 64-bit frame (9 header ones, 10 rows of 4 data bits with even parity,
column parity, a stop bit) sits on the tape as 8 bytes; the lane feeds them to its bit
engine, which sends them in Manchester at the tag's data rate, frame after frame.
Five records.

**RTC-8564.** An I²C target that checks its address with `match`, takes the register
pointer from the first data byte (`ptr sr`), stores written bytes (`tape wr`) and
serves reads (`tape rd`) with auto-increment, and detects a repeated START or a
STOP in the middle of any byte. The test also checks that a foreign address is not
acknowledged.

**RFM12.** Two lanes. Lane 0 is the SPI target for 16-bit commands, with the status
word ready from the first clock edge. It classifies each command through a tape lookup
table and serves the receive FIFO, the transmit register and the FIFO reset. Lane 1 receives
the over-the-air bitstream on its bit engine, hunts the 2D D4 sync, and a link carries
the payload into lane 0's FIFO.

**rc_encode.** PT2262 code words (12 tri-state pins plus sync) from the tape, repeated
while the active-low TE input is held and finished cleanly on release. The program
contains no rate: the host sets the oscillator period `a` in TA/TB, so it runs at a real
remote's a = 350 µs as well as the test's 25 µs.

**nRF24L01.** The radio's register file on two tape pages, with reset values,
multi-byte addresses, read-only registers and the TX/RX payload commands. The command
class is decided by branching on MOSI while the command byte is still arriving.

**DS1307.** Lane 0 is the I²C target (with START/STOP detection that tolerates a
near-zero hold time). Lane 1 is the clock: every half second it drives the SQW/OUT pin,
and once a second it counts BCD seconds, minutes and hours (24 h) through a tape
table, unless the clock-halt bit is set. With DIV = 255 and TA = 46874 it is
exactly 1 Hz at 48 MHz.

## Limits the authors reported

None of these stopped a protocol; each is a limit of the emulation, recorded so a
reader can judge it.

* **Target speed.** A software SPI target answers about 6 clocks after each SCK edge.
  So the nRF24L01 target runs to 4 MHz (the real part: 10 MHz), the RFM12 to 2.4 MHz, and
  the DS1307's I²C target to a 3 MHz SCL, far above I²C's 400 kHz.
* **One input per state.** An SPI target sees chip select only between bytes, so an
  aborted byte is not noticed until the next one.
* **Not modelled.** nRF24L01: write-1-to-clear STATUS bits, IRQ/CE, separate TX and RX
  FIFOs. DS1307: date rollover, 12-hour mode, the RS rate bits, a read snapshot.
  RTC-8564: timekeeping (it stores and serves its registers). RFM12: the chip cannot
  derive its bit rate from the `C6xx` command; the host sets `BE_PER`.
* **sigrok's decoders.** sigrok's own decoders constrained some tests. The rfm12 decoder crashes on the
  frequency (`Axxx`) and sync-pattern (`CExx`) commands. The rtc8564 decoder ignores the
  address and stalls after a NACK. So those waveforms leave them out.

## What the documents did not tell them, and what changed

The point of a blind trial is to find out whether the documents are enough. They
were: no author needed help. Some rules had to be discovered by assembling, reading
the model or failing a test. Those are now written down, mostly in
[ARCHITECTURE.md, *Programming patterns and pitfalls*](../ARCHITECTURE.md#programming-patterns-and-pitfalls):

| found by | what was missing | now |
|---|---|---|
| EM4100, RTC-8564, rc_encode, DS1307 | one immediate per record: `cnt=N`, `timer=N`, `ld` and every SETL 2 op share it | stated in the record format and the pitfalls |
| RTC-8564, RFM12, nRF24L01, DS1307 | one input per state; a two-input target must poll, so the other side must hold a line for more than 2 ticks | new paragraph under *Input vector*, and a pattern |
| RTC-8564, RFM12 | an edge that lands as a state is entered is lost | stated in the conditions table |
| EM4100 | the bit engine's bit order follows the lane's `CTRL[0]`; `brdy`/`bend` are inputs, not conditions | stated in the engine and input sections |
| RFM12 | the receiver samples the idle line until IDLE ends the frame; the sync hunt is 8 bits | the engine section explains the IDLE trade-off |
| nRF24L01, DS1307 | `tape lut`/`ptr sr`/`cnt sr` see SR after the tick's shift; a `tape rd` byte lands even without a state change; the pointer only moves forward; a lane can read its own flag | stated with the new ops |
| rc_encode | light lanes run only in 4- or 8-slot mode (tick ≥ 4 clocks) | stated where light lanes are introduced |
| rc_encode, nRF24L01 | my brief said "41.7 ns per clock" (it is per tick; a clock is 20.8 ns); the judge's starting levels at `t0` | the judge's docstring |
| rc_encode | the sigrok judge matched expected values as substrings, so a bit "f" could match inside "off" | whole-word matching |

After the trial, the IHP SRAM-model run found one more thing. rc_encode's program
prefetches one tape byte past its 12-byte table, which its sync step discards. That is
harmless on silicon, but the macro model's unwritten memory is X. The test now writes that
byte; the program is unchanged.
