"""Blind trial: Epson RTC-8564 JE/NB (sigrok decoder `rtc8564`, stacked on `i2c`).

The chip is the RTC: an I2C target at 0xA2 whose 16 registers live on a tape
page (programs/blind/rtc8564.setl, one lane).  A 400 kHz I2C controller model
written here (open-drain on uio0 = SCL, uio1 = SDA) then:

  1. reads the date/time the host preloaded (31.12.25 23:59:59),
  2. writes a new date/time (19.12.26 14:35:27, Saturday),
  3. reads it back (the chip must serve what it stored),
  4. breaks a data byte with a repeated START (then reads) and another with
     a STOP: nothing may be written, and the chip must follow the new transfer,
  5. reads again, then addresses another device (0xA0): the chip must not ACK.

The controller checks every ACK and every byte it reads; the host reads the
register page back; sigrok's rtc8564 decoder must report the register
accesses and the three date/time transactions, in order.
"""
from protobench import src

SCL, SDA = 0, 1                 # uio bits
CLK_NS = 1000.0 / 48            # 48 MHz
LOW, HIGH, HOLD = 64, 56, 15    # clocks: SCL low 1.33 us, high 1.17 us (400 kHz); tHD;DAT 312 ns
PAGE = 1                        # tape page of the register file (tape 0x100-0x1FF)

T_OLD = [0x00, 0x00, 0x59, 0x59, 0x23, 0x31, 0x03, 0x12, 0x25]   # regs 0x00-0x08
T_NEW = [0x27, 0x35, 0x14, 0x19, 0x06, 0x12, 0x26]               # regs 0x02-0x08


class I2CMaster:
    """A bit-banged I2C controller: generator BFM helpers (yield clocks)."""

    def __init__(self, b):
        self.b = b
        self.log = []

    def scl(self, v):
        self.b.pins.drive(SCL, v)

    def sda(self, v):
        self.b.pins.drive(SDA, v)

    def sda_in(self):
        return self.b.pins.line("uio1")

    def start(self):                    # SCL high, SDA high -> SDA low -> SCL low
        self.sda(1)
        yield HOLD
        self.scl(1)
        yield HIGH
        self.sda(0)
        yield HIGH
        self.scl(0)
        yield HOLD

    def stop(self):                     # SCL low: SDA low, SCL high, SDA high
        self.sda(0)
        yield LOW - HOLD
        self.scl(1)
        yield HIGH
        self.sda(1)
        yield 4 * HIGH

    def clock_bit(self, v):
        """Called with SCL low, HOLD clocks after its fall.  Returns SDA at mid-high."""
        self.sda(v)
        yield LOW - HOLD
        self.scl(1)
        yield HIGH // 2
        got = self.sda_in()
        yield HIGH - HIGH // 2
        self.scl(0)
        yield HOLD
        return got

    def write_byte(self, v):
        for i in range(7, -1, -1):
            yield from self.clock_bit((v >> i) & 1)
        ack = yield from self.clock_bit(1)
        return ack == 0

    def read_byte(self, ack):
        v = 0
        for _ in range(8):
            v = (v << 1) | (yield from self.clock_bit(1))
        yield from self.clock_bit(0 if ack else 1)
        return v

    # ---- RTC transactions
    def write_regs(self, addr, reg, data):
        yield from self.start()
        acks = [(yield from self.write_byte(addr << 1))]
        if acks[0]:
            acks.append((yield from self.write_byte(reg)))
            for d in data:
                acks.append((yield from self.write_byte(d)))
        yield from self.stop()
        return acks

    def aborted(self, addr, reg, bits, then_read=0):
        """Write `reg`, then start a data byte and break it after `bits`
        (a list of bit values) with a STOP, or with a repeated START and a read
        of `then_read` bytes."""
        yield from self.start()
        acks = [(yield from self.write_byte(addr << 1)),
                (yield from self.write_byte(reg))]
        for v in bits:
            yield from self.clock_bit(v)
        out = []
        if then_read:
            yield from self.start()
            acks.append((yield from self.write_byte((addr << 1) | 1)))
            for i in range(then_read):
                out.append((yield from self.read_byte(i < then_read - 1)))
        yield from self.stop()
        return acks, out

    def read_regs(self, addr, reg, n):
        yield from self.start()
        acks = [(yield from self.write_byte(addr << 1)),
                (yield from self.write_byte(reg))]
        yield from self.start()                     # repeated START
        acks.append((yield from self.write_byte((addr << 1) | 1)))
        out = []
        for i in range(n):
            out.append((yield from self.read_byte(i < n - 1)))
        yield from self.stop()
        return acks, out


def controller(b, res):
    m = I2CMaster(b)
    m.scl(1)
    m.sda(1)
    yield 200
    res["read1"] = yield from m.read_regs(0x51, 0x02, 7)
    yield 400
    res["write"] = yield from m.write_regs(0x51, 0x02, T_NEW)
    yield 400
    res["read2"] = yield from m.read_regs(0x51, 0x02, 7)
    yield 400
    # a data byte broken by a repeated START (after a 1) and by a STOP (after a 0):
    # nothing may be written, and the chip must follow the new transaction
    res["sr"] = yield from m.aborted(0x51, 0x02, [0, 1, 1], then_read=7)
    yield 400
    res["stop"] = yield from m.aborted(0x51, 0x05, [1, 0, 0, 1, 0])
    yield 400
    res["read3"] = yield from m.read_regs(0x51, 0x02, 7)
    yield 400
    res["other"] = yield from m.write_regs(0x50, 0x00, [0x55])     # an EEPROM, not us
    yield 400


def bcd_str(regs):
    """The decoder's 'DD.MM.YY hh:mm:ss' of registers 0x02-0x08."""
    s, mi, h, d, _w, mo, y = regs
    b = lambda v: (v >> 4) * 10 + (v & 15)  # noqa: E731
    return "%02d.%02d.%02d %02d:%02d:%02d" % (b(d & 0x3F), b(mo & 0x1F), b(y), b(h & 0x3F),
                                             b(mi & 0x7F), b(s & 0x7F))


def test_rtc8564(b):
    image, syms = src("blind/rtc8564.setl", 0)
    h = b.host
    yield h.load_image(image)
    yield h.write_tape(PAGE << 8, bytes(T_OLD + [0] * 7))
    yield h.config_lane(0, start=syms["rtc8564"], msb=True, outmap=[("uio1", "od", False)],
                        outinit=0xF, match=0xA2, mask=0xFE)
    yield h.config_tape(0, pbase=PAGE)
    yield h.run(1)
    yield b.wait(100)

    res = {}
    t0 = b.cycle
    m = b.spawn(controller(b, res), "i2c-controller")
    yield b.until(b.done(m), limit=400_000, what="I2C controller")

    acks, got = res["read1"]
    assert acks == [True, True, True], f"read 1 ACKs {acks}"
    assert got == T_OLD[2:], f"read 1 got {[hex(x) for x in got]}"
    assert res["write"] == [True] * (2 + len(T_NEW)), f"write ACKs {res['write']}"
    acks, got = res["read2"]
    assert acks == [True, True, True], f"read 2 ACKs {acks}"
    assert got == T_NEW, f"read 2 got {[hex(x) for x in got]}"
    assert res["sr"] == ([True, True, True], T_NEW), f"aborted by Sr: {res['sr']}"
    assert res["stop"] == ([True, True], []), f"aborted by STOP: {res['stop']}"
    assert res["read3"] == ([True, True, True], T_NEW), f"read 3: {res['read3']}"
    assert res["other"] == [False], f"0xA0 was ACKed: {res['other']}"

    yield h.run(0)
    page = yield h.read_tape(PAGE << 8, 16)
    assert list(page[:9]) == T_OLD[:2] + T_NEW, f"register page {page.hex()}"
    assert not any(page[9:]), f"register page {page.hex()}"

    old, new = bcd_str(T_OLD[2:]), bcd_str(T_NEW)
    expect = ["Read register 02: 59", "Read register 08: 25", "Read date/time: " + old]
    expect += ["Write register %02X: %02X" % (2 + i, v) for i, v in enumerate(T_NEW)]
    expect += ["Write date/time: " + new]
    expect += ["Read register %02X: %02X" % (2 + i, v) for i, v in enumerate(T_NEW)]
    expect += ["Read date/time: " + new] * 3      # read 2, the read after Sr, read 3
    b.judge("rtc8564", {"scl": "uio0", "sda": "uio1"}, "i2c:scl=scl:sda=sda,rtc8564",
            "rtc8564=read:write:reg-read:reg-write", expect, ns_per_cycle=CLK_NS, t0=t0)


TESTS = {"rtc8564": test_rtc8564}
