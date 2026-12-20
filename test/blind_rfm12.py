"""Blind trial: HopeRF RFM12 (sigrok decoder `rfm12`).

The chip is the RFM12 module.  A microcontroller model (SPI controller, mode 0,
1 MHz) configures it with the usual init sequence, waits for nIRQ, reads the
status word and the receiver FIFO, then transmits through the TX register.
A radio model sends a packet (preamble AA AA AA, synchron 2D D4, payload) as
demodulated FSK data at the configured 114.9 kb/s on ui3; the chip's receiver
lane hunts the synchron pattern and fills the receiver FIFO.

Pins: ui0 SCK, ui1 SDI (MOSI), ui2 nSEL, ui3 radio data in;
      uio0 SDO (MISO, tri-state), uo0 nIRQ.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from protobench import src  # noqa: E402
from setl import isa  # noqa: E402

CLK_HZ = 48_000_000
NS = 1e9 / CLK_HZ            # 20.83 ns per clock
SPI_HALF = 24                # 1 MHz SCK
RATE_R = 2                   # data rate command C602: 10000/29/(R+1) kb/s = 114.9 kb/s
BIT_CLK = CLK_HZ * 29 * (RATE_R + 1) / 1e7   # 417.6 clocks a bit
PAYLOAD = b"Splice"
TXDATA = [0xAA, 0xAA, 0x2D, 0xD4, 0x52, 0x46]

INIT = [0x80E7,   # configuration: el, ef, 868 MHz, 12.0 pF
        0x8208,   # power: crystal oscillator only
        0xC600 | RATE_R,   # data rate 114.9 kb/s
        0x94A0,   # receiver control: 134 kHz, 0 dB, -103 dBm
        0xC2AC,   # data filter: auto clock recovery, digital, DQD 4
        0xCA81,   # FIFO: level 8, fill never (clears the FIFO)
        0xC483,   # AFC
        0x9850,   # TX control: 75 kHz deviation, 0 dB
        0xCC77,   # PLL
        0xE000,   # wake-up timer off
        0xC800,   # low duty cycle off
        0xC049,   # low battery 3.15 V, clock 1.66 MHz
        0x82D8,   # power: receiver on (er, ebb, es, ex)
        0xCA83]   # FIFO fill after the synchron pattern


def lut_table():
    t = bytearray(256)
    t[0x00] = 0x80   # status read
    t[0xB0] = 0x40   # receiver FIFO read
    t[0xB8] = 0x20   # transmit register write
    t[0xCA] = 0x10   # FIFO and reset mode
    return bytes(t)


def test_rfm12(b):
    image, sym = src("blind/rfm12.setl", 0)
    h = b.host
    yield h.run(0)
    yield h.set_lanes(2)
    yield h.load_image(image)
    yield h.write_tape(0, lut_table())
    yield h.config_lane(0, start=sym["rfm12"], msb=True,
                        outmap=[("uio0", "oe"), None, "uo0", None], outinit=0b0101,
                        match=0x00, mask=0x02)
    yield h.config_tape(0, pbase=1, lbase=0, ptr=0x100)
    yield h.config_lane(1, start=sym["radio"], msb=True, match=0xD4, mask=0xFF)
    yield h.config_be(1, isa.BE_EN | isa.BE_RX | isa.BE_HUNT | isa.BE_NRZ,
                      per=round(BIT_CLK) - 1, isel=3, sync=0x2D, smask=0xFF, idle=160)
    yield h.link(0, 1)
    p = b.pins
    p.set_ui(2, 1)          # nSEL idle high
    p.set_ui(0, 0)
    p.set_ui(3, 0)
    yield b.wait(20)
    t0 = b.cycle
    yield h.run(3)
    yield b.wait(200)

    log = []                # (command, reply) as the MCU saw them
    st = {"radio_go": False, "radio_done": False}

    def spi16(cmd):
        p.set_ui(2, 0)
        yield SPI_HALF
        r = 0
        for i in range(15, -1, -1):
            p.set_ui(1, (cmd >> i) & 1)
            yield SPI_HALF
            p.set_ui(0, 1)
            r = (r << 1) | p.line("uio0")      # sample SDO on the rising edge
            yield SPI_HALF
            p.set_ui(0, 0)
        yield SPI_HALF
        p.set_ui(2, 1)
        yield 4 * SPI_HALF
        log.append((cmd, r))
        return r

    def nirq_low():
        return lambda: p.line("uo0") == 0

    def mcu():
        yield from spi16(0x0000)                        # status after power-on
        for c in INIT:
            yield from spi16(c)
        st["radio_go"] = True
        yield nirq_low()                                # a byte reached the FIFO
        yield from spi16(0x0000)
        for _ in PAYLOAD:
            yield nirq_low()
            yield from spi16(0xB000)
        yield lambda: st["radio_done"]
        yield 6000                                      # receiver sees the line idle
        yield from spi16(0x0000)                        # FIFO empty again
        yield from spi16(0xCA81)
        yield from spi16(0x8238)                        # transmitter on
        for d in TXDATA:
            yield from spi16(0xB800 | d)
        yield from spi16(0x8208)
        yield from spi16(0x0000)

    def radio():
        yield lambda: st["radio_go"]
        yield 2000
        bits = []
        for byte in b"\xAA\xAA\xAA\x2D\xD4" + PAYLOAD:
            bits += [(byte >> (7 - i)) & 1 for i in range(8)]
        start = b.cycle
        for k, v in enumerate(bits):
            p.set_ui(3, v)
            yield max(1, round(start + (k + 1) * BIT_CLK) - b.cycle)
        st["radio_done"] = True            # the line keeps its last level (no edge)

    m = b.spawn(mcu(), "mcu")
    b.spawn(radio(), "radio")
    yield b.until(b.done(m), 400_000, "the MCU's command sequence")

    # --- what the MCU saw on SDO
    status = [r for c, r in log if c == 0x0000]
    assert status[0] >> 8 == 0x42, f"POR | FFEM expected first, got {status[0]:04x}"
    assert status[1] >> 8 == 0x80, f"FFIT expected with data, got {status[1]:04x}"
    assert status[2] >> 8 == 0x02, f"FFEM expected when drained, got {status[2]:04x}"
    assert status[3] >> 8 == 0x02, f"FFEM expected at the end, got {status[3]:04x}"
    got = bytes(r & 0xFF for c, r in log if c == 0xB000)
    assert got == PAYLOAD, f"FIFO read {got!r}, expected {PAYLOAD!r}"
    # --- what the chip saw on SDI: every command in its tape log
    sent = [c for c, r in log]
    raw = yield h.read_tape(0x100, 2 * len(sent))
    seen = [(raw[2 * i] << 8) | raw[2 * i + 1] for i in range(len(sent))]
    assert seen == sent, f"tape log {[hex(x) for x in seen]} != sent {[hex(x) for x in sent]}"
    # --- the transmitted bytes leave through the RX FIFO
    s = yield h.status(0)
    assert s["rx"] == len(TXDATA), s
    tx = yield h.pop(0, len(TXDATA))
    assert list(tx) == TXDATA, [hex(x) for x in tx]

    expect = ["Status read command", "Power on Reset", "FIFO is empty",
              "Configuration command", "868MHz", "12.0pF",
              "Power management", "Crystal oscillator",
              "Data rate command", "114.9kbps",
              "Receiver control command", "Bandwidth: 134kHz",
              "Data filter command", "Clock recovery: auto mode",
              "FIFO and reset command", "FIFO trigger level: 8", "FIFO fill: Never",
              "AFC command", "Transceiver control command", "FSK frequency delta: 75kHz",
              "PLL setting command", "Wake-up timer command", "Low duty cycle command",
              "Low battery detector command", "3.15V",
              "Power management", "Receiver chain",
              "FIFO and reset command", "FIFO fill: After synchron pattern",
              "Status read command", "Received data in FIFO"]
    expect += [f"Data: {c:02X}" for c in PAYLOAD]
    expect += ["Status read command", "FIFO is empty",
               "FIFO and reset command", "FIFO fill: Never",
               "Power management", "Transmission"]
    expect += [f"Data: {d}" for d in TXDATA]
    expect += ["Power management", "Status read command", "FIFO is empty"]
    b.judge("rfm12", {"sck": "ui0", "sdi": "ui1", "sdo": "uio0", "nsel": "ui2"},
            "spi:clk=sck:mosi=sdi:miso=sdo:cs=nsel:cpol=0:cpha=0,rfm12", "rfm12",
            expect, ns_per_cycle=NS, t0=t0, unit="ns", tail_ns=2000)


TESTS = {"rfm12": test_rfm12}
