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
        i = bisect.bisect_right(self.t, t)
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
        yield 410 * U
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
