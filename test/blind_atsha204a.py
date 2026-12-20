"""Blind trial: Microchip ATSHA204A (I2C), the chip as the device.

Lane 0 is an I2C target at 0xC8/0xC9 (7-bit 0x64) that stores each command
frame in a tape buffer and answers the following read with the canned response
selected by the command's opcode (tape lookup table).  The testbench is the
host MCU: a 400 kHz I2C controller that wakes the device, reads the wake
response, then sends DevRev, Read, Random and Nonce commands (with correct
ATSHA204A CRC-16) and reads each response.  Real time: 48 MHz clock
(20.83 ns), 2-lane barrel, 400 kHz bus; only the device's execution delays
(tEXEC) and tWHI are shortened, which the decoder does not look at.
"""
from protobench import src

SCL, SDA = 0, 1          # uio bits
ADDR = 0x64              # 7-bit (0xC8 write / 0xC9 read)
LOW, HIGH = 64, 56       # SCL low / high, clocks at 48 MHz (2.5 us bit = 400 kHz)

OPS = {0x30: "DevRev", 0x02: "Read", 0x1B: "Random", 0x16: "Nonce", 0x01: "Pause"}
PARAM = {0x30: ("Mode: 00", "-"), 0x02: ("Zone: CONFIG, Length: 4 bytes", "Address: 00 00"),
         0x1B: ("Mode: 00", "Zero: 00 00"), 0x16: ("Mode: 03", "Zero: 00 00"),
         0x01: ("Selector: 00", "Zero: 00 00")}


def crc16(data):
    """ATSHA204A CRC-16: poly 0x8005, data bits LSB first, register MSB first."""
    crc = 0
    for byte in data:
        for k in range(8):
            d = (byte >> k) & 1
            c = crc >> 15
            crc = (crc << 1) & 0xFFFF
            if d != c:
                crc ^= 0x8005
    return bytes([crc & 0xFF, crc >> 8])


def packet(body):
    """count byte + body + CRC (count includes itself and the CRC)."""
    p = bytes([len(body) + 3]) + bytes(body)
    return p + crc16(p)


WAKE_RESP = packet([0x11])
assert WAKE_RESP == bytes([0x04, 0x11, 0x33, 0x43])
RESP = {
    0x00: WAKE_RESP,                                  # before any command: wake
    0x30: packet([0x00, 0x00, 0x00, 0x09]),           # DevRev
    0x02: packet([0x01, 0x23, 0x6C, 0x5E]),           # Read config word 0: SN[0:3]
    0x1B: packet([0xFF, 0xFF, 0x00, 0x00] * 8),       # Random before the config lock
    0x16: packet([0x00]),                             # Nonce pass-through: success
    0x01: packet([0x00]),                             # Pause: success
}
PARSE_ERR = packet([0x03])


def tape_pages():
    page = bytearray(256)                     # command buffer 0x00-0x5F
    lut = bytearray(256)
    off = 0x60
    offs = {}
    for op, r in list(RESP.items()) + [(None, PARSE_ERR)]:
        offs[op] = off
        page[off:off + len(r)] = r
        off += len(r)
    assert off < 256
    for op in range(256):
        lut[op] = offs.get(op, offs[None])
    return bytes(page), bytes(lut)


def command(opcode, p1, p2, data=b""):
    body = bytes([opcode, p1, p2 & 0xFF, p2 >> 8]) + bytes(data)
    return bytes([0x03]) + packet(body)


CMDS = [
    command(0x30, 0x00, 0x0000),                       # DevRev
    command(0x02, 0x00, 0x0000),                       # Read config, 4 bytes, word 0
    command(0x1B, 0x00, 0x0000),                       # Random, mode 0
    command(0x16, 0x03, 0x0000, bytes(range(0x40, 0x60))),   # Nonce pass-through
    command(0x01, 0x00, 0x0000),                       # Pause
]


def controller(b, log):
    """The host MCU: a 400 kHz I2C controller (open drain on uio0/uio1)."""
    p = b.pins

    def sda(v):
        p.drive(SDA, v)

    def scl(v):
        p.drive(SCL, v)

    def start():
        sda(0)
        yield 30
        scl(0)
        yield 16

    def stop():
        sda(0)
        yield LOW - 16
        scl(1)
        yield 30
        sda(1)
        yield 200

    def wbyte(v):
        for k in range(7, -1, -1):
            sda((v >> k) & 1)
            yield LOW - 16
            scl(1)
            yield HIGH
            scl(0)
            yield 16
        sda(1)                             # release for the ACK
        yield LOW - 16
        scl(1)
        yield HIGH // 2
        ack = p.line("uio1") == 0
        yield HIGH - HIGH // 2
        scl(0)
        yield 16
        return ack

    def rbyte(ack):
        sda(1)
        v = 0
        for _ in range(8):
            yield LOW - 16
            scl(1)
            yield HIGH // 2
            v = (v << 1) | p.line("uio1")
            yield HIGH - HIGH // 2
            scl(0)
            yield 16
        sda(0 if ack else 1)
        yield LOW - 16
        scl(1)
        yield HIGH
        scl(0)
        yield 16
        sda(1)
        return v

    def read_response():
        yield from start()
        a = yield from wbyte((ADDR << 1) | 1)
        assert a, "device did not ACK its read address"
        n = yield from rbyte(True)
        resp = [n]
        for i in range(n - 1):
            resp.append((yield from rbyte(i < n - 2)))
        yield from stop()
        return bytes(resp)

    def write(frame):
        yield from start()
        a = yield from wbyte(ADDR << 1)
        assert a, "device did not ACK its write address"
        for v in frame:
            a = yield from wbyte(v)
            assert a, "device did not ACK a command byte"
        yield from stop()

    yield 400
    # wake: SDA low for 60 us (tWLO), then tWHI (shortened from 2.5 ms)
    sda(0)
    yield 60_000 * 48 // 1000
    sda(1)
    yield 4800
    log.append(("wake", (yield from read_response())))
    # another device's address (0xCA) must be left alone: no ACK
    yield from start()
    log.append(("other", (yield from wbyte((ADDR + 1) << 1))))
    yield from stop()
    for c in CMDS:
        yield from write(c)
        yield 2400                          # tEXEC (shortened)
        log.append((c[2], (yield from read_response())))
        yield 1200
    # idle the device (word address 0x02), as a host does after a sequence
    yield from write(bytes([0x02]))
    yield 400


def test_atsha204a(b):
    img, sym = src("blind/atsha204a.setl", 0)
    page, lut = tape_pages()
    yield b.host.load_image(img)
    yield b.host.write_tape(0, page)
    yield b.host.write_tape(256, lut)
    yield b.host.config_tape(0, pbase=0, lbase=1, ptr=0)
    yield b.host.config_lane(0, start=sym["atsha"], msb=True, outmap=[("uio1", "od", False)],
                             outinit=0xF, match=ADDR, mask=0x7F)
    yield b.host.run(1)
    yield b.wait(200)
    t0 = b.cycle
    log = []
    h = b.spawn(controller(b, log), "host")
    yield b.until(b.done(h), limit=2_000_000, what="the I2C host")

    want = [("wake", RESP[0x00]), ("other", False)] + [(c[2], RESP[c[2]]) for c in CMDS]
    assert log == want, f"responses {log} != {want}"
    # the device kept each command frame in its tape buffer (last: word address 0x02)
    buf = yield b.host.read_tape(0, 3)
    assert buf[0] == 0x02 and buf[2] == 0x01, buf.hex()

    expect = ["Count: 4"]
    for c in CMDS:
        r = RESP[c[2]]
        expect += ["Word addr: COMMAND", f"Count: {c[1]}", f"Opcode: {OPS[c[2]]}", *PARAM[c[2]]]
        if len(c) > 8:
            expect += ["Data: " + " ".join("%02x" % v for v in c[6:-2])]
        expect += ["CRC: %02X %02X" % (c[-2], c[-1])]
        expect += [f"Count: {r[0]}"]
        if r[0] == 4:
            expect += ["Data: %02x" % r[1], "CRC: %02X %02X" % (r[2], r[3]),
                       "Status: Command success"]
        else:
            expect += ["Data: " + " ".join("%02x" % v for v in r[1:-2]),
                       "CRC: %02X %02X" % (r[-2], r[-1])]
    expect += ["Word addr: IDLE"]
    b.judge("atsha204a", {"SCL": "uio0", "SDA": "uio1"},
            "i2c:scl=SCL:sda=SDA,atsha204a", "atsha204a", expect,
            ns_per_cycle=20.83, t0=t0, tail_ns=2000)


TESTS = {"atsha204a": test_atsha204a}
