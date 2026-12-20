"""Independent protocol decoders and device models for the protocol tests.

Decoders work on edge lists from the bench's logic analyzer ([(clock, level)],
see protobench.Analyzer.edges); they share no code with the chip's programs or
the golden model.  Device models are generator BFMs (protobench.Bench.spawn).
"""
import bisect


# ------------------------------------------------------------------ waveforms
class Wave:
    def __init__(self, edges):
        self.t = [e[0] for e in edges]
        self.v = [e[1] for e in edges]

    def at(self, t):
        i = bisect.bisect_right(self.t, t) - 1
        return self.v[max(i, 0)]

    def next_edge(self, t, level=None):
        """First edge strictly after t (to `level` if given): its clock, or None."""
        i = max(bisect.bisect_right(self.t, t), 1)      # t[0] is the starting level, not an edge
        while i < len(self.t):
            if level is None or self.v[i] == level:
                return self.t[i]
            i += 1
        return None

    def pulses(self, level):
        """[(start, length)] of every complete pulse at `level`."""
        out = []
        for i in range(1, len(self.t) - 1):
            if self.v[i] == level:
                out.append((self.t[i], self.t[i + 1] - self.t[i]))
        return out


def parity(v):
    return bin(v).count("1") & 1


# ------------------------------------------------------------------ async serial
def uart_decode(edges, bit, nbits=8, par=None, stops=1, idle=1, t0=0, t1=None):
    """Asynchronous serial frames, LSB first.  par: None, 'even' or 'odd'.
    Returns [(clock, value, parity_ok, stop_ok)]."""
    w = Wave(edges)
    out = []
    t = t0
    while True:
        s = w.next_edge(t, 1 - idle)
        if s is None or (t1 is not None and s > t1):
            return out
        if w.at(s + bit // 2) == idle:        # glitch, not a start bit
            t = s
            continue
        v = 0
        for i in range(nbits):
            b = w.at(s + int((1.5 + i) * bit)) ^ (1 - idle)
            v |= b << i
        k = nbits
        pok = True
        if par is not None:
            p = w.at(s + int((1.5 + k) * bit)) ^ (1 - idle)
            want = parity(v) ^ (1 if par == "odd" else 0)
            pok = p == want
            k += 1
        sok = all(w.at(s + int((1.5 + k + j) * bit)) == idle for j in range(stops))
        out.append((s, v, pok, sok))
        t = s + int((k + 0.5) * bit)
        # resynchronise on the next start edge after the stop bit's middle


def uart_send(pins_set, bit, data, nbits=8, par=None, stops=1, idle=1):
    """BFM: send frames by calling pins_set(level) (a generator)."""
    for v in data:
        bad = False
        if isinstance(v, tuple):          # (value, 'badpar')
            v, bad = v[0], True
        pins_set(1 - idle)
        yield bit
        for i in range(nbits):
            pins_set(((v >> i) & 1) ^ (1 - idle))
            yield bit
        if par is not None:
            p = parity(v & ((1 << nbits) - 1)) ^ (1 if par == "odd" else 0) ^ bad
            pins_set(p ^ (1 - idle))
            yield bit
        pins_set(idle)
        yield bit * stops


# ------------------------------------------------------------------ DMX512
def dmx_decode(edges, bit, t0=0):
    """DMX512 frames: [(start_code, [slots], break_clocks, mab_clocks)].
    A break is the line low for more than 22 bits; MAB is the high time after it."""
    w = Wave(edges)
    frames = []
    lows = [(s, n) for s, n in w.pulses(0) if s >= t0]
    breaks = [(s, n) for s, n in lows if n >= 22 * bit]
    for k, (s, n) in enumerate(breaks):
        end = breaks[k + 1][0] if k + 1 < len(breaks) else None
        r = s + n
        f = w.next_edge(r, 0)
        if f is None or (end is not None and f >= end):
            continue
        bytes_ = uart_decode(edges, bit, stops=2, t0=r, t1=(end - 1) if end else None)
        if end is None:
            # the last frame may be cut off: keep only bytes whose stops were seen
            bytes_ = [x for x in bytes_ if w.next_edge(x[0] + int(10.5 * bit)) is not None]
        else:
            assert all(x[3] for x in bytes_), "DMX slot with a bad stop bit"
        vals = [x[1] for x in bytes_]
        frames.append((vals[0] if vals else None, vals[1:], n, f - r))
    return frames


# ------------------------------------------------------------------ LIN
def lin_decode(edges, t0=0, min_break_bits=11):
    """LIN frames on a bus: [(bit, pid, [bytes after the PID])].  The bit time is
    measured from each sync field (its five falling edges span 8 bits)."""
    w = Wave(edges)
    frames = []
    lows = [(s, n) for s, n in w.pulses(0) if s >= t0]
    i = 0
    while i < len(lows):
        s, n = lows[i]
        # a break: low for >= 11 bits of the following sync field's rate
        f = [lows[j][0] for j in range(i + 1, min(i + 6, len(lows)))]
        if len(f) < 5:
            break
        bit = (f[4] - f[0]) / 8
        if n < min_break_bits * bit:
            i += 1
            continue
        sync = uart_decode(edges, bit, t0=f[0] - 1, t1=f[0] + 1)
        assert sync and sync[0][1] == 0x55, "LIN sync field is not 0x55"
        nxt = None
        for j in range(i + 1, len(lows)):
            if lows[j][1] >= min_break_bits * bit:
                nxt = lows[j][0]
                break
        body = uart_decode(edges, bit, t0=f[0] + int(9.6 * bit), t1=(nxt - 1) if nxt else None)
        assert all(x[3] for x in body), "LIN byte with a bad stop bit"
        frames.append((bit, body[0][1] if body else None, [x[1] for x in body[1:]]))
        i += 1
        while i < len(lows) and lows[i][0] < (nxt if nxt else 1 << 62):
            i += 1
    return frames


def lin_pid(ident):
    p0 = (ident ^ (ident >> 1) ^ (ident >> 2) ^ (ident >> 4)) & 1
    p1 = ~((ident >> 1) ^ (ident >> 3) ^ (ident >> 4) ^ (ident >> 5)) & 1
    return ident | (p0 << 6) | (p1 << 7)


def lin_checksum(data, pid=None):
    """Enhanced checksum (with the PID) or classic (pid=None)."""
    s = pid or 0
    for d in data:
        s += d
        if s > 255:
            s -= 255
    return (~s) & 0xFF


# ------------------------------------------------------------------ 1-Wire
def crc8_maxim(data):
    c = 0
    for d in data:
        for i in range(8):
            b = ((d >> i) & 1) ^ (c & 1)
            c >>= 1
            if b:
                c ^= 0x8C
    return c


def rom_bits(rom):
    return [(rom[i // 8] >> (i % 8)) & 1 for i in range(64)]


class OneWireBus:
    """Helpers for 1-Wire BFMs on uio[pin] (U clocks per microsecond)."""

    def __init__(self, b, pin, U, who):
        self.b, self.P, self.pin, self.U, self.who = b, b.pins, pin, U, who
        self.name = f"uio{pin}"

    def low(self):
        return lambda: self.P.line(self.name) == 0

    def high(self):
        return lambda: self.P.line(self.name) == 1

    def drive(self, v):
        self.P.drive(self.pin, v, self.who)

    def level(self):
        return self.P.line(self.name)


def ow_device(b, pin, U, rom, scratch=b"", who="owdev", log=None):
    """A 1-Wire device: presence, READ/SKIP/MATCH/SEARCH ROM, READ SCRATCHPAD."""
    o = OneWireBus(b, pin, U, who)
    bits = rom_bits(rom)

    def slot_start():
        yield o.high()
        yield o.low()
        return b.cycle

    def recv_bit():
        t = yield from slot_start()
        yield 25 * U
        v = o.level()
        if v == 0:
            yield o.high()
            if b.cycle - t > 300 * U:
                return None              # that was a reset
        return v

    def send_bit(v):
        yield from slot_start()
        if not v:
            o.drive(0)
            yield 30 * U
            o.drive(1)
        yield o.high()

    def recv_byte():
        v = 0
        for i in range(8):
            x = yield from recv_bit()
            if x is None:
                return None
            v |= x << i
        return v

    def send_byte(v):
        for i in range(8):
            yield from send_bit((v >> i) & 1)

    while True:
        # wait for a reset pulse
        while True:
            yield o.high()
            yield o.low()
            t = b.cycle
            yield o.high()
            if b.cycle - t > 300 * U:
                break
        yield 25 * U
        o.drive(0)
        yield 110 * U
        o.drive(1)
        while True:
            cmd = yield from recv_byte()
            if cmd is None:
                break                         # a reset in the middle: presence again
            if log is not None:
                log.append(cmd)
            if cmd == 0x33:
                yield from send_byte_list(send_byte, rom)
                cmd = yield from recv_byte()
                if cmd is None:
                    break
                if cmd == 0xBE:
                    yield from send_byte_list(send_byte, scratch)
            elif cmd == 0xF0:
                ok = True
                for v in bits:
                    yield from send_bit(v)
                    yield from send_bit(1 - v)
                    d = yield from recv_bit()
                    if d != v:
                        ok = False
                        break
            elif cmd in (0xCC, 0x55):
                if cmd == 0x55:
                    match = True
                    for v in bits:
                        d = yield from recv_bit()
                        if d != v:
                            match = False
                    if not match:
                        break
                cmd = yield from recv_byte()
                if cmd == 0xBE:
                    yield from send_byte_list(send_byte, scratch)
            break                             # wait for the next reset


def send_byte_list(send_byte, data):
    for v in data:
        yield from send_byte(v)


class OneWireMaster:
    """A 1-Wire bus master BFM (standard speed timing, U clocks per us)."""

    def __init__(self, b, pin, U, who="owm"):
        self.o = OneWireBus(b, pin, U, who)
        self.U = U

    def reset(self):
        o, U = self.o, self.U
        yield o.high()
        o.drive(0)
        yield 480 * U
        o.drive(1)
        yield 70 * U
        present = o.level() == 0
        yield 420 * U            # recovery: at least 480 us after the release (spec), with margin
        return present

    def bit(self, v):
        o, U = self.o, self.U
        o.drive(0)
        yield (6 if v else 60) * U
        o.drive(1)
        if v:
            yield 9 * U
            r = o.level()
            yield 55 * U
        else:
            r = 0
            yield 10 * U
        yield o.high()
        yield 2 * U
        return r

    def write(self, data):
        for v in data:
            for i in range(8):
                yield from self.bit((v >> i) & 1)

    def read(self, n):
        out = []
        for _ in range(n):
            v = 0
            for i in range(8):
                v |= (yield from self.bit(1)) << i
            out.append(v)
        return bytes(out)

    def search(self):
        """The Maxim ROM search: every ROM on the bus."""
        roms = []
        last_disc = -1
        rom = [0] * 64
        done = False
        while not done:
            assert (yield from self.reset()), "no presence during search"
            yield from self.write([0xF0])
            disc = -1
            for i in range(64):
                a = yield from self.bit(1)
                c = yield from self.bit(1)
                if a and c:
                    return roms                  # nobody answered
                if a != c:
                    d = a
                else:
                    if i < last_disc:
                        d = rom[i]
                    elif i == last_disc:
                        d = 1
                    else:
                        d = 0
                    if d == 0:
                        disc = i
                rom[i] = d
                yield from self.bit(d)
            roms.append(bytes(sum(rom[8 * k + j] << j for j in range(8)) for k in range(8)))
            last_disc = disc
            done = disc < 0
        return roms


# ------------------------------------------------------------------ NEC infrared
def nec_decode(edges, unit, active=1):
    """Pulse-distance frames from an envelope (`active` = burst level):
    [list of bytes] per frame (LSB first)."""
    w = Wave(edges)
    bursts = w.pulses(active)
    frames = []
    i = 0
    while i < len(bursts):
        s, n = bursts[i]
        if n < 12 * unit:
            i += 1
            continue
        bits = []
        j = i + 1
        while j < len(bursts):
            prev_end = bursts[j - 1][0] + bursts[j - 1][1]
            space = bursts[j][0] - prev_end
            if j == i + 1:
                assert 6 * unit < space < 10 * unit, f"NEC leader space {space}"
                j += 1
                continue
            if space > 5 * unit:
                break
            assert 0.6 * unit < bursts[j - 1][1] < 1.6 * unit, "NEC burst length"
            bits.append(1 if space > 2 * unit else 0)
            j += 1
        nb = len(bits) // 8
        frames.append([sum(bits[8 * k + b] << b for b in range(8)) for k in range(nb)])
        i = j
    return frames


def nec_send(set_line, unit, data, active=0):
    """BFM: an NEC frame on a demodulator-style output (active low)."""
    idle = 1 - active
    set_line(active)
    yield 16 * unit
    set_line(idle)
    yield 8 * unit
    for v in data:
        for i in range(8):
            set_line(active)
            yield unit
            set_line(idle)
            yield (3 if (v >> i) & 1 else 1) * unit
    set_line(active)
    yield unit
    set_line(idle)
    yield 4 * unit


# ------------------------------------------------------------------ DCC
def dcc_decode(edges, one_half, zero_half):
    """NMRA DCC from one rail: half-bit lengths -> bits -> packets
    [(preamble_ones, [bytes...], error_byte_ok)]."""
    w = Wave(edges)
    halves = [w.t[i + 1] - w.t[i] for i in range(1, len(w.t) - 1)]
    lv = [w.v[i] for i in range(1, len(w.t) - 1)]
    bits = []
    k = 0
    # align on a rising edge: a bit is high half + low half
    while k < len(halves) and lv[k] != 1:
        k += 1
    while k + 1 < len(halves):
        a, b2 = halves[k], halves[k + 1]
        tol = one_half // 20                      # 52-64 us halves around 58
        assert abs(a - b2) <= 2, f"DCC halves differ: {a} {b2}"
        if abs(a - one_half) <= tol:
            bits.append(1)
        elif abs(a - zero_half) <= tol:
            bits.append(0)
        else:
            raise AssertionError(f"DCC half of {a} clocks")
        k += 2
    packets = []
    i = 0
    while i < len(bits):
        ones = 0
        while i < len(bits) and bits[i] == 1:
            ones += 1
            i += 1
        if i >= len(bits) or ones < 10:
            i += 1
            continue
        i += 1                                     # packet start bit (0)
        data = []
        while i + 9 <= len(bits):
            v = 0
            for b in bits[i:i + 8]:
                v = (v << 1) | b
            data.append(v)
            i += 8
            if bits[i] == 1:                       # packet end bit
                break
            i += 1
        else:
            break
        x = 0
        for v in data[:-1]:
            x ^= v
        packets.append((ones, data[:-1], x == data[-1]))
    return packets


# ------------------------------------------------------------------ Wiegand
def wiegand_decode(d0_edges, d1_edges):
    """[(clock, bit)] from the D0/D1 low pulses."""
    out = [(s, 0) for s, n in Wave(d0_edges).pulses(0)]
    out += [(s, 1) for s, n in Wave(d1_edges).pulses(0)]
    return sorted(out)


def wiegand26(facility, card):
    v = (facility << 16) | card
    hi = (v >> 12) & 0xFFF
    lo = v & 0xFFF
    pe = parity(hi)                 # even parity over the first 12 bits
    po = 1 - parity(lo)             # odd parity over the last 12
    return [pe] + [(v >> (23 - i)) & 1 for i in range(24)] + [po]


# ------------------------------------------------------------------ ARINC 429
def arinc_decode(hi_edges, lo_edges, gap):
    """Words from HI/LO lines: [(value 32 bits, bit 1 = LSB)]; a word ends after
    `gap` clocks without a bit."""
    bits = sorted([(s, 1) for s, n in Wave(hi_edges).pulses(1)] +
                  [(s, 0) for s, n in Wave(lo_edges).pulses(1)])
    words, cur, last = [], [], None
    for t, b in bits:
        if last is not None and t - last > gap and cur:
            words.append(cur)
            cur = []
        cur.append(b)
        last = t
    if cur:
        words.append(cur)
    return [sum(b << i for i, b in enumerate(wd)) if len(wd) == 32 else ("bad", len(wd))
            for wd in words]


def arinc_send(set_hi, set_lo, half, words):
    for wd in words:
        for i in range(32):
            b = (wd >> i) & 1
            set_hi(b)
            set_lo(1 - b)
            yield half
            set_hi(0)
            set_lo(0)
            yield half
        yield 8 * half


def arinc_word(v31):
    """Add the odd parity bit (bit 32) to a 31-bit word."""
    v31 &= 0x7FFFFFFF
    return v31 | ((1 - parity(v31)) << 31)


# ------------------------------------------------------------------ MIL-STD-1553
def m1553_decode(p_edges, half):
    """Words from the positive line: [(sync 'cmd'|'data', 16-bit value, parity_ok)].
    Bits are sampled in the middle of each half bit after the sync's middle edge."""
    w = Wave(p_edges)
    out = []
    t = 0
    while True:
        # a sync: the line at one level for 3 half bits, then 3 at the other
        e = w.next_edge(t)
        if e is None:
            return out
        lvl = w.at(e)
        nxt = w.next_edge(e)
        if nxt is None:
            return out
        if not 2.5 * half <= nxt - e <= 4.5 * half:
            t = e
            continue
        mid = nxt
        kind = "cmd" if lvl == 1 else "data"
        bits = []
        for i in range(17):
            a = w.at(mid + int((3 + 2 * i + 0.5) * half))
            b2 = w.at(mid + int((3 + 2 * i + 1.5) * half))
            assert a != b2, f"no mid-bit transition in bit {i}"
            bits.append(a)
        v = 0
        for b2 in bits[:16]:
            v = (v << 1) | b2
        out.append((kind, v, (sum(bits) & 1) == 1))
        t = mid + int(35.5 * half)          # before the parity bit's middle edge


def m1553_send(set_p, set_n, half, words):
    """BFM: contiguous words [(kind, value, bad_parity)] on P/N, then idle."""
    def lvl(v):
        set_p(v)
        set_n(1 - v)
    for kind, v, bad in words:
        first = 1 if kind == "cmd" else 0
        lvl(first)
        yield 3 * half
        lvl(1 - first)
        yield 3 * half
        bits = [(v >> (15 - i)) & 1 for i in range(16)]
        par = 1 - (sum(bits) & 1)
        bits.append(par ^ (1 if bad else 0))
        for b in bits:
            lvl(b)
            yield half
            lvl(1 - b)
            yield half
    set_p(0)
    set_n(0)
    yield 4 * half


# ------------------------------------------------------------------ HDMI-CEC
def cec_decode(edges, tick):
    """CEC frames from the bus: [[(byte, eom, ack_low)]] (tick = clocks per 10 us)."""
    w = Wave(edges)
    lows = w.pulses(0)
    frames, cur = [], None
    bits = []
    for s, n in lows:
        if 340 * tick <= n <= 390 * tick:            # start bit
            if cur:
                frames.append(cur)
            cur, bits = [], []
            continue
        if cur is None:
            continue
        bits.append(0 if w.at(s + 105 * tick) == 0 else 1)
        if len(bits) == 10:
            v = sum(bits[i] << (7 - i) for i in range(8))
            cur.append((v, bits[8], bits[9] == 0))
            bits = []
    if cur:
        frames.append(cur)
    return frames


# ------------------------------------------------------------------ MDIO
def mdio_decode(mdc_edges, mdio_edges):
    """Clause-22 frames, MDIO sampled at each MDC rise:
    [(op 'r'|'w', phy, reg, data)]."""
    m = Wave(mdio_edges)
    rises = [s for s, n in Wave(mdc_edges).pulses(1)]
    bits = [m.at(t) for t in rises]
    out = []
    i = 0
    while i + 32 <= len(bits):
        ones = 0
        while i < len(bits) and bits[i] == 1:
            ones += 1
            i += 1
        if i + 32 > len(bits) + 1 or ones < 32:
            i += 1
            continue
        f = bits[i:i + 32]
        if len(f) < 32 or f[0:2] != [0, 1]:
            i += 1
            continue
        op = {(1, 0): "r", (0, 1): "w"}[tuple(f[2:4])]
        val = lambda bs: sum(b << (len(bs) - 1 - k) for k, b in enumerate(bs))
        out.append((op, val(f[4:9]), val(f[9:14]), val(f[16:32])))
        i += 32
    return out


# ------------------------------------------------------------------ SPI controller BFM
def spi_xfer(P, half, cs, sck, mosi, miso, data, result, cs_end=True, cut=None):
    """Mode 0 controller on ui pins; miso() reads the chip's MISO.  Appends the
    bytes read to `result`.  cut=(byte, bit): raise CS there (an aborted transfer)."""
    P.set_ui(cs, 0)
    yield 2 * half
    for k, v in enumerate(data):
        r = 0
        for i in range(7, -1, -1):
            if cut == (k, 7 - i):
                P.set_ui(cs, 1)
                yield 4 * half
                return
            P.set_ui(mosi, (v >> i) & 1)
            yield half
            P.set_ui(sck, 1)
            r = (r << 1) | miso()
            yield half
            P.set_ui(sck, 0)
        result.append(r)
    yield half
    if cs_end:
        P.set_ui(cs, 1)
        yield 4 * half


# ------------------------------------------------------------------ I2S
def i2s_decode(bclk_edges, ws_edges, sd_edges, bits=16):
    """(left, right) 16-bit frames: SD and WS sampled on BCLK rising edges; a
    word starts one BCLK after WS changes (Philips I2S)."""
    ws, sd = Wave(ws_edges), Wave(sd_edges)
    rises = [s for s, n in Wave(bclk_edges).pulses(1)]
    smp = [(ws.at(t), sd.at(t)) for t in rises]
    words = []
    i = 1
    while i < len(smp):
        if smp[i][0] != smp[i - 1][0]:
            start = i + 1
            if start + bits <= len(smp):
                v = 0
                for k in range(bits):
                    v = (v << 1) | smp[start + k][1]
                words.append((smp[i][0], v))
        i += 1
    frames = []
    for k in range(len(words) - 1):
        if words[k][0] == 0 and words[k + 1][0] == 1:
            frames.append((words[k][1], words[k + 1][1]))
    return frames


# ------------------------------------------------------------------ SENT
def sent_crc4(nibbles):
    """SAE J2716 (2010) CRC-4 over the data nibbles: seed 5, poly x^4+x^3+x^2+1,
    with the extra zero nibble."""
    crc = 5
    for n in list(nibbles) + [0]:
        for i in range(3, -1, -1):
            fb = ((crc >> 3) & 1) ^ ((n >> i) & 1)
            crc = (crc << 1) & 0xF
            if fb:
                crc ^= 0xD
    return crc


def sent_wave_decode(edges, unit):
    """SENT frames from the line: nibble values between falling edges, the
    sync pulse (56 units) starting each frame."""
    w = Wave(edges)
    falls = [w.t[i] for i in range(1, len(w.t)) if w.v[i] == 0]
    out, cur = [], None
    for a, b2 in zip(falls, falls[1:]):
        u = (b2 - a) / unit
        if 55 <= u <= 57.5:
            if cur:
                out.append(cur)
            cur = []
        elif cur is not None:
            cur.append(round(u) - 12)
    if cur:
        out.append(cur)
    return out


# ------------------------------------------------------------------ HDLC
def crc16_x25(data):
    c = 0xFFFF
    for d in data:
        c ^= d
        for _ in range(8):
            c = (c >> 1) ^ 0x8408 if c & 1 else c >> 1
    return c ^ 0xFFFF


def hdlc_decode(edges, bit, nrzi=False, idle=1):
    """Frames between flags: [(payload bytes, fcs_ok)].  Bits from run lengths;
    NRZI: no transition = 1."""
    w = Wave(edges)
    runs = []
    for i in range(1, len(w.t) - 1):
        n = round((w.t[i + 1] - w.t[i]) / bit)
        runs.append((w.v[i], n))
    if nrzi:
        bits = []
        for lv, n in runs:
            bits.append(0)                     # the transition that began this run
            bits += [1] * (n - 1)
        bits.append(0)                         # the transition into the final idle
    else:
        bits = []
        for lv, n in runs:
            bits += [lv] * n
    s = "".join(map(str, bits))
    frames = []
    pos = 0
    while True:
        a = s.find("01111110", pos)
        if a < 0:
            break
        b2 = s.find("01111110", a + 8)
        if b2 < 0:
            break
        body = s[a + 8:b2]
        if body:
            dst = []
            ones = 0
            k = 0
            while k < len(body):
                c = body[k]
                if ones == 5:
                    assert c == "0", "missing stuff bit"
                    ones = 0
                    k += 1
                    continue
                dst.append(c)
                ones = ones + 1 if c == "1" else 0
                k += 1
            nb = len(dst) // 8
            data = bytes(int("".join(reversed(dst[8 * i:8 * i + 8])), 2) for i in range(nb))
            if len(data) >= 3:
                fcs = int.from_bytes(data[-2:], "little")
                frames.append((data[:-2], fcs == crc16_x25(data[:-2])))
        pos = b2
    return frames


# ------------------------------------------------------------------ PS/2
def ps2_host(b, clk, dat, who, rx, cmd=None, U=1, inhibit=0):
    """A PS/2 host BFM on uio[clk]/uio[dat]: collects device frames (sampled on
    CLK falling edges) into `rx` as (byte, parity_ok, stop_ok); if `cmd` is a
    byte it first sends it (request to send, bits changed while CLK is low)
    and records the device's ACK as ('ack', bit).  inhibit > 0: after each
    received byte the host holds CLK low that many clocks (host inhibit)."""
    P = b.pins
    lc, ld = f"uio{clk}", f"uio{dat}"
    if cmd is not None:
        P.drive(clk, 0, who)
        yield 120 * U
        P.drive(dat, 0, who)
        yield 10 * U
        P.drive(clk, 1, who)
        bits = [(cmd >> i) & 1 for i in range(8)]
        bits.append(1 - parity(cmd))
        bits.append(1)                                   # stop (released)
        for v in bits:
            yield lambda: P.line(lc) == 0               # device: CLK low
            P.drive(dat, v, who)
            yield lambda: P.line(lc) == 1
        P.drive(dat, 1, who)
        yield lambda: P.line(lc) == 0                    # the ACK clock
        rx.append(("ack", P.line(ld)))
        yield lambda: P.line(lc) == 1
    while True:
        frame = []
        for k in range(11):
            yield lambda: P.line(lc) == 1
            yield lambda: P.line(lc) == 0
            frame.append(P.line(ld))
        v = sum(frame[1 + i] << i for i in range(8))
        rx.append((v, (sum(frame[1:10]) & 1) == 1, frame[10] == 1 and frame[0] == 0))
        if inhibit:
            yield lambda: P.line(lc) == 1
            yield inhibit // 4                          # the clock is high a while first
            P.drive(clk, 0, who)
            yield inhibit
            P.drive(clk, 1, who)


# ------------------------------------------------------------------ HX711
def hx711_dev(b, sck, dout_ui, values, U=1):
    """An HX711: DOUT low when a conversion is ready, bits shifted out MSB
    first on PD_SCK rising edges, the 25th pulse ends it."""
    P = b.pins
    for v in values:
        P.set_ui(dout_ui, 1)
        yield 50 * U
        P.set_ui(dout_ui, 0)
        for i in range(24):
            yield lambda: P.line(sck) == 1
            P.set_ui(dout_ui, (v >> (23 - i)) & 1)
            yield lambda: P.line(sck) == 0
        yield lambda: P.line(sck) == 1
        P.set_ui(dout_ui, 1)
        yield lambda: P.line(sck) == 0
    P.set_ui(dout_ui, 1)


# ------------------------------------------------------------------ Manchester (10BASE-T)
def manchester_decode(edges, period, t0=0):
    """IEEE 802.3 Manchester (1 = low->high in the middle of the bit): the bits
    of the first burst after t0, from the middle-of-bit edges."""
    w = Wave(edges)
    e = w.next_edge(t0)
    if e is None:
        return []
    bits = []
    t = e
    # the first edge of a 10BASE-T frame (preamble 1010...) is a middle edge
    while t is not None:
        bits.append(w.at(t))
        nxt = w.next_edge(t + int(0.75 * period))
        if nxt is None or nxt - t > 1.25 * period:
            break
        t = nxt
    return bits


# ------------------------------------------------------------------ USB full-speed host
def usb_crc5(v11):
    c = 0x1F
    for i in range(11):
        b = (v11 >> i) & 1
        c = (c >> 1) ^ 0x14 if (c & 1) ^ b else c >> 1
    return c ^ 0x1F


def usb_crc16(data):
    c = 0xFFFF
    for d in data:
        c ^= d
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
    return c ^ 0xFFFF


PID_OUT, PID_IN, PID_SETUP = 0xE1, 0x69, 0x2D
PID_DATA0, PID_DATA1 = 0xC3, 0x4B
PID_ACK, PID_NAK, PID_STALL = 0xD2, 0x5A, 0x1E


class UsbHost:
    """A USB full-speed host on uio[dp]/uio[dm] (period clocks a bit), written
    from the USB 2.0 specification: NRZI, bit stuffing, SYNC, CRC5/CRC16, EOP,
    the bus turnaround timeout, and control transfers.  It drives the bus only
    while it transmits; `log` records every packet both ways with its start."""

    def __init__(self, b, dp=0, dm=1, period=4, who="usbhost"):
        self.b, self.P, self.dp, self.dm, self.T, self.who = b, b.pins, dp, dm, period, who
        self.log = []
        self.turnaround = []          # device response delays, in bit times

    def _lv(self, p, m):
        self.P.drive(self.dp, p, self.who)
        self.P.drive(self.dm, m, self.who)

    def send(self, data):
        bits = [0, 0, 0, 0, 0, 0, 0, 1]
        for v in data:
            bits += [(v >> i) & 1 for i in range(8)]
        seq, ones = [], 0
        for v in bits:
            seq.append(v)
            ones = ones + 1 if v else 0
            if ones == 6:
                seq.append(0)
                ones = 0
        line = 1                                   # J
        self.log.append(("h", self.b.cycle, list(data)))
        for v in seq:
            if v == 0:
                line ^= 1
            self._lv(line, 1 - line)
            yield self.T
        self._lv(0, 0)                             # SE0, SE0, J
        yield 2 * self.T
        self._lv(1, 0)
        yield self.T
        self._lv(1, 1)                             # release
        self.t_eop = self.b.cycle

    def recv(self, timeout_bits=18):
        """The next packet from the device, or None if it does not start within
        the turnaround timeout."""
        P, T = self.P, self.T
        dpn, dmn = f"uio{self.dp}", f"uio{self.dm}"
        t0 = self.b.cycle
        while P.line(dpn) == 1:
            if self.b.cycle - t0 > timeout_bits * T:
                return None
            yield 1
        start = self.b.cycle
        self.turnaround.append((start - self.t_eop) / T)
        # sample in the middle of each bit
        yield T // 2
        bits, last = [], 0                          # the line went K (0) from J (1)
        prev = 1
        while True:
            dp, dm = P.line(dpn), P.line(dmn)
            if dp == 0 and dm == 0:
                break
            bits.append(1 if dp == prev else 0)
            prev = dp
            yield T
        yield 3 * T                                 # SE0, J
        out, ones, k = [], 0, 0
        clean = []
        for v in bits:
            if ones == 6:
                assert v == 0, "missing stuff bit from the device"
                ones = 0
                continue
            clean.append(v)
            ones = ones + 1 if v else 0
        assert clean[:8] == [0, 0, 0, 0, 0, 0, 0, 1], f"bad SYNC {clean[:8]}"
        clean = clean[8:]
        data = [sum(clean[8 * i + j] << j for j in range(8)) for i in range(len(clean) // 8)]
        self.log.append(("d", start, data))
        return data

    def token(self, pid, addr, ep=0):
        v = addr | (ep << 7)
        crc = usb_crc5(addr | (ep << 7))
        yield from self.send([pid, v & 0xFF, (v >> 8) | (crc << 3)])

    def data(self, pid, payload):
        crc = usb_crc16(payload)
        yield from self.send([pid] + list(payload) + [crc & 0xFF, crc >> 8])

    def setup(self, addr, req):
        yield from self.token(PID_SETUP, addr)
        yield 3 * self.T
        yield from self.data(PID_DATA0, req)
        r = yield from self.recv()
        return r

    def in_(self, addr, tries=50):
        for _ in range(tries):
            yield from self.token(PID_IN, addr)
            r = yield from self.recv()
            if r is None:
                return None
            if r[0] in (PID_DATA0, PID_DATA1):
                assert usb_crc16(r[1:-2]) == r[-2] | (r[-1] << 8), "bad CRC16 from the device"
                yield 3 * self.T
                yield from self.send([PID_ACK])
                return r
            if r[0] == PID_STALL:
                return r
            assert r[0] == PID_NAK, f"unexpected PID {r[0]:#x}"
            self.naks = getattr(self, "naks", 0) + 1
            yield 8 * self.T                        # NAK: try again
        raise AssertionError("the device NAKed every IN")

    def control_read(self, addr, req, gap=10):
        """SETUP, one IN data stage, OUT status.  Returns the data, or 'STALL'.
        `gap` bit times between the SETUP's ACK and the first IN."""
        r = yield from self.setup(addr, req)
        assert r == [PID_ACK], f"SETUP not ACKed: {r}"
        yield gap * self.T
        r = yield from self.in_(addr)
        if r is None:
            return None
        if r[0] == PID_STALL:
            return "STALL"
        assert r[0] == PID_DATA1, f"first data packet must be DATA1, got {r[0]:#x}"
        yield 10 * self.T
        yield from self.token(PID_OUT, addr)
        yield 3 * self.T
        yield from self.data(PID_DATA1, [])
        h = yield from self.recv()
        assert h == [PID_ACK], f"status stage not ACKed: {h}"
        yield 10 * self.T
        return r[1:-2]

    def control_write0(self, addr, req):
        """SETUP, then the IN status stage (a zero-length DATA1)."""
        r = yield from self.setup(addr, req)
        assert r == [PID_ACK], f"SETUP not ACKed: {r}"
        yield 10 * self.T
        r = yield from self.in_(addr)
        assert r is not None and r[0] == PID_DATA1 and len(r) == 3, f"status stage: {r}"
        yield 10 * self.T
        return True


def get_descriptor(dtype, index, length):
    return [0x80, 0x06, index, dtype, 0x00 if dtype != 3 else 0x09, 0x00 if dtype != 3 else 0x04,
            length & 0xFF, length >> 8]


# ------------------------------------------------------------------ SMBus
def crc8_smbus(data):
    c = 0
    for d in data:
        c ^= d
        for _ in range(8):
            c = ((c << 1) ^ 0x07) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def smbus_device(b, scl, sda, addr, rdata, log, bad_pec=False, who="smb"):
    """An SMBus target on uio[scl]/uio[sda]: ACKs its address; a write's bytes
    (the last one is the controller's PEC) go to `log` as ('w', bytes); a read
    returns `rdata` then the PEC over [address byte] + rdata (corrupted if
    bad_pec), logged as ('r', master ACK bits)."""
    P = b.pins
    S, D = f"uio{scl}", f"uio{sda}"
    hi = lambda n: (lambda: P.line(n) == 1)
    lo = lambda n: (lambda: P.line(n) == 0)

    def rx_byte():
        v = 0
        for _ in range(8):
            yield hi(S)
            v = (v << 1) | P.line(D)
            yield lo(S)
        return v

    def ack():
        P.drive(sda, 0, who)
        yield hi(S)
        yield lo(S)
        P.drive(sda, 1, who)

    while True:
        yield lambda: P.line(S) == 1 and P.line(D) == 1
        yield lambda: P.line(S) == 0 or P.line(D) == 0
        if P.line(S) == 0:
            continue                                   # not a START
        yield lo(S)
        a = yield from rx_byte()
        if a >> 1 != addr:
            continue
        yield from ack()
        if not a & 1:
            got = [a]
            while True:
                # the next byte, or a STOP (SDA rises while SCL is high)
                yield hi(S)
                first = P.line(D)
                while P.line(S) == 1:
                    if P.line(D) != first:
                        break
                    yield 1
                if P.line(S) == 1:                     # STOP
                    log.append(("w", got))
                    break
                v = first
                for _ in range(7):
                    yield hi(S)
                    v = (v << 1) | P.line(D)
                    yield lo(S)
                got.append(v)
                yield from ack()
        else:
            out = list(rdata)
            pec = crc8_smbus([a] + out) ^ (0x5A if bad_pec else 0)
            acks = []
            for v in out + [pec]:
                for i in range(7, -1, -1):
                    P.drive(sda, (v >> i) & 1, who)
                    yield hi(S)
                    yield lo(S)
                P.drive(sda, 1, who)
                yield hi(S)
                acks.append(P.line(D))
                yield lo(S)
                if acks[-1]:
                    break
            log.append(("r", acks))


# ------------------------------------------------------------------ IrDA SIR
def irda_decode(edges, bit, active=1):
    """IrDA SIR frames from pulse positions: a pulse in a bit cell is a 0.
    Returns [(value, pulse_widths)]."""
    w = Wave(edges)
    pulses = w.pulses(active)
    out = []
    i = 0
    while i < len(pulses):
        s0 = pulses[i][0]                          # the start bit's pulse
        cells = [0] * 10
        widths = [pulses[i][1]]
        j = i + 1
        while j < len(pulses) and pulses[j][0] < s0 + 9.5 * bit:
            k = round((pulses[j][0] - s0) / bit)
            cells[k] = 1
            widths.append(pulses[j][1])
            j += 1
        v = sum((0 if cells[1 + b] else 1) << b for b in range(8))
        out.append((v, widths))
        i = j
    return out


def irda_send(set_line, bit, pulse, data):
    """BFM: IrDA SIR frames on an active-low RXD line."""
    for v in data:
        bits = [0] + [(v >> i) & 1 for i in range(8)] + [1]
        for x in bits:
            if x == 0:
                set_line(0)
                yield pulse
                set_line(1)
                yield bit - pulse
            else:
                yield bit
        yield bit


# ------------------------------------------------------------------ RC-5
def rc5_decode(edges, half, active=1):
    """RC-5 frames from an envelope: 14 bits each, Manchester (1 = space then
    burst).  Returns the 14-bit values."""
    w = Wave(edges)
    bursts = w.pulses(active)
    out = []
    i = 0
    while i < len(bursts):
        s0 = bursts[i][0]                          # S1's middle (burst start)
        start = s0 - half                          # the frame's first cell
        v = 0
        for k in range(14):
            first = w.at(start + k * 2 * half + half // 2)
            second = w.at(start + k * 2 * half + 3 * half // 2)
            assert first != second, f"RC-5 cell {k} has no middle transition"
            v = (v << 1) | (1 if second == active else 0)
        out.append(v)
        end = start + 28 * half
        while i < len(bursts) and bursts[i][0] < end:
            i += 1
    return out


# ------------------------------------------------------------------ USB PD (BMC)
PD_5B4B = {0x1E: 0, 0x09: 1, 0x14: 2, 0x15: 3, 0x0A: 4, 0x0B: 5, 0x0E: 6, 0x0F: 7,
           0x12: 8, 0x13: 9, 0x16: 10, 0x17: 11, 0x1A: 12, 0x1B: 13, 0x1C: 14, 0x1D: 15}
PD_K = {0x18: "S1", 0x11: "S2", 0x0D: "EOP", 0x07: "R1", 0x19: "R2", 0x06: "S3"}


def pd_decode(edges, ui):
    """BMC: every bit starts with a transition; a 1 has another in its middle.
    Returns (preamble bits, [symbols...]) where data symbols are nibbles and
    K-codes are their names."""
    w = Wave(edges)
    ts = w.t[1:]
    bits = []
    i = 0
    while i + 1 < len(ts):
        d = ts[i + 1] - ts[i]
        if abs(d - ui) <= ui // 4:
            bits.append(0)
            i += 1
        elif abs(d - ui // 2) <= ui // 4 and i + 2 < len(ts) and abs(ts[i + 2] - ts[i + 1] - ui // 2) <= ui // 4:
            bits.append(1)
            i += 2
        else:
            break
    # preamble: alternating from 0, 64 bits
    pre = bits[:64]
    syms, k = [], 64
    while k + 5 <= len(bits):
        v = sum(bits[k + j] << j for j in range(5))
        syms.append(PD_K.get(v, PD_5B4B.get(v, ("?", v))))
        k += 5
        if syms[-1] == "EOP":
            break
    return pre, syms


# ------------------------------------------------------------------ shift registers
def hc595_chain(b, ser, srclk, rclk, n, log):
    """n 74HC595s in a chain: SER shifted in on SRCLK rises; on an RCLK rise
    the output registers (the nearest first) are appended to `log`."""
    P = b.pins
    sh = [0] * (8 * n)
    while True:
        yield lambda: P.line(srclk) == 1 or P.line(rclk) == 1
        if P.line(srclk) == 1:
            sh = [P.line(ser)] + sh[:-1]
            yield lambda: P.line(srclk) == 0
        else:
            regs = [sum(sh[8 * k + i] << i for i in range(8)) for k in range(n)]
            log.append(regs)
            yield lambda: P.line(rclk) == 0


def hc165_chain(b, pl, clk, q7_ui, values):
    """74HC165s in a chain: /PL low loads `values` (the nearest register
    first, MSB of each first out); CLK rises shift; Q7 drives ui[q7_ui]."""
    P = b.pins
    bits = []
    while True:
        yield lambda: P.line(pl) == 0
        bits = [(v >> (7 - i)) & 1 for v in values for i in range(8)]
        P.set_ui(q7_ui, bits[0])
        yield lambda: P.line(pl) == 1
        while True:
            yield lambda: P.line(clk) == 1 or P.line(pl) == 0
            if P.line(pl) == 0:
                break
            bits = bits[1:] + [0]
            P.set_ui(q7_ui, bits[0])
            yield lambda: P.line(clk) == 0 or P.line(pl) == 0
            if P.line(pl) == 0:
                break
        # (another load)
        continue


# ------------------------------------------------------------------ TM1637
def tm1637_chip(b, clk, dio, log, who="tm"):
    """A TM1637: START (DIO falls while CLK is high), bytes LSB first sampled
    on CLK rises, an ACK (DIO pulled low through the 9th clock), STOP.  Each
    transaction's bytes are appended to `log`."""
    P = b.pins
    C, D = f"uio{clk}", f"uio{dio}"
    while True:
        yield lambda: P.line(C) == 1 and P.line(D) == 1
        yield lambda: P.line(D) == 0 or P.line(C) == 0
        if P.line(C) == 0:
            continue
        got = []
        while True:
            yield lambda: P.line(C) == 0
            # a byte: 8 rises; a STOP: DIO rises while CLK is high
            v, k, stop = 0, 0, False
            while k < 8:
                yield lambda: P.line(C) == 1
                bit = P.line(D)
                while P.line(C) == 1:
                    if P.line(D) != bit:
                        stop = True
                        break
                    yield 1
                if stop:
                    break
                v |= bit << k
                k += 1
            if stop:
                log.append(got)
                break
            got.append(v)
            yield lambda: P.line(C) == 0
            P.drive(dio, 0, who)                       # ACK
            yield lambda: P.line(C) == 1
            yield lambda: P.line(C) == 0
            P.drive(dio, 1, who)


# ------------------------------------------------------------------ Qi
def qi_decode(edges, half):
    """Qi power-receiver packets: bi-phase bits (as BMC), then 11-bit frames
    after the preamble.  Returns [(bytes, parity_ok)]."""
    w = Wave(edges)
    ts = w.t[1:]
    ui = 2 * half
    bits, i = [], 0
    while i + 1 < len(ts):
        d = ts[i + 1] - ts[i]
        if abs(d - ui) <= ui // 4:
            bits.append(0)
            i += 1
        elif abs(d - half) <= ui // 4 and i + 2 < len(ts):
            bits.append(1)
            i += 2
        else:
            i += 1
    k = 0
    while k < len(bits) and bits[k] == 1:
        k += 1
    pre = k
    out, ok = [], True
    while k + 11 <= len(bits):
        f = bits[k:k + 11]
        if f[0] != 0:
            break
        v = sum(f[1 + j] << j for j in range(8))
        ok &= (sum(f[1:10]) & 1) == 1 and f[10] == 1
        out.append(v)
        k += 11
    return pre, out, ok


# ------------------------------------------------------------------ JTAG TAP
JTAG_NEXT = {   # state: (next if TMS=0, next if TMS=1)  (IEEE 1149.1)
    "TLR": ("RTI", "TLR"), "RTI": ("RTI", "SDR"), "SDR": ("CDR", "SIR"),
    "CDR": ("SHDR", "E1DR"), "SHDR": ("SHDR", "E1DR"), "E1DR": ("PDR", "UDR"),
    "PDR": ("PDR", "E2DR"), "E2DR": ("SHDR", "UDR"), "UDR": ("RTI", "SDR"),
    "SIR": ("CIR", "TLR"), "CIR": ("SHIR", "E1IR"), "SHIR": ("SHIR", "E1IR"),
    "E1IR": ("PIR", "UIR"), "PIR": ("PIR", "E2IR"), "E2IR": ("SHIR", "UIR"),
    "UIR": ("RTI", "SDR"),
}


def jtag_tap(b, tck, tms, tdi, tdo_ui, idcode, ir_len=4, log=None, who="tap"):
    """A JTAG TAP (written from IEEE 1149.1, independently of the program): TCK,
    TMS, TDI are chip outputs (pin names), TDO is ui[tdo_ui].  IDCODE (32 bits)
    is the data register after Test-Logic-Reset or with IR = 0b0001 (any other
    IR: BYPASS).  Samples on rising TCK, updates TDO on falling TCK."""
    P = b.pins
    st, ir, ir_sh, dr = "TLR", 0b0001, 0, 0
    nbits = 0
    while True:
        yield lambda: P.line(tck) == 0
        yield lambda: P.line(tck) == 1
        m, d = P.line(tms), P.line(tdi)
        if st == "SHDR":
            dr = (dr >> 1) | (d << (nbits - 1))
        elif st == "SHIR":
            ir_sh = (ir_sh >> 1) | (d << (ir_len - 1))
        nxt = JTAG_NEXT[st][m]
        if nxt == "TLR":
            ir = 0b0001
        if nxt == "CDR":
            nbits, dr = (32, idcode) if ir == 0b0001 else (1, 0)
        if nxt == "CIR":
            ir_sh = 0b0001                            # capture value: ...01
        if nxt == "UIR":
            ir = ir_sh
        st = nxt
        if log is not None:
            log.append(st)
        yield lambda: P.line(tck) == 0
        if st == "SHDR":
            P.set_ui(tdo_ui, dr & 1)
        elif st == "SHIR":
            P.set_ui(tdo_ui, ir_sh & 1)


# ------------------------------------------------------------------ SWD target
def swd_target(b, swclk, dio, dpidr, log, errors, who="swd"):
    """A minimal SWD debug port on open-drain uio[dio] (SWCLK is the pin name
    `swclk`): JTAG-to-SWD switch, line reset, request with parity/stop/park
    checks, turnaround, ACK OK, and for a DP read of address 0 the 32-bit
    DPIDR and its parity.  Samples on rising SWCLK, drives right after it."""
    P = b.pins
    D = f"uio{dio}"
    mode, last16, ones, zeros = "jtag", 0, 0, 0
    wait_turn, out, turn, req = False, [], 0, []
    while True:
        yield lambda: P.line(swclk) == 0
        yield lambda: P.line(swclk) == 1
        bit = P.line(D)
        if wait_turn:                                  # turnaround: nobody drives
            wait_turn = False
            if out:
                P.drive(dio, out.pop(0), who)
            continue
        if out:                                        # we are driving
            P.drive(dio, out.pop(0), who)
            if not out:
                turn = 1
            continue
        if turn:                                       # turnaround back to the host
            P.drive(dio, 1, who)
            turn = 0
            continue
        ones = ones + 1 if bit else 0
        zeros = 0 if bit else zeros + 1
        last16 = ((last16 >> 1) | (bit << 15)) & 0xFFFF
        if mode == "jtag":
            if last16 == 0xE79E:
                mode = "wait_reset"
                log.append("switched to SWD")
        elif ones >= 50:
            mode = "reset"
        elif mode == "reset":
            if zeros >= 2:
                mode = "idle"
        elif mode == "idle":
            if bit:
                mode, req = "req", [1]
        elif mode == "req":
            req.append(bit)
            if len(req) == 8:
                start, apndp, rnw, a2, a3, par, stop, park = req
                if par != (apndp + rnw + a2 + a3) & 1 or stop or not park:
                    errors.append(f"bad request {req}")
                    mode = "idle"
                    continue
                log.append(("req", apndp, rnw, a2 | a3 << 1))
                data = dpidr if (not apndp and rnw and not (a2 or a3)) else 0
                bits = [(data >> i) & 1 for i in range(32)]
                out = [1, 0, 0] + (bits + [sum(bits) & 1] if rnw else [])
                wait_turn = True
                P.drive(dio, 1, who)
                mode = "idle"


# ------------------------------------------------------------------ SPI target
def spi_target(b, sck, mosi, cs, miso_ui, cpol, cpha, responses, received, frames, stop=None):
    """An SPI target (any mode) on chip outputs sck/mosi/cs (pin names) that
    answers on ui[miso_ui]: MSB first, `responses` one byte per byte received.
    Received bytes go to `received`; every CS assertion counts in frames[0].
    Ends when stop[0] is set while CS is high."""
    P = b.pins
    lead = (lambda: P.line(sck) != cpol)           # leading edge: away from idle
    trail = (lambda: P.line(sck) == cpol)
    resp = list(responses)
    stop = stop or [False]
    while True:
        yield lambda: P.line(cs) == 1
        yield lambda: P.line(cs) == 0 or stop[0]
        if stop[0]:
            return
        frames[0] += 1
        while P.line(cs) == 0:
            out = resp.pop(0) if resp else 0xFF
            v = 0
            for i in range(8):
                bit = (out >> (7 - i)) & 1
                if cpha == 0:
                    P.set_ui(miso_ui, bit)              # valid before the leading edge
                    yield lambda: lead() or P.line(cs) == 1
                    if P.line(cs) == 1:
                        break
                    v = (v << 1) | P.line(mosi)
                    yield lambda: trail() or P.line(cs) == 1
                else:
                    yield lambda: lead() or P.line(cs) == 1
                    if P.line(cs) == 1:
                        break
                    P.set_ui(miso_ui, bit)              # change on leading, sample on trailing
                    yield lambda: trail() or P.line(cs) == 1
                    v = (v << 1) | P.line(mosi)
            else:
                received.append(v)
                continue
            break


# ------------------------------------------------------------------ 24xx I2C EEPROM
def eeprom24_device(b, scl, sda, addr, mem, log, who="ee"):
    """A 24xx-style I2C EEPROM on uio[scl]/uio[sda] with an 8-bit word address:
    a write sets the address pointer from its first byte and stores the rest
    (auto-increment); a read returns mem[ptr++] until the controller NACKs.
    Transactions go to `log` as ('w', [bytes]) / ('r', [bytes])."""
    P = b.pins
    S, D = f"uio{scl}", f"uio{sda}"
    hi = lambda n: (lambda: P.line(n) == 1)
    lo = lambda n: (lambda: P.line(n) == 0)
    ptr = 0

    def ack():
        P.drive(sda, 0, who)
        yield hi(S)
        yield lo(S)
        P.drive(sda, 1, who)

    while True:
        yield lambda: P.line(S) == 1 and P.line(D) == 1
        yield lambda: P.line(S) == 0 or P.line(D) == 0
        if P.line(S) == 0:
            continue                                   # not a START
        yield lo(S)
        a = 0
        for _ in range(8):
            yield hi(S)
            a = (a << 1) | P.line(D)
            yield lo(S)
        if a >> 1 != addr:
            continue                                   # not us: no ACK
        yield from ack()
        if not a & 1:
            got = []
            while True:
                yield hi(S)
                first = P.line(D)
                while P.line(S) == 1 and P.line(D) == first:
                    yield 1
                if P.line(S) == 1:                     # SDA moved while SCL high: STOP
                    break
                v = first
                for _ in range(7):
                    yield hi(S)
                    v = (v << 1) | P.line(D)
                    yield lo(S)
                got.append(v)
                yield from ack()
            if got:
                ptr = got[0]
                for v in got[1:]:
                    mem[ptr] = v
                    ptr = (ptr + 1) & 0xFF
            log.append(("w", got))
        else:
            out = []
            while True:
                v = mem[ptr]
                ptr = (ptr + 1) & 0xFF
                out.append(v)
                for i in range(7, -1, -1):
                    P.drive(sda, (v >> i) & 1, who)
                    yield hi(S)
                    yield lo(S)
                P.drive(sda, 1, who)
                yield hi(S)
                nack = P.line(D)
                yield lo(S)
                if nack:
                    break
            log.append(("r", out))
