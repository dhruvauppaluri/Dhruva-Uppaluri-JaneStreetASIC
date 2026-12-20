"""Blind trial: EM4305 / EM4205 reader -> tag commands (sigrok decoder `em4305`).

The chip is the reader: it sends a Login and a Write word (address 4, the
configuration word) by gating a 125 kHz field on uo0, at real speed
(48 MHz clock, 2-lane barrel, 1 tick = 41.67 ns; 1 field clock FC = 8 us =
192 ticks).  Program: programs/blind/em4305.setl; the bit stream is tape data.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from protobench import src  # noqa: E402

CLK_NS = 1e9 / 48e6          # 20.83 ns
FC = 384                     # clocks per field clock (125 kHz)
TICK = 2                     # clocks per lane tick (2-lane barrel)
FC_T = FC // TICK            # 192 ticks per field clock

S0, S1, SFRAME, SEND = 0x00, 0x40, 0xC0, 0x80


def _par(bits):
    return sum(bits) & 1


def _byte(v):
    return [(v >> (7 - i)) & 1 for i in range(8)]


def _data_rows(words4):
    """4 data bytes (each sent MSB first + even row parity), column parity, stop."""
    out = []
    for v in words4:
        out += _byte(v) + [_par(_byte(v))]
    col = words4[0] ^ words4[1] ^ words4[2] ^ words4[3]
    return out + _byte(col) + [0]


def login_frame(password):
    b = [0, 0, 0, 1, 1]                       # logic 0, command 001 (Login), parity
    b += _data_rows([(password >> s) & 0xFF for s in (0, 8, 16, 24)])
    assert len(b) == 50
    return b


def write_frame(addr, data_bits32):
    """data_bits32: the 32 data bits in the order sent (parity bits are added)."""
    b = [0, 0, 1, 0, 1]                       # logic 0, command 010 (Write word), parity
    a = [(addr >> i) & 1 for i in range(4)] + [0, 0]
    b += a + [_par(a)]
    words = [int("".join(map(str, data_bits32[8 * k:8 * k + 8])), 2) for k in range(4)]
    b += _data_rows(words)
    assert len(b) == 57
    return b, words


def config_bits(rate=3, enc=1, delay=0, lwr=6, rlogin=1, wlogin=0, disable=0, rtf=0, pigeon=0):
    """The configuration word as sigrok's decoder reads it (data-bit positions,
    i.e. frame positions with the row-parity bits removed)."""
    d = [0] * 32
    d[2], d[3], d[4] = (rate >> 2) & 1, (rate >> 1) & 1, rate & 1
    d[6], d[7] = enc & 1, (enc >> 1) & 1
    d[12], d[13] = delay & 1, (delay >> 1) & 1
    d[14], d[15], d[16], d[17] = (lwr >> 3) & 1, (lwr >> 2) & 1, (lwr >> 1) & 1, lwr & 1
    d[18], d[20], d[23], d[24], d[26] = rlogin, wlogin, disable, rtf, pigeon
    return d


def own_decode(edges):
    """Independent check of the line: a level of more than 12 FC is a field gap;
    a gap of more than 40 FC is a first field stop (a new command); every other
    gap is a 0 bit, after one 1 bit per 32 FC of carrier beyond the 20 FC that
    precede each 0.  Returns the commands (bit lists)."""
    gaps = [(a, c) for (a, _), (c, _) in zip(edges, edges[1:]) if c - a > 12 * FC]
    frames, cur, prev_end = [], None, None
    for a, c in gaps:
        if c - a > 40 * FC:
            if cur:
                frames.append(cur)
            cur = []
        elif cur is not None:
            on = (a - prev_end) / FC
            cur += [1] * round((on - 20) / 32) + [0]
        prev_end = c
    if cur:
        frames.append(cur)
    return frames


def test_em4305(b):
    image, sym = src("blind/em4305.setl", 0)
    yield b.host.run(0)
    yield b.host.load_image(image)

    pw = 0x12345678
    lf = login_frame(pw)
    cfg = config_bits()
    wf, words = write_frame(4, cfg)
    tape = []
    for fr in (lf, wf):
        tape.append(SFRAME)
        tape += [S1 if x else S0 for x in fr]
    tape.append(SEND)
    tape.append(SEND)                         # spare byte (never read; keeps the SRAM model defined)
    assert len(tape) <= 2048
    yield b.host.write_tape(0, bytes(tape))
    yield b.host.set_lanes(2)
    yield b.host.config_tape(0, pbase=0)
    # lane 0: envelope (slot 0 = 1 is a gap). TA = 20 FC, TB = 32 FC, less the
    # 3-4 decision ticks per symbol.
    yield b.host.config_lane(0, start=sym["em_env"], ta=20 * FC_T - 4, tb=32 * FC_T - 4,
                             msb=True, outmap=["uo0"], outinit=0)
    # lane 1: carrier, half period 4 us = 96 clocks = 48 ticks
    yield b.host.config_lane(1, start=sym["em_car"], ta=FC_T // 2 - 1, outmap=["uo0"], outinit=0)
    t0 = b.cycle
    yield b.host.run(3)
    # wait until lane 0 has played the whole tape (em_fin raises a host event)
    for _ in range(60):
        yield b.wait(100_000)
        st = yield b.host.status(0)
        if st["event"]:
            break
    else:
        raise AssertionError("em_fin never reached")
    yield b.wait(340 * FC)                    # > 300 FC of field: the decoder closes the command

    edges = b.la.edges("uo0", t0)
    got = own_decode(edges)
    assert got == [lf, wf], f"own decode: {got} want {[lf, wf]}"

    pwb = [(pw >> s) & 0xFF for s in (0, 8, 16, 24)]
    expect = (["Login"] + [f"Data: {v:X}" for v in pwb] + ["Column parity OK", "Stop bit",
              f"Login password: {pw:X}"] +
              ["Write word", "Addr: 4"] + [f"Data: {v:X}" for v in words] +
              ["Column parity OK", "Stop bit", "Data rate: RF/32", "Encoder: Manchester",
               "Delayed on: No delay", "Last default read word: 6", "Read login: 1",
               "Write login: 0", "Disable: 0", "Reader talk first: 0", "Pigeon mode: 0"])
    b.judge("em4305", {"data": "uo0"}, "em4305:data=data", "em4305=fields:decode", expect,
            ns_per_cycle=CLK_NS, t0=t0, unit="us")


TESTS = {"em4305": test_em4305}
