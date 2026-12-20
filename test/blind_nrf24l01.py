"""Blind trial: nRF24L01(+) -- the chip *is* the radio's SPI register interface.

programs/blind/nrf24l01.setl (one lane) answers an SPI controller (this test's
mode-0 BFM at 3 MHz, like an MCU driving the radio): STATUS on MISO during
every command byte, R_REGISTER / R_RX_PAYLOAD / R_RX_PL_WID served from the
tape, W_REGISTER / W_TX_PAYLOAD written into the tape (the payload buffer is
shared, so the emulated radio loops a written TX payload back as the next RX
payload).  The register file and its reset values live on the tape; the chip
serves them with no host in the data path.

Pins: ui0 SCK, ui1 MOSI, ui2 CSN (inputs), uio0 MISO (tri-state: released
while CSN is high).
"""
from protobench import src
from setl import isa

CLK_NS = 1000 / 48          # 48 MHz, 2-lane barrel: one lane tick = 2 clocks
HALF = 8                    # SCK half period in clocks: 3 MHz SCK (the model passes down to
                            # HALF = 6, 4 MHz; 3 MHz leaves a clock of margin for real pins)
SCK, MOSI, CSN = 0, 1, 2
MISO = "uio0"

REG_PAGE, LUT_PAGE = 0, 1   # tape pages
STATUS_AT = 0x38
PAYLOAD_AT = 0xC0
SCRATCH = 0xF0

# reset values (nRF24L01+ datasheet), multi-byte registers LSByte first
RESET = {
    0x00: [0x08], 0x01: [0x3F], 0x02: [0x03], 0x03: [0x03], 0x04: [0x03],
    0x05: [0x02], 0x06: [0x0E], 0x07: [0x0E], 0x08: [0x00], 0x09: [0x00],
    0x0A: [0xE7] * 5, 0x0B: [0xC2] * 5, 0x0C: [0xC3], 0x0D: [0xC4],
    0x0E: [0xC5], 0x0F: [0xC6], 0x10: [0xE7] * 5,
    0x11: [0], 0x12: [0], 0x13: [0], 0x14: [0], 0x15: [0], 0x16: [0],
    0x17: [0x11], 0x1C: [0x00], 0x1D: [0x00],
}
READ_ONLY = {0x07, 0x08, 0x09, 0x17}     # STATUS (W1C, not modelled), OBSERVE_TX, RPD, FIFO_STATUS
RX_PAYLOAD = b"Splice!!"


def tape_pages():
    regs = bytearray(256)
    for r, v in RESET.items():
        regs[8 * r:8 * r + len(v)] = bytes(v)
    regs[PAYLOAD_AT:PAYLOAD_AT + len(RX_PAYLOAD)] = RX_PAYLOAD
    lut = bytearray([SCRATCH] * 256)
    for r in range(32):
        lut[r] = 8 * r                                   # R_REGISTER
        lut[0x20 | r] = SCRATCH if r in READ_ONLY else 8 * r   # W_REGISTER
    lut[0x60] = 8 * 0x11                                 # R_RX_PL_WID: width of pipe 0
    lut[0x61] = PAYLOAD_AT                               # R_RX_PAYLOAD
    for c in [0xA0, 0xB0] + list(range(0xA8, 0xB0)):     # W_TX_PAYLOAD(_NOACK), W_ACK_PAYLOAD
        lut[c] = PAYLOAD_AT
    return bytes(regs), bytes(lut)


def spi_master(b, transactions, log):
    """Mode 0 controller: for each list of MOSI bytes, one CSN-framed transfer;
    MISO is sampled on each rising SCK edge, like the controller would."""
    p = b.pins
    for mosi in transactions:
        p.set_ui(CSN, 0)
        yield HALF
        got = []
        for byte in mosi:
            v = 0
            for k in range(7, -1, -1):
                p.set_ui(MOSI, (byte >> k) & 1)
                yield HALF
                p.set_ui(SCK, 1)
                v = (v << 1) | p.line(MISO)
                yield HALF
                p.set_ui(SCK, 0)
            got.append(v)
        yield HALF
        p.set_ui(CSN, 1)
        p.set_ui(MOSI, 0)
        log.append(got)
        yield 4 * HALF


def test_nrf24l01(b):
    b.pins.set_ui(CSN, 1)                       # CSN idles high (released)
    yield b.wait(4)
    image, syms = src("blind/nrf24l01.setl", 0)
    yield b.host.run_all(0)
    yield b.host.load_image(image)
    regs, lut = tape_pages()
    yield b.host.write_tape(REG_PAGE * 256, regs)
    yield b.host.write_tape(LUT_PAGE * 256, lut)
    yield b.host.config_tape(0, pbase=REG_PAGE, lbase=LUT_PAGE)
    yield b.host.config_lane(0, start=syms["nrf24l01"], msb=True,
                             outmap=[(MISO, "oe"), None], outinit=0x1)
    yield b.host.run(1)
    t0 = b.cycle                                # the logic-analyzer capture starts here
    yield b.wait(4 * HALF)

    tx_payload = b"nRF24 ok"
    T = [
        ([0x00, 0xFF], [0x0E, 0x08]),                       # R_REGISTER CONFIG
        ([0x20, 0x0B], [0x0E, None]),                       # W_REGISTER CONFIG = 0x0B
        ([0x00, 0xFF], [0x0E, 0x0B]),                       # read it back
        ([0x30, 0x11, 0x22, 0x33, 0x44, 0x55], [0x0E] + [None] * 5),   # W_REGISTER TX_ADDR
        ([0x10] + [0xFF] * 5, [0x0E, 0x11, 0x22, 0x33, 0x44, 0x55]),   # R_REGISTER TX_ADDR
        ([0x0B] + [0xFF] * 5, [0x0E] + [0xC2] * 5),         # R_REGISTER RX_ADDR_P1 (reset value)
        ([0x05, 0xFF], [0x0E, 0x02]),                       # R_REGISTER RF_CH
        ([0x25, 0x4C], [0x0E, None]),                       # W_REGISTER RF_CH = 76
        ([0x05, 0xFF], [0x0E, 0x4C]),
        ([0x31, 0x08], [0x0E, None]),                       # W_REGISTER RX_PW_P0 = 8
        ([0x60, 0xFF], [0x0E, 0x08]),                       # R_RX_PL_WID
        ([0x61] + [0xFF] * 8, [0x0E] + list(RX_PAYLOAD)),   # R_RX_PAYLOAD
        ([0xA0] + list(tx_payload), [0x0E] + [None] * 8),   # W_TX_PAYLOAD
        ([0x61] + [0xFF] * 8, [0x0E] + list(tx_payload)),   # looped back
        ([0x27, 0x70], [0x0E, None]),                       # W_REGISTER STATUS (read-only here)
        ([0x07, 0xFF], [0x0E, 0x0E]),                       # R_REGISTER STATUS
        ([0x17, 0xFF], [0x0E, 0x11]),                       # R_REGISTER FIFO_STATUS
        ([0x50, 0x73], [0x0E, None]),                       # ACTIVATE
        ([0xE1], [0x0E]),                                   # FLUSH_TX
        ([0xE2], [0x0E]),                                   # FLUSH_RX
        ([0xFF], [0x0E]),                                   # NOP
    ]
    log = []
    h = b.spawn(spi_master(b, [m for m, _ in T], log), "spi")
    yield b.until(b.done(h), 400_000, "SPI transactions")

    # our own check of every MISO byte the controller sampled
    for (mosi, want), got in zip(T, log):
        for w, g in zip(want, got):
            assert w is None or w == g, f"cmd {mosi[0]:#04x}: MISO {[hex(x) for x in got]}, want {want}"
    regs_now = bytes((yield b.host.read_tape(REG_PAGE * 256, 256)))
    assert regs_now[0x00] == 0x0B and regs_now[0x80:0x85] == bytes([0x11, 0x22, 0x33, 0x44, 0x55])
    assert regs_now[PAYLOAD_AT:PAYLOAD_AT + 8] == tx_payload
    assert regs_now[STATUS_AT] == 0x0E
    assert not (b.pins.uio_oe & 1), "MISO must be released while CSN is high"

    expect = [
        'Cmd R_REGISTER "CONFIG"', 'Reg STATUS = "0E"', 'Reg CONFIG = "08"',
        'Reg STATUS = "0E"', 'Cmd W_REGISTER: CONFIG = "0B"',
        'Cmd R_REGISTER "CONFIG"', 'Reg CONFIG = "0B"',
        'Cmd W_REGISTER: TX_ADDR = "5544332211"',
        'Cmd R_REGISTER "TX_ADDR"', 'Reg TX_ADDR = "5544332211"',
        'Cmd R_REGISTER "RX_ADDR_P1"', 'Reg RX_ADDR_P1 = "C2C2C2C2C2"',
        'Reg RF_CH = "02"', 'Cmd W_REGISTER: RF_CH = "4C"', 'Reg RF_CH = "4C"',
        'Cmd W_REGISTER: RX_PW_P0 = "08"',
        'Cmd R_RX_PL_WID', 'Payload width = 8',
        'Cmd R_RX_PAYLOAD', 'RX payload = "Splice!!"',
        'TX payload = "nRF24 ok"',
        'Cmd R_RX_PAYLOAD', 'RX payload = "nRF24 ok"',
        'Cmd W_REGISTER: STATUS = "70"', 'Reg STATUS = "0E"',
        'Cmd R_REGISTER "FIFO_STATUS"', 'Reg FIFO_STATUS = "11"',
        'Cmd ACTIVATE', 'Cmd FLUSH_TX', 'Cmd FLUSH_RX', 'Cmd NOP', 'Reg STATUS = "0E"',
    ]
    b.judge("nrf24l01", {"csn": f"ui{CSN}", "sck": f"ui{SCK}", "mosi": f"ui{MOSI}", "miso": MISO},
            "spi:clk=sck:mosi=mosi:miso=miso:cs=csn,nrf24l01", "nrf24l01", expect,
            ns_per_cycle=CLK_NS, t0=t0, tail_ns=2000)


TESTS = {"nrf24l01": test_nrf24l01}
