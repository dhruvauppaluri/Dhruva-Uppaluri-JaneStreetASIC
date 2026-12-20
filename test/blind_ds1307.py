"""Blind trial: the chip is a Dallas DS1307 real-time clock (I2C target 0x68).

programs/blind/ds1307.setl: lane 0 is the I2C target (register pointer,
auto-increment, reads and writes of the 64-byte register file on the tape),
lane 1 is the clock (1 Hz SQW/OUT pin from the control register, BCD
seconds -> minutes -> hours counting, CH halts it).

The controller below is an independent I2C BFM at 100 kHz (the DS1307's bus
speed).  It sets the time, counts the square wave's falling edges (the clock
ticks there), reads the time back, checks a device at another address is
ignored (NACK), uses the battery-backed RAM and halts the clock (CH).  sigrok's i2c + ds1307 decoders judge the
waveform.  The test second is shortened (DIV/TA below); DIV=255, TA=46874 is
exactly 1 Hz at 48 MHz.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from protobench import src  # noqa: E402

SCL, SDA, SQW = 2, 3, 4          # uio pins
Q = 120                          # quarter bit in clocks: 100 kHz at 48 MHz
NS = 1000.0 / 48                 # ns per clock at 48 MHz
ADDR = 0x68
RTC_DIV, RTC_TA = 127, 124       # half second = 2*(DIV+1)*(TA+1) clocks (32000 here)


def bcd(v):
    return ((v // 10) << 4) | (v % 10)


def inc_table():
    """Lane 1 LBASE page: BCD v -> v+1, 0x59 -> 0x80 (carry marker)."""
    t = bytearray(256)
    for v in range(60):
        t[bcd(v)] = 0x80 if v == 59 else bcd(v + 1)
    return bytes(t)


def mask_table():
    """Lane 0 LBASE page: register pointer x -> x & 0x3F."""
    return bytes(x & 0x3F for x in range(256))


def controller(b, script, log):
    """I2C controller BFM (open-drain SCL/SDA). script: ('start',), ('sr',),
    ('stop',), ('w', byte) -> log ('ack', bit), ('r', ack) -> log ('rd', byte)."""
    p = b.pins

    def scl(v):
        p.drive(SCL, v)

    def sda(v):
        p.drive(SDA, v)

    def wbit(v):                 # SCL is low on entry and on exit
        sda(v)
        yield Q
        scl(1)
        yield 2 * Q
        scl(0)
        yield Q

    def rbit():
        sda(1)
        yield Q
        scl(1)
        yield Q
        v = p.line(f"uio{SDA}")
        yield Q
        scl(0)
        yield Q
        return v

    for op in script:
        if op[0] == "start":     # bus idle: SCL, SDA high
            assert p.line(f"uio{SCL}") and p.line(f"uio{SDA}"), "bus not idle"
            sda(0)
            yield 2 * Q
            scl(0)
            yield Q
        elif op[0] == "sr":      # repeated START
            sda(1)
            yield Q
            scl(1)
            yield 2 * Q
            sda(0)
            yield 2 * Q
            scl(0)
            yield Q
        elif op[0] == "stop":
            sda(0)
            yield Q
            scl(1)
            yield 2 * Q
            sda(1)
            yield 4 * Q
        elif op[0] == "w":
            for k in range(7, -1, -1):
                yield from wbit((op[1] >> k) & 1)
            a = yield from rbit()
            log.append(("ack", a))
        elif op[0] == "r":
            v = 0
            for _ in range(8):
                v = (v << 1) | (yield from rbit())
            yield from wbit(0 if op[1] else 1)
            log.append(("rd", v))


def sqw_watch(b, falls):
    while True:
        yield lambda: b.pins.line(f"uio{SQW}") == 1
        yield lambda: b.pins.line(f"uio{SQW}") == 0
        falls.append(b.cycle)


def write_regs(reg, data, addr=ADDR):
    return [("start",), ("w", addr << 1), ("w", reg)] + [("w", d) for d in data] + [("stop",)]


def read_regs(reg, n, addr=ADDR):
    return ([("start",), ("w", addr << 1), ("w", reg), ("sr",), ("w", (addr << 1) | 1)]
            + [("r", k < n - 1) for k in range(n)] + [("stop",)])


def t_ds1307(b):
    image, syms = src("blind/ds1307.setl", 0)
    yield b.host.load_image(image)
    regs = bytearray(64)
    regs[0] = 0x80               # power-on: CH set, clock halted
    regs[7] = 0x10               # SQWE, 1 Hz
    yield b.host.write_tape(0x000, bytes(regs))
    yield b.host.write_tape(0x100, inc_table())
    yield b.host.write_tape(0x200, mask_table())
    yield b.host.config_lane(0, start=syms["ds1307"], msb=True, outmap=[(f"uio{SDA}", "od")],
                             outinit=0xF, match=ADDR << 1, mask=0xFE)
    yield b.host.config_tape(0, pbase=0, lbase=2)
    yield b.host.config_lane(1, start=syms["rtc"], ta=RTC_TA, div=RTC_DIV, msb=True,
                             outmap=[(f"uio{SQW}", "od")], outinit=0xF, match=0x23, mask=0xFF)
    yield b.host.config_tape(1, pbase=0, lbase=1)
    yield b.host.run(3)

    falls = []
    b.spawn(sqw_watch(b, falls), "sqw")
    half = 2 * (RTC_DIV + 1) * (RTC_TA + 1)

    def i2c(script):
        log = []
        h = b.spawn(controller(b, script, log), "i2c")
        return h, log

    # 1. right after a tick (SQW falling edge), set Friday 18.12.2026 12:59:58
    yield b.until(lambda: len(falls) >= 1, limit=4 * half, what="SQW falling edge")
    yield b.wait(6000)
    t_set = [0x58, 0x59, 0x12, 0x06, 0x18, 0x12, 0x26, 0x10]
    h, log = i2c(write_regs(0x00, t_set))
    yield b.until(b.done(h), limit=200_000, what="write time")
    assert all(a == 0 for _, a in log), f"DS1307 did not ACK the write: {log}"
    tape = yield b.host.read_tape(0, 8)
    assert list(tape) == t_set, f"registers {list(tape)} != {t_set}"

    # 2. two ticks later the clock reads 13:00:00 (seconds, minutes carry; hours count)
    n0 = len(falls)
    yield b.until(lambda: len(falls) >= n0 + 2, limit=6 * half, what="two SQW ticks")
    p = [falls[k + 1] - falls[k] for k in range(len(falls) - 1)]
    assert all(d == 2 * half for d in p), f"SQW period {p} != {2 * half}"
    yield b.wait(6000)
    h, log = i2c(read_regs(0x00, 8))
    yield b.until(b.done(h), limit=200_000, what="read time")
    acks = [v for k, v in log if k == "ack"]
    got = [v for k, v in log if k == "rd"]
    assert acks == [0, 0, 0], f"acks {acks}"
    want = [0x00, 0x00, 0x13, 0x06, 0x18, 0x12, 0x26, 0x10]
    assert got == want, f"read {[hex(v) for v in got]} != {[hex(v) for v in want]}"

    # 3. a device at another address (an EEPROM at 0x50) is not answered
    h, log = i2c([("start",), ("w", 0x50 << 1), ("w", 0x00), ("stop",)])
    yield b.until(b.done(h), limit=100_000, what="foreign address")
    assert log[0] == ("ack", 1), f"answered address 0x50: {log}"

    # 4. RAM: write three bytes at 0x08 and read them back
    ram = [0x53, 0x70, 0x6C]
    h, log = i2c(write_regs(0x08, ram))
    yield b.until(b.done(h), limit=200_000, what="RAM write")
    assert all(a == 0 for _, a in log), log
    h, log = i2c(read_regs(0x08, 3))
    yield b.until(b.done(h), limit=200_000, what="RAM read")
    got = [v for k, v in log if k == "rd"]
    assert got == ram, f"RAM read {got} != {ram}"
    tape = yield b.host.read_tape(8, 3)
    assert list(tape) == ram

    # 5. halt the clock (CH = 1): seconds stop counting.  The write is placed
    # just after a tick: the registers are not double-buffered, so a write
    # racing the tick's read-modify-write of the seconds could be lost.
    n0 = len(falls)
    yield b.until(lambda: len(falls) >= n0 + 1, limit=6 * half, what="SQW tick")
    yield b.wait(6000)
    h, log = i2c(write_regs(0x00, [0x80 | 0x30]))
    yield b.until(b.done(h), limit=200_000, what="halt")
    n0 = len(falls)
    yield b.until(lambda: len(falls) >= n0 + 1, limit=6 * half, what="SQW tick")
    yield b.wait(6000)
    tape = yield b.host.read_tape(0, 3)
    assert list(tape) == [0xB0, 0x00, 0x13], [hex(v) for v in tape]
    yield b.wait(2000)

    expect = ["Second: 58", "Minute: 59", "Hour: 12", "Weekday: Friday", "Date: 18",
              "Month: 12", "Year: 26", "Square wave output: enabled",
              "Written date/time: Friday, 18.12.2026 12:59:58",
              "Second: 0", "Minute: 0", "Hour: 13", "Weekday: Friday",
              "Read date/time: Friday, 18.12.2026 13:00:00",
              "Ignoring non-DS1307 data (slave 0x50)",
              "SRAM: 0x53", "SRAM: 0x70", "SRAM: 0x6C", "Written date/time",
              "SRAM: 0x53", "SRAM: 0x70", "SRAM: 0x6C", "Read date/time",
              "Clock halt: 1", "Second: 30"]
    b.judge("ds1307", {"scl": f"uio{SCL}", "sda": f"uio{SDA}"},
            "i2c:scl=scl:sda=sda,ds1307", "ds1307", expect, ns_per_cycle=NS)


TESTS = {"ds1307": t_ds1307}
