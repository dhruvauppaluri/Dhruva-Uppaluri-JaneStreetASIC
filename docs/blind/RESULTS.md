# Blind trial: results

Draw: drand round 6743379 (see README.md, DRAW.txt). Six protocols, each written by a fresh agent from the docs and tools only, judged by sigrok's own decoder and run on the RTL with the golden model in lockstep. **6 of 6 pass all three** (re-verified independently on the model and with sigrok; tests now in the main suite as `blind_*`).

Authors' reports, condensed (including what the docs did not tell them):

## em4100 (PASS model / sigrok / RTL; 5 records, lane 0 + engine, 8 tape bytes)
Doc gaps: engine Manchester polarity (IEEE 1 = low->high) not stated per protocol; engine bit order follows CTRL[0]
(not stated in the engine section); cnt=N/timer=N share IMM with SETL 2 ops (docs say only pop/push/ld);
brdy is an input (in brdy wait pin), not a condition; judge unit="us" for slow protocols; config_lane docstring misplaced.
## rtc8564 (PASS model / sigrok / RTL; 47 records, 1 lane, no engine; 16-byte register file in tape)
Chip is the RTC (I2C target 0xA2): match for address, R/W via SDA branch, ptr sr / tape wr / tape rd, START/STOP
detection by polling. Doc gaps: one input per state (ISEL) -> 2-tick poll for SDA+SCL, so controller SDA hold must be
> ~2 ticks (83 ns) (I2C allows 0; real 400 kHz ~300 ns) - should be documented; rise/fall never fire on a state's first
tick -> edges at state entry are lost (consequence not stated); IMM sharing again. sigrok rtc8564 decoder quirks:
ignores address, crashes on reg > 0x0F, stuck after NACKed address. Not a clock: registers stored, no timekeeping.
## rfm12 (PASS model / sigrok / RTL; 51 records, 2 lanes, 256 B LUT + command log)
Chip is the RFM12 module: lane 0 SPI target (16-bit cmds, status high byte built while nSEL high, tape lut classifies,
FIFO read/write, nIRQ); lane 1 engine NRZ RX at 114.9 kb/s hunting 0x2D + graph checks 0xD4; link RX->TX FIFO.
SCK to 2.4 MHz (3 MHz fails: byte-1 classification ~9 ticks). sigrok rfm12 decoder crashes on Axxx and CExx; no CS
reset. Doc gaps: one ISEL per state (nSEL only checked between commands); rise/fall miss at state entry; engine RX
keeps sampling after last edge until IDLE timeout (phantom bits) -> IDLE trade-off undocumented; sync hunt 8 bits
only; data rate not adopted on chip (host sets BE_PER).
## rc_encode (PASS model / sigrok / RTL; 16 records, 1 light lane (lane 2, 4-lane mode), 12 tape bytes)
PT2262 tri-state words from tape (bit7/bit6 per pin), TE active-low on ui0, rate-free (TA=a-1, TB=2a-1); sync 31a.
sigrok rc_encode (maplin_l95ar) decodes all 12 bits, address, button, sync; a planted wrong bit makes the judge fail.
Found: MY BRIEF was wrong ("41.7 ns per clock" -> 41.7 ns per tick; a clock is 20.8 ns). Judge matching is weak:
case-insensitive substring in order, so short values like "f" or "1" can match inside other lines -> tighten.
IMM sharing (again). Active-low inputs start asserted (Pins.ui starts 0). Light lanes' 4-clock tick not stated where
light lanes are introduced.
## nrf24l01 (PASS model / sigrok / RTL; 44 records, 1 lane, 2 tape pages)
Chip is the nRF24L01's SPI register interface: STATUS on every command byte, command class by branching on MOSI bits
7-5 while it arrives, tape lut -> register pointer, reads/writes tape[ptr++], read-only regs, MISO tri-stated.
21 transactions at 3 MHz SCK; model works to 4 MHz (spec 10 MHz): ~6 clocks per MISO bit after SCK fall (2 sync + 1
edge tick + 1 state entry + 1 output flop). CSN only checked before each byte. Not modelled: STATUS write-1-to-clear,
IRQ/CE, separate FIFOs. Doc gaps: brief's 41.7 ns/clock error; judge t0 level (leave idle after t0); tape lut / ptr sr
use SR after the tick's shift/load (only stated for tape wr); tape read data lands on the next tick even if not an
entry tick; two-input target polling pattern not documented.
