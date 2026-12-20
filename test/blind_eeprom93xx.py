"""Blind trial: the chip as a 93xx Microwire EEPROM (93C56-style, x16).

programs/blind/eeprom93xx.setl runs on lane 0 (2-lane barrel, 48 MHz: one tick
= 2 clocks = 41.7 ns).  A Microwire controller written here (a BFM, not the
chip) drives CS = ui0, SK = ui1, DI = ui2 at SK = 2 MHz (the 93C56's maximum
below 4.5 V) and reads DO from uio0, which the chip drives only while it sends
data or ready/busy status (tri-state, pulled up when released).

The controller runs every instruction of the part: READ (sequential, and with
the don't-care A7 set), WRITE and ERASE with the write-enable latch off
(ignored) and on, EWEN, EWDS, WRAL and ERAL, and polls the ready/busy status
after each programming cycle.  Every word read is checked against a Python
model of the part, and so is the whole tape afterwards.  Then sigrok's
microwire + eeprom93xx decoders read the pins.

Scaling: SK and DO timing are real time at 48 MHz.  The self-timed write cycle
tWC (TB) is 100 us here, shorter than a real part's 1-5 ms, to keep the RTL
simulation short; TB is 16 bits, so up to 2.7 ms on silicon.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from protobench import src  # noqa: E402

NS = 20.83          # ns per clock at 48 MHz
HALF = 12           # SK half period in clocks: 250 ns -> SK = 2 MHz
TWC = 2399          # TB: tWC = 2400 ticks of 41.7 ns = 100 us
WORDS = 128
CS, SK, DI = 0, 1, 2
DO = "uio0"


def initial_words():
    return [((0x5A00 + 0x0301 * i) ^ (i << 9)) & 0xFFFF for i in range(WORDS)]


def addr_bits(a):
    return [(a >> (7 - k)) & 1 for k in range(8)]


def word_bits(w):
    return [(w >> (15 - k)) & 1 for k in range(16)]


class Ctl:
    """A Microwire controller: changes DI on SK falling, samples DO just
    before SK falls (as sigrok's microwire decoder does)."""

    def __init__(self, b):
        self.b = b
        self.p = b.pins
        self.log = []

    def frame(self, out_bits, n_in=0):
        p = self.p
        p.set_ui(SK, 0)
        p.set_ui(CS, 1)
        yield HALF                         # tCSS
        so = []
        for v in list(out_bits) + [0] * n_in:
            p.set_ui(DI, v)
            yield HALF
            p.set_ui(SK, 1)
            yield HALF
            so.append(self.p.line(DO))     # level as SK falls
            p.set_ui(SK, 0)
        yield HALF
        p.set_ui(DI, 0)
        p.set_ui(CS, 0)
        yield 4 * HALF                     # tCS: CS low between instructions
        return so

    def read(self, a, n):
        so = yield from self.frame([1, 1, 0] + addr_bits(a), 16 * n)
        n_cmd = 11
        dummy = so[n_cmd - 1]              # during A0: the dummy 0
        words = []
        for k in range(n):
            bits = so[n_cmd + 16 * k: n_cmd + 16 * (k + 1)]
            words.append(int("".join(map(str, bits)), 2))
        return dummy, words

    def status(self, limit=20_000):
        """CS high without clocks: DO = 0 while busy, 1 when ready."""
        p, b = self.p, self.b
        p.set_ui(CS, 1)
        yield 2 * HALF                     # tSV = 500 ns
        first = p.line(DO)
        t0 = b.cycle
        yield lambda: p.line(DO) == 1 or b.cycle - t0 > limit
        busy = b.cycle - t0
        ready = p.line(DO)
        yield 2 * HALF
        p.set_ui(CS, 0)
        yield 4 * HALF
        return first, ready, busy


def test_eeprom93xx(b):
    image, syms = src("blind/eeprom93xx.setl", 0)
    mem = initial_words()
    tape = b"".join(w.to_bytes(2, "big") for w in mem) + bytes([0xC3, 0x3C])  # + prefetch byte(s)
    yield b.host.load_image(image)
    yield b.host.write_tape(0, tape)
    yield b.host.config_tape(0, pbase=0, lbase=0)
    yield b.host.config_lane(0, start=syms["ee93"], tb=TWC, msb=True,
                             outmap=[(DO, "oe", False)], outinit=0)
    t0 = b.cycle
    yield b.host.run(1)
    yield b.wait(200)

    model = list(mem)
    ann = []           # what sigrok's eeprom93xx decoder must report, in order
    results = {}
    ctl = Ctl(b)

    def ctl_run():
        wen = False

        def rd(a, n):
            dummy, words = yield from ctl.read(a, n)
            want = [model[(a + k) & 0x7F] for k in range(n)]
            assert dummy == 0, f"READ {a:#x}: dummy bit {dummy}"
            assert words == want, f"READ {a:#x}: {[hex(w) for w in words]} != {[hex(w) for w in want]}"
            ann.extend(["Read word", f"0x{a:04x}"] + [f"0x{w:04x}" for w in want])

        def busy_check(what):
            first, ready, busy = yield from ctl.status()
            assert first == 0 and ready == 1, f"{what}: status {first}->{ready}"
            results.setdefault("busy", []).append(busy)
            ann.extend(["Busy", "Ready"])              # sigrok microwire status check

        def ext(bits2, name, data=None):
            nonlocal wen
            out = [1, 0, 0] + bits2 + [0] * 6 + (word_bits(data) if data is not None else [])
            yield from ctl.frame(out)
            ann.append(name)
            if data is not None:
                ann.append(f"0x{data:04x}")

        def write(a, w):
            yield from ctl.frame([1, 0, 1] + addr_bits(a) + word_bits(w))
            ann.extend(["Write word", f"0x{a:04x}", f"0x{w:04x}"])
            if wen:
                model[a & 0x7F] = w
                yield from busy_check(f"WRITE {a:#x}")

        def erase(a):
            yield from ctl.frame([1, 1, 1] + addr_bits(a))
            ann.extend(["Erase word", f"0x{a:04x}"])
            if wen:
                model[a & 0x7F] = 0xFFFF
                yield from busy_check(f"ERASE {a:#x}")

        yield from rd(0x10, 3)                     # sequential read
        yield from write(0x20, 0x1111)             # write-protected: ignored
        yield from ext([1, 1], "Write enable")     # EWEN
        wen = True
        yield from write(0x20, 0xBEEF)
        yield from erase(0x21)
        yield from rd(0x9F, 3)                     # A7 is don't-care: words 1F, 20, 21
        yield from ext([0, 0], "Write disable")    # EWDS
        wen = False
        yield from write(0x22, 0x2222)             # ignored again
        yield from rd(0x22, 1)
        yield from ext([1, 1], "Write enable")
        wen = True
        yield from ext([0, 1], "Write all memory", 0xA55A)   # WRAL
        model[:] = [0xA55A] * WORDS
        yield from busy_check("WRAL")
        yield from rd(0x7E, 2)
        yield from ext([1, 0], "Erase all memory")           # ERAL
        model[:] = [0xFFFF] * WORDS
        yield from busy_check("ERAL")
        yield from ext([0, 0], "Write disable")
        wen = False
        yield from erase(0x05)                     # ignored
        yield from rd(0x04, 2)
        yield 40 * HALF

    h = b.spawn(ctl_run(), "microwire-controller")
    yield b.until(b.done(h), limit=400_000, what="controller")
    got = yield b.host.read_tape(0, 2 * WORDS)
    want = b"".join(w.to_bytes(2, "big") for w in model)
    assert bytes(got) == want, "tape after the run does not match the EEPROM model"
    busy = results["busy"]
    assert len(busy) == 4 and all(x > 0 for x in busy), busy

    b.judge("eeprom93xx", {"CS": f"ui{CS}", "SK": f"ui{SK}", "SI": f"ui{DI}", "SO": DO},
            "microwire:cs=CS:sk=SK:si=SI:so=SO,eeprom93xx", "microwire=status,eeprom93xx", ann,
            ns_per_cycle=NS, t0=t0)


TESTS = {"eeprom93xx": test_eeprom93xx}
