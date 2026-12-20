"""Blind trial: ADF4350/ADF4351 PLL synthesizer programming (sigrok `adf435x`).

The chip is the controller: hostless, it writes the six 32-bit registers of an
ADF4351 (R5 first, R0 last, as the datasheet orders them) from the tape over
the part's 3-wire interface: CLK (uo1), DATA (uo0), LE (uo2).  Each word is
32 bits MSB first, clocked into the part on CLK's rising edge while LE is low;
an LE pulse then latches it into the register its 3 control bits select.

Real time: 48 MHz clock, 2-lane barrel, BE_PER = 3 (4 clocks a bit: a
12 MHz CLK with 41.7 ns high and low; the part allows 20 MHz, 25 ns), LE high
for 2 ticks (83 ns; the part needs 20 ns).
"""
from protobench import src
from setl import isa

NS = 20.83            # ns per clock at 48 MHz
PER = 3               # bit period - 1, in clocks
TA = 1                # LE high: TA + 1 ticks

# 25 MHz PFD, 4.4 GHz fundamental (INT 176), +5 dBm, digital lock detect
REGS = [
    0x00580005,       # R5: LD pin = digital lock detect
    0x008C803C,       # R4: fundamental feedback, ÷1, band-select div 200, RF out on, +5 dBm
    0x000004B3,       # R3: clock divider 150
    0x18004E42,       # R2: MUXOUT digital lock detect, R = 1, CP 2.50 mA, PD positive
    0x08008011,       # R1: prescaler 8/9, phase 1, MOD 2
    0x00580000,       # R0: INT 176, FRAC 0
]

EXPECT = [
    "Register: 5", "LD Pin Mode: Digital Lock Detect",
    "Register: 4", "Output Power: +5dBm", "Output Enable: Enabled",
    "Band Select Clock Divider: 200", "Feedback Select: Fundamental",
    "Register: 3", "Clock Divider: 150",
    "Register: 2", "PD Polarity: Positive", "2.50mA", "R Counter: 1",
    "MUXOUT: Digital Lock Detect",
    "Register: 1", "MOD: 2", "Phase: 1", "Prescalar: 8/9",
    "Register: 0", "FRAC: 0", "INT: 176",
]


def tape_image(regs):
    """Per word: 4 bytes MSB first, then the 'more' byte (0x80: another word
    follows).  One spare byte after the end keeps the SRAM model defined."""
    t = bytearray()
    for i, r in enumerate(regs):
        t += r.to_bytes(4, "big")
        t.append(0x80 if i + 1 < len(regs) else 0x00)
    t.append(0x00)
    return bytes(t)


def capture(la, t0):
    """An independent ADF435x receiver on the logic-analyser record: shift
    DATA on each CLK rise while LE is low; latch the word on LE's rise.
    Also returns the shortest CLK high / low, LE high and CLK-fall-to-LE-rise
    intervals, in clocks."""
    words, sh, n = [], 0, 0
    prev = None
    last = {"clk1": None, "clk0": None, "le1": None}
    tmin = {"clk_hi": 1 << 30, "clk_lo": 1 << 30, "le_hi": 1 << 30, "clk_le": 1 << 30}
    for cyc, ui, uo, uio in la.rec:
        if cyc < t0:
            prev = uo
            continue
        d, c, le = uo & 1, (uo >> 1) & 1, (uo >> 2) & 1
        if prev is not None:
            pc, ple = (prev >> 1) & 1, (prev >> 2) & 1
            if c and not pc:
                if last["clk0"] is not None and n:
                    tmin["clk_lo"] = min(tmin["clk_lo"], cyc - last["clk0"])
                last["clk1"] = cyc
                if not le:
                    sh = ((sh << 1) | d) & 0xFFFFFFFF
                    n += 1
            if pc and not c:
                tmin["clk_hi"] = min(tmin["clk_hi"], cyc - last["clk1"])
                last["clk0"] = cyc
            if le and not ple:
                assert n == 32, f"LE rose after {n} bits"
                tmin["clk_le"] = min(tmin["clk_le"], cyc - last["clk0"])
                words.append(sh)
                last["le1"] = cyc
                sh, n = 0, 0
            if ple and not le:
                tmin["le_hi"] = min(tmin["le_hi"], cyc - last["le1"])
        prev = uo
    return words, tmin


def test_adf435x(b):
    image, sym = src("blind/adf435x.setl", 0)
    yield b.host.run(0)
    yield b.host.load_image(image)
    yield b.host.write_tape(0, tape_image(REGS))
    yield b.host.config_tape(0, pbase=0)
    yield b.host.config_lane(0, start=sym["adf435x"], ta=TA, msb=True,
                             outmap=["uo0", "uo1", "uo2"], outinit=0)
    # bit engine: TX, NRZ, NCO, clock out on slot 1, idle low
    yield b.host.config_be(0, isa.BE_EN | isa.BE_NRZ, ctrl2=isa.BE2_CLKOUT, per=PER)
    yield b.wait(100)
    t0 = b.cycle
    yield b.wait(200)                       # idle bus for the decoder
    yield b.host.run(1)

    def le_pulses():
        return sum(1 for c, v in b.la.edges("uo2", t0) if v == 0 and c > t0)

    yield b.until(lambda: le_pulses() >= len(REGS), 20_000, "six LE pulses")
    yield b.wait(400)
    st = yield b.host.status(0)
    assert st["event"], "lane 0 did not reach adf_done"
    assert le_pulses() == len(REGS)

    words, tmin = capture(b.la, t0)
    assert words == REGS, [hex(w) for w in words]
    # ADF4351 serial timing (datasheet t4/t5 25 ns, t6 10 ns, t7 20 ns), in clocks
    assert tmin["clk_hi"] * NS >= 25 and tmin["clk_lo"] * NS >= 25, tmin
    assert tmin["clk_le"] * NS >= 10 and tmin["le_hi"] * NS >= 20, tmin

    b.judge("adf435x", {"clk": "uo1", "data": "uo0", "le": "uo2"},
            "spi:clk=clk:mosi=data:cs=le,adf435x", "adf435x", EXPECT,
            ns_per_cycle=NS, t0=t0, tail_ns=2000)


TESTS = {"adf435x": test_adf435x}
