# Verification

There are three independent views of correctness. They meet at one artifact: the
64-bit state record.

## 1. Golden model in lockstep (every RTL test)

`tools/setl/model.py` is a cycle-accurate Python model of the core: the barrel, lanes,
FIFOs, pin router and synchronisers. The cocotb harness (`test/harness.py`) runs it in
**lockstep with the RTL**. On every clock it:

* replays into the model the host strobes the RTL actually produced (register writes, FIFO
  pops, granted memory writes). This means the SPI shell is exercised for real, not modelled;
* steps the model with the same pin inputs;
* compares all 15 lane-driven outputs, the output enables, the slot counter, every internal
  register of all eight lanes (`pc`, `valid`, `pending`, `first`, `timer`, `cnt`, `sr`,
  `slot_val`, `flag`, the stopwatch `sw`, `crc`, `ones`, `crc_hold`, `run_bit`, the tape
  pointer `ptr`, `tload`) and every register of the two bit engines (17 of them: shifters,
  phase counters, holding registers, sync and end-of-frame state, error flags).

Any divergence is reported at the cycle where it starts, not when it reaches a pin.

## 2. Independent protocol models (directed tests, `test/test.py`)

The test benches in `test/bfm.py` know nothing about SETL. They implement the
protocols from their specifications:

| test | checks |
|------|--------|
| `test_id_regs_mem` | ID/version, register readback, program memory write/readback, byte-granular writes |
| `test_uart_tx` | 7 bytes including 0x00/0xFF, TX FIFO refilled while sending |
| `test_uart_rx_and_loopback_lane` | 3 lanes at once in 4-lane mode: RX from the test bench, TX, and a second RX lane listening to the TX lane through the on-chip output readback |
| `test_spi_modes` | SPI controller, **all four modes**, full duplex, multi-byte frame with CS held |
| `test_uart_autobaud` | the lane learns 40 and then 26 ticks/bit from a calibration character, receives at each rate, and the learned TA is read back |
| `test_spi_target` | SPI **target** role: a 3-byte full-duplex exchange driven by a test-bench controller |
| `test_spi_target_shared_bus` | the SPI target on a tri-state `uio` MISO: MISO is driven only while CS is low (checked every clock), and another device can pull the shared line while the target is deselected |
| `test_host_write_while_lanes_busy` | lanes that change state on every tick leave the memory no free clock: a program write is dropped, **reported** in HOSTERR and raised as `HostError`, and lands once the lanes stop |
| `test_host_single_byte_while_lanes_busy` | a single-byte write that cannot be placed shows as pending (HOSTERR[2]) and completes when the lanes stop |
| `test_i2c_target` | the chip as an I²C **target**: writes, pointer write + repeated START + read with ACK/NACK, wrong address ignored |
| `test_i2c_controller_and_target_on_one_chip` | lane 0 is the controller and lane 1 the target, on the same open-drain pins, so the chip talks to itself through its pads (512-word memory only) |
| `test_ws2812` | LED bit stream decoded by pulse width; exact high times |
| `test_ps2_rx` | PS/2 keyboard frames (start, data, odd parity, stop) clocked by the device |
| `test_jtag_idcode` | JTAG adapter against a full 16-state TAP model: reset, walk to Shift-DR, read a 32-bit IDCODE, return to Run-Test/Idle with the exact TCK count |
| `test_learn_and_impersonate` | **learn, then impersonate**, swept over three bus rates (half periods of 300, 166 and 42 clocks: 80–570 kHz at the 48 MHz sign-off clock). Each has a random bus-to-barrel phase, random host-service delays in the capture and serve loops, and controller timing jitter. An MCU model talks to a sensor model while lane 0 sniffs. The host learns a register-device model, the sensor is unplugged, and the chip is reprogrammed as a host-served target. The MCU's traffic gets identical answers. Then a **held-out session** (other pointers, crossing reads, a one-byte write, an absent address that must be NACKed), driven by a second controller with different timing, is compared against answers recorded from the real sensor. The sweep caught an SCL/SDA sampling race in the I²C programs, which is now fixed. |
| `test_modbus_crc` | MODBUS RTU on three lanes: lane 0 appends CRC-16 on chip (matches the standard `01 03 00 00 00 0A → C5 CD` vector), lane 1 receives over the on-chip readback and checks the CRC, lane 2 flags a corrupted frame |
| `test_usb_ls_tx` | USB low-speed DATA0 (with forced bit stuffing), ACK handshake, and empty DATA1. An independent decoder does NRZI, un-stuffing, SYNC, PID, CRC-16 and EOP, and asserts that **every transition lies exactly on the bit grid** (512-word memory only) |
| `test_usb_ls_48mhz` | USB low-speed at the exact 1.5 Mb/s of the 48 MHz build (2 lanes, DIV=0, 16 ticks per bit): the independent decoder checks every edge on the 32-clock grid, and an on-chip receiver lane decodes the same packets and checks the CRC (512-word memory only) |
| `test_usb_ls_loopback` | USB LS TX lane → RX lane through the on-chip readback: clock recovery, NRZI, un-stuffing, CRC check; data packets and a handshake (512-word memory only) |
| `test_can_tx` | CAN 2.0A frames at 500 kbit/s against a real-time receiver that de-stuffs, checks the bit grid and the CRC-15, and drives the ACK slot; stuffing in the ID and data fields; a frame with no ACK raises the host event (512-word memory only) |
| `test_swd_read_dpidr` | SWD against a debug-port model: line reset, JTAG-to-SWD switch, DPIDR read with ACK=OK, data and parity |
| `test_manchester` | the tutorial's protocol: Manchester line coding decoded independently, with every edge on the half-bit grid |
| `test_i2c_eeprom` | I²C controller write, pointer set, 3-byte read with ACK/NACK, **clock stretching**, NACK on a wrong address raising a host event, and the rest of the transaction discarded |

`test/test_setl2.py` adds eight directed tests of the eight-lane chip, also in lockstep:

| test | checks |
|------|--------|
| `test_setl2_registers_and_tapes` | register pages 0-2, the tape written and read by the host and by lanes |
| `test_eight_lanes_at_once` | all eight lanes started in one clock (RUNALL) on the 8-slot barrel |
| `test_usb_full_speed` | USB full-speed TX and RX on the bit engines at four clocks a bit, against an independent decoder |
| `test_usb_fs_rx_clock_recovery` | the full-speed receiver against a test-bench transmitter with ±1-clock bit jitter, and a corrupted packet |
| `test_ethernet_10base_t` | 10BASE-T TX and RX against an independent Manchester decoder and `zlib.crc32` |
| `test_link_bridge_hostless` | a UART-to-UART bridge through a link, with no host in the data path |
| `test_i2c_learn_and_become` | the chip learns an I²C device into the tape by listening, then becomes it, with no host |
| `test_identify_protocol` | four lanes test four UART rates and lane 0's engine hunts a Manchester sync on the same wire; exactly one hypothesis matches |

The 31 directed tests run on the RTL with the 512-word memory (`make`); on the 64-word
fallback memory (`make SETL_MEM=small`) 18 of the 23 in `test.py` run and the five
marked "512-word memory only" are skipped. They are designed to run on the gate-level
netlist (`GATES=yes`), where the lockstep model is switched off automatically.

## 2b. The protocol library (`test/protocols.py`)

Every program added for Splice has a test in `test/protocols.py`, written once and
run two ways: on the golden model alone (`pytest test/test_protocols_model.py`, about five
minutes for all of them) and on the RTL under cocotb with the golden model in lockstep
(`test_protocols.py`, part of the default `make`). A test is a generator that drives
the chip through `test/protobench.py`: host operations, device models written as
generators (a 1-Wire master and devices, a PS/2 host, an HX711, a SPI controller...),
and a logic analyzer that records every pin change. Transmitters are checked after the
fact by decoders in `test/protodec.py` that work on those edge lists and share nothing
with the programs (UART with parity, DMX512, LIN, NEC, DCC, Wiegand, ARINC 429,
MIL-STD-1553, HDMI-CEC, MDIO, I²S, SENT with its CRC-4, HDLC with NRZI, de-stuffing and
the X.25 FCS, Manchester).

| test | checks |
|---|---|
| `uart_parity` | 8E1 and 8O1 on light lanes: parity bits on the wire, a corrupted parity bit raising the receiver's event |
| `dmx512` | a 300-slot universe from the tape, break and MAB lengths, continuous refresh, and the on-chip receiver's capture equal to the source |
| `lin_bus` | commander and responder on one open-drain bus; a published response, a frame for another node, and a testbench commander 9 % slow that the responder follows (learned TA read back) |
| `onewire_controller` | reset/presence, READ ROM against a device model, the Maxim CRC-8 equal to 0 on chip |
| `onewire_device` | the chip as a device: READ ROM, MATCH ROM + READ SCRATCHPAD, silence when another ROM is matched, and the ROM search finding it beside a second device |
| `ir_nec` | an NEC frame's envelope, the carrier lane ANDed onto one pin, and the receiver decoding a testbench demodulator |
| `dcc_railway` | preamble, packet bytes and the on-chip XOR error byte; the two rails in antiphase at every sample |
| `wiegand` | a 26-bit frame with parity bits, received on chip including the partial last byte and the bit count |
| `arinc429` | three words with odd parity added on chip, received with parity checked; a bad-parity word raising the event |
| `mil1553` | a command word and two contiguous data words, odd parity; the receiver's word and status bytes; a bad-parity word flagged |
| `hdmi_cec` | a frame to the follower ACKed per block, a frame to an absent address NACKed and dropped, recovery |
| `mdio` | PHY ID reads, a write landing in the tape, a read from another PHY address returning the pull-up |
| `spi_flash` | JEDEC ID, READ, FAST READ across a tape page, READ STATUS, a read cut short by CS |
| `i2s` | stereo frames from the FIFO; a 5-frame loop from the tape repeating exactly |
| `sent` | sync, status, data and CRC-4 nibbles on the wire; the pulse-capture lane's counts decoded back |
| `dht22` | the sensor served from the tape read by the reader lane, and decoded independently |
| `hdlc` | flags, bit stuffing and the X.25 FCS, NRZ and NRZI |
| `ps2_device` | a host-to-device command ACKed and delivered; scan codes with odd parity |
| `servo` | pulse widths for three positions, changed at frame boundaries |
| `quadrature` | moves in both directions; the on-chip decoder's position and an independent decoder agree; no skipped states |
| `hx711` | two 24-bit conversions from a device model |
| `ssi` | a 25-bit position from the encoder lane to the controller lane, twice |
| `dali` | forward and backward frames, received on chip |
| `ethernet_link` | link-pulse width, period and polarity while idle, a frame with its FCS, pulses again after it |
| `smbus_pec` | a Write Word with the PEC appended on chip (checked by an SMBus device model), a read whose PEC is checked on chip, a corrupted PEC raising the event |
| `irda` | 3/16-bit pulses for every 0 bit; `uart_rx` as the IrDA receiver from a testbench transceiver |
| `midi` | a Note On with running status at 31250 bit/s, sent and received |
| `ir_rc5` | two RC-5 frames (toggle bit, address, command) received on chip through an inverted pin mapping, and decoded independently |
| `can_node` | CAN 2.0A both ways on one open-drain bus: three frames (stuffing in ID and data, 0 and 8 data bytes) sent by `can_tx`, received, CRC-checked and ACKed by `can_rx`, so the sender sees its ACK; a testbench frame with a bad CRC gets no ACK and raises the receiver's event |
| `nmea` | a GPGGA sentence: '$', the body, '*', the XOR checksum in hex and CR LF, all framed on chip |
| `rc_ppm` | four channels from the tape, repeated with the sync gap; channel times decoded back |
| `stepper` | three moves in both directions: pulses counted with the DIR level at each |
| `usb_pd` | a USB PD Request message on the CC line: preamble, SOP K-codes, 4b5b symbols, EOP and BMC timing decoded independently; the CRC-32 checked |
| `usb_pd_rx` | a Source_Capabilities message from `pd_tx` decoded by `pd_rx` on chip (BMC, SOP hunt, 5b/4b table, EOP), rebuilt from nibbles with its CRC-32 checked |
| `smart_card` | the card answers two resets with its ATR, 8E2 with even parity, checked by a testbench reader |
| `shift_registers` | two 74HC595s latched twice, two 74HC165s read, each against a chip model |
| `tm1637` | the three transactions that show "12:34", against a chip model that ACKs each byte |
| `qi` | a Qi Control Error packet: preamble, bi-phase bits, 11-bit frames with odd parity, checksum |
| `bridge_uart_i2c` | UART bytes from a testbench flow through a lane link into the I²C controller and are written to an I²C device, with no host in the data path |
| `usb_device` | **enumeration with no CPU**: a USB full-speed host model (NRZI, stuffing, CRC5/CRC16, turnaround timeout) does GET_DESCRIPTOR device (64) at address 0, SET_ADDRESS 23, device, configuration (9 then 18), string 0 and the product string, a device qualifier that must STALL, SET_CONFIGURATION; an IN before any request is NAKed; address 0 is dead afterwards; every response starts 2 to 6.5 bit times after the host's end of packet |

The same tests also run on the IHP SRAM macro models (`make SETL_MEM=ihp
COCOTB_TEST_MODULES=test_protocols`, in CI): the records and the tape then live
in the macros' behavioural models, which power up with random contents. That
run caught three tests that let a program prefetch a tape byte they had never
written (the last was a blind-trial program, whose prefetched byte is discarded
before use); the tests now write it.

The 19 blind-trial tests (`blind_*`, from `test/blind_<name>.py`; two rounds, 18
protocols; unchanged except for that one tape byte) are part of the suite: they run on the model, on
the RTL in lockstep, on the IHP models and under sigrok in every CI run. How
they were made: [blind/README.md](blind/README.md); results and what their
authors had to discover: [blind/RESULTS.md](blind/RESULTS.md).

sigrok judging ([SIGROK.md](SIGROK.md), `test/sigrok_judge.py`): 62 waveforms
from these tests are decoded by 50 of sigrok's own decoders, matched as whole
words in order; 62 of 62 pass. Library programs first tested only in the cocotb
suite (WS2812, JTAG, SWD, Modbus RTU, USB low speed, the SPI controller in all four
modes, an I²C EEPROM) are here again as bench tests so that sigrok judges them.

Timing listings (`test/test_timing_model.py`): `python3 -m setl.asm prog.setl -t`
claims an exact duration for every state, read off its record. The test runs
programs on the model and checks the pin-edge spacing against the claim, to the
clock, on 2-, 4- and 8-lane barrels and dividers, including a data-dependent path.

Stress ([STRESS.md](STRESS.md), `test/stress.py`): each receiver is swept
against a testbench sender with a clock error until frames stop arriving
exactly; eight protocols run at once on the 8-slot barrel (`eight_at_once`).

**Gate level.** In CI the routed netlist passes the 31 directed tests (`gl_test`) and all 67
protocol tests, 48 library and 19 blind (`gl_protocols`; locally `make GATES=yes COCOTB_TEST_MODULES=test_protocols`
with the netlist from a GDS run; CI's `gl_protocols` jobs run the library in two shards and the
blind half beside them). The netlist has the standard cells, the clock-gated configuration
latches and the IHP SRAM macro models. On gate level the lockstep model is off; the
checks are the tests' own decoders and device models.

Which instruction-set features the library uses, and how often the tests
exercise them: [COVERAGE.md](COVERAGE.md) (`test/isa_coverage.py`).

## 3. Constrained-random co-simulation (`test/test_random.py`)

Each seed generates random 64-bit records for all eight lanes (24 states each, all
condition and action encodings including the reserved ones). It also randomises the
configuration: barrel width, dividers, bit order, pin maps with open-drain and
inversion, match and mask. Random pin activity is driven on `ui[4:0]` and the `uio` bus.
While the lanes run, random host traffic arrives: FIFO pushes and pops, host flags,
**program rewrites while lanes are running**, lane stop/restart, and status clears.
The lockstep comparator (section 1) is the oracle.

A default run (`make COCOTB_TEST_MODULES=test_random`) is 16 seeds; `SETL_SEEDS`,
`SETL_CYCLES` and `SETL_SEED0` change it. The recorded runs on the eight-lane chip total
**80 seeds and about 11 million clocks, zero mismatches**: 32 seeds and 4.2 million clocks
first, then 48 seeds and 6,858,759 clocks from `SETL_SEED0=1001` ([STRESS.md](STRESS.md)).
Coverage counters (`model.cov`) are printed per seed.

The stimulus is coverage-directed. The test watches the golden model, and a lane that
has not changed state since the last look (parked on a condition that may never come) is
restarted, sometimes from a different start state. This steadied the per-seed coverage:
the minimum state entries per seed went from tens to hundreds or thousands.

## 4. Formal proofs of the programs on the RTL (`formal/`)

The assembler can emit any program as a Verilog ROM (`--vrom`, `--vsyms`). Each
harness (`formal/fv_*.v`) runs one program on the real `setl_lane` RTL, with the
chip's record-memory timing: fetch in the lane's slot, data one clock later. The
environment is unconstrained, apart from "the host never overfills the TX FIFO" and
"quiet during reset". Any data can be pushed at any time, any target can ACK or NACK,
drive any data, and stretch SCL for any length. A **shadow FIFO** tracks the host's
pushes, so the proofs check the *data* that comes out, not just the waveform shape.

| program | properties proved |
|---------|-------------------|
| `uart_tx` | Every frame is an exact 8N1 frame of the next byte the host pushed, in order. Every bit lasts exactly 2·(TA+1) clocks. The line never glitches and idles high. Every frame consumes exactly one FIFO byte. |
| `spi_ctrl` (mode 0) | SCK only moves while CS is low. MOSI is stable while SCK is high and across the rising edge. Each popped byte goes out MSB-first on exactly 8 rising edges. CS only rises on a byte boundary. The received byte equals the MISO bits at the rising edges. |
| `i2c_ctrl` | Under any target behaviour, including unbounded clock stretching, SDA changes while SCL is high only in the START state (falling) and the STOP state (rising). SCL and SDA never change in the same clock. |

The proofs are **bounded**: every behaviour from reset for 90 / 110 / 300 clocks. That is
several complete UART frames, several SPI bytes, and a full I²C write and read
transaction. Each harness also has a **reachability check** (`-DREACH`, SBY `expect fail`).
It asserts that a milestone never happens within the *same* bound: two complete UART
frames; a received SPI byte and then CS released; an I²C read byte followed by STOP. The
solver must find a trace that reaches it. This shows the proofs are not vacuous. This
check found a real harness bug during development: a mis-sized I²C input vector made
the read path unreachable, and the shallow proof had been passing vacuously.

### Unbounded proof: the barrel never stalls a lane (`formal/barrel.sby`)

This proof runs on the **complete chip** with the host SPI pins and protocol pins left
completely free. That means any register, memory or FIFO traffic, lanes started and
stopped at any time, and the barrel width changed at any time. The record memory is
replaced by arbitrary data (`SETL_FORMAL_ANY_MEM`), so it covers every program at once.
ABC's PDR proves, for all time:

* at most one lane fetches a record in any clock;
* every fetch is answered on the very next clock, to the lane that asked;
* a lane never reaches its slot while it is still waiting for record data.

Together these are the architecture's determinism claim: a lane can change state on
every one of its ticks, whatever the other lanes and the host do. The proof covers all
eight lanes, the three barrel widths and the tape port, and takes about 44 s. A
reachability check (lane 3 receiving a record in 4-lane mode, which needs real SPI
configuration traffic) shows it is not vacuous there. **Open:** the same witness in
8-lane mode (lane 7 fetching) did not finish within a 25-minute run (BMC depth 92 of
160).

The protocol-level proofs above stay bounded. PDR on the full lane datapath with a
protocol monitor did not converge within 30 minutes.

```
cd formal && make                 # about 7 minutes; needs yosys, sby, yosys-abc
python3 cex.py <task_dir> sig...  # print a counterexample (no SMT solver needed)
```

## Running

```
cd test
make                                  # directed tests (RTL, 512-word memory, lockstep model)
make SETL_MEM=small                   # same tests, 64-word fallback memory
make COCOTB_TEST_MODULES=test_random  # random co-simulation (SETL_SEEDS, SETL_CYCLES, SETL_SEED0)
make GATES=yes                        # gate level (after the GDS action has produced a netlist)
```

## 5. Routed netlist vs RTL

`formal/equiv/run.sh` asks Yosys to prove the routed gate-level netlist equal to the
RTL, register by register (`equiv_make`, `clk2fflogic`, `equiv_simple -seq 4`,
`equiv_induct -seq 4`). Both SRAM macros are cut identically on both sides, so the proof
holds for any memory contents. The configuration latches are modelled as flops that
capture on their enable's rising edge, which is sound under the assumption `src/setl.sdc`
already makes (latch D is stable while the clock gate is open).

**5,111 of 6,852 correspondence points are proven (75%)**, including every
configuration register's output. Of the 1,741 open points, 1,304 are latch D inputs (the
write data presented to a closed latch), 398 are lane control and bit-engine state, and
39 are host-shell and top-level flops. These need invariants that four-step induction
does not find. This is not a full equivalence proof; the rest of the netlist is covered
by the gate-level simulations above. Details: [formal/equiv/README.md](../formal/equiv/README.md).

## Not yet done

* Unbounded versions of the program-level proofs.
* The barrel proof's 8-lane non-vacuity witness (section 4).
* The last quarter of the netlist-vs-RTL equivalence (section 5).
* FPGA and silicon bring-up ([BRINGUP.md](BRINGUP.md)).

## AI use

This design, its model, toolchain, tests and documentation were written with the help of an
AI assistant (Claude). The human author reviewed and directed the work.
