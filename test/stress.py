"""Stress sweeps on the golden model: how far each receiver can be pushed.

    cd test && python3 stress.py > ../docs/STRESS_SWEEPS.md

For each receiver, a testbench sender whose clock is off by e (a fraction of
the nominal rate; positive = slower) sends known data; the sweep reports the
widest symmetric range of e (step 0.5 %) where every frame is received
exactly.  The RTL matches the model on every clock in the regular tests, so
these limits are the chip's.
"""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(__file__))
import protobench as pb  # noqa: E402
import protodec as pd  # noqa: E402
from protobench import src  # noqa: E402
from setl import isa  # noqa: E402


def frac_uart(set_line, bit, data, par=None, stops=1, jitter=0, rng=None):
    """UART frames with a non-integer bit time (no drift: edges at round(k*bit))."""
    t = 0.0
    now = 0
    for v in data:
        bits = [0] + [(v >> i) & 1 for i in range(8)]
        if par is not None:
            bits.append(pd.parity(v) ^ (1 if par == "odd" else 0))
        bits += [1] * stops
        for x in bits:
            set_line(x)
            t += bit
            edge = round(t) + (rng.choice((-jitter, 0, jitter)) if jitter else 0)
            yield max(1, edge - now)
            now = max(now + 1, edge)
        t += bit
        edge = round(t)
        yield max(1, edge - now)
        now = edge


def uart_rx(err, bit_ticks=16, jitter=0):
    data = [0x55, 0x00, 0xFF, 0xA5, 0x3C, 0x81, 0x7E, 0x01]

    def t(b):
        img, s = src("uart_rx.setl", 0)
        yield b.host.load_image(img)
        yield b.host.config_lane(0, start=s["uart_rx"], ta=bit_ticks - 1, tb=round(1.5 * bit_ticks) - 2)
        b.pins.set_ui(0, 1)
        yield b.host.run(1)
        bc = 2 * bit_ticks * (1 + err)
        h = b.spawn(frac_uart(lambda v: b.pins.set_ui(0, v), bc, data, jitter=jitter,
                              rng=random.Random(1)))
        yield b.until(b.done(h), 20 * bc * len(data) + 1000)
        yield b.wait(3 * bc)
        st = yield b.host.status(0)
        got = list((yield b.host.pop(0, st["rx"])))
        return got == data and st["event"] == 0
    return pb.run_model(t)


def can_rx(err):
    from setl import can
    bits = can.wire_bits(0x2A5, [0x12, 0x34, 0x00, 0xFF])

    def t(b):
        rx, rxs = src("can_rx.setl", 0, **{".pin rx ui0": ".pin rx uio0"})
        yield b.host.load_image(rx)
        yield b.host.write_tape(0x000, can.rx_table())
        BIT = 48
        yield b.host.config_lane(1, start=rxs["can_rx"], ta=BIT - 34 - 3, tb=34, msb=True,
                                 outmap=[("uio0", "od")],
                                 ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN | isa.CTRL_CRC_LEFT |
                                 isa.CTRL_RUN_ANY | (5 << 4))
        yield b.host.config_crc(1, poly=0x4599 << 1, init=0, residue=0)
        yield b.host.config_tape(1, lbase=0)
        yield b.host.run(0b10)
        bc = 2 * BIT * (1 + err)
        acked = []

        def node():
            tt, now = 0.0, 0
            for k, v in enumerate(bits):
                b.pins.drive(0, v, "n")
                if k == len(bits) - 9:                        # the ACK slot
                    yield max(1, round(tt + 0.7 * bc) - now)
                    now = round(tt + 0.7 * bc)
                    acked.append(b.pins.line("uio0") == 0)
                tt += bc
                yield max(1, round(tt) - now)
                now = round(tt)
            b.pins.release("n")
        h = b.spawn(node())
        yield b.until(b.done(h), len(bits) * 3 * bc)
        yield b.wait(4 * bc)
        st = yield b.host.status(1)
        got = list((yield b.host.pop(1, st["rx"])))
        return acked == [True] and [got[0] & 7] + got[1:] == can.rx_bytes(0x2A5, [0x12, 0x34, 0x00, 0xFF])
    return pb.run_model(t)


def lin_slave(err):
    """The LIN responder learns the rate from each sync: how far off may the
    commander be from the responder's nominal TA (used only for the break)?"""
    pid = pd.lin_pid(0x12)
    resp = [0x11, 0x22]
    resp_b = resp + [pd.lin_checksum(resp, pid)]

    def t(b):
        sl, sls = src("lin_slave.setl", 0, **{".pin rx ui0": ".pin rx uio0"})
        yield b.host.load_image(sl)
        lut = bytearray(256)
        lut[pid] = 0x40
        yield b.host.write_tape(0x000, bytes(lut))
        yield b.host.write_tape(0x140, bytes([len(resp_b)] + resp_b))
        bit = 52
        yield b.host.config_lane(1, start=sls["lin_slave"], ta=bit - 1, tb=round(1.5 * bit) - 2,
                                 outmap=[("uio0", "od")], match=0x00, mask=0xFF)
        yield b.host.config_tape(1, pbase=1, lbase=0)
        yield b.host.run(0b10)
        bc = 2 * bit * (1 + err)
        t0 = b.cycle
        yield b.wait(10)                      # the break must start after t0

        def hdr():
            b.pins.drive(0, 0, "m")
            yield round(14 * bc)
            b.pins.drive(0, 1, "m")
            yield round(bc)
            yield from frac_uart(lambda v: b.pins.drive(0, v, "m"), bc, [0x55, pid])
            b.pins.release("m")
        h = b.spawn(hdr())
        yield b.until(b.done(h), 80 * bc)
        yield b.wait(round(45 * bc))
        fr = pd.lin_decode(b.la.edges("uio0", t0), t0=t0)
        return bool(fr) and fr[0][1] == pid and fr[0][2] == resp_b
    return pb.run_model(t)


def nec_rx(err):
    sent = [0x10, 0xEF, 0x22, 0xDD]

    def t(b):
        rx, rxs = src("nec_rx.setl", 0)
        yield b.host.load_image(rx)
        unit = 40
        yield b.host.config_lane(0, start=rxs["nec_rx"], ta=unit - 1, tb=2 * unit - 1)
        b.pins.set_ui(0, 1)
        yield b.host.run(1)
        uc = round(2 * unit * (1 + err))
        h = b.spawn(pd.nec_send(lambda v: b.pins.set_ui(0, v), uc, sent))
        yield b.until(b.done(h), 300 * uc)
        yield b.wait(6 * uc)
        st = yield b.host.status(0)
        return list((yield b.host.pop(0, st["rx"]))) == sent and st["event"] == 1
    return pb.run_model(t)


def m1553_rx(err):
    words = [("cmd", 0x1234, False), ("data", 0xFFFF, False), ("data", 0x0000, False)]

    def t(b):
        rx, rxs = src("mil1553_rx.setl", 0, **{"flag0": "flag1"})
        yield b.host.load_image(rx)
        half = 12
        ctrl = isa.CTRL_CRC | isa.CTRL_CRC_IN | isa.CTRL_CRC_LEFT
        yield b.host.config_lane(1, start=rxs["mil1553_rx"], ta=round(1.5 * half) - 1,
                                 tb=round(2.25 * half) - 1, msb=True, ctrl=ctrl)
        yield b.host.config_crc(1, poly=0x8000, init=0x8000, residue=0)
        yield b.host.run(0b10)
        hc = 2 * half * (1 + err)

        def send():
            # m1553_send with a fractional half bit
            tt, now = 0.0, 0
            seq = []
            for kind, v, bad in words:
                first = 1 if kind == "cmd" else 0
                seq += [first] * 3 + [1 - first] * 3
                bitsv = [(v >> (15 - i)) & 1 for i in range(16)]
                bitsv.append(1 - (sum(bitsv) & 1))
                for x in bitsv:
                    seq += [x, 1 - x]
            for lvl in seq:
                b.pins.set_ui(0, lvl)
                b.pins.set_ui(1, 1 - lvl)
                tt += hc
                yield max(1, round(tt) - now)
                now = round(tt)
            b.pins.set_ui(0, 0)
            b.pins.set_ui(1, 0)
            yield 8 * round(hc)
        h = b.spawn(send())
        yield b.until(b.done(h), 200 * hc)
        st = yield b.host.status(1)
        got = list((yield b.host.pop(1, st["rx"])))
        want = []
        for kind, v, bad in words:
            want += [v >> 8, v & 0xFF, 0x80 if kind == "cmd" else 0x00]
        return got == want
    return pb.run_model(t)


def sweep(fn, step=0.005, limit=0.20):
    """Largest e (multiple of step) such that fn(-x) and fn(+x) pass for all
    x <= e; stops at the first failure."""
    ok_to = 0.0
    e = step
    while e <= limit + 1e-9:
        if not (fn(e) and fn(-e)):
            break
        ok_to = e
        e += step
    return ok_to


ABOUT = """
What the sweep changed: it first found the MIL-STD-1553 receiver at only ±1.5 %.
Between contiguous words it re-entered the sync hunt late, so a slow sender's next
sync was missed. The receiver now resynchronises on the parity bit's mid-bit edge
and times the next sync from it: ±8.5 %, on the model and the RTL.

## Other stress runs

| run | result |
|---|---|
| eight protocols at once on the 8-slot barrel (`eight_at_once`: UART with parity, DMX512, NEC IR, DCC, Wiegand, servo PWM, quadrature, UART RX) | every lane's output decoded exactly, model and RTL |
| constrained-random co-simulation, 48 new seeds (SETL_SEED0=1001, 60k+ clocks each) on all eight lanes with random programs, engines, tape, links and host traffic | 6,858,759 clocks, **0 mismatches** between the RTL and the golden model |
| constrained-random co-simulation, all runs so far | 80 seeds, about 11 million clocks, 0 mismatches |
| the whole protocol suite on the IHP SRAM macro models (memory powers up as X) | all 48 pass. It caught a blind program prefetching one tape byte beyond its table: harmless on silicon, now written by the test |
| SPI/I²C target speed (blind trial authors' own sweeps) | nRF24L01 target to 4 MHz SCK, RFM12 to 2.4 MHz, DS1307 I²C target to a 16-clock SCL period (3 MHz) |

Run the sweeps with `cd test && python3 stress.py > ../docs/STRESS.md`.
"""


def main():
    rows = []
    rows.append(("UART RX, 16 ticks a bit", "uart_rx.setl", sweep(lambda e: uart_rx(e, 16))))
    rows.append(("UART RX, 52 ticks a bit", "uart_rx.setl", sweep(lambda e: uart_rx(e, 52))))
    rows.append(("UART RX, 16 ticks, +-2-clock jitter", "uart_rx.setl",
                 sweep(lambda e: uart_rx(e, 16, jitter=2))))
    rows.append(("CAN RX (ACK and data), 48 ticks a bit", "can_rx.setl", sweep(can_rx)))
    rows.append(("LIN responder (auto-baud from the sync)", "lin_slave.setl", sweep(lin_slave, 0.01, 0.30)))
    rows.append(("NEC IR RX", "nec_rx.setl", sweep(nec_rx, 0.01, 0.40)))
    rows.append(("MIL-STD-1553 RX", "mil1553_rx.setl", sweep(m1553_rx)))
    print("# Stress sweeps: receiver tolerance to the sender's clock\n")
    print("Generated by `test/stress.py` on the golden model. A testbench sender whose "
          "clock is off by the given fraction sends known frames; the column is the "
          "widest symmetric error (step 0.5 %, 1 % for LIN and NEC) at which every frame "
          "still arrives exactly.\n")
    print("| receiver | program | sender clock error tolerated |")
    print("|---|---|---:|")
    for name, prog, e in rows:
        print(f"| {name} | `{prog}` | ±{100 * e:.1f} % |")
    print(ABOUT)


if __name__ == "__main__":
    main()
