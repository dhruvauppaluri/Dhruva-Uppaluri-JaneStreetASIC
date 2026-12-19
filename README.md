# SETL 2: a protocol emulator chip with no CPU

> **SETL 2** (this branch) runs eight lanes, gives two of them a clock-rate bit
> engine, and adds a 2 KB tape and lane-to-lane links. New: **USB full speed
> (12 Mb/s) TX and RX** from 15 + 11 records, **10BASE-T TX and RX** with the
> CRC-32 FCS on chip, an I²C device the chip **learns and then becomes with no
> host in the loop**, hostless protocol bridges, and **protocol identification**
> by running competing receivers on one wire. **It routes in the 8x4 tile**: the full
> Tiny Tapeout flow completes with zero DRC errors (detailed router and the PDK's KLayout
> deck), LVS clean and timing met at all three corners at 48 MHz; 38.6k cells at 65 %
> utilization beside two SRAMs (SETL 1: 16k cells). How, and what did not work:
> [docs/HANDOFF.md](docs/HANDOFF.md). Design, gap analysis and the honest list of what is
> still unverified: [docs/SETL2.md](docs/SETL2.md). The text below describes SETL 1,
> which SETL 2 keeps register for register on lanes 0-3 (lanes 2-3 are now light
> lanes: 4-deep FIFOs and a 16-bit CRC).


SETL (Sparse Event-Transition Lanes) is my entry to the Jane Street protocol emulator ASIC
competition. It targets the IHP 130 nm process through Tiny Tapeout, in an 8×4 tile area.

The competition asks for a chip that can speak serial protocols, including ones it was not
designed for. Most entries put a small CPU on the chip and emulate each protocol in
software. SETL has no CPU. Each protocol is compiled into a state graph and stored in
on-chip SRAM, one 64-bit word per state. Four hardware lanes run these graphs at the same
time, and each lane changes state at most once per tick, on a fixed schedule that never
stalls. Adding a protocol means writing a program, not changing the silicon.

## Results

- **Routed and signed off at 48 MHz.** The submitted build passes the Tiny Tapeout
  precheck with clean LVS and no setup or hold violations at any corner (slow-corner
  slack +1.02 ns).
- **23 of 23 directed tests pass at gate level** on the routed netlist with the IHP SRAM
  macro models, including USB low-speed at exactly 1.5 Mb/s.
- **17 protocol programs**: UART TX/RX with auto-baud, SPI controller (modes 0–3) and
  target, I²C controller, target and sniffer, JTAG, SWD, PS/2, WS2812, MODBUS RTU, CAN 2.0A
  TX, and USB low-speed TX/RX.
- **About 850,000 clock cycles of constrained-random co-simulation** against a
  cycle-accurate Python model (16 seeds) with zero mismatches.
- **Formal proofs**: an unbounded proof that the lane scheduler never stalls a lane, for any
  program and any host traffic, plus bounded proofs of the UART, SPI and I²C programs
  running on the lane RTL.

Because protocols are programs, the chip can do things a fixed-function design can't: learn
an unknown device's baud rate on chip; record an I²C sensor's traffic, then impersonate that
sensor after it is unplugged; and act as an I²C controller and target at the same time.

Evidence: [status and run history](docs/STATUS.md), [write-up](docs/WRITEUP.md),
[verification](docs/VERIFICATION.md).

## How it was built

1. Wrote an executable spec first: a cycle-accurate Python model (`tools/setl/model.py`)
   that the RTL must match in lockstep.
2. Built an assembler, a host driver, and a learn-and-impersonate tool (`tools/setl/`).
3. Wrote the SystemVerilog lanes, scheduler, pin router and SRAM interface, with test
   benches that implement each protocol independently from its specification.
4. Took it through RTL-to-GDS in Tiny Tapeout CI. Getting to a clean 48 MHz build took
   several rounds: DRC errors from the SRAM macro, routing congestion after the FIFOs grew,
   and output-pad timing paths. Each fix is recorded in [STATUS.md](docs/STATUS.md).

## Status

GDS is complete and the submission build is green. The chip has not been fabricated, so
nothing here has run on silicon yet. The [bring-up plan](docs/BRINGUP.md) describes how it
will be tested when it returns.

## Documents

| | |
|-|-|
| **Write-up (start here)** | [docs/WRITEUP.md](docs/WRITEUP.md) |
| Architecture and instruction format | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Add a protocol in 15 minutes | [docs/TUTORIAL.md](docs/TUTORIAL.md) |
| Verification | [docs/VERIFICATION.md](docs/VERIFICATION.md) |
| Learn-and-impersonate demo | [docs/DEMO.md](docs/DEMO.md) |
| Hardware bring-up plan | [docs/BRINGUP.md](docs/BRINGUP.md) |
| Status and run history | [docs/STATUS.md](docs/STATUS.md) |

Code: assembler, model and host driver in `tools/setl/`; protocol programs in `programs/`;
formal proofs in `formal/`.

## Running the tests

```sh
cd test && make                       # directed protocol tests with the golden model in lockstep
make COCOTB_TEST_MODULES=test_random  # constrained-random co-simulation
```

## License

Built from the [Tiny Tapeout IHP Verilog template](https://github.com/TinyTapeout/ttihp-verilog-template);
template files keep their Apache-2.0 notices. The IHP SRAM simulation models in
`test/ihp_sram/` are copies of the IHP Open PDK models (Apache-2.0, © IHP PDK Authors).
Everything else is MIT; see `LICENSE`.
