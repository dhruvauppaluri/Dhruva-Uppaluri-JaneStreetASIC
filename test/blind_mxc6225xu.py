"""Blind trial: the chip is a MEMSIC MXC6225XU orientation sensor (I2C target, 0x2A).

programs/blind/mxc6225xu.setl runs on lane 0 (2-lane barrel, 48 MHz: one tick =
2 clocks = 41.7 ns).  The register file (XOUT, YOUT, STATUS, DETECTION) lives on
tape page 0; the lane's tape pointer is the I2C register pointer.  A controller
BFM written here talks to it at ~375 kHz (fast mode) on uio1 (SCL) / uio0 (SDA),
both open-drain: it writes DETECTION, probes a foreign address (must be NACKed),
reads XOUT/YOUT/STATUS with a repeated START, the host then posts a new sample,
and the controller reads YOUT/STATUS from register 1.  sigrok's i2c +
mxc6225xu decoders must read the registers from the pins.  Real time scale.
"""
from protobench import src

ADDR = 0x2A
Q = 32                      # quarter I2C bit = 32 clocks: 128 clocks/bit = 375 kHz at 48 MHz
SDA, SCL = 0, 1             # uio bits


def controller(b, script, log):
    """I2C controller BFM.  script: list of ('w', addr, [bytes]) / ('r', addr, reg, n)
    / ('probe', addr).  Appends (kind, values, acks) to log."""
    p = b.pins

    def sda(v):
        p.drive(SDA, v)

    def scl(v):
        p.drive(SCL, v)

    def start(rep=False):
        if rep:                       # from SCL low
            sda(1)
            yield Q
            scl(1)
            yield 2 * Q
        sda(0)
        yield 2 * Q
        scl(0)
        yield Q

    def wbyte(v, acks):
        for i in range(7, -1, -1):
            sda((v >> i) & 1)
            yield Q
            scl(1)
            yield 2 * Q
            scl(0)
            yield Q
        sda(1)                        # release for the target's ACK
        yield Q
        scl(1)
        yield Q
        acks.append(p.line("uio0"))
        yield Q
        scl(0)
        yield Q

    def rbyte(ack, out):
        v = 0
        sda(1)
        for i in range(8):
            yield Q
            scl(1)
            yield Q
            v = (v << 1) | p.line("uio0")
            yield Q
            scl(0)
            yield Q
        sda(0 if ack else 1)
        yield Q
        scl(1)
        yield 2 * Q
        scl(0)
        yield Q
        out.append(v)

    def stop():
        sda(0)
        yield Q
        scl(1)
        yield 2 * Q
        sda(1)
        yield 8 * Q

    for op in script:
        acks, vals = [], []
        yield from start()
        if op[0] == "w":
            _, a, data = op
            yield from wbyte(a << 1, acks)
            for d in data:
                yield from wbyte(d, acks)
        elif op[0] == "probe":
            yield from wbyte((op[1] << 1) | 1, acks)
        else:
            _, a, reg, n = op
            yield from wbyte(a << 1, acks)
            yield from wbyte(reg, acks)
            yield from start(rep=True)
            yield from wbyte((a << 1) | 1, acks)
            for k in range(n):
                yield from rbyte(k < n - 1, vals)
        yield from stop()
        log.append((op[0], vals, acks))


def test_mxc6225xu(b):
    image, syms = src("blind/mxc6225xu.setl", 0)
    yield b.host.load_image(image)
    # register file on tape page 0; every byte the pointer can reach is written
    regs = bytearray(256)
    regs[0:4] = bytes([0x17, 0xE9, 0x95, 0x00])     # XOUT 23, YOUT -23, STATUS, DETECTION
    yield b.host.write_tape(0, bytes(regs))
    yield b.host.config_tape(0, pbase=0)
    yield b.host.config_lane(0, start=syms["mxc6225xu"], msb=True,
                             outmap=[("uio0", "od", False)], outinit=0xF,
                             match=ADDR << 1, mask=0xFE)
    yield b.host.run(1)
    t0 = b.cycle
    yield b.wait(40 * Q)                             # bus idle before the first START

    log = []
    h = b.spawn(controller(b, [
        ("w", ADDR, [0x03, 0x5B]),                   # DETECTION: SHM=1 SHTH=1.0g SHC=64 ORC=128
        ("probe", 0x50),                             # someone else's address: no ACK
        ("r", ADDR, 0x00, 3),                        # XOUT, YOUT, STATUS
    ], log), "ctl")
    yield b.until(b.done(h), 200_000, "first controller script")
    assert log[0] == ("w", [], [0, 0, 0]), log[0]
    assert log[1] == ("probe", [], [1]), log[1]
    assert log[2] == ("r", [0x17, 0xE9, 0x95], [0, 0, 0]), log[2]

    # a new sample, posted by the host into the register file while the lane runs
    yield b.host.write_tape(1, bytes([0x02, 0x05]))   # YOUT 2, STATUS: upright / CW, INT=0
    yield b.wait(10 * Q)
    log2 = []
    h = b.spawn(controller(b, [("r", ADDR, 0x01, 2)], log2), "ctl2")
    yield b.until(b.done(h), 200_000, "second controller script")
    assert log2[0] == ("r", [0x02, 0x05], [0, 0, 0]), log2[0]

    yield b.host.run(0)
    det = yield b.host.read_tape(0, 4)
    assert bytes(det) == bytes([0x17, 0x02, 0x05, 0x5B]), bytes(det).hex()

    b.judge("mxc6225xu", {"SCL": "uio1", "SDA": "uio0"},
            "i2c:scl=SCL:sda=SDA,mxc6225xu", "mxc6225xu",
            ["SHM = 1", "XOUT: 23", "YOUT: 233", "INT = 1", "YOUT: 2", "INT = 0"],
            ns_per_cycle=20.83, t0=t0)


TESTS = {"mxc6225xu": test_mxc6225xu}
