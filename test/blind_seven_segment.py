"""Blind trial: sigrok `seven_segment` (a static 7-segment display, 8 pins).

The chip is a hostless display driver: lanes 0 and 1 run the same records
(programs/blind/seven_segment.setl) and show a stream of digit codes from the
tape, each for TA+14 ticks.  Lane 0 drives a b c d (uo0-uo3), lane 1 drives
e f g (uo4-uo6) and dp (uio0); each lane has its own lookup table on the tape.

Time scaling: real 48 MHz clock, 2-lane barrel (one tick = 2 clocks = 41.7 ns),
ns_per_cycle = 20.83.  Only the dwell is short (TA = 500, about 21 us a digit)
to keep the simulation fast; on silicon DIV = 255, TA = 46874 gives 0.5 s a
digit with the same program.  The decoder itself has no timing assumptions.
"""
import protobench as pb
from protobench import src

# sigrok's table (libsigrokdecode seven_segment/pd.py), segments a..g
SEG = {
    " ": "0000000", "0": "1111110", "1": "0110000", "2": "1101101", "3": "1111001",
    "4": "0110011", "5": "1011011", "6": "1011111", "7": "1110000", "8": "1111111",
    "9": "1111011", "A": "1110111", "B": "0011111", "C": "1001110", "D": "0111101",
    "E": "1001111", "F": "1000111",
}
DECODE = {v: k for k, v in SEG.items()}

BLANK, DP, END = 0x10, 0x20, 0xFF
POISON_A = "0001"          # a b c d: only d lit -- no digit and not blank
POISON_B = "010"           # e f g: only f lit -- no digit and not blank
TA = 500

PINS = {"a": "uo0", "b": "uo1", "c": "uo2", "d": "uo3",
        "e": "uo4", "f": "uo5", "g": "uo6", "dp": "uio0"}


def code_segments(code):
    """Code -> (segments a..g, dp): low nibble = hex digit, 0x10 = blank,
    0x20 = decimal point; any other code shows blank."""
    if code & 0x10:
        ch = " "
    else:
        ch = "0123456789ABCDEF"[code & 15]
    if code & ~0x3F:
        return SEG[" "], 0
    return SEG[ch], (code >> 5) & 1


def tables():
    """The LBASE pages of lane 0 (abcd) and lane 1 (efg dp): high nibble =
    poison pattern, low nibble = the segments; nibble bit 3 -> slot 0."""
    t0, t1 = bytearray(256), bytearray(256)
    for code in range(256):
        s, dp = code_segments(code)
        t0[code] = int(POISON_A + s[0:4], 2)
        t1[code] = int(POISON_B + "0" + s[4:7] + str(dp), 2)
    return bytes(t0), bytes(t1)


def stream_text(codes):
    out = []
    for c in codes:
        s, dp = code_segments(c)
        out.append(DECODE[s] + ("." if dp else ""))
    return out


# what the display shows: every hex digit, some with the point, a repeated
# digit (it must show as two separate digits), a blank between two digits,
# and a final blank so the decoder closes the last digit
CODES = ([0x0, 0x1, 0x2, 0x3, 0x4, 0x5, 0x6, 0x7, 0x8, 0x9, 0xA, 0xB, 0xC, 0xD, 0xE, 0xF]
         + [DP | 0x8, 0x8, DP | 0x3, 0x1, 0x1, BLANK, 0x7, DP | BLANK, 0x2, BLANK])


def state_text(lv):
    s = "".join(str(lv[p]) for p in "abcdefg")
    if s not in DECODE:
        return None
    return DECODE[s] + ("." if lv["dp"] else "")


def t_seven_segment(b):
    image, syms = src("blind/seven_segment.setl", 0)
    yield b.host.load_image(image)
    t0, t1 = tables()
    stream = bytearray([END] * 256)
    stream[:len(CODES)] = bytes(CODES)
    yield b.host.write_tape(0x000, bytes(stream))     # page 0: the digit stream
    yield b.host.write_tape(0x100, t0)                # page 1: lane 0 table
    yield b.host.write_tape(0x200, t1)                # page 2: lane 1 table
    start = syms["seg_start"]
    yield b.host.config_lane(0, start, ta=TA, msb=True, outmap=["uo0", "uo1", "uo2", "uo3"],
                             outinit=0, match=END, mask=0xFF)
    yield b.host.config_lane(1, start, ta=TA, msb=True, outmap=["uo4", "uo5", "uo6", "uio0"],
                             outinit=0, match=END, mask=0xFF)
    yield b.host.config_tape(0, pbase=0, lbase=1, ptr=0)
    yield b.host.config_tape(1, pbase=0, lbase=2, ptr=0)
    yield b.wait(200)
    tstart = b.cycle
    yield b.host.run(3)                               # both lanes in one clock
    per_digit = 2 * (TA + 14)
    yield b.wait(per_digit * (len(CODES) + 2))

    # both lanes read the whole stream and its end code, and stopped there
    # (the PC debug registers do not read back on the model, so check PTR)
    for lane in (0, 1):
        lo = yield b.host.xread(lane, 0xC)
        hi = yield b.host.xread(lane, 0xD)
        assert (hi << 8 | lo) == len(CODES) + 1, (lane, hi, lo)

    # independent check of the pins: every pin state the display passes
    # through, decoded with sigrok's table; intermediate states must not decode
    before = [r for r in b.la.rec if r[0] < tstart]
    rec = [(tstart,) + before[-1][1:]] + [r for r in b.la.rec if r[0] >= tstart]
    states = []
    for cyc, ui, uo, uio in rec:
        lv = {p: ((uo >> int(pin[2:])) & 1) if pin.startswith("uo") and not pin.startswith("uio")
              else ((uio >> int(pin[3:])) & 1) for p, pin in PINS.items()}
        states.append((cyc, lv))
    shown = [state_text(lv) for _, lv in states]
    dec = [s for s in shown if s is not None]
    want = [" "] + stream_text(CODES)
    assert dec == want, f"decoded {dec}\n want {want}"
    # each digit is held for its dwell; the undecodable gaps are short
    # (the first state is the idle blank before the lanes start)
    for (c0, lv), (c1, _) in zip(states[1:], states[2:]):
        if state_text(lv) is None:
            assert c1 - c0 <= 12, (c0, c1, lv)
        else:
            assert c1 - c0 >= 2 * TA, (c0, c1, lv)

    # sigrok: annotations end at the next change, so every code but the last
    # (blank) is reported; blanks are annotated as " " and drop out of the match
    expect = [s for s in stream_text(CODES)[:-1] if s.strip()]
    b.judge("seven_segment", dict(PINS),
            "seven_segment:a=a:b=b:c=c:d=d:e=e:f=f:g=g:dp=dp", "seven_segment",
            expect, ns_per_cycle=20.83, t0=tstart - 100, unit="ns")


TESTS = {"seven_segment": t_seven_segment}

if __name__ == "__main__":
    pb.run_model(t_seven_segment)
    print("ok")
