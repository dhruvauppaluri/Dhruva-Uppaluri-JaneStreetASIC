"""The protocol library's tests: one source, run on the golden model
(test_protocols_model.py, pytest) and on the RTL with the model in lockstep
(test_protocols.py, cocotb).  Each test loads a program from programs/, drives
the chip only through the host port and its pins, and checks the pins with an
independent decoder or device model (protodec.py).

Timing: the 2-lane barrel ticks every 2 clocks; DIV = 0 unless stated, so the
programs run faster than their protocols' nominal rates (the rates are TA/TB/DIV
settings; each program's header gives the real-time values).
"""
import random

from protobench import src, X
import protodec as pd
from setl import isa
from setl.host import dmx_residue

TESTS = {}


def protocol(fn):
    TESTS[fn.__name__] = fn
    return fn


def uo(n):
    return f"uo{n}"


# ------------------------------------------------------------------ UART parity
@protocol
def uart_parity(b):
    """8E1 / 8O1 transmit (light lane 2) and receive with a parity check
    (light lane 3), the parity computed by the CRC unit as a 1-bit LFSR."""
    tx, txs = src("uart_tx_par.setl", 0)
    rx, rxs = src("uart_rx_par.setl", 16)
    yield b.host.load_image({**tx, **rx})
    yield b.host.set_lanes(4)                     # tick = 4 clocks
    bit = 12                                      # ticks per bit
    bc = 4 * bit
    b.pins.set_ui(0, 1)
    for mode, init in (("even", 0), ("odd", 1)):
        yield b.host.run(0)
        yield b.host.config_lane(2, start=txs["uart_tx_par"], ta=bit - 1, outmap=["uo2"],
                                 ctrl=isa.CTRL_CRC)
        yield b.host.config_crc(2, poly=1, init=init)
        yield b.host.config_lane(3, start=rxs["uart_rx_par"], ta=bit - 1,
                                 tb=round(1.5 * bit) - 2, ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN)
        yield b.host.config_crc(3, poly=1, init=init, residue=0)
        yield b.host.run(0b1100)
        t0 = b.cycle
        data = [0x00, 0x01, 0x7F, 0xA5]
        yield b.host.push(2, data)
        yield b.wait(len(data) * 12 * bc + 6 * bc)
        got = pd.uart_decode(b.la.edges("uo2"), bc, par=mode, t0=t0)
        assert [g[1] for g in got] == data, (mode, got)
        assert all(g[2] and g[3] for g in got), f"{mode} parity/stop wrong: {got}"
        # receive: three good frames, then one with a corrupted parity bit
        sent = [0x3C, 0x00, 0xFF]
        h = b.spawn(pd.uart_send(lambda v: b.pins.set_ui(0, v), bc, sent, par=mode))
        yield b.until(b.done(h), 40 * bc * len(sent))
        yield b.wait(2 * bc)
        st = yield b.host.status(3)
        assert st["rx"] == 3 and st["event"] == 0, st
        assert bytes((yield b.host.pop(3, 3))) == bytes(sent)
        h = b.spawn(pd.uart_send(lambda v: b.pins.set_ui(0, v), bc, [(0x81, "bad")], par=mode))
        yield b.until(b.done(h), 40 * bc)
        yield b.wait(2 * bc)
        st = yield b.host.status(3)
        assert st["rx"] == 1 and st["event"] == 1, st
        yield b.host.pop(3, 1)
        yield b.host.clear_event(3)


# ------------------------------------------------------------------ DMX512
@protocol
def dmx512(b):
    """A DMX512 universe sent from the tape forever with no host (lane 0), and
    captured back into the tape by a receiver on chip (lane 1, reading uo0).
    The slot count is an LFSR residue: no counter."""
    N = 300                                       # slots: the frame crosses a tape page
    tx, txs = src("dmx_tx.setl", 0)
    rx, rxs = src("dmx_rx.setl", 16, **{".pin rx ui0": ".pin rx uo0"})
    yield b.host.load_image({**tx, **rx})
    rng = random.Random(512)
    frame = bytes([0x00] + [rng.randrange(256) for _ in range(N)])
    yield b.host.write_tape(0x000, frame)
    yield b.host.write_tape(0x400, bytes(len(frame) + 8))
    bit = 8                                       # ticks per bit (2-lane barrel: 16 clocks)
    brk = 25 * bit
    yield b.host.config_lane(0, start=txs["dmx_tx"], ta=bit - 1, tb=brk - 1, outmap=["uo0"],
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN)
    yield b.host.config_crc(0, poly=0xB400, init=0xACE1, residue=dmx_residue(N))
    yield b.host.config_tape(0, pbase=0)
    yield b.host.config_lane(1, start=rxs["dmx_rx"], ta=bit - 1, tb=round(1.5 * bit) - 2)
    yield b.host.config_tape(1, pbase=4)
    t0 = b.cycle
    yield b.host.run(0b11)
    bc = 2 * bit
    per_frame = (brk + 2 * bit + (N + 1) * (11 * bit + 1) + 2 * bit) * 2
    yield b.wait(int(1.15 * per_frame) + brk * 2)
    frames = pd.dmx_decode(b.la.edges("uo0"), bc, t0=t0)
    assert frames, "no DMX frame"
    sc, slots, brk_c, mab_c = frames[0]
    assert sc == 0 and bytes(slots) == frame[1:], f"slots differ ({len(slots)} decoded)"
    assert brk_c >= 22 * bc and mab_c >= 2 * bc, (brk_c, mab_c)
    # the second frame has started (continuous refresh, no host)
    assert len(frames) >= 2
    got = bytes((yield b.host.read_tape(0x400, len(frame))))
    assert got == frame, "the on-chip receiver's capture differs"
    ev = yield b.host.status(1)
    assert ev["event"] == 1          # each break raised the receiver's event


# ------------------------------------------------------------------ LIN
@protocol
def lin_bus(b):
    """A LIN commander (lane 0) and a responder node (lane 1) on one open-drain
    bus.  The responder publishes from a tape table, ignores other PIDs, and
    re-learns the bit rate from every sync field: a testbench commander 9 %
    slower than nominal still gets its answer."""
    ms, mss = src("lin_master.setl", 0, **{".pin rx ui0": ".pin rx uio0"})
    sl, sls = src("lin_slave.setl", 32, **{".pin rx ui0": ".pin rx uio0"})
    yield b.host.load_image({**ms, **sl})
    bit = 52                                      # 1-us ticks at 19.2 kbit/s
    bc = 2 * bit
    pub = pd.lin_pid(0x12)
    other = pd.lin_pid(0x05)
    resp = [0x11, 0x22, 0x33]
    resp_b = resp + [pd.lin_checksum(resp, pub)]
    lut = bytearray(256)
    lut[pub] = 0x40
    yield b.host.write_tape(0x000, bytes(lut))                       # LBASE page 0
    yield b.host.write_tape(0x140, bytes([len(resp_b)] + resp_b))   # PBASE page 1, offset 0x40
    yield b.host.config_lane(0, start=mss["lin_master"], ta=bit - 1, tb=14 * bit - 1,
                             outmap=[("uio0", "od")])
    yield b.host.config_lane(1, start=sls["lin_slave"], ta=bit - 1, tb=round(1.5 * bit) - 2,
                             outmap=[("uio0", "od")], match=0x00, mask=0xFF)
    yield b.host.config_tape(1, pbase=1, lbase=0)
    t0 = b.cycle
    yield b.host.run(0b11)
    # 1: header only, published by the responder
    yield b.host.push(0, [0, pub])
    # 2: a frame the commander fills itself (the responder only listens)
    d2 = [0xA0, 0x0B]
    yield b.host.push(0, [3, other] + d2 + [pd.lin_checksum(d2, other)])
    yield b.until(lambda: b.cycle - t0 > 190 * bc, 200 * bc)
    # 3: a testbench commander 9 % slow, on the same bus
    slow = int(bc * 1.09)
    P = b.pins

    def bfm_header():
        P.drive(0, 0, "tbm")
        yield 14 * slow
        P.drive(0, 1, "tbm")
        yield slow
        yield from pd.uart_send(lambda v: P.drive(0, v, "tbm"), slow, [0x55, pub])
    h = b.spawn(bfm_header())
    yield b.until(b.done(h), 60 * slow)
    yield b.wait(6 * 10 * slow)
    frames = pd.lin_decode(b.la.edges("uio0"), t0=t0)
    want = [(pub, resp_b), (other, d2 + [pd.lin_checksum(d2, other)]), (pub, resp_b)]
    assert [(f[1], f[2]) for f in frames] == want, frames
    assert abs(frames[2][0] - slow) <= 2, frames[2][0]
    st = yield b.host.status(1)
    assert st["rx"] == 3, st
    assert bytes((yield b.host.pop(1, 3))) == bytes([pub, other, pub])
    ta = yield b.host.read_regs(0x10 + isa.R_TA_LO, 2)
    learned = int.from_bytes(bytes(ta), "little")
    assert abs((learned + 1) * 2 - slow) <= 4, f"learned TA={learned} for {slow} clocks/bit"


# ------------------------------------------------------------------ 1-Wire
ROM_A = bytes([0x28, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66])
ROM_A += bytes([pd.crc8_maxim(ROM_A)])
ROM_B = bytes([0x28, 0x11, 0x22, 0x33, 0x44, 0x55, 0x67])
ROM_B += bytes([pd.crc8_maxim(ROM_B)])
SCRATCH = bytes([0x50, 0x05, 0x4B, 0x46, 0x7F, 0xFF, 0x0C, 0x10])
SCRATCH += bytes([pd.crc8_maxim(SCRATCH)])


@protocol
def onewire_controller(b):
    """1-Wire controller (lane 0) against a testbench device: reset/presence,
    READ ROM and READ SCRATCHPAD, with the Maxim CRC-8 checked on chip."""
    img, s = src("onewire_ctrl.setl", 0)
    yield b.host.load_image(img)
    U = 2                                          # clocks per "us" (tick)
    yield b.host.config_lane(0, start=s["onewire_ctrl"], outmap=[("uio0", "od")],
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN, match=0x02, mask=0x02)
    yield b.host.config_crc(0, poly=0x8C, init=0)
    b.spawn(pd.ow_device(b, 0, U, ROM_A, SCRATCH, who="dev"))
    yield b.host.run(1)
    yield b.host.push(0, [0x01, 0x00, 0x33, 0x02])    # reset, READ ROM, restart the CRC
    yield b.wait(1100 * U + 80 * 8 * U)
    yield b.host.push(0, [0x00, 0xFF] * 2)
    yield b.wait(2 * 80 * 8 * U)
    yield b.host.push(0, [0x00, 0xFF] * 2)
    yield b.wait(2 * 80 * 8 * U)
    yield b.host.push(0, [0x00, 0xFF] * 2)
    yield b.wait(2 * 80 * 8 * U)
    yield b.host.push(0, [0x00, 0xFF] * 2)
    yield b.wait(2 * 80 * 8 * U)
    st = yield b.host.status(0)
    got = bytes((yield b.host.pop(0, st["rx"])))
    assert got == bytes([0x00, 0x33]) + ROM_A, got.hex()
    crc = yield b.host.read_crc(0)
    assert crc & 0xFF == 0, f"CRC-8 over the ROM: {crc:#x}"


@protocol
def onewire_device(b):
    """The chip is a 1-Wire device served from the tape (lane 1, no host).  A
    testbench master finds it and a second testbench device with the ROM search,
    reads its ROM, addresses it with MATCH ROM and reads its scratchpad."""
    img, s = src("onewire_target.setl", 0)
    yield b.host.load_image(img)
    U = 2
    yield b.host.write_tape(0x100, ROM_A + SCRATCH)
    lut = bytearray(256)
    for c, v in ((0x33, 0x01), (0xCC, 0x02), (0x55, 0x04), (0xF0, 0x08), (0xBE, 0x10)):
        lut[c] = v
    yield b.host.write_tape(0x000, bytes(lut))
    yield b.host.config_lane(1, start=s["onewire_target"], outmap=[("uio0", "od")],
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN)
    yield b.host.config_crc(1, poly=0x0080, init=0x0001, residue=0x0001)
    yield b.host.config_tape(1, pbase=1, lbase=0)
    yield b.host.run(0b10)
    yield b.wait(20)
    m = pd.OneWireMaster(b, 0, U)
    result = {}

    def session():
        assert (yield from m.reset())
        yield from m.write([0x33])
        result["rom"] = yield from m.read(8)
        assert (yield from m.reset())
        yield from m.write([0x55] + list(ROM_A) + [0xBE])
        result["sp"] = yield from m.read(9)
        assert (yield from m.reset())
        yield from m.write([0x55] + list(ROM_B) + [0xBE])   # not us: we must stay quiet
        result["other"] = yield from m.read(1)
        result["roms"] = yield from m.search()
    h = b.spawn(session(), "master")
    yield b.until(b.done(h), 3_000_000, "the 1-Wire master session")
    assert result["rom"] == ROM_A, result["rom"].hex()
    assert result["sp"] == SCRATCH, result["sp"].hex()
    assert result["other"] == b"\xff"
    assert ROM_A in result["roms"], result["roms"]
    # with a second device on the bus the search finds both
    b.spawn(pd.ow_device(b, 0, U, ROM_B, who="dev2"))
    h = b.spawn((lambda: (yield from m.search()))(), "search2")
    yield b.until(b.done(h), 3_000_000, "the two-device search")
    assert sorted(h.result) == sorted([ROM_A, ROM_B]), h.result


# ------------------------------------------------------------------ NEC infrared
@protocol
def ir_nec(b):
    """NEC infrared: the envelope from lane 0, a carrier from lane 1, ANDed by
    the pin router onto an active-low LED pin; and the NEC receiver (lane 0)
    decoding a testbench demodulator's output."""
    tx, txs = src("nec_tx.setl", 0)
    cr, crs = src("carrier.setl", 16)
    rx, rxs = src("nec_rx.setl", 24)
    yield b.host.load_image({**tx, **cr, **rx})
    unit = 20                                  # ticks per NEC unit
    uc = 2 * unit
    yield b.host.config_lane(0, start=txs["nec_tx"], ta=unit - 1, tb=3 * unit - 1,
                             outmap=["uo0", ("uo1", "pp", True)])
    # slot 1 of lane 0 is unused (idle 1): map the envelope (slot 0) inverted to
    # uo1 as well, through lane 0's second mapping of the same slot value
    yield b.host.config_lane(0, start=txs["nec_tx"], ta=unit - 1, tb=3 * unit - 1,
                             outmap=["uo0"])
    yield b.host.config_lane(1, start=crs["carrier"], ta=2, tb=2, outmap=[("uo1", "pp", True)])
    t0 = b.cycle
    yield b.host.run(0b11)
    frame = [0x04, 0xFB, 0x18, 0xE7]
    yield b.host.push(0, frame)
    yield b.wait((16 + 8 + 32 * 4 + 6) * uc)
    got = pd.nec_decode(b.la.edges("uo0", t0), uc)
    assert got == [frame], got
    # the carrier runs on uo1 (inverted: a 6-tick period)
    lows = pd.Wave(b.la.edges("uo1", t0)).pulses(0)
    assert len(lows) > 100 and all(5 <= n <= 7 for s, n in lows[1:-1]), lows[:5]
    # receive
    yield b.host.run(0)
    yield b.host.config_lane(0, start=rxs["nec_rx"], ta=unit - 1, tb=2 * unit - 1)
    b.pins.set_ui(0, 1)
    yield b.host.run(1)
    sent = [0x00, 0xFF, 0x45, 0xBA]
    h = b.spawn(pd.nec_send(lambda v: b.pins.set_ui(0, v), uc, sent))
    yield b.until(b.done(h), 200 * uc)
    yield b.wait(6 * uc)
    st = yield b.host.status(0)
    assert st["rx"] == 4 and st["event"] == 1, st
    assert list((yield b.host.pop(0, 4))) == sent


# ------------------------------------------------------------------ DCC
@protocol
def dcc_railway(b):
    """DCC command station: 1s while idle, then a packet with its error byte
    (XOR) computed on chip, on two rails in antiphase."""
    img, s = src("dcc_tx.setl", 0)
    yield b.host.load_image(img)
    one, zero = 58, 100                         # half-bit ticks (1-us ticks: real DCC)
    yield b.host.config_lane(0, start=s["dcc_tx"], ta=one - 1, tb=zero - 1, msb=True,
                             outmap=["uo0", "uo1"], ctrl=isa.CTRL_CRC | isa.CTRL_CRC_LEFT)
    yield b.host.config_crc(0, poly=0x0100, init=0)
    t0 = b.cycle
    yield b.host.run(1)
    yield b.wait(16 * 2 * 2 * one)
    pkt = [0x03, 0x3F, 0x9A]                    # address 3, speed/direction
    yield b.host.push(0, pkt)
    yield b.wait((5 * 9) * 2 * 2 * zero + 8 * 2 * 2 * one)
    p0 = b.la.edges("uo0", t0)
    pk = pd.dcc_decode(p0, 2 * one, 2 * zero)
    assert len(pk) == 1 and pk[0][1] == pkt and pk[0][2] and pk[0][0] >= 14, pk
    w0, w1 = pd.Wave(p0), pd.Wave(b.la.edges("uo1", t0))
    for t in range(t0 + 400, b.cycle, 37):
        assert w0.at(t) != w1.at(t), f"rails not in antiphase at {t}"


# ------------------------------------------------------------------ Wiegand
@protocol
def wiegand(b):
    """Wiegand 26-bit: transmitter on lane 0 (uo0 = D0, uo1 = D1) and receiver
    on lane 1 reading those pins on chip."""
    tx, txs = src("wiegand_tx.setl", 0)
    rx, rxs = src("wiegand_rx.setl", 16, **{".pin d0 ui0": ".pin d0 uo0", ".pin d1 ui1": ".pin d1 uo1"})
    yield b.host.load_image({**tx, **rx})
    pulse, gap = 10, 60
    yield b.host.config_lane(0, start=txs["wiegand_tx"], ta=pulse - 1, tb=gap - 1, msb=True,
                             outmap=["uo0", "uo1"], ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN)
    yield b.host.config_crc(0, poly=0x0080, init=0x0001, residue=0x0001)
    yield b.host.config_lane(1, start=rxs["wiegand_rx"], tb=3 * gap, msb=True)
    t0 = b.cycle
    yield b.host.run(0b11)
    bits = pd.wiegand26(123, 45678)
    padded = bits + [0] * 6
    data = [sum(padded[8 * k + i] << (7 - i) for i in range(8)) for k in range(4)]
    yield b.host.push(0, [26] + data[:3])
    yield b.wait(10 * (pulse + gap) * 2)
    yield b.host.push(0, data[3:])
    yield b.wait(30 * (pulse + gap) * 2 + 4 * gap * 2)
    got = pd.wiegand_decode(b.la.edges("uo0", t0), b.la.edges("uo1", t0))
    assert [g[1] for g in got] == bits, got
    st = yield b.host.status(1)
    rxb = list((yield b.host.pop(1, st["rx"])))
    # 3 full bytes, the partial byte (2 bits, right-aligned) and 8 - 2 = 6
    assert rxb[:3] == data[:3] and (rxb[3] & 3) == (bits[24] << 1 | bits[25]) and rxb[4] == 6, rxb
    assert st["event"] == 1


# ------------------------------------------------------------------ ARINC 429
@protocol
def arinc429(b):
    """ARINC 429: words with the odd parity added on chip (lane 0), received on
    chip (lane 1) with the parity checked; a testbench word with bad parity
    raises the receiver's event."""
    tx, txs = src("arinc429_tx.setl", 0)
    rx, rxs = src("arinc429_rx.setl", 32, **{".pin hi ui0": ".pin hi uo0", ".pin lo ui1": ".pin lo uo1"})
    yield b.host.load_image({**tx, **rx})
    half = 6
    yield b.host.config_lane(0, start=txs["arinc429_tx"], ta=half - 1, tb=8 * half - 1,
                             outmap=["uo0", "uo1"], ctrl=isa.CTRL_CRC)
    yield b.host.config_crc(0, poly=1, init=1)
    yield b.host.config_lane(1, start=rxs["arinc429_rx"], tb=5 * half, match=8, mask=0xFF,
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN)
    yield b.host.config_crc(1, poly=1, init=0, residue=1)
    t0 = b.cycle
    yield b.host.run(0b11)
    words = [0x1234_5678 & 0x7FFFFFFF, 0x0000_00C1, 0x7FFF_FFFF]
    out = []
    for wd in words:
        yield b.host.push(0, list(wd.to_bytes(4, "little")))
        yield b.wait(32 * 2 * half * 2 + 12 * half * 2)
        st = yield b.host.status(1)
        out.append(bytes((yield b.host.pop(1, st["rx"]))))
        assert st["event"] == 0, (hex(wd), st)
    want = [pd.arinc_word(wd) for wd in words]
    assert [int.from_bytes(o, "little") for o in out] == want, [o.hex() for o in out]
    dec = pd.arinc_decode(b.la.edges("uo0", t0), b.la.edges("uo1", t0), 6 * half * 2)
    assert dec == want, dec
    # a word with bad parity from the testbench
    rx2, rxs2 = src("arinc429_rx.setl", 64)
    yield b.host.run(0)
    yield b.host.load_image(rx2)
    yield b.host.config_lane(1, start=rxs2["arinc429_rx"], tb=5 * half, match=8, mask=0xFF,
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN)
    yield b.host.run(0b10)
    bad = pd.arinc_word(0x0ABCDEF) ^ (1 << 31)
    h = b.spawn(pd.arinc_send(lambda v: b.pins.set_ui(0, v), lambda v: b.pins.set_ui(1, v),
                              2 * half, [bad]))
    yield b.until(b.done(h), 200 * half)
    yield b.wait(12 * half * 2)
    st = yield b.host.status(1)
    assert st["rx"] == 4 and st["event"] == 1, st


# ------------------------------------------------------------------ MIL-STD-1553
@protocol
def mil1553(b):
    """MIL-STD-1553: a command word and two data words, contiguous, with odd
    parity made on chip (lane 0), received on chip (lane 1) through P/N; then a
    testbench word with bad parity."""
    tx, txs = src("mil1553_tx.setl", 0)
    rx, rxs = src("mil1553_rx.setl", 32, **{".pin p ui0": ".pin p uo0", ".pin n ui1": ".pin n uo1",
                                            "flag0": "flag1"})
    yield b.host.load_image({**tx, **rx})
    half = 12
    yield b.host.config_lane(0, start=txs["mil1553_tx"], ta=half - 1, tb=3 * half - 1, msb=True,
                             outmap=["uo0", "uo1"], outinit=0, ctrl=isa.CTRL_CRC | isa.CTRL_CRC_LEFT)
    yield b.host.config_crc(0, poly=0x8000, init=0x8000)
    rxctrl = isa.CTRL_CRC | isa.CTRL_CRC_IN | isa.CTRL_CRC_LEFT
    yield b.host.config_lane(1, start=rxs["mil1553_rx"], ta=round(1.5 * half) - 1,
                             tb=round(2.25 * half) - 1, msb=True, ctrl=rxctrl)
    yield b.host.config_crc(1, poly=0x8000, init=0x8000, residue=0)
    t0 = b.cycle
    words = [("cmd", 0x0C22), ("data", 0xBEEF), ("data", 0x0001)]
    # the host's SPI is slower than the bus: queue the words, then start
    yield b.host.push(0, [0x80, 0x0C, 0x22, 0x00, 0xBE, 0xEF, 0x00, 0x00])
    yield b.host.run(0b10)
    yield b.host.run(0b11)
    yield b.wait(7 * half * 2)
    yield b.host.push(0, [0x01])
    yield b.wait(3 * 20 * 2 * half * 2 + 10 * half * 2)
    dec = pd.m1553_decode(b.la.edges("uo0", t0), 2 * half)
    assert [(k, v) for k, v, ok in dec] == words and all(ok for *_, ok in dec), dec
    # contiguous: the second word's sync starts right after the first parity bit
    st = yield b.host.status(1)
    got = list((yield b.host.pop(1, st["rx"])))
    want = []
    for k, v in words:
        want += [v >> 8, v & 0xFF, 0x80 if k == "cmd" else 0x00]
    assert got == want, [hex(x) for x in got]
    # the receiver on testbench pins, a word with bad parity
    rx2, rxs2 = src("mil1553_rx.setl", 64, **{"flag0": "flag1"})
    yield b.host.run(0)
    yield b.host.load_image(rx2)
    yield b.host.config_lane(1, start=rxs2["mil1553_rx"], ta=round(1.5 * half) - 1,
                             tb=round(2.25 * half) - 1, msb=True, ctrl=rxctrl)
    yield b.host.run(0b10)
    h = b.spawn(pd.m1553_send(lambda v: b.pins.set_ui(0, v), lambda v: b.pins.set_ui(1, v),
                              2 * half, [("data", 0x5A5A, True), ("cmd", 0x8001, False)]))
    yield b.until(b.done(h), 100 * half * 2)
    yield b.wait(4 * half * 2)
    st = yield b.host.status(1)
    got = list((yield b.host.pop(1, st["rx"])))
    assert got == [0x5A, 0x5A, 0x01, 0x80, 0x01, 0x80], [hex(x) for x in got]
