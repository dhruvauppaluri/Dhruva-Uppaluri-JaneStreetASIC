"""Blind trial: the chip is a Wii Nunchuk (I2C target 0x52) on lane 0.

The testbench is the Wii: a 400 kHz I2C controller (SCL uio0, SDA uio1, open
drain, pull-ups) that sends the init write (0x40 0x00), then polls the six
report bytes (write the register pointer 0x00, STOP, read 6, NACK, STOP).
Between polls the sensor side (the host) updates the report in the tape.
It also addresses another device (must be NACKed) and does one poll with a
repeated START.  Real time: 48 MHz clock, 2-lane barrel (tick 41.7 ns).
"""
from protobench import src

ADDR = 0x52
H = 60          # SCL half period in clocks: 1.25 us -> 400 kHz at 48 MHz
Q = 15          # SDA changes a quarter of the way into SCL low
PAGE = 0x100    # tape page of the register file (PBASE = 1)
SCL, SDA = 0, 1


def report(sx, sy, ax, ay, az, z_pressed, c_pressed):
    """The six bytes of a report from 8-bit stick and 10-bit accelerometer values."""
    b5 = ((az & 3) << 6) | ((ay & 3) << 4) | ((ax & 3) << 2)
    b5 |= (0 if c_pressed else 2) | (0 if z_pressed else 1)
    return [sx, sy, ax >> 2, ay >> 2, az >> 2, b5]


REPORTS = [report(0x7E, 0x83, 0x1F2, 0x1E1, 0x2B6, False, False),
           report(0x23, 0xD0, 0x2A7, 0x19C, 0x231, True, False),
           report(0xE1, 0x11, 0x200, 0x2FF, 0x1C5, False, True)]


def i2c_controller(b, log, marks):
    p = b.pins

    def scl(v):
        p.drive(SCL, v)

    def sda(v):
        p.drive(SDA, v)

    def start(repeated=False):
        if repeated:              # SCL is low: release SDA, raise SCL
            yield Q
            sda(1)
            yield H - Q
            scl(1)
            yield H
        sda(0)
        yield H
        scl(0)

    def stop():
        yield Q
        sda(0)
        yield H - Q
        scl(1)
        yield H
        sda(1)
        yield 4 * H               # bus free time

    def clock(bit):
        """One bit from the controller's side (bit 1 = release); returns SDA at mid-high."""
        yield Q
        sda(bit)
        yield H - Q
        scl(1)
        yield H // 2
        v = p.line("uio1")
        yield H - H // 2
        scl(0)
        return v

    def write_byte(v):
        for i in range(7, -1, -1):
            yield from clock((v >> i) & 1)
        ack = yield from clock(1)
        return ack == 0

    def read_byte(last):
        v = 0
        for _ in range(8):
            v = (v << 1) | (yield from clock(1))
        yield from clock(1 if last else 0)
        yield Q
        sda(1)
        return v

    def write(addr, data, end=True):
        yield from start()
        ok = yield from write_byte(addr << 1)
        log.append(("addr_w", addr, ok))
        if ok:
            for d in data:
                ack = yield from write_byte(d)
                log.append(("w", d, ack))
        if end:
            yield from stop()

    def read(addr, n, repeated=False):
        yield from start(repeated)
        ok = yield from write_byte((addr << 1) | 1)
        log.append(("addr_r", addr, ok))
        got = []
        if ok:
            for i in range(n):
                got.append((yield from read_byte(i == n - 1)))
        log.append(("r", got))
        yield from stop()
        return got

    yield 20 * H                              # idle bus
    yield from write(ADDR, [0x40, 0x00])      # Nunchuk init
    yield from write(0x50, [0x00])            # someone else (an EEPROM): NACK
    reads = []
    for k in range(2):
        log.append(("poll", k))
        marks.append(b.cycle)
        yield lambda: log[-1] == ("tape", k)  # the sensor wrote this report
        yield 4 * H
        yield from write(ADDR, [0x00])
        reads.append((yield from read(ADDR, 6)))
    # a poll with a repeated START instead of STOP (not part of the judged trace)
    log.append(("poll", 2))
    marks.append(b.cycle)
    yield lambda: log[-1] == ("tape", 2)
    yield 4 * H
    yield from write(ADDR, [0x00], end=False)
    reads.append((yield from read(ADDR, 6, repeated=True)))
    return reads


def test_nunchuk(b):
    image, syms = src("blind/nunchuk.setl", 0)
    yield b.host.run(0)
    yield b.host.load_image(image)
    regs = bytearray(256)
    regs[0xFA:0x100] = bytes([0x00, 0x00, 0xA4, 0x20, 0x00, 0x00])   # Nunchuk ID
    yield b.host.write_tape(PAGE, bytes(regs))
    yield b.host.config_tape(0, pbase=PAGE >> 8, ptr=PAGE)
    yield b.host.config_lane(0, start=syms["nunchuk"], msb=True,
                             outmap=[("uio1", "od", False)], outinit=0xF,
                             match=ADDR, mask=0x7F)
    yield b.host.run(1)
    t0 = b.cycle
    log, marks = [], []
    ctl = b.spawn(i2c_controller(b, log, marks), "wii")
    for k in range(3):
        yield b.until(lambda: log and log[-1] == ("poll", k), 2_000_000, f"poll {k}")
        yield b.host.write_tape(PAGE, bytes(REPORTS[k]))   # the sensor updates its report
        e = yield b.host.host_errors()
        assert not e & 3, f"tape write lost: HOSTERR={e:#x}"
        log.append(("tape", k))
    yield b.until(b.done(ctl), 2_000_000, "the controller")
    yield b.wait(200)
    reads = ctl.result
    acks = [x for x in log if x[0] in ("addr_w", "addr_r", "w")]
    assert acks[0] == ("addr_w", ADDR, True), acks
    assert acks[1:3] == [("w", 0x40, True), ("w", 0x00, True)], acks
    assert ("addr_w", 0x50, False) in acks, "a foreign address was ACKed"
    assert all(a[2] for a in acks if a[0] != "addr_w" or a[1] == ADDR), acks
    assert reads == REPORTS, (reads, REPORTS)
    regs_after = yield b.host.read_tape(PAGE + 0x40, 1)
    assert regs_after[0] == 0x00
    # sigrok's nunchuk decoder (libsigrokdecode 0.5.3) labels only the first read of a
    # capture correctly (after register 5 it sets reg = 0 and then increments it), so
    # each poll is judged in a capture that starts on the idle bus just before it.
    def values(r):
        ax, ay, az = [(r[2 + i] << 2) | ((r[5] >> (2 + 2 * i)) & 3) for i in range(3)]
        z = "not pressed" if r[5] & 1 else "pressed"
        c = "not pressed" if r[5] & 2 else "pressed"
        return [f"0x{r[0]:02X}", f"0x{r[1]:02X}", f"0x{r[2] << 2:03X}", f"0x{r[3] << 2:03X}",
                f"0x{r[4] << 2:03X}", f"Z: {z}", f"C: {c}",
                f"Analog stick: {r[0]}/{r[1]}, accelerometer: {ax}/{ay}/{az}, Z: {z}, C: {c}"]
    sig = {"scl": "uio0", "sda": "uio1"}
    # the repeated-START poll: the nunchuk decoder ignores it (it waits for a STOP
    # after a write), so the plain I2C decoder reads it
    b.judge("nunchuk_rs", sig, "i2c:scl=scl:sda=sda", "i2c=data-read",
            [f"{v:02X}" for v in REPORTS[2]], ns_per_cycle=20.83, t0=marks[2])
    b.judge("nunchuk_poll2", sig, "i2c:scl=scl:sda=sda,nunchuk", "nunchuk",
            values(REPORTS[1]), ns_per_cycle=20.83, t0=marks[1])
    b.judge("nunchuk", sig, "i2c:scl=scl:sda=sda,nunchuk", "nunchuk",
            ["Initialize Nunchuk"] + values(REPORTS[0]), ns_per_cycle=20.83, t0=t0)

TESTS = {"nunchuk": test_nunchuk}
