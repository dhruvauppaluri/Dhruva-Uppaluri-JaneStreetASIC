"""Blind trial: ADE77xx (ADE7758 energy meter) -- the chip is the SPI device.

programs/blind/ade77xx.setl, lanes 0-1 (2-lane barrel, 48 MHz: one tick = 2
clocks).  Lane 0's bit engine receives DIN on SCLK falling edges, lane 1's
serializes DOUT on SCLK rising edges (SPI mode 1, as the ADE7758 datasheet
specifies).  The register file is on the tape: a 256-entry command -> offset
table (LBASE page 0) and the packed big-endian registers (PBASE page 1),
loaded with the ADE7758 reset values plus a few "measurements".  The test's
controller BFM runs SCLK at 2 MHz in real time (ns_per_cycle = 20.83) and
waits t9 = 4 us between a read command and its data, as the datasheet asks.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from protobench import src  # noqa: E402
from setl import isa  # noqa: E402

NS = 20.83                  # ns per clock at 48 MHz
HALF = 12                   # SCLK half period in clocks: 2 MHz
T9 = 192                    # 4 us between a read command and the data (datasheet t9)
SCLK, DIN, CS = 0, 1, 2     # ui pins
DOUT = "uio0"

# ADE7758 registers: addr -> (name, bits, reset value, writable)
REGS = {}


def _r(lo, hi, bits, rst, rw, names):
    for a, n in zip(range(lo, hi + 1), names.split()):
        REGS[a] = (n, bits, rst, rw)


_r(0x01, 0x09, 16, 0, False, "AWATTHR BWATTHR CWATTHR AVARHR BVARHR CVARHR AVAHR BVAHR CVAHR")
_r(0x0A, 0x0F, 24, 0, False, "AIRMS BIRMS CIRMS AVRMS BVRMS CVRMS")
_r(0x10, 0x10, 12, 0, False, "FREQ")
_r(0x11, 0x11, 8, 0, False, "TEMP")
_r(0x12, 0x12, 24, 0, False, "WFORM")
for a, n, rst in [(0x13, "OPMODE", 0x04), (0x14, "MMODE", 0xFC), (0x15, "WAVMODE", 0),
                  (0x16, "COMPMODE", 0x1C), (0x17, "LCYCMODE", 0x78)]:
    REGS[a] = (n, 8, rst, True)
REGS[0x18] = ("Mask", 24, 0, True)
REGS[0x19] = ("Status", 24, 0, False)
REGS[0x1A] = ("RSTATUS", 24, 0, False)
_r(0x1B, 0x1C, 16, 0xFFFF, True, "ZXTOUT LINECYC")
for a, n, rst, rw in [(0x1D, "SAGCYC", 0xFF, True), (0x1E, "SAGLVL", 0, True),
                      (0x1F, "VPINTLVL", 0xFF, True), (0x20, "IPINTLVL", 0xFF, True),
                      (0x21, "VPEAK", 0, False), (0x22, "IPEAK", 0, False), (0x23, "Gain", 0, True)]:
    REGS[a] = (n, 8, rst, rw)
_r(0x24, 0x3E, 12, 0, True, "AVRMSGAIN BVRMSGAIN CVRMSGAIN AIGAIN BIGAIN CIGAIN AWG BWG CWG "
   "AVARG BVARG CVARG AVAG BVAG CVAG AVRMSOS BVRMSOS CVRMSOS AIRMSOS BIRMSOS CIRMSOS "
   "AWATTOS BWATTOS CWATTOS AVAROS BVAROS CVAROS")
_r(0x3F, 0x41, 7, 0, True, "APHCAL BPHCAL CPHCAL")
_r(0x42, 0x44, 8, 0, True, "WDIV VARDIV VADIV")
REGS[0x45] = ("APCFNUM", 16, 0, True)
REGS[0x46] = ("APCFDEN", 12, 0x3F, True)
REGS[0x47] = ("VARCFNUM", 16, 0, True)
REGS[0x48] = ("VARCFDEN", 12, 0x3F, True)
REGS[0x7E] = ("CHKSUM", 8, 0, False)
REGS[0x7F] = ("Version", 8, 0x0D, False)     # die version: an arbitrary value

# the meter's "measurements" (read-only registers the device serves)
MEAS = {0x01: 0x1234, 0x0D: 0x1A2B3C, 0x10: 0x0C35, 0x11: 0x2A}


def nbytes(a):
    return (REGS[a][1] + 7) // 8


def tape_image():
    """(LUT page, data page): cmd byte -> offset; registers packed big-endian.
    Offsets 0xF0-0xF2 read as zero (unknown registers); 0xF8-0xFF is the
    scratch area for writes to read-only or unknown registers.  Lane 0 reads
    3 bytes from any offset, so every offset + 2 stays inside the page."""
    data = bytearray(256)
    off = {}
    p = 0
    for a in sorted(REGS):
        n = nbytes(a)
        off[a] = p
        v = MEAS.get(a, REGS[a][2])
        data[p:p + n] = v.to_bytes(n, "big")
        p += n
    assert p <= 0xF0
    ZERO, SCRATCH = 0xF0, 0xF8
    lut = bytearray(256)
    for cmd in range(256):
        a, w = cmd & 0x7F, cmd >> 7
        if a not in REGS:
            lut[cmd] = SCRATCH if w else ZERO
        elif w and not REGS[a][3]:
            lut[cmd] = SCRATCH
        else:
            lut[cmd] = off[a]
    return bytes(lut), bytes(data)


def spi_frame(b, out, rx, gap_after_cmd):
    """Controller BFM, SPI mode 1: the controller changes DIN on SCLK rising
    edges and samples DOUT on falling edges.  `out` is the bytes to send; the
    DOUT bytes go to `rx`."""
    p = b.pins
    p.set_ui(CS, 0)
    yield 48                                   # CS falling to first SCLK edge: 1 us
    for i, byte in enumerate(out):
        if i == 1 and gap_after_cmd:
            yield gap_after_cmd
        got = 0
        for k in range(8):
            p.set_ui(SCLK, 1)
            p.set_ui(DIN, (byte >> (7 - k)) & 1)
            yield HALF
            got = (got << 1) | p.line(DOUT)     # sampled at the falling edge
            p.set_ui(SCLK, 0)
            yield HALF
        rx.append(got)
    yield 2 * HALF
    p.set_ui(CS, 1)
    p.set_ui(DIN, 0)
    yield 96                                   # CS high for 2 us


def controller(b, script, log):
    for op, a, val in script:
        n = nbytes(a)
        rx = []
        if op == "w":
            yield from spi_frame(b, [0x80 | a] + list(val.to_bytes(n, "big")), rx, 0)
            log.append(("w", a, val))
        else:
            yield from spi_frame(b, [a] + [0] * n, rx, T9)
            log.append(("r", a, int.from_bytes(bytes(rx[1:]), "big")))


SCRIPT = [
    ("r", 0x7F, None),          # Version
    ("r", 0x13, None),          # OPMODE (reset 0x04)
    ("r", 0x1C, None),          # LINECYC (reset 0xFFFF)
    ("w", 0x23, 0x09),          # Gain
    ("w", 0x1C, 0x00C8),        # LINECYC: 200 half line cycles
    ("w", 0x18, 0x000E00),      # Mask
    ("r", 0x1C, None),
    ("r", 0x18, None),
    ("r", 0x23, None),
    ("r", 0x0D, None),          # AVRMS
    ("r", 0x01, None),          # AWATTHR
    ("r", 0x10, None),          # FREQ (12 bits in 2 bytes)
    ("r", 0x11, None),          # TEMP
    ("w", 0x0D, 0x000000),      # write to a read-only register: ignored
    ("r", 0x0D, None),
    ("w", 0x46, 0x0ABC),        # APCFDEN, 12 bits
    ("r", 0x46, None),
    ("r", 0x14, None),          # MMODE (reset 0xFC)
]


def expected():
    """What a real ADE7758 would answer, from the same register model."""
    regs = {a: MEAS.get(a, REGS[a][2]) for a in REGS}
    out = []
    for op, a, val in SCRIPT:
        if op == "w":
            if REGS[a][3]:
                regs[a] = val
            out.append(("w", a, val))
        else:
            out.append(("r", a, regs[a]))
    return out


def test_ade77xx(b):
    p = b.pins
    p.set_ui(CS, 1)                     # CS idle high, SCLK idle low (CPOL 0)
    p.set_ui(SCLK, 0)
    p.set_ui(DIN, 0)
    image, syms = src("blind/ade77xx.setl", 0)
    yield b.host.run(0)
    yield b.host.set_lanes(2)
    yield b.host.load_image(image)
    lut, data = tape_image()
    yield b.host.write_tape(0x000, lut)
    yield b.host.write_tape(0x100, data)
    yield b.host.config_tape(0, pbase=1, lbase=0)
    # lane 0: DIN receiver; lane 1: DOUT, tri-stated (slot 1 enables uio0)
    yield b.host.config_lane(0, start=syms["ade_rx"], msb=True, outmap=(), outinit=0)
    yield b.host.config_lane(1, start=syms["ade_tx"], msb=True, outmap=[("uio0", "oe", False)],
                             outinit=0)
    yield b.host.config_be(0, isa.BE_EN | isa.BE_RX | isa.BE_NRZ, ctrl2=isa.BE2_EXT_FALL,
                           isel=isa.PINS["ui1"], csel=isa.PINS["ui0"])
    yield b.host.config_be(1, isa.BE_EN | isa.BE_NRZ, ctrl2=isa.BE2_EXT_RISE,
                           isel=0, csel=isa.PINS["ui0"])
    yield b.host.link(1, 0)
    yield b.host.run(0b11)
    yield b.wait(200)
    t0 = b.cycle
    yield b.wait(200)
    log = []
    h = b.spawn(controller(b, SCRIPT, log), "ade7758_controller")
    yield b.until(b.done(h), limit=400_000, what="controller script")
    yield b.wait(200)
    want = expected()
    assert log == want, f"\n got {[(o, hex(a), hex(v)) for o, a, v in log]}" \
                        f"\nwant {[(o, hex(a), hex(v)) for o, a, v in want]}"
    # the register file on the tape holds the writes, and only the legal ones
    tape = yield b.host.read_tape(0x100, 256)
    _, d0 = tape_image()
    ok = {a: v for o, a, v in want if o == "w" and REGS[a][3]}
    off = {}
    pnt = 0
    for a in sorted(REGS):
        off[a] = pnt
        pnt += nbytes(a)
    for a, v in ok.items():
        assert bytes(tape[off[a]:off[a] + nbytes(a)]) == v.to_bytes(nbytes(a), "big"), hex(a)
    assert bytes(tape[off[0x0D]:off[0x0D] + 3]) == d0[off[0x0D]:off[0x0D] + 3]
    st = yield b.host.be_status(0)
    assert not st["ovr"], st
    st = yield b.host.be_status(1)
    assert not st["ovr"], st
    exp = [f"{REGS[a][0]}: {v:#x}" for o, a, v in want]
    b.judge("ade77xx", {"SCLK": "ui0", "MOSI": "ui1", "MISO": DOUT, "CS": "ui2"},
            "spi:clk=SCLK:mosi=MOSI:miso=MISO:cs=CS:cpol=0:cpha=1,ade77xx", "ade77xx",
            exp, ns_per_cycle=NS, t0=t0)


TESTS = {"ade77xx": test_ade77xx}
