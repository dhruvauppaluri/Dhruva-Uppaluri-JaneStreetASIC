# Splice architecture and instruction set

Splice is a protocol emulator for the Jane Street / Tiny Tapeout competition. It does
not run instructions. Each SRAM word is one **state record**: what to do when you enter
a state, what to wait for, and where to go next. A protocol is a small state graph;
changing the protocol means loading a different graph. (The toolchain package and the
RTL modules keep the name of the first generation, `setl`.)

The executable specification is `tools/setl/model.py`. This document describes it, and
the RTL is checked against it on every clock (see `VERIFICATION.md`).

**Words used throughout.** A **record** is one state (64 bits). A **lane** is a hardware
thread that runs one state graph. The **barrel** shares the record memory among the
lanes: lane *i* owns the clocks where the slot counter equals *i*. A **tick** is one lane
step (clk / slots / (DIV+1)). A **bit engine** is a lane's clock-rate serializer. The
**tape** is a shared 2 KB memory for tables and frames. A **link** moves bytes from one
lane's RX FIFO into another's TX FIFO.

## Block diagram

```
            host SPI (ui7 SCK, ui6 MOSI, ui5 CS_n, uo7 MISO)
                 │  registers, FIFOs, records, tape
                 ▼
   ┌──────────────────────────────┐   ┌──────────────────────────┐
   │ record memory 512 x 64       │   │ tape 2 KB (512 x 32)     │
   │ (IHP 512x64 SRAM macro)      │   │ (IHP 512x32 SRAM macro)  │
   └──────────────┬───────────────┘   └────────────┬─────────────┘
                  │ fetch on state change only       │ read/write in the lane's slot
   ┌──────────────▼───────────────────────────────────▼──────────────┐
   │ barrel: 2, 4 or 8 slots; lane i owns the clocks where slot == i  │
   │  lanes 0-1 (full): record, timers, counter, SR, 32-bit CRC,      │
   │                    bit engine, TX FIFO 8, RX FIFO 16             │
   │  lanes 2-7 (light): record, timers, counter, SR, 16-bit CRC,     │
   │                    TX FIFO 4, RX FIFO 4                          │
   │  links: lane g's TX FIFO can be fed from another lane's RX FIFO  │
   └──────────────────────────────────────────────────────────────────┘
         │ 4 output slots per lane          ▲ 32-entry input vector
         ▼                                  │ (pins, outputs, lane flags)
   OMAP pin router (push-pull / open-drain / tri-state / invert) ──► uo[6:0], uio[7:0]
```

## Lanes and timing

* The lanes share one single-port record memory with **registered** read data, which is
  how the IHP macro behaves. A slot counter gives lane *i* the clocks where `slot == i`.
  The barrel is 2, 4 or 8 slots wide (`G_CTRL[1:0]`: `00` lanes 0-1, `01` lanes 0-3,
  `10` lanes 0-7). Light lanes 2-7 run only in the 4- and 8-slot modes.
* A lane only touches memory when it changes state. Its fetch is issued in its own slot, and the
  data comes back in the next clock, which is always before the lane's next slot. **Every lane
  can change state on every one of its ticks**, so timing is fully deterministic: no stalls,
  no arbitration, and no dependence on what the other lanes are doing (proved formally,
  `formal/`).
* A **tick** is one lane step. The tick rate is `clk / (N × (DIV+1))`, where N is the
  barrel width (2, 4 or 8). At the 48 MHz sign-off clock with 2 lanes that is 24 MHz, or
  41.7 ns per tick (16 ticks = one USB low-speed bit). Every lane output leaves the chip
  through a flip-flop, so pins change one clock after the state that sets them,
  glitch-free.
* Every state exit fetches, including a transition back to the same state, which
  re-runs its entry action. The record returns before the lane's next slot, so this
  costs nothing visible and keeps a next-state compare off the fetch path.
* The host gets the memory in any clock where the owning lane isn't fetching.

## The state record (64 bits)

| bits  | field     | meaning |
|-------|-----------|---------|
| 63:55 | `T1`      | next state when BR is true |
| 54:46 | `T0`      | next state when BR is false |
| 45    | `W_INV`   | invert WAIT |
| 44:41 | `W_SEL`   | WAIT condition |
| 40    | `B_INV`   | invert BR |
| 39:36 | `B_SEL`   | BR (branch) condition |
| 35:31 | `ISEL`    | input select (pin conditions, shift-in bit) |
| 30:27 | `OMASK`   | output slots written by the entry action |
| 26:23 | `OVAL`    | values for those slots |
| 22    | `SOUT_EN` | slot `SOUT` ← shift-register out bit |
| 21:20 | `SOUT`    | |
| 19    | `SH`      | shift the shift register |
| 18:17 | `FIFO`    | 0 –, 1 pop TX→SR, 2 push SR→RX, 3 SR←IMM[7:0] |
| 16:15 | `CNT`     | 0 –, 1 decrement, 2 load IMM[7:0], 3 increment |
| 14:13 | `TMR`     | 0 –, 1 load TA, 2 load TB, 3 load IMM |
| 12:11 | `FLAG`    | 0 –, 1 set lane flag, 2 clear lane flag, 3 raise host event |
| 10:9  | `XOP`     | timing learning: 0 –, 1 stopwatch ← 0, 2 TA ← SW, 3 TB ← SW + SW/2 |
| 8:0   | `IMM`     | immediate: **one per record**, shared by `cnt=N`, `timer=N`, `ld N` and every extended op (`tape rd`, `ptr clr`, `crc clr`, `ser`…), so a state can use only one of them |

### What one tick does

On every tick the lane holds one record:

1. **Entry action**, only on the first tick in the state:
   * SR pipeline: **load** (pop or IMM), then take the **out bit** (SR[7] if MSB-first,
     otherwise SR[0]), then **shift** (the new bit comes from `in[ISEL]`).
     `push` sends the post-shift SR to the RX FIFO. Pushing to a full RX FIFO drops the byte
     and sets the lane's overflow flag.
   * Output slots: `OMASK`/`OVAL` are applied first, then `SOUT` takes the out bit.
   * The counter, timer and flag ops are applied.
   * **Stopwatch** `SW` (16-bit, per lane) counts ticks and saturates at 0xFFFF. `XOP=1` clears it.
     `XOP=2/3` write the lane's own **TA** / **TB** registers from it (`TB` gets 1.5 × SW). A
     program can therefore measure a bit time on the line and adopt it, which is how on-chip
     auto-baud works (`programs/uart_rx_autobaud.setl`). The host can read the learned value back.
2. **Timer:** if this tick did not load it, the timer decrements towards 0.
3. **Conditions** see the values *after* this tick's action. If **WAIT** holds, the lane moves to
   `BR ? T1 : T0`. Otherwise it stays, and later ticks run no action.

So `timer=N … wait timer` makes the state last N+1 ticks. Without a wait, a state takes one tick.

### Conditions (`W_SEL` / `B_SEL`, each with an invert bit)

| # | name | true when |
|---|------|-----------|
| 0 | `always` | always |
| 1 | `timer` | timer == 0 |
| 2 | `cnt0` | counter == 0 |
| 3 | `txready` | TX FIFO not empty |
| 4 | `rxfull` | RX FIFO full |
| 5 | `pin` | `in[ISEL]` high |
| 6/7/8 | `rise`/`fall`/`edge` | `in[ISEL]` changed since the previous tick *in this state* (never on the entry tick: an edge that lands as the state is entered is lost, so where the input may already have moved, wait on the level with `wait pin` / `wait !pin`) |
| 9 | `edge_or_timer` | edge, or timer == 0 (timeouts) |
| 10 | `match` | `((SR ^ MATCH) & MASK) == 0` |
| 11 | `bit` | SR out-end bit |
| 12 | `hflag` | host flag for this lane |
| 13 | `crcok` | CRC register == residue (after this tick) |
| 14 | `ones` | ones-run counter == run length (bit stuffing) |
| 15 | – | reserved (false) |

### Input vector (`ISEL`)

| index | source |
|-------|--------|
| 0–7 | `ui[0..7]` (2-flop synchronised) |
| 8–15 | `uio[0..7]` (2-flop synchronised) |
| 16–22 | `uo[0..6]`: the chip's own outputs, read back one clock late (registered), for lane-to-lane links on chip |
| 24–27 | lane flags 0–3, for lane-to-lane synchronisation |
| 30 / 31 | constant 0 / 1 |

**One input per state.** `ISEL` feeds the shift-in bit *and* every pin condition
(`pin`, `rise`, `fall`, `edge`, `edge_or_timer`) of the state, for both the wait and
the branch. Two consequences: a state that shifts a constant (`in zero shift`,
`in one shift`) cannot also wait on a pin, so split it into two states; and a
target that must watch two inputs at once (SCL and SDA, SCK and CS) polls them in
alternate states (see *Programming patterns* below).

### Outputs

Each lane drives 4 **output slots**. The per-lane `OMAP` registers route each slot to a pin
(`uo0-6` or `uio0-7`). Each mapping can be **open-drain** (0 drives low, 1 releases) and/or
**inverted**. SPI CPOL is just an inverted SCK mapping. A `uio` mapping can also be
**tri-state** (OMAP bit 7): the slot drives the data and the lane's next slot (k+1 mod 4)
is the output enable. `programs/spi_target.setl` uses this to release MISO whenever CS is
high, so the target can share a MISO line with other devices. The `uo` pins have no
output enable in Tiny Tapeout, so a signal that must be released has to use a `uio` pin.
If several slots map to the same pin, their values (and enables) are OR-ed.

### CRC / LFSR and bit-stuffing assist

Each lane has a programmable CRC/LFSR and a ones-run counter: 16 bits on the light
lanes 2-7, up to 32 bits on lanes 0-1 (width in page 2's CRCW, the upper bytes at page 2
`0x80 + 8g`). They are
configured by `CTRL` and the per-lane registers at `0xA0 + 8·lane` (POLY, INIT,
RESIDUE, CRC; little-endian 16-bit; CRC can be read and written).

* `CTRL[1]` enables the CRC. On every `shift` it takes one bit: the shifted-out bit, or
  the input bit when `CTRL[2]` is set. `CTRL[3]` selects shift-left (MSB-first
  polynomials); otherwise it shifts right (reflected polynomials, e.g. 0xA001 for
  CRC-16/MODBUS and USB).
* `CTRL[6:4]` sets the run length (0 = off). The counter counts consecutive 1 bits on the
  same bit source, or with `CTRL[7]` consecutive *identical* bits of either polarity.
  `ones` becomes true when the counter reaches the length (USB: 6 ones; HDLC: 5 ones;
  CAN: 5 identical).
* `ld` with IMM[8] set is a special form: `crc lo` (SR ← CRC[7:0]), `crc hi`,
  `crc clr` (CRC ← INIT) and `ones clr` (records an inserted stuff bit of the opposite
  polarity: it ends a run of 1s, or starts a new run of identical bits); `crc nlo` /
  `crc nhi` load the *complemented* CRC byte and freeze the CRC until the next `crc clr`
  (USB, HDLC/PPP).

A reflected CRC shifts its own low byte out to the old high byte, so a transmitter
appends the CRC with `crc lo` twice. A receiver that passes the CRC bytes through the
unit ends with the CRC at the residue: `crcok` (`programs/modbus_tx.setl` /
`modbus_rx.setl`).

## Host interface

The host interface is an SPI target (mode 0, MSB first, SCK ≤ clk/16) on `ui7`/`ui6`/`ui5`/`uo7`.

Lanes 0-1 have an 8-entry TX FIFO and a 16-entry RX FIFO; lanes 2-7 have 4 and 4.

Program memory is single-ported and the lanes come first: a host memory access uses a
clock in which no lane fetches. While every lane is changing state on every tick there is
no such clock. A memory write that cannot be placed before the next byte arrives is
**dropped and reported**: HOSTERR[0] is set and `Setl.load_image()` raises `HostError`.
A read byte that is not ready in time sets HOSTERR[1]. Stop the lanes (`RUN = 0`) to
reprogram them reliably; writes into a running program work only when the lanes leave
free clocks (`test_host_write_while_lanes_busy`).

| byte 0 | then |
|--------|------|
| `0x00` WREG (`|0x20` no auto-increment) | reg address, data… |
| `0x40` RREG | reg address, dummy… (data is returned during the following bytes) |
| `0x80` WMEM | addr[11:8], addr[7:0] (byte address, word = addr>>3, byte 0 = bits 63:56), data… |
| `0xC0` RMEM | addr[11:8], addr[7:0], dummy… |

### Registers

The lane *L* registers are at `L*0x10 + r`: lanes 0-3 on register page 0, lanes 4-7 at
the same addresses on page 1 (the command byte's bits [1:0] select the page; see Host
pages below):

| r | name | |
|---|------|-|
| 0 | CTRL | [0] MSB-first shift, [1] CRC on, [2] CRC/run bit = input, [3] CRC shifts left, [6:4] run length, [7] runs of identical bits |
| 1,2 | START | first state (9 bits) |
| 3 | DIV | tick divider (DIV+1) |
| 4,5 / 6,7 | TA / TB | 16-bit timer reload values |
| 8–B | OMAP0–3 | [4:0] pin (0–6 uo, 8–15 uio, other = none), [5] open-drain, [6] invert, [7] tri-state (uio only; enable = next slot) |
| C | OUTINIT | slot values loaded at start |
| D,E | MATCH, MASK | for the `match` condition |
| F | FIFO | write: push TX. Read: pop RX (popped only when the host clocks the byte) |

Global registers:

| addr | name | |
|------|------|-|
| 0x80 | G_CTRL | [1:0] barrel width: `00` 2 lanes, `01` 4, `10` 8 |
| 0x81 | RUN | [3:0] lanes 0-3 (page 1: lanes 4-7; page 2 `0xC0` RUNALL: all eight); a 0→1 transition restarts that lane at START (lanes started together start in lock-step) |
| 0x82/83 | ID / VERSION | 0x5E / 0x02 (the first generation: 0x01) |
| 0x84 | EVENTS | [3:0] events, [7:4] lane flags (page 1: lanes 4-7) |
| 0x85 | HFLAG | host flags (`hflag` condition) |
| 0x86 | HOSTERR | [0] a program-memory write was lost, [1] a memory read byte came too late, [2] a memory access is still pending; writing 1s clears [1:0] |
| 0x88+L | STATUS | [2:0] TX level, [5:3] RX level (both saturate at 7), [6] event, [7] overflow; writing 1s clears [7:6] |
| 0xC0+2L | LEVEL | [4:0] TX level (0–8 on lanes 0-1, 0–4 on lanes 2-7), [6] event, [7] overflow |
| 0xC1+2L | RXLEVEL | [4:0] RX level (0–16 on lanes 0-1, 0–4 on lanes 2-7) |
| 0x8C+L / 0x90+L / 0x94+L / 0x98 | PC / SR / CNT / PC[8] | debug |
| 0xA0+8L … +7 | POLY, INIT, RESIDUE, CRC | CRC unit, bits [15:0], little-endian (CRC is read/write; lanes 0-1's bits [31:16] are on page 2) |

## Memory build options (`src/setl_mem.v`)

| define | memory | use |
|--------|--------|-----|
| `SETL_IHP_SRAM` | 1 × `RM_IHPSG13_1P_512x64_c2_bm_bist` (512 words; the tape is a `RM_IHPSG13_1P_512x32_c2_bm_bist`) | target silicon |
| `SETL_SIM_FULLMEM` | 512-word behavioural array | RTL simulation / FPGA |
| *(none)* | 64-word flip-flop array | stock Tiny Tapeout flow fallback |

## Configuration registers (`src/setl_cfg.v`)

The ~1,300 host-written configuration bits (lane control, start, divider,
OMAP, OUTINIT, MATCH/MASK, CRC polynomial/init/residue, links, tape bases and
the bit engines' settings) are `setl_cfg` registers. In the chip
(`SETL_CFG_LATCH`) each is one integrated clock gate (`lgcp`) and a latch per
bit instead of a flip-flop and a hold multiplexer per bit: the gate opens the
latches for the high phase of the clock after the host's write strobe, so a
write takes effect in the same clock as a flip-flop's would. That is safe
because the host's write address and data are registers that hold for many
clocks around the strobe; `src/setl.sdc` makes the latch D pins false paths.
Simulation and formal use the equivalent flip-flop form; the gate-level
simulation runs the latch form. TA/TB stay flip-flops (the lane writes them).
Each lane also forms its own read byte, and the core ORs the eight.

## Example: UART transmitter (complete program)

```
tx_idle:  wait txready                                goto tx_start
tx_start: pop set 0=0 cnt=8 timer=TA wait timer       goto tx_bit
tx_bit:   out 0 shift dec timer=TA wait timer         if cnt0 goto tx_stop else tx_bit
tx_stop:  set 0=1 timer=TA wait timer                 if txready goto tx_start else tx_idle
```

That is four 64-bit words. The baud rate is the `TA` register, so the same program runs at
any rate.

---

# Eight lanes, the tape, the bit engines and links

The sections above describe one lane and the page-0 registers. This part covers what
the eight-lane chip adds around them. Design rationale: [DESIGN.md](DESIGN.md).

## Lanes and the barrel

* **Eight lanes, one core.** The barrel is 2, 4 or 8 slots wide: `G_CTRL[1:0]`
  (page 0) = `00` lanes 0-1, `01` lanes 0-3, `10` lanes 0-7. Tick = clk / N / (DIV+1).
  Records and tape are touched only in a lane's own slot, so the no-stall
  argument (and the formal proof) is unchanged.
* **Full lanes 0-1** (NFULL = 2; lanes 2-3 are light): bit engine, CRC up to 32 bits, 8-deep TX and 16-deep RX FIFO.
  **Light lanes 2-7**: state graph, tape and links, 16-bit CRC, 4-deep FIFOs.
  Light lanes run only in 4- or 8-slot mode, so their tick is at least 4 clocks (83 ns at 48 MHz).
* `RUNALL` (page 2, 0xC0) starts or stops all eight lanes in one clock.

## Host pages

The command byte's bits [1:0] select a page.

| page | registers | memory |
|---|---|---|
| 0 | the lane map above, lanes 0-3 (and the globals) | records (byte address, as before) |
| 1 | the same map for lanes 4-7 (RUN, HFLAG, STATUS, LEVEL, CRC... of lanes 4-7) | — |
| 2 | bit engines, links, tape and wide-CRC registers, below | tape (byte address 0-2047) |

Write-only now (the read mux would cost more than it is worth): CTRL, OMAP,
OUTINIT, MATCH, MASK, POLY, INIT, RESIDUE, and the bit-engine configuration.
START, DIV, TA, TB (including values learned on chip), the live CRC, FIFOs,
levels and status still read back.

### Page 2

Lane *g* (0-7) at `0x10*g`:

| r | name | |
|---|---|---|
| 0 | BE_CTRL | [0] EN [1] RX [3:2] code: 0 NRZ, 1 NRZI, 2 Manchester [4] STUFF [5] DIFF (slot 1 = ¬slot 0) [6] SE0 [7] HUNT (read back) |
| 1 | BE_CTRL2 | [1:0] clock: 0 NCO, 1 external rising, 2 external falling; [2] CLKOUT on slot 1; [3] idle line level; [4] CRC bytes complemented |
| 2,3 | BE_PER | bit period − 1, in clocks |
| 4 | BE_ISEL | RX data input (an `in_vec` index; SE0 also reads ISEL+1) |
| 5 | BE_CSEL | external clock input |
| 6,7 | BE_SYNC, BE_SMASK | RX: the sync pattern that ends the hunt |
| 8 | BE_CRCSKIP | RX: bytes after sync before the CRC window opens (USB: 1, the PID) |
| 9 | BE_IDLE | RX: end of frame after IDLE×16 clocks without an edge (0 = off) |
| A | LINK | [3] enable [2:0] source lane: its RX FIFO feeds this lane's TX FIFO |
| B | TAPE | [2:0] PBASE (pointer page) [6:4] LBASE (lookup-table page) |
| C,D | PTR | 11-bit tape pointer (read/write) |
| E | CRCW | CRC width − 1 (reset 15) |
| F | BE_STAT | [0] BRDY [1] BEND [2] synced [3] overrun / dropped `ser` [4] stuff error; write 1s to clear [4:3] |

`0x80 + 8g`: POLY[31:16], INIT[31:16], RESIDUE[31:16], CRC[31:16] (lanes 0-1).
`0xC0` RUNALL, `0xC1` ID2 (0x52), `0xC2` events of all lanes, `0xC3` flags of
all lanes, `0xC4` barrel mode.

## Inputs

`in_vec` gains three per-lane entries: 23 = the flag of the partner lane (g ^ 4),
28 = **brdy** (TX: holding register empty; RX: a byte is ready), 29 = **bend**
(TX: drained, line idle; RX: end of frame). Flags 24-27 are those of the lane's
own group of four; a lane can read its own flag as an input, which makes it a
one-bit mode register (`flag set` … `in flag0 if pin …`). `brdy` and `bend` are
inputs, not conditions: select them and test the pin, e.g. `in brdy wait pin`.

## New ops

All use the `ld` slot with IMM[8] set (so one per state, and not with
pop/push/ld); IMM[7:0] selects the op. Assembler syntax in `tools/setl/asm.py`.

| op | IMM | effect |
|---|---|---|
| `crc b2`, `crc b3`, `crc nb2`, `crc nb3` | 0x106/07/0E/0F | SR ← CRC bytes 2, 3 (complemented forms freeze the CRC) |
| `tape rd` | 0x110 | SR ← tape[PTR] at the lane's next tick; PTR++ |
| `tape wr` | 0x111 | tape[PTR] ← SR (after this tick's shift); PTR++ |
| `ptr sr`, `ptr clr` | 0x112/13 | PTR ← {PBASE, SR} / {PBASE, 0} |
| `tape lut` | 0x114 | SR ← tape[{LBASE, SR}] at the next tick |
| `cnt sr`, `sr cnt` | 0x115/16 | CNT ← SR / SR ← CNT |
| `ser`, `ser raw`, `ser clr`, `ser crc` | 0x120-23 | engine holding register ← SR, tagged data / raw / raw-and-restart-CRC / next CRC byte |
| `ser pop`, `ser popraw`, `ser popclr` | 0x124-26 | the same, straight from the TX FIFO |
| `des`, `des push`, `des tape` | 0x128-2A | the engine's RX byte → SR / RX FIFO / tape[PTR++] |
| `be on`, `be off`, `stuff on`, `stuff off`, `be rx`, `be tx` | 0x130-35 | engine control (a lane op wins over a host write in the same clock) |

A tape read returns in the clock after the lane's slot, so it is always ready by
the lane's next tick: the next state sees the byte in SR. The byte lands on that
next tick even if the lane is still waiting in the same state, so `tape rd` with
a wait is a prefetch. `tape lut`, `ptr sr`, `cnt sr` and `tape wr` all use SR
*after* this tick's load and shift. The pointer only moves forward (`++`) or to
{PBASE, SR} / {PBASE, 0}: to revisit a byte, rebuild the pointer from SR. A `ser` with the
holding register full is dropped and sets BE_STAT[3].

## Bit engine (lanes 0-1)

Runs every clock, independently of the lane's ticks, while EN is set (held in
reset while EN is clear). While it is on it owns the lane's CRC and run counter.

**TX** (NCO): a byte in the holding register starts the line on the next clock.
Each bit lasts PER+1 clocks. At each bit boundary the engine sends, in order of
priority: the next end-of-packet phase (SE0, SE0, idle level, when SE0 is set), a
stuff bit (when STUFF is set and the run counter has reached the run length),
the next data bit, or nothing (the line goes to the idle level). Manchester (IEEE
802.3: 1 = low→high) flips at mid-bit; PER+1 should be even. Slot 0 is the line;
with DIFF slot 1 is its complement (both low in SE0); with CLKOUT slot 1 is a bit
clock (high in the second half). Tags: data bytes go through the CRC; raw bytes
don't; `clr` bytes are raw and restart the CRC from INIT; a `crc` token sends the
next CRC byte (the low byte for reflected CRCs, the top byte of an 8/16/24/32-bit
register for MSB-first CRCs), complemented with BE_CTRL2[4].

**RX**: NRZ/NRZI: the first edge starts the receiver; it samples at mid-bit and
resynchronises (PER/2) on every edge. Manchester: edges in the first 3/4 of a bit
are boundary edges and are ignored; the next edge is a mid-bit edge and its
direction is the bit. Stuff bits are removed (a wrong one sets BE_STAT[4]). With
HUNT, bits go into a window until (window ^ SYNC) & SMASK = 0; then bytes are
assembled, and the CRC restarts from INIT after CRCSKIP bytes. End of frame: SE0
on ISEL and ISEL+1, or IDLE×16 clocks without an edge. External-clock mode
samples ISEL on each selected edge of CSEL (TX shifts on them).

Bit order in both directions (and the order bits enter the HUNT window) follows
the lane's `CTRL[0]`, as for the state graph. The sync hunt is 8 bits; a longer
sync word (RFM12's 2D D4) is checked by the state graph on the bytes that
follow. With IDLE ending a frame, the receiver keeps sampling the idle line
until the timeout: a short IDLE ends frames quickly but limits the longest run
of identical bits in the payload, while a long one can append a partial byte
of idle bits. Choose IDLE just above the longest run the protocol allows.


## Links

Each clock, lane *g* with LINK enabled takes one byte from its source's RX FIFO
into its own TX FIFO if the source has one, *g* has room, and the host is not
pushing *g* or popping the source in that clock. If several lanes name one
source, the lowest-numbered gets it.

## Pin router

`OMAP[7]` + `OMAP[5]` (tri-state + open-drain bits together) = tri-state with
slot 3 as the output enable (USB: D+ and D- on slots 0 and 1, enable on slot 3).

## Programming patterns and pitfalls

Collected from the [blind trial](blind/RESULTS.md), where fresh authors wrote 18
protocols from these documents alone. Each item is something an author had to
discover.

* **One immediate per state.** `cnt=8` and `tape rd` cannot share a state; nor
  can `timer=N` and `ptr clr`. Split the state, or move one op into the
  previous state.
* **One input per state.** See *Input vector* above. To watch two inputs (an I²C
  or SPI target watching its clock and its select or data line), poll them in
  two alternating states; each input is then seen every 2 ticks, so the other
  side must hold a line for more than 2 ticks (83 ns at 48 MHz with 2 lanes)
  after a clock edge. Real 400 kHz I²C controllers hold SDA for about 300 ns,
  well above that.
* **Edges at state entry.** `rise`/`fall`/`edge` never fire on the entry tick.
  Prefer level waits wherever the input may already have changed.
* **Throughput of target modes.** Each received clock edge costs about 2 clocks
  of input synchronisation, a tick to see it and a tick to enter the next
  state, plus the output flop. A software SPI target therefore runs to about
  clk/12-clk/16 (3-4 MHz at 48 MHz); the blind nRF24L01 runs at 3 MHz, the
  RFM12 at 2.4 MHz.
* **Unwritten tape.** A prefetching `tape rd` after the last byte of a table
  reads one byte beyond it. On silicon that byte is discarded, but tests should
  write it so the IHP SRAM model (which starts as X) stays defined.
* **Rate-free programs.** Put bit times in `TA`/`TB` (or constants) rather than
  counting ticks in states, so one program runs at any rate the host sets.

Found in round 2 of the trial (twelve more protocols):

* **`bit` looks at the out end, not at the bit just received.** With MSB-first
  shifting, a received bit enters SR[0] while `bit` tests SR[7], so a target cannot
  branch on the bit it just shifted in (an I²C R/W bit, a Microwire opcode bit).
  Branch on the pin in the sampling state instead (`in sda if pin ...`). `match`, by
  contrast, sees SR after the shift.
* **A state re-entered runs its entry action again.** A polling loop that goes back
  through a state with `set` re-applies it every pass. If another state changed the
  same slot in between, the pin glitches for a tick (the blind 93xx EEPROM released
  DO for one tick this way). Put `set` only in states entered once per level.
* **Up to 4 pins change in the same clock.** A lane's slots change together; two
  lanes never change in the same clock, and which lane moves first depends on the
  barrel phase when RUN was written. A wide parallel bus (seven-segment) must
  tolerate a one-clock skew: the blind program steps through a pattern no digit uses.
* **Several lanes may drive one pin.** Slots mapped to the same pin are OR-ed, values
  and enables. Open-drain slots of two lanes on one pin make a wired-AND bus (the
  blind Maple Bus host and device share SDCKA/SDCKB); a second lane holding a pin
  high gates another lane's carrier (the blind EM4305 reader).
* **Random reads without moving the pointer.** `tape lut` reads tape[{LBASE, SR}]
  and leaves PTR alone. With LBASE = PBASE it reads the lane's own data page at
  random (a bulk copy, or a register read while PTR stays on another).
* **The pointer runs over the whole tape.** `PTR++` carries across pages (11
  bits); it does not wrap within the PBASE page.
* **The CRC unit follows the lane's bit order** (`CTRL[0]`), and `CTRL[2]` (CRC fed
  by the input bit) is fixed per lane. An LSB-first CRC over an MSB-first bus
  (ATSHA204A) cannot be computed from the wire; a lane that both receives and sends
  can check a received CRC by replaying the stored bytes through the unit.
* **Halting.** `wait never` (condition 15) parks a lane for good.
* **Bit engine, external clock.** A byte loaded while the engine is idle starts
  at once, not on the next clock edge, and an engine that runs dry restarts the
  same way: load the first byte while the external clock is stopped (the blind
  AC'97 controller loads both engines while RESET# holds BIT_CLK), or one byte
  ahead (the blind ADE7758 loads a dummy byte), and never let it run dry
  mid-frame. From an external clock edge to the pin takes 4 clocks (83 ns at
  48 MHz): 2 synchroniser flops, the engine, the output flop.
* **Bit engine, clock out.** With CLKOUT the clock idles low, has its rising edge
  at mid-bit (SPI mode 0) and is gapless while bytes are fed back to back; the high
  phase is PER/2+1 clocks, so an odd PER gives a symmetric clock.
* **Full-duplex SPI targets** need both full lanes: one engine receives, the other
  transmits, and a link carries bytes between them. Toggling `be off` / `be on` at
  chip select realigns the receiver's byte boundary.
* **Host tape writes while lanes run** are granted in any clock in which no lane
  touches the tape; one that cannot get such a clock in time is dropped and sets
  HOSTERR[0], so check it. Several blind tests update a register file on the tape
  while their target runs, with HOSTERR clear.

