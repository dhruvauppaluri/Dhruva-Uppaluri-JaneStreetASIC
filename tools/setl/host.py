"""Host-side driver for SETL.

`Setl` turns high-level operations into SPI transactions.  The transport is
anything with `xfer(bytes) -> bytes` (one CS-framed transaction).  The same
code drives the cocotb testbench and real hardware (e.g. an RP2350 running
MicroPython/CPython with an SPI bridge).
"""
from . import isa

WREG, RREG, WMEM, RMEM = 0x00, 0x40, 0x80, 0xC0


class HostError(RuntimeError):
    """A program-memory access did not complete (see G_HOSTERR)."""
NOINC = 0x20


class Setl:
    def __init__(self, xfer):
        self.xfer = xfer

    # ---- raw access -------------------------------------------------------
    def write_regs(self, addr, data, noinc=False, page=0):
        self.xfer(bytes([WREG | (NOINC if noinc else 0) | page, addr]) + bytes(data))

    def read_regs(self, addr, n, noinc=False, page=0):
        r = self.xfer(bytes([RREG | (NOINC if noinc else 0) | page, addr]) + bytes(n))
        return r[2:]

    def write_reg(self, addr, val, page=0):
        self.write_regs(addr, [val], page=page)

    def read_reg(self, addr, page=0):
        return self.read_regs(addr, 1, page=page)[0]

    def write_mem(self, byte_addr, data, page=0):
        self.xfer(bytes([WMEM | page, (byte_addr >> 8) & 0xF, byte_addr & 0xFF]) + bytes(data))

    def read_mem(self, byte_addr, n, page=0):
        r = self.xfer(bytes([RMEM | page, (byte_addr >> 8) & 0xF, byte_addr & 0xFF]) + bytes(n))
        return r[3:]

    # ---- program loading ---------------------------------------------------
    def host_errors(self, clear=True):
        e = self.read_reg(isa.G_HOSTERR)
        if e & 3 and clear:
            self.write_reg(isa.G_HOSTERR, e & 3)
        return e

    def load_image(self, image, check=True):
        """Write {word_addr: 64-bit record} using one transaction per contiguous run.

        Lanes have priority on the record memory (that is what keeps their timing
        exact), so a write can only land in a clock where no lane fetches.  If the
        running lanes left no such clock, the chip flags it and this raises instead
        of returning as if the program had been loaded.  Stop the lanes (run(0))
        to load safely."""
        if check:
            self.host_errors()
        addrs = sorted(image)
        i = 0
        while i < len(addrs):
            j = i
            while j + 1 < len(addrs) and addrs[j + 1] == addrs[j] + 1:
                j += 1
            data = b"".join(image[a].to_bytes(8, "big") for a in addrs[i:j + 1])
            self.write_mem(addrs[i] * 8, data)
            i = j + 1
        if check:
            e = self.host_errors()
            if e:
                raise HostError(f"program memory write lost (HOSTERR={e:#x}): the running "
                                "lanes kept the memory busy; stop them with run(0) and reload")

    def load_json(self, obj, base=0):
        """Load an assembler JSON image (dict already parsed); returns the symbols.
        `base` relocates nothing: assemble with `.org` to place programs."""
        image = {int(a): int(w, 16) for a, w in obj["image"].items()}
        self.load_image(image)
        return obj["symbols"]

    def read_word(self, word_addr):
        return int.from_bytes(self.read_mem(word_addr * 8, 8), "big")

    # ---- SETL 2: tape, links, bit engines -----------------------------------
    def write_tape(self, byte_addr, data):
        self.write_mem(byte_addr, data, page=isa.MPAGE_TAPE)

    def read_tape(self, byte_addr, n):
        return self.read_mem(byte_addr, n, page=isa.MPAGE_TAPE)

    def xreg(self, lane, r, val):
        self.write_reg(0x10 * lane + r, val, page=isa.PAGE_X)

    def xread(self, lane, r):
        return self.read_reg(0x10 * lane + r, page=isa.PAGE_X)

    def config_be(self, lane, ctrl, ctrl2=0, per=0, isel=0, csel=0, sync=0, smask=0,
                  crcskip=0, idle=0):
        """Bit engine of a lane (write ctrl last: it holds EN)."""
        self.write_regs(0x10 * lane + isa.X_BE_CTRL2,
                        [ctrl2, per & 0xFF, per >> 8, isel, csel, sync, smask, crcskip, idle],
                        page=isa.PAGE_X)
        self.xreg(lane, isa.X_BE_CTRL, ctrl)

    def be_status(self, lane):
        v = self.xread(lane, isa.X_BE_STAT)
        return {"brdy": v & 1, "bend": (v >> 1) & 1, "synced": (v >> 2) & 1,
                "ovr": (v >> 3) & 1, "serr": (v >> 4) & 1}

    def link(self, lane, src):
        """Feed `lane`'s TX FIFO from lane `src`'s RX FIFO (src=None: unlink)."""
        self.xreg(lane, isa.X_LINK, 0 if src is None else 8 | src)

    def config_tape(self, lane, pbase=0, lbase=0, ptr=None):
        self.xreg(lane, isa.X_TAPE, (lbase << 4) | pbase)
        if ptr is not None:
            self.write_regs(0x10 * lane + isa.X_PTR_LO, [ptr & 0xFF, ptr >> 8], page=isa.PAGE_X)

    def config_crc32(self, lane, poly, init=0, residue=0, width=32):
        """CRC of up to 32 bits (lanes 0-1): low halves on page 0, high halves on page 2."""
        self.write_regs(isa.G_CRC + 8 * lane, [poly & 0xFF, (poly >> 8) & 0xFF, init & 0xFF,
                                                (init >> 8) & 0xFF, residue & 0xFF, (residue >> 8) & 0xFF])
        self.write_regs(isa.X_CRCHI + 8 * lane, [(poly >> 16) & 0xFF, poly >> 24, (init >> 16) & 0xFF,
                                                  init >> 24, (residue >> 16) & 0xFF, residue >> 24],
                        page=isa.PAGE_X)
        self.xreg(lane, isa.X_CRCW, width - 1)

    def run_all(self, mask8):
        """Start/stop all eight lanes in one clock."""
        self.write_reg(isa.X_RUNALL, mask8, page=isa.PAGE_X)

    def set_lanes(self, n):
        """Barrel width: 2, 4 or 8 lanes (tick = clk / n)."""
        self.write_reg(isa.G_CTRL, {2: 0, 4: 1, 8: 2}[n])

    # ---- lane configuration -------------------------------------------------
    def config_lane(self, lane, start, ta=0, tb=0, div=0, msb=False, outmap=(),
                    outinit=0xF, match=0, mask=0, ctrl=0):
        """Lane 0-7 (lanes 4-7 are on register page 1).  msb sets CTRL[0], the
        bit order of the state graph and of the lane's bit engine.

        outmap: up to 4 entries, each a pin name ('uo3', 'uio1') or a tuple
        (pin, 'od'|'pp'|'oe', invert) or None.  'oe' (uio pins only) is tri-state:
        the next slot (k+1) is the output enable."""
        page, lane = lane >> 2, lane & 3
        om = []
        for k in range(4):
            e = outmap[k] if k < len(outmap) else None
            if e is None:
                om.append(isa.OMAP_NONE)
                continue
            if isinstance(e, str):
                e = (e, "pp", False)
            e = list(e)
            pin = e[0]
            mode = e[1] if len(e) > 1 else "pp"
            inv = bool(e[2]) if len(e) > 2 else False
            if mode not in ("pp", "od", "oe", "oe3"):
                raise ValueError(f"output mode must be 'pp', 'od', 'oe' or 'oe3', not {mode!r}")
            v = isa.omap_pin(pin)
            if mode == "od":
                v |= isa.OMAP_OD
            if mode in ("oe", "oe3"):
                if not 8 <= v <= 15:
                    raise ValueError("tri-state ('oe') needs a uio pin: uo pins are always driven")
                v |= isa.OMAP_OE | (isa.OMAP_OD if mode == "oe3" else 0)   # oe3: slot 3 enables
            if inv:
                v |= isa.OMAP_INV
            om.append(v)
        base = lane * isa.LANE_STRIDE
        # idle levels first, so a pin never shows anything else once it is mapped
        self.write_reg(base + isa.R_OUTINIT, outinit, page=page)
        self.write_regs(base, page=page, data=[
            (ctrl & 0xFE) | (1 if msb else 0), start & 0xFF, start >> 8, div,
            ta & 0xFF, ta >> 8, tb & 0xFF, tb >> 8,
            *om, outinit, match, mask,
        ])

    def config_crc(self, lane, poly, init=0, residue=0, crc=None):
        """CRC/LFSR unit of a lane; enable it with ctrl=CTRL_CRC (| CTRL_CRC_IN | CTRL_CRC_LEFT)."""
        regs = [poly & 0xFF, poly >> 8, init & 0xFF, init >> 8, residue & 0xFF, residue >> 8]
        if crc is not None:
            regs += [crc & 0xFF, crc >> 8]
        self.write_regs(isa.G_CRC + 8 * (lane & 3), regs, page=lane >> 2)

    def read_crc(self, lane):
        lo = int.from_bytes(self.read_regs(isa.G_CRC + 8 * (lane & 3) + 6, 2, page=lane >> 2), "little")
        hi = int.from_bytes(self.read_regs(isa.X_CRCHI + 8 * lane + 6, 2, page=isa.PAGE_X), "little")
        return lo | (hi << 16)

    def set_mode4(self, on):
        self.write_reg(isa.G_CTRL, 1 if on else 0)

    def run(self, mask):
        """Run bits of lanes 0-3 (page 0); lanes 4-7 through run_all or page 1."""
        self.write_reg(isa.G_RUN, mask)

    def push(self, lane, data):
        self.write_regs((lane & 3) * isa.LANE_STRIDE + isa.R_FIFO, list(data), noinc=True,
                        page=lane >> 2)

    def status(self, lane):
        a, b = self.read_regs(isa.G_LEVEL + 2 * (lane & 3), 2, page=lane >> 2)
        return {"tx": a & 31, "rx": b & 31, "event": (a >> 6) & 1, "ovf": a >> 7}

    def pop(self, lane, n):
        return self.read_regs((lane & 3) * isa.LANE_STRIDE + isa.R_FIFO, n, noinc=True,
                              page=lane >> 2)

    def clear_event(self, lane):
        self.write_reg(isa.G_STATUS + (lane & 3), 0xC0, page=lane >> 2)


def ticks(clk_hz, lanes_mode4, div, seconds):
    """Lane ticks for a duration (float) at a clock / barrel configuration."""
    n = 4 if lanes_mode4 else 2
    return seconds * clk_hz / (n * (div + 1))


def lfsr_after(steps, poly, init, width=16):
    """The lane CRC unit after `steps` shifts of 0 bits (CTRL = CRC | CRC_IN with
    `in zero`, shifting right): programs use it as a counter that needs no state
    of its own, with this value as RESIDUE (dmx_tx.setl)."""
    c = init
    mask = (1 << width) - 1
    for _ in range(steps):
        c = ((c >> 1) ^ (poly if c & 1 else 0)) & mask
    return c


def dmx_residue(slots, poly=0xB400, init=0xACE1):
    """RESIDUE for dmx_tx.setl sending a start code and `slots` slots."""
    return lfsr_after(8 * (slots + 1), poly, init)


def i2s_residue(frames, poly=0xB400, init=0xACE1):
    """RESIDUE for i2s_tape.setl looping `frames` stereo frames."""
    return lfsr_after(28 * frames - 7, poly, init)


def sent_table():
    """The 16-entry nibble table of sent_tx.setl: v -> v + 7 high units."""
    return bytes(v + 7 for v in range(16))


def sent_decode(counts, per_tick=4):
    """Nibbles from pulse_capture.setl counts (units of 1/per_tick SENT tick):
    the frame after each synchronization pulse, scaled by that pulse."""
    out, cur, scale = [], None, None
    for c in counts:
        if 50 * per_tick <= c <= 62 * per_tick:          # sync: 56 ticks
            if cur:
                out.append(cur)
            cur, scale = [], 56.0 / c
            continue
        if cur is not None:
            cur.append(round(c * scale) - 12)
    if cur:
        out.append(cur)
    return out


def usb_device_tape(vid=0x1209, pid=0x0001, product="Splice",
                    ptrs=(0x90, 0xA4, 0xB8, 0xC0)):
    """Tape pages for usb_dev.setl + usb_ctl.setl: (page A, MIN page).
    Page A: LUT[0] = 1 (address 0 answered until SET_ADDRESS), the setup buffer
    and mailbox at 0x80-0x8F, the descriptors at `ptrs` (device, configuration,
    string 0, string 2 = the product name).  MIN page: entry 4 w + id =
    min(w, len(descriptor id)) for w < 64.  A vendor-specific device with one
    configuration and one interface without endpoints; EP0 packets of 64 bytes."""
    dev = bytes([18, 1, 0x00, 0x02, 0xFF, 0x00, 0x00, 64, vid & 0xFF, vid >> 8,
                 pid & 0xFF, pid >> 8, 0x00, 0x01, 0, 2, 0, 1])
    conf = bytes([9, 2, 18, 0, 1, 1, 0, 0x80, 50,
                  9, 4, 0, 0, 0, 0xFF, 0x00, 0x00, 0])
    s0 = bytes([4, 3, 0x09, 0x04])
    s2 = bytes([2 + 2 * len(product), 3]) + product.encode("utf-16-le")
    descs = [dev, conf, s0, s2]
    page = bytearray(256)
    page[0] = 1
    for p, d in zip(ptrs, descs):
        assert p + len(d) <= 256 and len(d) < 64
        page[p:p + len(d)] = d
    for a, d in zip(ptrs, descs):
        for b2, e in zip(ptrs, descs):
            if a < b2:
                assert a + len(d) <= b2, "descriptors overlap"
    mn = bytearray(256)
    for w in range(64):
        for i, d in enumerate(descs):
            mn[4 * w + i] = min(w, len(d))
    return bytes(page), bytes(mn), descs


def nmea_hex_table():
    """The LBASE page of nmea_tx.setl: x -> the ASCII hex digit of x & 15."""
    return bytes(ord("0123456789ABCDEF"[x & 15]) for x in range(256))


PD_4B5B = [0x1E, 0x09, 0x14, 0x15, 0x0A, 0x0B, 0x0E, 0x0F,
           0x12, 0x13, 0x16, 0x17, 0x1A, 0x1B, 0x1C, 0x1D]


def pd_symbol_table():
    """The LBASE page of pd_tx.setl: x -> 0x20 | 4b5b(x & 15) (the 0x20 is the
    sentinel that ends the symbol)."""
    return bytes(0x20 | PD_4B5B[x & 15] for x in range(256))


def pd_message(header, objects=()):
    """The tape page of pd_tx.setl for a message: [n, nibbles...] of the
    16-bit header, the 32-bit data objects and the CRC-32 (all little-endian,
    least significant nibble first)."""
    import zlib
    raw = header.to_bytes(2, "little") + b"".join(o.to_bytes(4, "little") for o in objects)
    raw += zlib.crc32(raw).to_bytes(4, "little")
    nib = []
    for v in raw:
        nib += [v & 15, v >> 4]
    return bytes([len(nib)] + nib), raw


PD_K_CODES = {0x18: 0x41, 0x11: 0x42, 0x07: 0x47, 0x19: 0x49, 0x06: 0x46, 0x0D: 0xC0}


def pd_rx_table():
    """The LBASE page of pd_rx.setl: SR (a 5-bit symbol in bits 7..3) -> the
    nibble, a K-code value, 0xC0 for EOP or 0xFF."""
    dec = {c: n for n, c in enumerate(PD_4B5B)}
    t = bytearray(256)
    for x in range(256):
        s = x >> 3
        t[x] = dec.get(s, PD_K_CODES.get(s, 0xFF))
    return bytes(t)
