"""Blind trial: rc_encode (PT2262 / HX2262 / SC5262 remote-control encoder).

One light lane (lane 2, 4-lane barrel) plays a PT2262: the 12 tri-state pins
(A0..A11/D0) of the code word sit on the tape, one byte per pin, and the lane
sends the word followed by a sync bit for as long as TE (ui0, active low, as on
the PT2262) is held.  Releasing TE lets the word in flight finish.

Checks: an exact edge-grid decode written here (every pulse is 1a or 3a, the
sync low 31a, two whole words, nothing after TE is released), then sigrok's
rc_encode decoder (with its Maplin L95AR model, so the address and button
code words are checked too).
"""
from protobench import src

ORG = 0
LANE = 2                  # a light lane: both bit engines stay free
A_TICKS = 300             # pulse unit a, in lane ticks (4 clocks each in 4-lane mode)
CLK_NS = 1000.0 / 48      # 48 MHz: a = 300 * 4 clocks = 25 us (fosc = 4/a = 160 kHz)
TAPE = 0x300              # tape page holding the code word
CODE = "0f10f1101ff0"     # A0 .. A11/D0
TRIT_BYTE = {"0": 0x00, "1": 0xC0, "f": 0x40}
TRIT_PULSES = {"0": "SS", "1": "LL", "f": "SL"}


def expected_wave(code, words):
    """(level, units of a) from the first rising edge."""
    w = []
    for _ in range(words):
        for t in code:
            for p in TRIT_PULSES[t]:
                w += [(1, 3), (0, 1)] if p == "L" else [(1, 1), (0, 3)]
        w += [(1, 1), (0, 31)]
    return w


def maplin(code):
    addr = "Addr " + " ".join(f"{i + 1}:" + ("on" if code[i] == "0" else "off") for i in range(6))
    z = [c == "0" for c in code]
    if z[6] and z[11]:
        btn = "A"
    elif z[7] and z[11]:
        btn = "B"
    elif z[9] and z[11]:
        btn = "C"
    elif z[8] and z[11]:
        btn = "D"
    else:
        btn = None
    return addr, ("Button " + btn + " ON/OFF") if btn else "Button Unknown"


def test_rc_encode(b):
    image, syms = src("blind/rc_encode.setl", ORG)
    clk_a = 4 * A_TICKS
    b.pins.set_ui(0, 1)                                   # TE released (pulled up)
    yield b.host.load_image(image)
    yield b.host.set_lanes(4)
    # + one pad byte: after the last pin the program prefetches the next byte,
    # which the sync then discards; on the IHP SRAM model an unwritten byte is X
    # (found by the IHP run after the trial; the program itself is unchanged)
    yield b.host.write_tape(TAPE, bytes(TRIT_BYTE[t] for t in CODE) + b"\x00")
    yield b.host.config_tape(LANE, pbase=TAPE >> 8)
    yield b.host.config_lane(LANE, start=syms["rc_encode"], ta=A_TICKS - 1, tb=2 * A_TICKS - 1,
                             msb=True, outmap=["uo0"], outinit=0)
    yield b.host.run(1 << LANE)
    yield b.wait(20 * clk_a)
    assert b.la.edges("uo0", 0)[-1][1] == 0 and len(b.la.edges("uo0", 0)) == 1, "line not idle"
    t0 = b.cycle
    b.pins.set_ui(0, 0)                                   # press: TE low
    yield b.wait(int(1.5 * 128 * clk_a))                  # into the second word
    b.pins.set_ui(0, 1)                                   # release mid-word
    yield b.wait(int(0.5 * 128 * clk_a) + 40 * clk_a)     # it finishes, then stays idle

    # ---- our own decode: every interval on the grid of a, exactly
    e = b.la.edges("uo0", t0)
    assert e[0][1] == 0 and len(e) > 1 and e[1][1] == 1, e[:3]
    first = e[1][0]
    lead = first - t0
    assert 4 * clk_a <= lead <= 5 * clk_a, f"first edge {lead} clocks after TE"
    got = []
    for (c0, v0), (c1, _) in zip(e[1:], e[2:]):
        assert (c1 - c0) % clk_a == 0, f"edge off the grid: {c1 - c0} clocks"
        got.append((v0, (c1 - c0) // clk_a))
    tail = b.cycle - e[-1][0]
    assert e[-1][1] == 0 and tail >= 31 * clk_a, f"line must end low and quiet ({tail})"
    got.append((0, 31))                                   # the last sync low runs on
    want = expected_wave(CODE, 2)
    assert got == want, f"waveform differs at {next(i for i, (x, y) in enumerate(zip(got, want)) if x != y) if len(got) == len(want) else (len(got), len(want))}"

    # ---- sigrok's decoder
    addr, btn = maplin(CODE)
    expect = []
    for _ in range(2):
        expect += [f": {t}" for t in CODE] + [f": {addr}", f": {btn}", ": Sync"]
    # the value keeps the ": " that follows the decoder's name, so a one-letter bit
    # value ("f", "1") can only match a bit line, never a letter inside "Addr ... off"
    b.judge("rc_encode", {"data": "uo0"}, "rc_encode:data=data:remote=maplin_l95ar",
            "rc_encode=bits:code-words", expect, ns_per_cycle=CLK_NS, t0=t0 - 10 * clk_a,
            unit="us", pattern=r"^\S+-\d+(: .*)$")


TESTS = {"rc_encode": test_rc_encode}
