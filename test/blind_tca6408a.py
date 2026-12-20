"""Blind trial: TI TCA6408A 8-bit I2C I/O expander, with the chip as the device.

The chip (programs/blind/tca6408a.setl) answers at I2C address 0x20 on
SCL = uio0 / SDA = uio1; its P7..P0 input pins are uio4 uio3 uio2 ui4..ui0.
A testbench I2C controller (400 kHz fast mode, 48 MHz chip clock, 2-lane
barrel: real time, no scaling) writes and reads the four registers, and
sigrok's i2c + tca6408a decoders must read the same register traffic.
"""
from protobench import src

CLK_NS = 20.83          # 48 MHz
LOW, HIGH = 66, 54      # SCL low / high in clocks: 1.375 us + 1.125 us = 400 kHz
HOLD = 15               # controller changes SDA 312 ns after SCL falls
TSU = 30                # START / STOP setup and hold, 625 ns
TBUF = 63               # bus free between transactions, 1.3 us
ADDR = 0x20
SCL, SDA = 0, 1         # uio bits
REG_IN, REG_OUT, REG_POL, REG_CFG = 0, 1, 2, 3


def controller(b, script, log):
    """I2C controller BFM: open-drain on SCL/SDA (uio0/uio1)."""
    p = b.pins

    def scl(v):
        p.drive(SCL, v)

    def sda(v):
        p.drive(SDA, v)

    def wbit(v):                    # SCL is low on entry and on exit
        yield HOLD
        sda(v)
        yield LOW - HOLD
        scl(1)
        yield HIGH
        scl(0)

    def rbit():
        yield HOLD
        sda(1)
        yield LOW - HOLD
        scl(1)
        yield HIGH // 2
        v = p.line("uio1")
        yield HIGH - HIGH // 2
        scl(0)
        return v

    def wbyte(v):
        for i in range(7, -1, -1):
            yield from wbit((v >> i) & 1)
        return (yield from rbit())   # 0 = ACK

    def rbyte(ack):
        v = 0
        for _ in range(8):
            v = (v << 1) | (yield from rbit())
        yield from wbit(0 if ack else 1)
        return v

    def start():                     # from an idle bus
        sda(0)
        yield TSU
        scl(0)

    def rstart():                    # SCL low: repeated START
        yield HOLD
        sda(1)
        yield LOW - HOLD
        scl(1)
        yield TSU
        sda(0)
        yield TSU
        scl(0)

    def stop():
        yield HOLD
        sda(0)
        yield LOW - HOLD
        scl(1)
        yield TSU
        sda(1)
        yield TBUF

    yield 400
    for op in script:
        kind = op[0]
        if kind == "pins":           # set the P7..P0 inputs
            v = op[1]
            for i in range(5):
                p.set_ui(i, (v >> i) & 1)
            for i in range(3):
                p.drive(2 + i, (v >> (5 + i)) & 1)
            yield 200
            continue
        yield from start()
        if kind == "write":          # ("write", addr, reg, data...)
            acks = [(yield from wbyte(op[1] << 1))]
            if acks[0] == 0:
                for v in op[2:]:
                    acks.append((yield from wbyte(v)))
            log.append(("write", op[1], acks))
        elif kind == "read":         # ("read", addr, reg or None, n)
            _, a, reg, n = op
            acks = []
            if reg is not None:
                acks.append((yield from wbyte(a << 1)))
                acks.append((yield from wbyte(reg)))
                yield from rstart()
            acks.append((yield from wbyte((a << 1) | 1)))
            data = []
            for k in range(n):
                data.append((yield from rbyte(k < n - 1)))
            log.append(("read", a, acks, data))
        yield from stop()


def test_tca6408a(b):
    image, syms = src("blind/tca6408a.setl", 0)
    yield b.host.run(0)
    yield b.host.load_image(image)
    # tape page 0: command byte -> register address; page 1: the registers
    cmd = bytes(0x10 | (c & 3) for c in range(256))
    regs = bytearray(256)
    regs[0x00] = 0x10                        # selected register at reset: Input Port
    regs[0x10:0x14] = bytes([0x00, 0xFF, 0x00, 0xFF])   # TCA6408A power-on values
    yield b.host.write_tape(0, cmd)
    yield b.host.write_tape(256, bytes(regs))
    yield b.host.config_lane(0, start=syms["tca6408a"], msb=True,
                             outmap=[("uio1", "od", False)], outinit=0xF,
                             match=0x80 | ADDR, mask=0xFF)
    yield b.host.config_tape(0, pbase=1, lbase=0)
    yield b.host.config_lane(1, start=syms["tca_in"], msb=True, outinit=0xF)
    yield b.host.config_tape(1, pbase=1, lbase=1)
    t0 = b.cycle
    yield b.host.run(3)

    script = [
        ("pins", 0xA5),
        ("write", ADDR, REG_CFG, 0xF0),            # Configuration <- F0
        ("write", ADDR, REG_OUT, 0x11, 0x5A),      # Output Port <- 11, then 5A (no auto-increment)
        ("read", ADDR, REG_OUT, 2),                # 5A 5A
        ("read", ADDR, REG_IN, 1),                 # pins: A5
        ("write", ADDR, REG_POL, 0x0F),            # Polarity <- 0F
        ("pins", 0x3C),
        ("read", ADDR, REG_IN, 2),                 # 3C ^ 0F = 33
        ("write", ADDR, REG_IN, 0x77),             # the Input Port is read-only
        ("read", ADDR, REG_POL, 1),                # 0F
        ("write", 0x50, REG_OUT, 0x99),            # someone else: NACK, nothing changes
        ("read", ADDR, REG_CFG, 1),                # F0
        ("read", ADDR, REG_IN, 1),                 # still 33
        ("read", ADDR, None, 1),                   # current register (Input Port): 33
        ("read", ADDR, REG_OUT, 1),                # 5A (0x99 went to nobody)
    ]
    log = []
    h = b.spawn(controller(b, script, log), "i2c")
    yield b.until(b.done(h), limit=2_000_000, what="I2C controller")
    yield b.wait(200)

    want = [
        ("write", ADDR, [0, 0, 0]),
        ("write", ADDR, [0, 0, 0, 0]),
        ("read", ADDR, [0, 0, 0], [0x5A, 0x5A]),
        ("read", ADDR, [0, 0, 0], [0xA5]),
        ("write", ADDR, [0, 0, 0]),
        ("read", ADDR, [0, 0, 0], [0x33, 0x33]),
        ("write", ADDR, [0, 0, 0]),
        ("read", ADDR, [0, 0, 0], [0x0F]),
        ("write", 0x50, [1]),
        ("read", ADDR, [0, 0, 0], [0xF0]),
        ("read", ADDR, [0, 0, 0], [0x33]),
        ("read", ADDR, [0], [0x33]),
        ("read", ADDR, [0, 0, 0], [0x5A]),
    ]
    assert log == want, f"controller saw {log}"
    regs = yield b.host.read_tape(256 + 0x10, 4)
    assert list(regs) == [0x33, 0x5A, 0x0F, 0xF0], regs

    b.judge("tca6408a", {"SCL": "uio0", "SDA": "uio1"},
            "i2c:scl=SCL:sda=SDA,tca6408a", "tca6408a",
            ["Configuration register", "F0",
             "Output port", "11", "5A",
             "Output port", "5A", "5A",
             "Input port", "A5",
             "Polarity inversion register", "0F",
             "Input port", "33", "33",
             "Input port", "77",
             "Polarity inversion register", "0F",
             "0x50",
             "Configuration register", "F0",
             "Input port", "33",
             "Output port", "5A"],
            ns_per_cycle=CLK_NS, t0=t0)


TESTS = {"tca6408a": test_tca6408a}
