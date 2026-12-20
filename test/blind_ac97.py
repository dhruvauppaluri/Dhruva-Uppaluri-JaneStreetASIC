"""Blind trial: AC'97 (AC-link), judged by sigrok's `ac97` decoder.

The chip is the AC'97 controller: it drives SYNC and SDATA_OUT, and RESET#.
The testbench is the codec's clock: once RESET# is released it runs BIT_CLK at
the real 12.288 MHz against the chip's 48 MHz clock (125/64 clocks per half
period, rounded to whole clocks, as a free-running oscillator would land).
The chip shifts SYNC and SDATA_OUT on BIT_CLK's rising edges with its two bit
engines in external-clock mode; the codec (and sigrok) sample on the falling
edges.  Four frames (register writes, a register read, PCM in slots 3/4) are
served from the tape and repeat without the host.

Pins: ui0 = BIT_CLK (in), uo0 = SDATA_OUT, uo1 = SYNC, uo2 = RESET#.
"""
from protobench import src
from setl import isa

CLK_HZ = 48e6
NS_PER_CYCLE = 1e9 / CLK_HZ          # 20.83 ns
HALF = 125 / 64                      # BIT_CLK half period in 48 MHz clocks (12.288 MHz)


def frame(tag_slots, slots):
    """One 256-bit AC-link output frame as 32 bytes (MSB first).
    tag_slots: the slot numbers marked valid; slots: {n: 20-bit value}."""
    tag = 0x8000                                    # frame valid ("READY")
    for n in tag_slots:
        tag |= 1 << (15 - n)                        # slot 1 -> bit 14 ... slot 12 -> bit 3
    v = tag
    for n in range(1, 13):
        v = (v << 20) | (slots.get(n, 0) & 0xFFFFF)
    return v.to_bytes(32, "big"), tag


def cmd_write(reg, data):
    return {1: (reg & 0x7F) << 12, 2: (data & 0xFFFF) << 4}


def cmd_read(reg):
    return {1: (1 << 19) | ((reg & 0x7F) << 12), 2: 0}


# (description, valid slots, slots, expected decoder words)
FRAMES = [
    ([1, 2, 3, 4], {**cmd_write(0x02, 0x0808), 3: 0x5A820, 4: 0xA57E0},
     ["READY: 1", "VALID: f00", "CODEC: 0", "WRITE", "ADDR:  2", "DATA:  808",
      "5a820", "a57e0"]),
    ([1, 2, 3, 4], {**cmd_write(0x2C, 0xBB80), 3: 0x7FFF0, 4: 0x80010},
     ["READY: 1", "VALID: f00", "CODEC: 0", "WRITE", "ADDR: 2c", "DATA: bb80",
      "7fff0", "80010"]),
    ([1, 2, 3, 4], {**cmd_read(0x7C), 3: 0x5A820, 4: 0xA57E0},
     ["READY: 1", "VALID: f00", "CODEC: 0", "READ", "ADDR: 7c",
      "5a820", "a57e0"]),
    ([3, 4], {3: 0x00010, 4: 0xFFFF0},
     ["READY: 1", "VALID: 300", "CODEC: 0", "00010", "ffff0"]),
]


def tape_pages():
    data = bytearray()
    for vs, sl, _ in FRAMES:
        data += frame(vs, sl)[0]
    nb = len(data)
    assert nb <= 255 and nb % 32 == 0
    # SDATA_OUT page: preamble 0x00, the frames; the rest written too (the
    # IHP SRAM model starts as X), though the program never reads past NB.
    p0 = bytes([0x00]) + bytes(data)
    p0 += bytes(256 - len(p0))
    # SYNC page: high for 16 bits from the bit before each tag (region bit
    # 255 of the previous frame, or the preamble's last bit for the first).
    sync = bytearray(nb)
    for r in range(8 * nb):
        if r % 256 < 15 or r % 256 == 255:
            sync[r // 8] |= 0x80 >> (r % 8)
    p1 = bytes([0x01]) + bytes(sync)
    p1 += bytes(256 - len(p1))
    return p0, p1, nb


def codec_clock(b, bits, state):
    """The codec: holds BIT_CLK low while RESET# is low, then (after ~1 us)
    runs BIT_CLK at 12.288 MHz for `bits` cycles."""
    p = b.pins
    p.set_ui(0, 0)
    yield lambda: p.line("uo2") == 1
    yield 50
    t0 = b.cycle
    state["t0"] = t0
    for n in range(1, 2 * bits + 1):
        at = t0 + round(n * HALF)
        yield max(1, at - b.cycle)
        p.set_ui(0, n & 1)          # odd n: rising, even n: falling
    p.set_ui(0, 0)


def decode_link(b, start):
    """Independent check: sample SYNC and SDATA_OUT on falling BIT_CLK edges,
    find frames by SYNC's rise, return the 32-byte frames."""
    clk = b.la.edges("ui0", start)
    def level(pin, t):
        lv = 0
        for c, v in b.la.edges(pin, start):
            if c > t:
                break
            lv = v
        return lv
    falls = [c for (c, v), (pc, pv) in zip(clk[1:], clk) if v == 0 and pv == 1]
    sy = [level("uo1", c) for c in falls]
    do = [level("uo0", c) for c in falls]
    frames = []
    k = 2
    while k + 256 <= len(falls):
        if sy[k - 2] == 0 and sy[k - 1] == 1:
            bits = do[k:k + 256]
            frames.append(int("".join(map(str, bits)), 2).to_bytes(32, "big"))
            k += 256
        else:
            k += 1
    return frames


def test_ac97(b):
    p0, p1, nb = tape_pages()
    image, sym = src("blind/ac97.setl", 0, NB=str(nb))
    nframes = 2 * len(FRAMES)                      # two passes: the tape loops
    state = {}
    start = b.cycle
    yield b.host.load_image(image)
    yield b.host.write_tape(0, p0 + p1)
    got = yield b.host.read_tape(0, 512)
    assert bytes(got) == p0 + p1, "tape readback"
    yield b.host.config_tape(0, pbase=0)
    yield b.host.config_tape(1, pbase=1)
    yield b.host.config_lane(0, start=sym["ac97"], msb=True,
                             outmap=["uo0", None, "uo2"], outinit=0)
    yield b.host.config_lane(1, start=sym["ac97"], msb=True, outmap=["uo1"], outinit=0)
    for lane in (0, 1):
        yield b.host.config_be(lane, isa.BE_EN | isa.BE_NRZ, ctrl2=isa.BE2_EXT_RISE, csel=0)
    yield b.host.set_lanes(2)
    clkbits = 8 + 256 * nframes + 16
    h = b.spawn(codec_clock(b, clkbits, state), "codec")
    yield b.host.run(0b11)
    yield b.until(b.done(h), limit=20_000 + int(2 * HALF * clkbits), what="codec clock")
    yield b.wait(40)

    # no engine underrun or dropped `ser`
    for lane in (0, 1):
        st = yield b.host.be_status(lane)
        assert not st["ovr"], f"lane {lane}: ser dropped"

    frames = decode_link(b, start)
    want = [frame(vs, sl)[0] for vs, sl, _ in FRAMES] * 2
    assert len(frames) == nframes, f"decoded {len(frames)} frames, want {nframes}"
    for i, (g, w) in enumerate(zip(frames, want)):
        assert g == w, f"frame {i}: {g.hex()} != {w.hex()}"

    expect = []
    for _ in range(2):
        for _, _, words in FRAMES:
            expect += words
    b.judge("ac97", {"sync": "uo1", "clk": "ui0", "out": "uo0", "rst": "uo2"},
                  "ac97:sync=sync:clk=clk:out=out:rst=rst",
                  "ac97=slot-out-tag:slot-out-cmd-addr:slot-out-cmd-data:"
                  "slot-out-03:slot-out-04:error",
                  expect, ns_per_cycle=NS_PER_CYCLE, t0=start)


TESTS = {"ac97": test_ac97}
