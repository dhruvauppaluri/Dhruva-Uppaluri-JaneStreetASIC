"""Blind trial: EM4100 125 kHz RFID tag (sigrok decoder `em4100`).

The chip is the tag: lane 0 streams a 64-bit EM4100 frame from the tape into its
bit engine, which Manchester-codes it at RF/64 (64 carrier periods a bit), and
repeats it forever.  The waveform on uo0 must decode, in sigrok's em4100
decoder, to the tag ID, every frame.

Clock: the chip is clocked at CLK_HZ (a tag lives on its reader's 125 kHz
field; here the chip runs at 8 x the carrier, so one bit is 512 clocks).  The
program does not depend on the clock: BE_PER is the only rate setting
(at 48 MHz one RF/64 bit is 24576 clocks, BE_PER = 24575, which still fits).
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
from setl import isa  # noqa: E402
from protobench import src  # noqa: E402

CARRIER_HZ = 125_000
DATARATE = 64                      # RF/64
CLK_HZ = 1_000_000                 # chip clock in this test
BIT_CLK = CLK_HZ * DATARATE // CARRIER_HZ
NS_PER_CYCLE = 1e9 / CLK_HZ


def em4100_frame(tag):
    """The 64 bits of an EM4100 frame for a 40-bit ID, as 8 bytes (MSB first)."""
    nib = [(tag >> (36 - 4 * i)) & 0xF for i in range(10)]
    bits = [1] * 9
    for n in nib:
        row = [(n >> (3 - k)) & 1 for k in range(4)]
        bits += row + [sum(row) & 1]
    for k in range(4):
        bits.append(sum((n >> (3 - k)) & 1 for n in nib) & 1)
    bits.append(0)
    assert len(bits) == 64
    out = bytearray()
    for i in range(0, 64, 8):
        v = 0
        for b in bits[i:i + 8]:
            v = (v << 1) | b
        out.append(v)
    return bytes(out), bits


def manchester_check(edges, bits, start_clk, BIT_CLK=BIT_CLK):
    """Independent check of the line: every edge on the half-bit grid, and the
    level in each half equals EM4100's coding of the frame bits (as sigrok's
    em4100 decoder reads it with its default active-high polarity: a 1 is high
    then low, a 0 low then high; the engine codes IEEE 802.3, so the pin is
    mapped inverted)."""
    half = BIT_CLK // 2
    lvl_at = []
    for c, v in edges:
        lvl_at.append((c, v))

    def level(t):
        v = lvl_at[0][1]
        for c, x in lvl_at:
            if c > t:
                break
            v = x
        return v
    for i, b in enumerate(bits):
        t = start_clk + i * BIT_CLK
        first, second = level(t + half // 2), level(t + half + half // 2)
        assert (first, second) == ((1, 0) if b else (0, 1)), \
            f"bit {i}: halves {first}{second}, want {'10' if b else '01'}"
    end = start_clk + len(bits) * BIT_CLK
    for c, v in edges[1:]:
        if c > end:
            break
        assert (c - start_clk) % half == 0, f"edge at clock {c} off the half-bit grid"


def make_test(tag, frames=3, datarate=DATARATE):
    BIT_CLK = CLK_HZ * datarate // CARRIER_HZ

    def test(b):
        data, bits = em4100_frame(tag)
        image, sym = src("blind/em4100.setl", 0)
        yield b.host.run(0)
        yield b.host.load_image(image)
        yield b.host.write_tape(0, data)
        yield b.host.config_tape(0, pbase=0, ptr=0)
        yield b.host.config_lane(0, start=sym["em4100"], msb=True, outmap=[("uo0", "pp", True)], outinit=0)
        yield b.host.config_be(0, ctrl=isa.BE_EN | isa.BE_MANCH, ctrl2=0, per=BIT_CLK - 1)
        assert data == bytes((yield b.host.read_tape(0, 8))), "tape readback"
        t0 = b.cycle
        yield b.host.run(1)
        yield b.wait(frames * 64 * BIT_CLK + BIT_CLK)
        ed = b.la.edges("uo0", t0)
        # the line idles high (inverted 0); the first bit is a header 1, high then
        # low, so its first edge is the falling one at mid-bit
        assert ed[0][1] == 1
        fall = next(c for c, v in ed if v == 0)
        start = fall - BIT_CLK // 2
        manchester_check(ed, bits * frames, start, BIT_CLK)
        b.judge(f"em4100_rf{datarate}_{tag:010x}", {"DATA": "uo0"},
                f"em4100:data=DATA:datarate={datarate}:coilfreq={CARRIER_HZ}",
                "em4100=tag", [f"Tag: {tag:010X}"] * frames,
                ns_per_cycle=NS_PER_CYCLE, t0=t0, unit="us", tail_ns=0)
    return test


def test_em4100(b):
    yield from make_test(0x4D2E7B19A3, frames=3)(b)


def test_em4100_rf32(b):
    # another ID (all-ones data rows, customer 0x01) at RF/32: only BE_PER changes
    yield from make_test(0x01FFFFFFFF, frames=2, datarate=32)(b)


TESTS = {"em4100": test_em4100, "em4100_rf32": test_em4100_rf32}
