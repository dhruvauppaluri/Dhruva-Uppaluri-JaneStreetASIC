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
        b.judge(f"uart_{mode}", {"TX": "uo2"}, f"uart:tx=TX:baudrate={1_000_000_000 // bc}:parity={mode}",
                "uart=tx-data", [f"{v:02X}" for v in data], t0=t0)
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
    b.judge("dmx512", {"DMX": "uo0"}, "dmx512:dmx=DMX", "dmx512=data",
            ["0 / 0x0"] + [f"{v} / {v:#x}" for v in frame[1:N + 1]], ns_per_cycle=250, t0=t0, pattern=r"^dmx512-1: (.*)$")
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
    d2_c = pd.lin_checksum(d2, other)
    want = [(pub, resp_b), (other, d2 + [d2_c]), (pub, resp_b)]
    b.judge("lin", {"LIN": "uio0"}, f"uart:rx=LIN:baudrate={1_000_000_000 // bc},lin", "lin=data",
            ["ID: 12", "Data: 0x11", "Data: 0x22", "Data: 0x33", f"Checksum: 0x{resp_b[-1]:02X}", "ID: 05", "Data: 0xA0", "Data: 0x0B", f"Checksum: 0x{d2_c:02X}"], t0=t0, pattern=r"^lin-1: (.*)$")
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
    b.judge("onewire", {"OWR": "uio0"}, "onewire_link:owr=OWR,onewire_network", "onewire_network",
            ["Reset/presence: true", "ROM command: 0x33", f"ROM: 0x{int.from_bytes(ROM_A, 'little'):016x}"], ns_per_cycle=500, pattern=r"^onewire_network-1: (.*)$")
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
    t_ow = b.cycle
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
    rom = f"ROM: 0x{int.from_bytes(ROM_A, 'little'):016x}"
    b.judge("onewire_device", {"OWR": "uio0"}, "onewire_link:owr=OWR,onewire_network",
            "onewire_network", ["Reset/presence: true", "ROM command: 0x33", rom,
                                "Reset/presence: true", "ROM command: 0x55", rom,
                                "Reset/presence: true", "ROM command: 0x55",
                                "Reset/presence: true", "ROM command: 0xf0", rom],
            ns_per_cycle=500, t0=t_ow, pattern=r"^onewire_network-1: (.*)$")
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
    unit = 80                                  # ticks per NEC unit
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
    b.judge("ir_nec", {"IR": "uo0"}, "ir_nec:ir=IR:polarity=active-high", "ir_nec=addr:cmd",
            ["Address: 0x04", "Command: 0x18"], unit="us", ns_per_cycle=562500 / uc, t0=t0, pattern=r"^ir_nec-1: (.*)$")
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
    b.judge("wiegand", {"D0": "uo0", "D1": "uo1"}, "wiegand:d0=D0:d1=D1", "wiegand",
            ["26 bits " + "".join(map(str, bits))], ns_per_cycle=2500, t0=t0, pattern=r"^wiegand-1: (.*)$")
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


# ------------------------------------------------------------------ HDMI-CEC
@protocol
def hdmi_cec(b):
    """HDMI-CEC: an initiator (lane 0) and a follower at logical address 4
    (lane 1) on one open-drain line.  A frame to 4 is ACKed block by block and
    delivered; a frame to absent address 5 gets no ACK (initiator event, frame
    dropped) and the follower recovers."""
    tx, txs = src("cec_tx.setl", 0)
    rx, rxs = src("cec_rx.setl", 32, **{"flag0": "flag1"})
    yield b.host.load_image({**tx, **rx})
    tick = 2                                        # clocks per "10 us" tick
    yield b.host.config_lane(0, start=txs["cec_tx"], msb=True, outmap=[("uio0", "od")],
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN)
    yield b.host.config_crc(0, poly=0x0080, init=1, residue=1)
    yield b.host.config_lane(1, start=rxs["cec_rx"], msb=True, outmap=[("uio0", "od")],
                             match=0x04, mask=0x0F)
    t0 = b.cycle
    yield b.host.run(0b11)
    frame = 450 + 3 * 240 * 10 // 10 * 10
    yield b.host.push(0, [3, 0x04, 0x44, 0x41])     # TV -> playback 1: user control pressed
    yield b.wait((450 + 30 * 240 + 400) * tick)
    st0 = yield b.host.status(0)
    st1 = yield b.host.status(1)
    assert st0["event"] == 0 and st1["event"] == 1 and st1["rx"] == 3, (st0, st1)
    assert list((yield b.host.pop(1, 3))) == [0x04, 0x44, 0x41]
    yield b.host.clear_event(1)
    yield b.host.push(0, [2, 0x05, 0x8F])            # to address 5: nobody there
    yield b.wait((450 + 20 * 240 + 600) * tick)
    st0 = yield b.host.status(0)
    assert st0["event"] == 1 and st0["tx"] == 0, st0   # NACK: the data block was dropped
    yield b.host.clear_event(0)
    yield b.host.pop(1, (yield b.host.status(1))["rx"])
    yield b.host.push(0, [2, 0x04, 0x8F])            # and 4 still answers
    yield b.wait((450 + 20 * 240 + 400) * tick)
    st1 = yield b.host.status(1)
    assert st1["rx"] == 2 and st1["event"] == 1, st1
    fr = pd.cec_decode(b.la.edges("uio0", t0), tick)
    b.judge("cec", {"CEC": "uio0"}, "cec:cec=CEC", "cec=bytes:ack:nack",
            ["0x04", "ACK", "0x44", "ACK", "0x41", "ACK", "0x05", "NACK", "0x04", "ACK", "0x8f", "ACK"], ns_per_cycle=5000, t0=t0, pattern=r"^cec-1: (.*)$")
    assert fr == [[(0x04, 0, True), (0x44, 0, True), (0x41, 1, True)],
                  [(0x05, 0, False)],
                  [(0x04, 0, True), (0x8F, 1, True)]], fr


# ------------------------------------------------------------------ MDIO
@protocol
def mdio(b):
    """MDIO clause 22: a controller (lane 0) and a PHY whose registers live in
    the tape (lane 1): read the PHY ID, write and read back the control
    register; a frame to another PHY address reads the pull-up (0xFFFF)."""
    ct, cts = src("mdio_ctrl.setl", 0)
    ph, phs = src("mdio_phy.setl", 32, **{".pin mdc ui0": ".pin mdc uo0"})
    yield b.host.load_image({**ct, **ph})
    PHY = 5
    regs = bytearray(64)
    regs[4:8] = bytes([0x00, 0x22, 0x16, 0x22])        # registers 2, 3: the PHY ID
    yield b.host.write_tape(0x100 + ((PHY & 3) << 6), bytes(regs))
    yield b.host.config_lane(0, start=cts["mdio_ctrl"], ta=5, msb=True,
                             outmap=[("uio0", "od"), "uo0"], match=0x20, mask=0x30)
    yield b.host.config_lane(1, start=phs["mdio_phy"], msb=True, outmap=[("uio0", "od")],
                             match=PHY << 1, mask=0x3E)
    yield b.host.config_tape(1, pbase=1)
    t0 = b.cycle
    yield b.host.run(0b11)
    T = (32 + 32 + 4) * 2 * 6 * 2

    def rd(phy, reg):
        return [0x60 | (phy >> 1), ((phy & 1) << 7) | (reg << 2)]

    def wr(phy, reg, v):
        return [0x50 | (phy >> 1), ((phy & 1) << 7) | (reg << 2) | 2, v >> 8, v & 0xFF]
    got = []
    for frame in (rd(PHY, 2), rd(PHY, 3), wr(PHY, 0, 0x1140), rd(PHY, 0), rd(7, 2)):
        yield b.host.push(0, frame)
        yield b.wait(T)
        if frame[0] & 0x20:
            got.append(int.from_bytes(bytes((yield b.host.pop(0, 2))), "big"))
    assert got == [0x0022, 0x1622, 0x1140, 0xFFFF], [hex(g) for g in got]
    assert bytes((yield b.host.read_tape(0x140, 2))) == b"\x11\x40"
    fr = pd.mdio_decode(b.la.edges("uo0", t0), b.la.edges("uio0", t0))
    b.judge("mdio", {"MDC": "uo0", "MDIO": "uio0"}, "mdio:mdc=MDC:mdio=MDIO", "mdio=decode",
            ["READ:  0022 PHYAD: 05 REGAD: 02", "READ:  1622 PHYAD: 05 REGAD: 03", "WRITE: 1140 PHYAD: 05 REGAD: 00", "READ:  1140 PHYAD: 05 REGAD: 00", "READ:  FFFF PHYAD: 07 REGAD: 02"], t0=t0, pattern=r"^mdio-1: (.*)$")
    assert fr == [("r", PHY, 2, 0x0022), ("r", PHY, 3, 0x1622), ("w", PHY, 0, 0x1140),
                  ("r", PHY, 0, 0x1140), ("r", 7, 2, 0xFFFF)], fr


# ------------------------------------------------------------------ SPI flash
@protocol
def spi_flash(b):
    """The chip is a SPI NOR flash served from the tape (lane 1, no host): JEDEC
    ID, READ, FAST READ streaming across a tape page, READ STATUS, and a read
    cut short by CS."""
    img, s = src("spi_flash.setl", 0, **{"flag0": "flag1"})
    yield b.host.load_image(img)
    rng = random.Random(7)
    image = bytes(rng.randrange(256) for _ in range(512))
    yield b.host.write_tape(0x200, image)                       # PBASE = 2
    lut = bytearray(256)
    lut[0x9F], lut[0x03], lut[0x0B], lut[0x05] = 0x80, 0x40, 0x20, 0x10
    lut[2], lut[1], lut[0] = 0xEF, 0x40, 0x18                    # JEDEC ID
    yield b.host.write_tape(0x100, bytes(lut))                  # LBASE = 1
    yield b.host.config_lane(1, start=s["spi_flash"], msb=True, outmap=["uo0"],
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN)
    yield b.host.config_crc(1, poly=0x0080, init=1, residue=1)
    # PTR starts at 0x000: a JEDEC ID read prefetches from it after the ID, so
    # point it into the image (the SRAM powers up random)
    yield b.host.config_tape(1, pbase=2, lbase=1, ptr=0x200)
    P = b.pins
    P.set_ui(0, 1)
    yield b.host.run(0b10)
    yield b.wait(20)
    half = 10
    miso = lambda: P.line("uo0")

    def x(data, n, **kw):
        r = []
        h = b.spawn(pd.spi_xfer(P, half, 0, 1, 2, miso, list(data) + [0] * n, r, **kw))
        yield b.until(b.done(h), (len(data) + n + 2) * 20 * half)
        return r[len(data):]
    assert (yield from x([0x9F], 3)) == [0xEF, 0x40, 0x18]
    b.judge("spiflash_id", {"CS": "ui0", "CLK": "ui1", "MOSI": "ui2", "MISO": "uo0"},
            "spi:cs=CS:clk=CLK:mosi=MOSI:miso=MISO", "spi=miso-data", ["EF", "40", "18"], pattern=r"^spi-1: (.*)$")
    assert bytes((yield from x([0x03, 0x00, 0x00, 0x10], 8))) == image[0x10:0x18]
    assert bytes((yield from x([0x0B, 0x12, 0x34, 0xF8, 0x00], 16))) == image[0xF8:0x108]
    assert (yield from x([0x05], 2)) == [0x00, 0x00]
    yield from x([0x03, 0x00, 0x00, 0x40], 4, cut=(5, 3))       # CS rises mid-byte
    assert bytes((yield from x([0x03, 0x00, 0x00, 0x41], 2))) == image[0x41:0x43]


# ------------------------------------------------------------------ I2S
@protocol
def i2s(b):
    """I2S, 16-bit stereo: samples streamed from the FIFO (lane 0), then a loop
    of N frames played from the tape with no host (lane 1); the loop length
    is an LFSR residue, so it needs no counter."""
    fi, fis = src("i2s_tx.setl", 0)
    tp, tps = src("i2s_tape.setl", 32)
    yield b.host.load_image({**fi, **tp})
    half = 8
    yield b.host.config_lane(0, start=fis["i2s_tx"], ta=half - 1, msb=True,
                             outmap=["uo0", "uo1", "uo2"], outinit=0)
    frames = [(0x1234, 0xFEDC), (0x8001, 0x7FFE), (0x0000, 0xFFFF)]
    data = []
    for l, r in frames:
        data += [l >> 8, l & 0xFF, r >> 8, r & 0xFF]
    yield b.host.push(0, data[:8])
    t0 = b.cycle
    yield b.host.run(1)
    yield b.wait(4 * 8 * 2 * half * 2 + 100)            # room for 4 more bytes
    yield b.host.push(0, data[8:])
    yield b.wait(4 * 32 * 2 * half * 2 + 200)
    got = pd.i2s_decode(b.la.edges("uo0", t0), b.la.edges("uo1", t0), b.la.edges("uo2", t0))
    assert got[:3] == frames, [(hex(a), hex(c)) for a, c in got]
    # the tape loop
    yield b.host.run(0)
    N = 5
    rng = random.Random(2)
    loop = [(rng.randrange(65536), rng.randrange(65536)) for _ in range(N)]
    tape = bytearray()
    for l, r in loop:
        tape += bytes([l >> 8, l & 0xFF, r >> 8, r & 0xFF])
    yield b.host.write_tape(0x300, bytes(tape))
    from setl.host import i2s_residue
    yield b.host.config_lane(1, start=tps["i2s_tape"], ta=half - 1, msb=True,
                             outmap=["uo3", "uo4", "uo5"], outinit=0,
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN)
    yield b.host.config_crc(1, poly=0xB400, init=0xACE1, residue=i2s_residue(N))
    yield b.host.config_tape(1, pbase=3)
    t1 = b.cycle
    yield b.host.run(0b10)
    half = 2
    yield b.host.config_lane(1, start=tps["i2s_tape"], ta=half - 1, msb=True,
                             outmap=["uo3", "uo4", "uo5"], outinit=0,
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN)
    yield b.wait(int(2.6 * N) * 32 * 2 * half * 2)
    got = pd.i2s_decode(b.la.edges("uo3", t1), b.la.edges("uo4", t1), b.la.edges("uo5", t1))
    b.judge("i2s", {"SCK": "uo3", "WS": "uo4", "SD": "uo5"}, "i2s:sck=SCK:ws=WS:sd=SD", "i2s=left:right",
            [f"channel: 0000{v:04x}" for l, r in (loop[1:] + loop[:1]) for v in (l, r)], t0=t1, pattern=r"^i2s-1: (.*)$")
    # the first frame's WS edge comes from reset, so it may be missed: compare
    # from the first complete frame on
    k = got.index(loop[1])
    seq = got[k:]
    want = (loop[1:] + loop * 3)[:len(seq)]
    assert len(seq) >= N + 3 and seq == want, [(hex(a), hex(c)) for a, c in got]


# ------------------------------------------------------------------ SENT
@protocol
def sent(b):
    """SENT (SAE J2716): a transmitter (lane 0) and the pulse-capture receiver
    (lane 1, reading uo0 on chip); the host decodes nibbles from the counts,
    calibrated by the sync pulse."""
    tx, txs = src("sent_tx.setl", 0)
    rx, rxs = src("pulse_capture.setl", 16, **{".pin in ui0": ".pin in uo0"})
    yield b.host.load_image({**tx, **rx})
    from setl.host import sent_table, sent_decode
    yield b.host.write_tape(0x000, sent_table())
    unit = 8                                             # lane ticks per SENT tick
    yield b.host.config_lane(0, start=txs["sent_tx"], ta=unit - 1, tb=5 * unit - 5,
                             outmap=["uo0"])
    yield b.host.config_tape(0, lbase=0)
    yield b.host.config_lane(1, start=rxs["pulse_capture"], tb=unit // 4 - 1)
    t0 = b.cycle
    data = [0x7, 0x3, 0xA, 0x0, 0xF, 0x5]
    nib = [0x0] + data + [pd.sent_crc4(data)]
    yield b.host.push(0, nib[:8])
    yield b.host.run(0b11)
    yield b.wait((56 + 8 * 27 + 10) * unit * 2)
    frames = pd.sent_wave_decode(b.la.edges("uo0", t0), unit * 2)
    assert frames and frames[0] == nib, frames
    st = yield b.host.status(1)
    counts = list((yield b.host.pop(1, st["rx"])))
    got = sent_decode(counts)
    assert got and got[0] == nib, (counts, got)


# ------------------------------------------------------------------ DHT22
@protocol
def dht22(b):
    """A DHT22 temperature/humidity sensor served from the tape (lane 1, no
    host) and a DHT22 reader (lane 0) on one open-drain line; the line is also
    decoded independently."""
    ct, cts = src("dht_ctrl.setl", 0)
    se, ses = src("dht_sensor.setl", 16)
    yield b.host.load_image({**ct, **se})
    reading = [0x02, 0x8C, 0x01, 0x5F]                   # 65.2 %RH, 35.1 C
    reading.append(sum(reading) & 0xFF)
    yield b.host.write_tape(0x100, bytes(reading))
    yield b.host.config_lane(0, start=cts["dht_ctrl"], ta=1100, tb=40, msb=True,
                             outmap=[("uio0", "od")])
    yield b.host.config_lane(1, start=ses["dht_sensor"], msb=True, outmap=[("uio0", "od")],
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN)
    yield b.host.config_crc(1, poly=0x0080, init=1, residue=1)
    yield b.host.config_tape(1, pbase=1)
    t0 = b.cycle
    yield b.host.run(0b11)
    yield b.host.push(0, [1])
    yield b.wait(2 * (1100 + 200 + 40 * 130 + 1300))
    st = yield b.host.status(0)
    got = list((yield b.host.pop(0, st["rx"])))
    assert got == reading, got
    b.judge("dht22", {"SDA": "uio0"}, "am230x:sda=SDA:device=am230x", "am230x", ["Byte: 0x02", "Byte: 0x8c", "Byte: 0x01", "Byte: 0x5f", f"Byte: {reading[4]:#04x}"],
            ns_per_cycle=500, t0=t0, pattern=r"^am230x-1: (.*)$")
    # independent decode: high times after each 50-us low
    w = pd.Wave(b.la.edges("uio0", t0))
    highs = [n for s, n in w.pulses(1) if 2 * 15 <= n <= 2 * 90]
    bits = [1 if n > 2 * 45 else 0 for n in highs[-40:]]
    val = [sum(bits[8 * k + i] << (7 - i) for i in range(8)) for k in range(5)]
    assert val == reading, val


# ------------------------------------------------------------------ HDLC
@protocol
def hdlc(b):
    """HDLC frames from the tape on the bit engine (lane 0): flags, bit
    stuffing, the CRC-16/X.25 FCS made on chip; NRZ, then NRZI (AX.25)."""
    img, s = src("hdlc_tx.setl", 0)
    yield b.host.load_image(img)
    per = 7
    payload = bytes([0x7E, 0xFF, 0x1F, 0x00, 0xF8]) + b"KD2ABC>APRS"
    yield b.host.write_tape(0x000, bytes([len(payload)]) + payload)
    ctrl = isa.CTRL_CRC | (5 << 4)
    yield b.host.config_lane(0, start=s["hdlc_tx"], outmap=["uo0"], ctrl=ctrl)
    yield b.host.config_crc(0, poly=0x8408, init=0xFFFF)
    for code, nrzi in ((0, False), (1, True)):
        yield b.host.run(0)
        yield b.host.config_be(0, ctrl=isa.BE_EN | (code << 2), ctrl2=isa.BE2_IDLE1 | isa.BE2_CRCINV,
                               per=per)
        t0 = b.cycle
        yield b.host.run(1)
        yield b.host.write_reg(isa.G_HFLAG, 1)
        yield b.wait((len(payload) + 6) * 10 * (per + 1) + 200)
        yield b.host.write_reg(isa.G_HFLAG, 0)
        yield b.wait(40)
        fr = pd.hdlc_decode(b.la.edges("uo0", t0), per + 1, nrzi=nrzi)
        assert fr == [(payload, True)], (nrzi, fr)


# ------------------------------------------------------------------ PS/2 device
@protocol
def ps2_device(b):
    """The chip is a PS/2 keyboard: it clocks scan codes out with odd parity
    (lane 0), waits while the host inhibits the clock after each byte, and
    takes a command from the host (request to send), ACKs it and delivers it."""
    img, s = src("ps2_dev.setl", 0)
    yield b.host.load_image(img)
    half = 10
    yield b.host.config_lane(0, start=s["ps2_dev"], ta=half - 1, tb=half // 2 - 1,
                             outmap=[("uio0", "od"), ("uio1", "od")], ctrl=isa.CTRL_CRC)
    yield b.host.config_crc(0, poly=1, init=1)
    yield b.host.run(1)
    rx = []
    h = b.spawn(pd.ps2_host(b, 0, 1, "host", rx, cmd=0xED, inhibit=4 * half), "ps2host")
    yield b.wait(60 * 2 * half * 2)
    st = yield b.host.status(0)
    assert st["rx"] == 1 and rx and rx[0] == ("ack", 0), (st, rx)
    assert list((yield b.host.pop(0, 1))) == [0xED]
    t_scan = b.cycle
    yield b.host.push(0, [0xFA, 0x1C, 0xF0, 0x1C])      # ACK, 'A' make and break
    yield b.wait(4 * 12 * 2 * half * 2 + 4 * 10 * half + 400)
    assert rx[1:] == [(v, True, True) for v in (0xFA, 0x1C, 0xF0, 0x1C)], rx
    b.judge("ps2", {"CLK": "uio0", "DATA": "uio1"}, "ps2:clk=CLK:data=DATA", "ps2", t0=t_scan, expect= [f"Data: {v:02x}" for v in (0xFA, 0x1C, 0xF0, 0x1C)],
            pattern=r"^ps2-1: (.*)$")


# ------------------------------------------------------------------ servo PWM
@protocol
def servo(b):
    """RC servo pulses: 1 ms + v units every frame; a new position takes
    effect at the next frame."""
    img, s = src("servo_pwm.setl", 0, **{".const U 95": ".const U 3"})
    yield b.host.load_image(img)
    base, frame = 100, 400                         # ticks
    yield b.host.config_lane(0, start=s["servo_pwm"], ta=base - 1, tb=frame - 1, outmap=["uo0"])
    t0 = b.cycle
    yield b.host.run(1)
    yield b.wait(2 * 2 * (base + frame))
    yield b.host.push(0, [50])
    yield b.wait(2 * 3 * (base + frame + 200))
    yield b.host.push(0, [255])
    yield b.wait(2 * 3 * (base + frame + 1100))
    highs = [n // 2 for s0, n in pd.Wave(b.la.edges("uo0", t0)).pulses(1)]
    vals = sorted(set(round((h - base - 2) / 4) for h in highs))   # 2-3 decision ticks
    assert vals == [0, 50, 255], (highs, vals)
    # sigrok's pwm decoder: duty / period between rising edges, as '%f%%'
    e = b.la.edges("uo0", t0)
    rises = [c for c, v in e[1:] if v == 1]
    falls = [c for c, v in e[1:] if v == 0]
    duty = []
    for r0, r1 in zip(rises, rises[1:]):
        f = next(c for c in falls if c > r0)
        duty.append("%f%%" % float((f - r0) / (r1 - r0) * 100))
    b.judge("servo", {"PWM": "uo0"}, "pwm:data=PWM", "pwm=duty-cycle", duty[1:], t0=t0,
            pattern=r"^pwm-1: (.*)$")


# ------------------------------------------------------------------ quadrature
@protocol
def quadrature(b):
    """A quadrature encoder emulated on lane 0 (moves forward and back) and a
    x4 decoder on lane 1 reading those pins on chip: the position read back
    matches, and an independent decoder agrees."""
    en, ens = src("quad_enc.setl", 0)
    de, des = src("quad_dec.setl", 32, **{".pin a ui0": ".pin a uo0", ".pin b ui1": ".pin b uo1"})
    yield b.host.load_image({**en, **de})
    yield b.host.config_lane(0, start=ens["q00"], ta=9, msb=True, outmap=["uo0", "uo1"],
                             outinit=0, match=0, mask=0x7F)
    yield b.host.config_lane(1, start=des["s00"], outinit=0)
    t0 = b.cycle
    yield b.host.run(0b11)
    pos = 0
    for mv in (37, 0x80 | 12, 5, 0x80 | 40):
        yield b.host.push(0, [mv])
        yield b.wait((mv & 0x7F) * 20 + 100)
        pos += -(mv & 0x7F) if mv & 0x80 else mv
    yield b.host.write_reg(isa.G_HFLAG, 0b10)
    yield b.wait(20)
    yield b.host.write_reg(isa.G_HFLAG, 0)
    got = (yield b.host.pop(1, 1))[0]
    assert got == pos & 0xFF, (got, pos)
    A, B = pd.Wave(b.la.edges("uo0", t0)), pd.Wave(b.la.edges("uo1", t0))
    ts = sorted(set(A.t[1:] + B.t[1:]))
    st, n = (0, 0), 0
    order = [(0, 0), (1, 0), (1, 1), (0, 1)]
    for t in ts:
        nx = (A.at(t), B.at(t))
        d = (order.index(nx) - order.index(st)) % 4
        assert d in (1, 3), f"skipped a quadrature state at {t}"
        n += 1 if d == 1 else -1
        st = nx
    assert n == pos, (n, pos)
    # sigrok's graycode decoder annotates each transition with the count before it
    st, c, counts = (0, 0), 0, []
    for t in ts:
        nx = (A.at(t), B.at(t))
        counts.append(f"{c}")
        c += 1 if (order.index(nx) - order.index(st)) % 4 == 1 else -1
        st = nx
    b.judge("quadrature", {"A": "uo0", "B": "uo1"}, "graycode:d0=A:d1=B", "graycode=count",
            counts, ns_per_cycle=1000 / 48, t0=t0, pattern=r"^graycode-1: (.*)$")


# ------------------------------------------------------------------ HX711
@protocol
def hx711(b):
    """HX711 24-bit ADC reader against a testbench HX711 (two conversions)."""
    img, s = src("hx711.setl", 0)
    yield b.host.load_image(img)
    yield b.host.config_lane(0, start=s["hx711"], ta=4, msb=True, outmap=["uo0"], outinit=0)
    b.pins.set_ui(0, 1)                                   # DOUT high: no conversion yet
    yield b.host.run(1)
    vals = [0x80_1234, 0x0F_FEDC]
    h = b.spawn(pd.hx711_dev(b, "uo0", 0, vals, U=1))
    yield b.until(b.done(h), 20000)
    yield b.wait(100)
    st = yield b.host.status(0)
    got = bytes((yield b.host.pop(0, st["rx"])))
    assert got == b"".join(v.to_bytes(3, "big") for v in vals), got.hex()


# ------------------------------------------------------------------ SSI
@protocol
def ssi(b):
    """SSI: an absolute encoder served from the tape (lane 1) read by the SSI
    controller (lane 0), 25 bits, twice (the encoder re-arms after its
    monoflop time)."""
    ct, cts = src("ssi_ctrl.setl", 0, **{".pin data ui0": ".pin data uo1"})
    en, ens = src("ssi_enc.setl", 16, **{".pin clk ui0": ".pin clk uo0"})
    yield b.host.load_image({**ct, **en})
    pos = 0x1ABCDEF                                       # 25 bits
    word = (pos << 7).to_bytes(4, "big")                  # MSB first, left-aligned
    # the encoder prefetches the byte after the last one: the SRAM powers up
    # random, so write it too
    yield b.host.write_tape(0x100, word + bytes(4))
    yield b.host.config_lane(0, start=cts["ssi_ctrl"], ta=5, tb=60, msb=True, outmap=["uo0"])
    yield b.host.config_lane(1, start=ens["ssi_enc"], tb=30, msb=True, outmap=["uo1"],
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN)
    yield b.host.config_crc(1, poly=0x0080, init=1, residue=1)
    yield b.host.config_tape(1, pbase=1)
    yield b.host.run(0b11)
    for _ in range(2):
        yield b.host.push(0, [8, 8, 8, 1])
        yield b.wait(30)
        yield b.host.push(0, [0])
        yield b.wait(26 * 12 * 2 + 200)
        st = yield b.host.status(0)
        got = list((yield b.host.pop(0, st["rx"])))
        val = (got[0] << 17) | (got[1] << 9) | (got[2] << 1) | (got[3] & 1)
        assert val == pos, (hex(val), [hex(x) for x in got])


# ------------------------------------------------------------------ DALI
@protocol
def dali(b):
    """DALI: a forward frame and a backward frame from lane 0, received by
    lane 1 on chip, and decoded independently from the bus."""
    tx, txs = src("dali_tx.setl", 0)
    rx, rxs = src("dali_rx.setl", 16, **{".pin bus ui0": ".pin bus uo0"})
    yield b.host.load_image({**tx, **rx})
    half = 48
    yield b.host.config_lane(0, start=txs["dali_tx"], ta=half - 1, tb=4 * half - 1, msb=True,
                             outmap=["uo0"])
    yield b.host.config_lane(1, start=rxs["dali_rx"], ta=half - 1, tb=half // 2 - 1, msb=True)
    t0 = b.cycle
    yield b.host.run(0b11)
    for frame in ([0xFF, 0x05], [0x3C]):                  # broadcast RECALL MAX LEVEL; an answer
        yield b.host.push(0, frame)
        yield b.wait((2 + 8 * len(frame) + 6) * 2 * half * 2)
        st = yield b.host.status(1)
        assert st["event"] == 1, st
        got = list((yield b.host.pop(1, st["rx"])))
        assert got == frame, (got, frame)
        yield b.host.clear_event(1)
    # independent: bit values are the second-half levels after the start bit
    b.judge("dali", {"DALI": "uo0"}, "dali:dali=DALI", "dali",
            ["Raw data: FF", "Raw data: 05", "Command: 5 (Recall Maximum Level)", "Reply: 3C"], unit="us", ns_per_cycle=416667 / (2 * half), t0=t0, pattern=r"^dali-1: (.*)$")
    w = pd.Wave(b.la.edges("uo0", t0))
    lows = w.pulses(0)
    assert lows and lows[0][1] in (2 * half, 4 * half), lows[:3]


# ------------------------------------------------------------------ 10BASE-T link pulses
@protocol
def ethernet_link(b):
    """10BASE-T with link integrity: normal link pulses while idle (a lane with
    the bit engine off), then a frame from the tape (engine on), then pulses
    again."""
    img, s = src("eth_link.setl", 0)
    yield b.host.load_image(img)
    frame = bytes([0xFF] * 6 + [0x02, 0, 0x5E, 0x10, 0, 1, 0x08, 0x06]) + bytes(range(46))
    yield b.host.write_tape(0, bytes([len(frame)]) + frame)
    TB = 200
    yield b.host.config_lane(0, start=s["eth_link"], tb=TB, outmap=["uo0", "uo1"], outinit=0,
                             ctrl=isa.CTRL_CRC)
    yield b.host.config_crc32(0, poly=0xEDB88320, init=0xFFFFFFFF)
    yield b.host.config_be(0, isa.BE_EN | (2 << 2) | isa.BE_DIFF, ctrl2=isa.BE2_CRCINV, per=3)
    t0 = b.cycle
    yield b.host.run(1)
    period = 2 * (6 * (TB + 2) + 4)
    yield b.wait(3 * period)
    t1 = b.cycle
    yield b.host.write_reg(isa.G_HFLAG, 1)
    yield b.wait(period + (8 + len(frame) + 4) * 8 * 4 + 400)
    yield b.host.write_reg(isa.G_HFLAG, 0)
    yield b.wait(3 * period)
    P, N = pd.Wave(b.la.edges("uo0", t0)), pd.Wave(b.la.edges("uo1", t0))
    pulses = [(s0, n) for s0, n in P.pulses(1) if s0 < t1 and n <= 8]
    assert len(pulses) >= 2 and all(n == 6 for s0, n in pulses), pulses
    gaps = [b2[0] - a[0] for a, b2 in zip(pulses, pulses[1:])]
    assert all(abs(g - period) <= 4 for g in gaps), gaps
    for s0, n in pulses:
        assert N.at(s0 + 2) == 0, "TD- must stay low during a link pulse"
    start = min(s0 for s0, n in P.pulses(1) if s0 > t1 and n == 4)   # the preamble
    bits = pd.manchester_decode(b.la.edges("uo0", start - 3), 4)
    import zlib
    wire = bytes(sum(bits[8 * k + i] << i for i in range(8)) for k in range(len(bits) // 8))
    fcs = zlib.crc32(frame).to_bytes(4, "little")
    assert wire[:8 + len(frame) + 4] == bytes([0x55] * 7 + [0xD5]) + frame + fcs, wire.hex()
    late = [s0 for s0, n in P.pulses(1) if s0 > b.cycle - 3 * period and n <= 8]
    assert len(late) >= 2, "no link pulses after the frame"


# ------------------------------------------------------------------ USB device
@protocol
def usb_device(b):
    """The chip enumerates as a USB full-speed device with no CPU and no host
    in the loop: lane 0 turns its bit engine around between RX and TX and
    answers tokens, lane 1 parses each SETUP from the tape and prepares the
    answer.  An independent USB host does what Linux does: GET_DESCRIPTOR
    (device, 64) at address 0, SET_ADDRESS, the device and configuration
    descriptors (9 bytes, then all), the strings, a device-qualifier request
    that must STALL, SET_CONFIGURATION; then address 0 must be dead."""
    from setl.host import usb_device_tape
    dv, dvs = src("usb_dev.setl", 0)
    ct, cts = src("usb_ctl.setl", 100)
    yield b.host.load_image({**dv, **ct})
    pageA, mn, descs = usb_device_tape()
    yield b.host.write_tape(0x200, pageA)
    yield b.host.write_tape(0x300, mn)
    usb = isa.CTRL_CRC | (6 << 4)
    yield b.host.config_lane(0, start=dvs["usb_dev"], ta=3, ctrl=usb, match=0x01, mask=0xFF,
                             outmap=[("uio0", "oe3"), ("uio1", "oe3")], outinit=0b0001)
    yield b.host.config_crc(0, poly=0xA001, init=0xFFFF, residue=0xB001)
    yield b.host.config_be(0, isa.BE_EN | isa.BE_RX | isa.BE_NRZI | isa.BE_STUFF | isa.BE_DIFF |
                           isa.BE_SE0 | isa.BE_HUNT, ctrl2=isa.BE2_IDLE1 | isa.BE2_CRCINV,
                           per=3, isel=isa.PINS["uio0"], sync=0x80, smask=0xC0, crcskip=1)
    yield b.host.config_tape(0, pbase=2, lbase=2)
    yield b.host.config_lane(1, start=cts["usb_ctl"], msb=True, match=0x00, mask=0xC0)
    yield b.host.config_tape(1, pbase=2, lbase=3)
    yield b.host.run(0b11)
    yield b.wait(50)
    H = pd.UsbHost(b, 0, 1, 4)
    res = {}

    def enumerate_():
        yield from H.token(pd.PID_IN, 0)                 # nothing requested yet: NAK
        res["nak"] = yield from H.recv()
        yield 10 * 4
        res["dev64"] = yield from H.control_read(0, pd.get_descriptor(1, 0, 64))
        res["setaddr"] = yield from H.control_write0(0, [0x00, 0x05, 23, 0, 0, 0, 0, 0])
        res["dev18"] = yield from H.control_read(23, pd.get_descriptor(1, 0, 18))
        res["conf9"] = yield from H.control_read(23, pd.get_descriptor(2, 0, 9))
        res["conf"] = yield from H.control_read(23, pd.get_descriptor(2, 0, 18), gap=2)
        # the answer is always ready before the host's IN at full speed: lane 1
        # parses a request in about 30 bit times, while the device's ACK and
        # the host's IN token take about 40
        res["s0"] = yield from H.control_read(23, pd.get_descriptor(3, 0, 255))
        res["s2"] = yield from H.control_read(23, pd.get_descriptor(3, 2, 255))
        res["qual"] = yield from H.control_read(23, pd.get_descriptor(6, 0, 10))
        res["setcfg"] = yield from H.control_write0(23, [0x00, 0x09, 1, 0, 0, 0, 0, 0])
        yield from H.token(pd.PID_SETUP, 0)
        yield 3 * 4
        yield from H.data(pd.PID_DATA0, pd.get_descriptor(1, 0, 18))
        res["addr0"] = yield from H.recv()
    h = b.spawn(enumerate_(), "usbhost")
    yield b.until(b.done(h), 600_000, "USB enumeration")
    dev, conf, s0, s2 = descs
    # (sigrok's usb_request decoder stops at the STALL a full-speed device must
    # send for the device-qualifier request, so the check ends at the strings)
    b.judge("usb", {"DP": "uio0", "DM": "uio1"},
            "usb_signalling:dp=DP:dm=DM:signalling=full-speed,usb_packet,usb_request",
            "usb_request", ["SETUP out: [ 00 05 17 00", "SETUP in: [ 80 06 00 01 00 00 12 00 ][ " + " ".join(f"{v:02X}" for v in dev) + " ]", "SETUP in: [ 80 06 00 02 00 00 09 00 ][ " + " ".join(f"{v:02X}" for v in conf[:9]) + " ]", "SETUP in: [ 80 06 00 02 00 00 12 00 ][ " + " ".join(f"{v:02X}" for v in conf) + " ]", "SETUP in: [ 80 06 00 03 09 04 FF 00 ][ " + " ".join(f"{v:02X}" for v in s0) + " ]", "SETUP in: [ 80 06 02 03 09 04 FF 00 ][ " + " ".join(f"{v:02X}" for v in s2) + " ]"], ns_per_cycle=1000 / 48, pattern=r"^usb_request-1: (.*)$")
    assert res["dev64"] == list(dev), res["dev64"]
    assert res["setaddr"] is True
    assert res["dev18"] == list(dev)
    assert res["conf9"] == list(conf[:9]), res["conf9"]
    assert res["conf"] == list(conf)
    assert res["s0"] == list(s0)
    assert bytes(res["s2"][2:]).decode("utf-16-le") == "Splice", res["s2"]
    assert res["qual"] == "STALL"
    assert res["setcfg"] is True
    assert res["addr0"] is None, "address 0 still answered after SET_ADDRESS"
    assert res["nak"] == [pd.PID_NAK], res["nak"]
    ta = H.turnaround
    assert all(2 <= t <= 6.5 for t in ta), f"device response times (bits): {ta}"


# ------------------------------------------------------------------ SMBus with PEC
@protocol
def smbus_pec(b):
    """SMBus/PMBus with Packet Error Checking on chip (lane 0): a Write Word
    gets its PEC appended (checked by a testbench device), a Receive Byte's
    PEC from the device is checked on chip, and a corrupted PEC raises the
    host event."""
    img, s = src("smbus_ctrl.setl", 0)
    yield b.host.load_image(img)
    yield b.host.config_lane(0, start=s["smbus_ctrl"], ta=7, tb=3, msb=True,
                             outmap=[("uio0", "od"), ("uio1", "od")], match=0x01, mask=0x01,
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN | isa.CTRL_CRC_LEFT)
    yield b.host.config_crc(0, poly=0x0700, init=0, residue=0)
    A = 0x16                                            # a smart battery
    log = []
    dev = b.spawn(pd.smbus_device(b, 0, 1, A, [0x34, 0x12], log), "smbdev")
    yield b.host.run(1)
    yield b.host.push(0, [A << 1, 0x21, 0xCD, 0xAB])   # Write Word 0x21 = 0xABCD
    yield b.until(lambda: log, 20000, "the write")
    w = log[-1][1]
    assert w[:4] == [A << 1, 0x21, 0xCD, 0xAB] and w[4] == pd.crc8_smbus(w[:4]), [hex(x) for x in w]
    b.judge("i2c_smbus", {"SCL": "uio0", "SDA": "uio1"}, "i2c:scl=SCL:sda=SDA",
            "i2c=address-write:data-write", ["Address write: 16", "Data write: 21", "Data write: CD", "Data write: AB", f"Data write: {w[4]:02X}"], pattern=r"^i2c-1: (.*)$")
    yield b.host.push(0, [(A << 1) | 1, 0, 0])            # Receive two bytes and the PEC
    yield b.until(lambda: len(log) >= 2, 20000, "the read")
    yield b.wait(200)
    st = yield b.host.status(0)
    assert st["rx"] == 2 and st["event"] == 0, st
    assert list((yield b.host.pop(0, 2))) == [0x34, 0x12]
    assert log[-1] == ("r", [0, 0, 1]), log[-1]          # ACK, ACK, NACK on the PEC
    dev.done = True
    b.pins.release("smbdev")
    b.spawn(pd.smbus_device(b, 0, 1, A, [0x99], log, bad_pec=True, who="smb2"), "smbdev2")
    yield b.host.push(0, [(A << 1) | 1, 0])
    yield b.until(lambda: len(log) >= 3, 20000, "the bad read")
    yield b.wait(200)
    st = yield b.host.status(0)
    assert st["event"] == 1, st


# ------------------------------------------------------------------ IrDA, MIDI
@protocol
def irda(b):
    """IrDA SIR: the transmitter (lane 0) makes a 3/16-bit pulse for every 0
    bit; the receiver is uart_rx.setl sampling each pulse (lane 1) from a
    testbench transceiver."""
    tx, txs = src("irda_tx.setl", 0, **{".const REST 165": ".const REST 37"})
    rx, rxs = src("uart_rx.setl", 16)
    yield b.host.load_image({**tx, **rx})
    bit, pulse = 48, 9                                  # ticks
    yield b.host.config_lane(0, start=txs["irda_tx"], ta=bit - 2, tb=pulse - 1, outmap=["uo0"],
                             outinit=0)
    yield b.host.config_lane(1, start=rxs["uart_rx"], ta=bit - 1, tb=bit + 3 * bit // 32 - 2)
    b.pins.set_ui(0, 1)
    t0 = b.cycle
    yield b.host.run(0b11)
    data = [0x00, 0xFF, 0xC0, 0x55]
    yield b.host.push(0, data)
    yield b.wait(len(data) * 11 * bit * 2 + 400)
    got = pd.irda_decode(b.la.edges("uo0", t0), 2 * bit)
    assert [g[0] for g in got] == data, got
    assert all(abs(wd - 2 * pulse) <= 1 for g in got for wd in g[1]), got
    sent = [0x3A, 0x00, 0xFF]
    h = b.spawn(pd.irda_send(lambda v: b.pins.set_ui(0, v), 2 * bit, 2 * pulse, sent))
    yield b.until(b.done(h), 40 * bit * 2)
    yield b.wait(bit * 2)
    st = yield b.host.status(1)
    assert st["rx"] == 3 and st["event"] == 0, st
    assert list((yield b.host.pop(1, 3))) == sent


@protocol
def midi(b):
    """MIDI is 31250 bit/s 8N1: uart_tx.setl and uart_rx.setl at 768 ticks a
    bit (48 MHz, 2-lane barrel) send and receive a Note On with running status,
    checked by an independent decoder."""
    tx, txs = src("uart_tx.setl", 0)
    rx, rxs = src("uart_rx.setl", 16, **{".pin rx ui0": ".pin rx uo0"})
    yield b.host.load_image({**tx, **rx})
    bit = 768
    yield b.host.config_lane(0, start=txs["uart_tx"], ta=bit - 1, outmap=["uo0"])
    yield b.host.config_lane(1, start=rxs["uart_rx"], ta=bit - 1, tb=round(1.5 * bit) - 2)
    t0 = b.cycle
    yield b.host.run(0b11)
    msg = [0x90, 0x3C, 0x64, 0x40, 0x64]               # Note On C4, then E4 (running status)
    yield b.host.push(0, msg[:4])
    yield b.wait(3 * 10 * bit * 2)
    yield b.host.push(0, msg[4:])
    yield b.wait(3 * 10 * bit * 2)
    got = pd.uart_decode(b.la.edges("uo0", t0), 2 * bit)
    assert [g[1] for g in got] == msg and all(g[3] for g in got), got
    st = yield b.host.status(1)
    assert list((yield b.host.pop(1, st["rx"]))) == msg
    b.judge("midi", {"TX": "uo0"}, "uart:tx=TX:baudrate=31250,midi", "midi=text-verbose",
            ["Channel 1: note on (note = 60 'C4', velocity = 100)",
             "Channel 1: note on (note = 64 'E4', velocity = 100)"],
            ns_per_cycle=1000 / 48, t0=t0, pattern=r"^midi-1: (.*)$")


# ------------------------------------------------------------------ RC-5
@protocol
def ir_rc5(b):
    """RC-5 infrared: frames from lane 0 (14 Manchester bits), received by
    lane 1 through the pin readback (mapped inverted, as a demodulator's
    output), and decoded independently."""
    tx, txs = src("rc5_tx.setl", 0)
    rx, rxs = src("rc5_rx.setl", 32, **{".pin ir ui0": ".pin ir uo0"})
    yield b.host.load_image({**tx, **rx})
    half = 16
    yield b.host.config_lane(0, start=txs["rc5_tx"], ta=half - 1, tb=20 * half, msb=True,
                             outmap=[("uo0", "pp", True)], outinit=0)
    yield b.host.config_lane(1, start=rxs["rc5_rx"], ta=round(1.5 * half) - 1, tb=half - 1, msb=True)
    t0 = b.cycle
    yield b.host.run(0b11)
    frames = [(1, 1, 0, 0x05, 0x35), (1, 1, 1, 0x1F, 0x00)]   # S1 S2 T addr cmd
    out = []
    for s1, s2, tg, a, c in frames:
        v = (s1 << 13) | (s2 << 12) | (tg << 11) | (a << 6) | c
        yield b.host.push(0, [v >> 6, (v & 0x3F) << 2])
        yield b.wait((28 + 22) * half * 2)
        st = yield b.host.status(1)
        assert st["event"] == 1 and st["rx"] == 2, st
        r = list((yield b.host.pop(1, 2)))
        yield b.host.clear_event(1)
        out.append(((r[0] << 5) | ((r[1] >> 1) & 0x1F), v & 0x1FFF))
    assert all(a == w for a, w in out), out
    dec = pd.rc5_decode(b.la.edges("uo0", t0), 2 * half, active=0)
    b.judge("ir_rc5", {"IR": "uo0"}, "ir_rc5:ir=IR", "ir_rc5=address:command",
            ["Address: 5 ", "Command: 53 ", "Address: 31 ", "Command: 0 "], unit="us", ns_per_cycle=889000 / (2 * half), t0=t0, pattern=r"^ir_rc5-1: (.*)$")
    assert dec == [((s1 << 13) | (s2 << 12) | (tg << 11) | (a << 6) | c) for s1, s2, tg, a, c in frames], dec


# ------------------------------------------------------------------ CAN node
@protocol
def can_node(b):
    """CAN 2.0A, both ways on one open-drain bus: can_tx.setl (lane 0) sends
    frames, can_rx.setl (lane 1) de-stuffs them, checks the CRC-15 and drives
    the ACK slot, so the transmitter sees its ACK; a testbench frame with a
    corrupted CRC is not ACKed and raises the receiver's event."""
    from setl import can
    tx, txs = src("can_tx.setl", 0, **{".pin rx ui0": ".pin rx uio0", ".pin txd uo0": ".pin txd uio0"})
    rx, rxs = src("can_rx.setl", 100, **{".pin rx ui0": ".pin rx uio0"})
    yield b.host.load_image({**tx, **rx})
    yield b.host.write_tape(0x000, can.rx_table())
    BIT = 48                                            # 500 kbit/s at 48 MHz, 2-lane barrel
    yield b.host.config_lane(0, start=txs["can_tx"], ta=BIT - 5, tb=BIT - 4, msb=True,
                             outmap=[("uio0", "od")],
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_LEFT | isa.CTRL_RUN_ANY | (5 << 4))
    yield b.host.config_crc(0, poly=0x4599 << 1, init=0)
    yield b.host.config_lane(1, start=rxs["can_rx"], ta=BIT - 34 - 3, tb=34, msb=True,
                             outmap=[("uio0", "od")],
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN | isa.CTRL_CRC_LEFT |
                             isa.CTRL_RUN_ANY | (5 << 4))
    yield b.host.config_crc(1, poly=0x4599 << 1, init=0, residue=0)
    yield b.host.config_tape(1, lbase=0)
    yield b.host.run(0b11)
    frames = [(0x0F0, [0x00, 0xFF]), (0x7FF, []), (0x123, [0x55, 0xAA, 1, 2, 3, 4, 5, 6])]
    for ident, data in frames:
        yield b.host.clear_event(0)
        msg = can.frame(ident, data)
        yield b.host.push(0, msg[:8])
        yield b.wait(4 * 8 * BIT * 2)                    # room for the rest
        if len(msg) > 8:
            yield b.host.push(0, msg[8:])
        yield b.wait((60 + 8 * len(data)) * BIT * 2)
        st0 = yield b.host.status(0)
        st1 = yield b.host.status(1)
        assert st0["event"] == 0, f"{ident:#x}: the transmitter saw no ACK"
        assert st1["event"] == 0, st1
        got = list((yield b.host.pop(1, st1["rx"])))
        want = can.rx_bytes(ident, data)
        assert [got[0] & 7] + got[1:] == want, ([hex(x) for x in got], [hex(x) for x in want])
    # a testbench node sends a frame with a bad CRC: no ACK, receiver event
    b.judge("can", {"CAN": "uio0"}, f"can:can_rx=CAN:nominal_bitrate={1_000_000_000 // (2 * BIT)}",
            "can=id:data", ["Identifier: 240 (0xf0)", "Data byte 0: 0x00", "Data byte 1: 0xff", "Identifier: 2047 (0x7ff)", "Identifier: 291 (0x123)"] + [f"Data byte {k}: {v:#04x}" for k, v in enumerate([0x55, 0xAA, 1, 2, 3, 4, 5, 6])], pattern=r"^can-1: (.*)$")
    bits = can.wire_bits(0x456, [0x12], bad_crc=True)
    acked = []

    def node():
        for k, v in enumerate(bits):
            b.pins.drive(0, v, "tbnode")
            if k == len(bits) - 10 + 1:                   # the ACK slot
                yield BIT
                acked.append(b.pins.line("uio0") == 0)
                yield BIT
            else:
                yield 2 * BIT
        b.pins.release("tbnode")
    h = b.spawn(node(), "tbnode")
    yield b.until(b.done(h), len(bits) * 2 * BIT + 100)
    yield b.wait(4 * BIT)
    st1 = yield b.host.status(1)
    assert st1["event"] == 1 and acked == [False], (st1, acked)


# ------------------------------------------------------------------ NMEA 0183, PPM, step/dir
@protocol
def nmea(b):
    """NMEA 0183: '$', the body from the FIFO, '*', the XOR checksum as two hex
    digits (made on chip: the CRC unit as an 8-bit rotate, a hex table in the
    tape), CR LF."""
    from setl.host import nmea_hex_table
    img, s = src("nmea_tx.setl", 0)
    yield b.host.load_image(img)
    yield b.host.write_tape(0x100, nmea_hex_table())
    bit = 40
    yield b.host.config_lane(0, start=s["nmea_tx"], ta=bit - 1, outmap=["uo0"], ctrl=isa.CTRL_CRC)
    yield b.host.config_crc(0, poly=0x80, init=0)
    yield b.host.config_tape(0, pbase=0, lbase=1)
    body = b"GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,"
    t0 = b.cycle
    yield b.host.push(0, list(body[:8]))
    yield b.host.run(1)
    k = 8
    while k < len(body):                               # keep the FIFO fed: a dry FIFO ends the sentence
        st = yield b.host.status(0)
        if st["tx"] <= 4:
            yield b.host.push(0, list(body[k:k + 4]))
            k += 4
        else:
            yield b.wait(10 * bit * 2)
    yield b.wait((len(body) + 10) * 10 * bit * 2)
    got = bytes(g[1] for g in pd.uart_decode(b.la.edges("uo0", t0), 2 * bit))
    x = 0
    for c in body:
        x ^= c
    assert got == b"$" + body + b"*" + f"{x:02X}".encode() + b"\r\n", got
    b.judge("nmea", {"TX": "uo0"}, f"uart:tx=TX:baudrate={1_000_000_000 // (2 * bit)}",
            "uart=tx-data", [f"{v:02X}" for v in got], t0=t0)


@protocol
def rc_ppm(b):
    """RC PPM: four channels from the tape, repeated with no host; the channel
    count is an LFSR residue."""
    from setl.host import lfsr_after
    img, s = src("ppm_tx.setl", 0, **{".const U 95": ".const U 3", ".const S 239": ".const S 9",
                                      ".const SYNC 200": ".const SYNC 150"})
    yield b.host.load_image(img)
    vals = [0, 64, 128, 255]
    yield b.host.write_tape(0x100, bytes(vals))
    mark, base = 12, 60
    yield b.host.config_lane(0, start=s["ppm_tx"], ta=base - 1, tb=mark - 1, outmap=["uo0"],
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN)
    yield b.host.config_crc(0, poly=0xB400, init=0xACE1, residue=lfsr_after(len(vals), 0xB400, 0xACE1))
    yield b.host.config_tape(0, pbase=1)
    t0 = b.cycle
    yield b.host.run(1)
    frame = sum(mark + base + 4 * v + 8 for v in vals) + mark + 150 * 10 + 10
    yield b.wait(3 * frame * 2)
    w = pd.Wave(b.la.edges("uo0", t0))
    starts = [s0 for s0, n in w.pulses(0)]
    gaps = [(b2 - a) // 2 for a, b2 in zip(starts, starts[1:])]
    # a frame: four channel gaps (mark + base + 4 v + a few decision ticks), then the sync
    i = next(k for k, g in enumerate(gaps) if g > 1300) + 1     # the sync is the longest gap
    ch = gaps[i:i + 4]
    est = [round((g - mark - base - 5) / 4) for g in ch]
    assert all(abs(e - v) <= 1 for e, v in zip(est, vals)), (ch, est)
    assert gaps[i + 4] > 1300 and gaps[i + 5:i + 9] == ch, gaps[i:i + 10]


@protocol
def stepper(b):
    """Stepper STEP/DIR: moves +10, -5, +3; DIR set before the pulses; the
    pulses counted with their direction add up."""
    img, s = src("step_dir.setl", 0)
    yield b.host.load_image(img)
    yield b.host.config_lane(0, start=s["step_dir"], ta=9, tb=4, msb=True, outmap=["uo0", "uo1"],
                             outinit=0, match=0, mask=0x7F)
    t0 = b.cycle
    yield b.host.run(1)
    for mv in (10, 0x80 | 5, 3):
        yield b.host.push(0, [mv])
        yield b.wait((mv & 0x7F) * 16 * 2 + 60)
    st, d = pd.Wave(b.la.edges("uo0", t0)), pd.Wave(b.la.edges("uo1", t0))
    pos = sum(-1 if d.at(s0) else 1 for s0, n in st.pulses(1))
    assert pos == 10 - 5 + 3 and len(st.pulses(1)) == 18, (pos, len(st.pulses(1)))
    # sigrok's stepper_motor counts DIR low as the negative direction (our DIR
    # high is reverse: a convention, the standard has none) and annotates a
    # position when the next step begins, so the last step has no annotation
    p, pos_steps = 0, []
    for s0, n in st.pulses(1):
        p += 1 if d.at(s0) else -1
        pos_steps.append(f"{p} steps")
    pos_steps = pos_steps[:-1]
    b.judge("stepper", {"STEP": "uo0", "DIR": "uo1"}, "stepper_motor:step=STEP:dir=DIR",
            "stepper_motor=position", pos_steps, ns_per_cycle=1000 / 48, t0=t0,
            pattern=r"^stepper_motor-1: (.*)$")


# ------------------------------------------------------------------ USB Power Delivery
@protocol
def usb_pd(b):
    """USB Power Delivery on the CC line: a Request message (a sink asking a
    source for 5 V) in BMC with preamble, SOP, 4b5b symbols and EOP; the
    decoder checks the line coding, the K-codes and the CRC-32."""
    import zlib
    from setl.host import pd_symbol_table, pd_message
    img, s = src("pd_tx.setl", 0)
    yield b.host.load_image(img)
    hdr = (1 << 12) | (0 << 9) | (2 << 6) | 0x02         # 1 object, ID 0, PD 3.0, Request
    rdo = (1 << 28) | (100 << 10) | 100                   # object 1, 1 A operating / max
    tape, raw = pd_message(hdr, [rdo])
    yield b.host.write_tape(0x100, tape)
    yield b.host.write_tape(0x000, pd_symbol_table())
    half = 20
    yield b.host.config_lane(0, start=s["idle"], ta=half - 1, outmap=["uo0"], outinit=0,
                             match=0x01, mask=0xFF)
    yield b.host.config_tape(0, pbase=1, lbase=0)
    t0 = b.cycle
    yield b.host.run(1)
    yield b.host.write_reg(isa.G_HFLAG, 1)
    yield b.wait((64 + 20 + 5 * len(raw) * 2 + 10) * 2 * half * 2)
    yield b.host.write_reg(isa.G_HFLAG, 0)
    pre, syms = pd.pd_decode(b.la.edges("uo0", t0), 4 * half)
    b.judge("usb_pd", {"CC": "uo0"}, "usb_power_delivery:cc1=CC", "usb_power_delivery",
            ["Request"], ns_per_cycle=3333.3 / (4 * half), t0=t0, pattern=r"^usb_power_delivery-1: (.*)$", tail_ns=3_000_000)
    assert pre == [k & 1 for k in range(64)], pre
    assert syms[:4] == ["S1", "S1", "S1", "S2"] and syms[-1] == "EOP", syms
    nib = syms[4:-1]
    data = bytes(nib[2 * i] | (nib[2 * i + 1] << 4) for i in range(len(nib) // 2))
    assert data == raw and zlib.crc32(data[:-4]).to_bytes(4, "little") == data[-4:], data.hex()


@protocol
def usb_pd_rx(b):
    """USB PD both ways on chip: pd_tx.setl (lane 0) sends a Source_Capabilities
    message, pd_rx.setl (lane 1, reading the CC pin) decodes BMC, finds SOP,
    decodes the 4b5b symbols and ends at EOP; the host rebuilds the message
    from the nibbles and checks the CRC-32."""
    import zlib
    from setl.host import pd_symbol_table, pd_message, pd_rx_table
    tx, txs = src("pd_tx.setl", 0)
    rx, rxs = src("pd_rx.setl", 64, **{".pin cc ui0": ".pin cc uo0"})
    yield b.host.load_image({**tx, **rx})
    hdr = (2 << 12) | (1 << 9) | (2 << 6) | (1 << 8) | 0x01     # 2 objects, Source_Capabilities
    pdo = [(1 << 26) | (100 << 10) | 300, (2 << 30) | (220 << 20) | (100 << 10) | 100]
    tape, raw = pd_message(hdr, pdo)
    yield b.host.write_tape(0x100, tape)
    yield b.host.write_tape(0x000, pd_symbol_table())
    yield b.host.write_tape(0x200, pd_rx_table())
    half = 40
    yield b.host.config_lane(0, start=txs["idle"], ta=half - 1, outmap=["uo0"], outinit=0,
                             match=0x01, mask=0xFF)
    yield b.host.config_tape(0, pbase=1, lbase=0)
    yield b.host.config_lane(1, start=rxs["pd_rx"], tb=round(1.5 * half) - 1, match=0xC0, mask=0xF8)
    yield b.host.config_tape(1, lbase=2)
    yield b.host.run(0b11)
    yield b.host.write_reg(isa.G_HFLAG, 1)
    got = []
    end = b.cycle + (64 + 20 + 5 * len(raw) * 2 + 20) * 4 * half
    while b.cycle < end:
        st = yield b.host.status(1)
        if st["rx"]:
            got += list((yield b.host.pop(1, st["rx"])))
        else:
            yield b.wait(400)
    yield b.host.write_reg(isa.G_HFLAG, 0)
    st = yield b.host.status(1)
    got += list((yield b.host.pop(1, st["rx"])))
    assert got[:3] == [0x41, 0x41, 0x42] and got[-1] == 0xC0, [hex(x) for x in got]
    nib = got[3:-1]
    data = bytes(nib[2 * i] | (nib[2 * i + 1] << 4) for i in range(len(nib) // 2))
    assert data == raw and zlib.crc32(data[:-4]).to_bytes(4, "little") == data[-4:], data.hex()
    assert st["event"] == 1


# ------------------------------------------------------------------ ISO 7816
@protocol
def smart_card(b):
    """An ISO 7816 smart card served from the tape (lane 1): a testbench reader
    asserts RST twice and receives the ATR both times, 8E2 with even parity."""
    img, s = src("iso7816_card.setl", 0)
    yield b.host.load_image(img)
    atr = bytes([0x3B, 0x8F, 0x80, 0x01, 0x80, 0x4F, 0x0C, 0xA0, 0x00])
    yield b.host.write_tape(0x100, bytes([len(atr)]) + atr)
    etu = 24
    yield b.host.config_lane(1, start=s["c_lo"], ta=etu - 1, tb=200, outmap=[("uio0", "od")],
                             ctrl=isa.CTRL_CRC)
    yield b.host.config_crc(1, poly=1, init=0)
    yield b.host.config_tape(1, pbase=1)
    yield b.host.run(0b10)
    for _ in range(2):
        b.pins.set_ui(0, 0)
        yield b.wait(400)
        t0 = b.cycle
        b.pins.set_ui(0, 1)
        yield b.wait(400 + len(atr) * 12 * etu * 2 + 200)
        got = pd.uart_decode(b.la.edges("uio0", t0), 2 * etu, par="even", stops=2)
        assert [g[1] for g in got] == list(atr) and all(g[2] and g[3] for g in got), got


# ------------------------------------------------------------------ shift registers
@protocol
def shift_registers(b):
    """74HC595 output chain (lane 0) and 74HC165 input chain (lane 1), each
    against a model of two chips."""
    o, os_ = src("sr595.setl", 0)
    i, is_ = src("sr165.setl", 16, **{".pin q7 ui0": ".pin q7 ui0"})
    yield b.host.load_image({**o, **i})
    yield b.host.config_lane(0, start=os_["sr595"], ta=3, msb=True, outmap=["uo0", "uo1", "uo2"],
                             outinit=0)
    yield b.host.config_lane(1, start=is_["sr165"], ta=3, msb=True, outmap=["uo3", "uo4"],
                             outinit=0b01)
    log = []
    b.spawn(pd.hc595_chain(b, "uo0", "uo1", "uo2", 2, log))
    ins = [0xA5, 0x3C]
    b.spawn(pd.hc165_chain(b, "uo3", "uo4", 0, ins))
    yield b.host.run(0b11)
    yield b.host.push(0, [0x81, 0x7E])                 # far register first
    yield b.wait(2 * 8 * 8 * 2 + 200)
    yield b.host.push(0, [0x00, 0xFF])
    yield b.wait(2 * 8 * 8 * 2 + 200)
    assert log == [[0x7E, 0x81], [0xFF, 0x00]], log
    yield b.host.push(1, [2])
    yield b.wait(2 * 8 * 8 * 2 + 300)
    st = yield b.host.status(1)
    assert list((yield b.host.pop(1, st["rx"]))) == ins


# ------------------------------------------------------------------ TM1637
@protocol
def tm1637(b):
    """TM1637 LED driver: the three transactions that show "12:34" (data
    command, address command with four digits, display control) against a
    chip model that ACKs every byte."""
    img, s = src("tm1637.setl", 0)
    yield b.host.load_image(img)
    yield b.host.config_lane(0, start=s["tm1637"], ta=5, tb=2, outmap=[("uio0", "od"), ("uio1", "od")])
    log = []
    b.spawn(pd.tm1637_chip(b, 0, 1, log))
    yield b.host.run(1)
    frames = [[0x40], [0xC0, 0x06, 0xDB, 0xCF, 0x66], [0x8F]]
    for f in frames:
        yield b.host.push(0, f)                         # one transaction (8-deep FIFO)
        yield b.wait(len(f) * 9 * 12 * 2 + 300)
    assert log == frames, log


# ------------------------------------------------------------------ Qi
@protocol
def qi(b):
    """Qi (WPC) power-receiver packet: a Control Error packet (header 0x03,
    one byte, checksum) after the preamble, bi-phase coded with odd parity
    made on chip."""
    img, s = src("qi_tx.setl", 0)
    yield b.host.load_image(img)
    half = 24
    yield b.host.config_lane(0, start=s["q_idle"], ta=half - 1, outmap=["uo0"], outinit=0,
                             ctrl=isa.CTRL_CRC)
    yield b.host.config_crc(0, poly=1, init=1)
    t0 = b.cycle
    yield b.host.run(1)
    pkt = [0x03, 0xF6]
    pkt.append(pkt[0] ^ pkt[1])
    yield b.host.push(0, pkt)
    yield b.wait((20 + 11 * len(pkt) + 4) * 2 * half * 2)
    pre, got, ok = pd.qi_decode(b.la.edges("uo0", t0), 2 * half)
    b.judge("qi", {"Q": "uo0"}, "qi:qi=Q", "qi", ["03", "f6", "f5"], unit="us", ns_per_cycle=500000 / (4 * half),
            t0=t0, pattern=r"^qi-1: (.*)$")
    assert pre >= 11 and got == pkt and ok, (pre, got, ok)


# ------------------------------------------------------------------ a bridge
@protocol
def bridge_uart_i2c(b):
    """A protocol bridge with no host in the data path: UART bytes received by
    lane 1 flow through a lane link into the I2C controller on lane 0, which
    writes them to an I2C device."""
    rx, rxs = src("uart_rx.setl", 64)
    ic, ics = src("i2c_ctrl.setl", 0)
    yield b.host.load_image({**rx, **ic})
    bit = 8
    yield b.host.config_lane(1, start=rxs["uart_rx"], ta=bit - 1, tb=round(1.5 * bit) - 2)
    yield b.host.config_lane(0, start=ics["i2c"], ta=29, tb=14, msb=True,
                             outmap=[("uio0", "od"), ("uio1", "od")], match=0x01, mask=0x01)
    yield b.host.link(0, 1)
    log = []
    b.spawn(pd.smbus_device(b, 0, 1, 0x48, [], log), "dev")
    b.pins.set_ui(0, 1)
    yield b.host.run(0b11)
    msg = [0x48 << 1, 0x01, 0x60, 0xA0]               # write two config bytes to 0x48
    h = b.spawn(pd.uart_send(lambda v: b.pins.set_ui(0, v), 2 * bit, msg))
    yield b.until(lambda: log, 40000, "the I2C write")
    assert log[0] == ("w", msg), log
    yield b.wait(400)
    b.judge("bridge_i2c", {"SCL": "uio0", "SDA": "uio1"}, "i2c:scl=SCL:sda=SDA",
            "i2c=address-write:data-write", ["Address write: 48", "Data write: 01",
                                             "Data write: 60", "Data write: A0"],
            pattern=r"^i2c-1: (.*)$")


# ------------------------------------------------------------------ stress: eight at once
@protocol
def eight_at_once(b):
    """Eight different protocols at the same time, one per lane, on the 8-slot
    barrel, with the host polling and writing the tape throughout: parity UART
    out (lane 0), UART in (1), NEC (2), Wiegand (3), DMX512 from the tape (4),
    a servo (5), DCC (6) and a quadrature encoder (7).  Every output is
    decoded independently afterwards."""
    from setl.host import dmx_residue
    from setl import can  # noqa: F401
    progs = [("uart_tx_par.setl", {}), ("uart_rx.setl", {}), ("nec_tx.setl", {}),
             ("wiegand_tx.setl", {}), ("dmx_tx.setl", {}),
             ("servo_pwm.setl", {".const U 95": ".const U 1"}), ("dcc_tx.setl", {}),
             ("quad_enc.setl", {})]
    image, syms, org = {}, [], 0
    for name, sub in progs:
        img, s = src(name, org, **sub)
        image.update(img)
        syms.append(s)
        org += len(img) + 2
    yield b.host.load_image(image)
    yield b.host.set_lanes(8)                    # one tick = 8 clocks
    T = 8
    N = 24
    frame = bytes([0] + [(17 * k + 5) & 0xFF for k in range(N)])
    yield b.host.write_tape(0x400, frame)
    C = isa.CTRL_CRC
    cfg = [
        (0, dict(start=syms[0]["uart_tx_par"], ta=5, outmap=["uo0"], ctrl=C)),
        (1, dict(start=syms[1]["uart_rx"], ta=5, tb=round(1.5 * 6) - 2)),
        (2, dict(start=syms[2]["nec_tx"], ta=7, tb=23, outmap=["uo1"], outinit=0)),
        (3, dict(start=syms[3]["wiegand_tx"], ta=2, tb=9, msb=True, outmap=["uo2", "uo3"],
                 ctrl=C | isa.CTRL_CRC_IN)),
        (4, dict(start=syms[4]["dmx_tx"], ta=3, tb=99, outmap=["uo4"], ctrl=C | isa.CTRL_CRC_IN)),
        (5, dict(start=syms[5]["servo_pwm"], ta=19, tb=60, outmap=["uo5"])),
        (6, dict(start=syms[6]["dcc_tx"], ta=5, tb=9, msb=True, outmap=["uo6", "uio0"],
                 ctrl=C | isa.CTRL_CRC_LEFT)),
        (7, dict(start=syms[7]["q00"], ta=3, msb=True, outmap=["uio1", "uio2"], outinit=0,
                 match=0, mask=0x7F)),
    ]
    for lane, kw in cfg:
        yield b.host.config_lane(lane, **kw)
    yield b.host.config_crc(0, poly=1, init=0)
    yield b.host.config_crc(3, poly=0x0080, init=1, residue=1)
    yield b.host.config_crc(4, poly=0xB400, init=0xACE1, residue=dmx_residue(N))
    yield b.host.config_tape(4, pbase=4)
    yield b.host.config_crc(6, poly=0x0100, init=0)
    b.pins.set_ui(0, 1)
    t0 = b.cycle
    yield b.host.run_all(0xFF)
    # inputs and outputs, all at once
    uart_in = [0x42, 0x99, 0x00, 0xFF]
    h = b.spawn(pd.uart_send(lambda v: b.pins.set_ui(0, v), 6 * T, uart_in))
    yield b.host.push(0, [0x31, 0x32, 0x33])
    yield b.host.push(2, [0x04, 0xFB, 0x18, 0xE7])
    wbits = pd.wiegand26(5, 1234)
    wpad = wbits + [0] * 6
    wdata = [sum(wpad[8 * k + i] << (7 - i) for i in range(8)) for k in range(4)]
    yield b.host.push(3, [26] + wdata[:3])     # a light lane's TX FIFO holds 4
    yield b.host.push(5, [100])
    yield b.host.push(6, [0x03, 0x3F, 0x9A])
    yield b.host.push(7, [20])
    yield b.wait(300)                          # the lane has popped the length byte by now
    yield b.host.push(3, wdata[3:])            # so the frame never pauses
    junk = random.Random(8)
    for k in range(6):                          # host traffic while every lane runs
        yield b.host.write_tape(0x100 + 16 * k, bytes(junk.randrange(256) for _ in range(16)))
        yield b.host.status(k & 7)
        yield b.wait(2000)
    yield b.host.push(7, [0x80 | 8])
    yield b.wait(60000)
    # ---- decode everything ----
    ub = 6 * T
    got = pd.uart_decode(b.la.edges("uo0", t0), ub, par="even")
    assert [g[1] for g in got] == [0x31, 0x32, 0x33] and all(g[2] for g in got), got
    st = yield b.host.status(1)
    assert list((yield b.host.pop(1, st["rx"]))) == uart_in
    assert pd.nec_decode(b.la.edges("uo1", t0), 8 * T)[0] == [0x04, 0xFB, 0x18, 0xE7]
    wg = pd.wiegand_decode(b.la.edges("uo2", t0), b.la.edges("uo3", t0))
    assert [g[1] for g in wg] == wbits, wg
    fr = pd.dmx_decode(b.la.edges("uo4", t0), 4 * T, t0=t0)
    assert fr and fr[0][0] == 0 and bytes(fr[0][1]) == frame[1:], fr[:1]
    highs = sorted({round((n / T - 20 - 2) / 2) for s0, n in pd.Wave(b.la.edges("uo5", t0)).pulses(1)})
    assert 100 in highs, highs
    pk = pd.dcc_decode(b.la.edges("uo6", t0), 6 * T, 10 * T)
    assert pk and pk[0][1] == [0x03, 0x3F, 0x9A] and pk[0][2], pk
    A, B = pd.Wave(b.la.edges("uio1", t0)), pd.Wave(b.la.edges("uio2", t0))
    order = [(0, 0), (1, 0), (1, 1), (0, 1)]
    st_, n = (0, 0), 0
    for t in sorted(set(A.t[1:] + B.t[1:])):
        nx = (A.at(t), B.at(t))
        d = (order.index(nx) - order.index(st_)) % 4
        n += 1 if d == 1 else -1
        st_ = nx
    assert n == 20 - 8, n
    # the same waveform, decoder by decoder, by sigrok (8 clocks a tick)
    b.judge("eight_uart", {"TX": "uo0"}, f"uart:tx=TX:baudrate={1_000_000_000 // ub}:parity=even",
            "uart=tx-data", ["31", "32", "33"], t0=t0)
    # (NEC runs at 8 ticks a unit here, too coarse for sigrok's tolerances; it is
    # judged at real timing in ir_nec)
    b.judge("eight_wiegand", {"D0": "uo2", "D1": "uo3"}, "wiegand:d0=D0:d1=D1", "wiegand",
            ["26 bits " + "".join(map(str, wbits))], ns_per_cycle=2500, t0=t0,
            pattern=r"^wiegand-1: (.*)$")
    b.judge("eight_dmx512", {"DMX": "uo4"}, "dmx512:dmx=DMX", "dmx512=data",
            ["0 / 0x0"] + [f"{v} / {v:#x}" for v in frame[1:N + 1]], ns_per_cycle=125, t0=t0,
            pattern=r"^dmx512-1: (.*)$")


# ------------------------------------------------------------------ catalogue protocols
# Library programs first tested in the cocotb suite (test/test.py), here again as
# generator tests so that sigrok's own decoders judge them too.

@protocol
def ws2812(b):
    """WS2812 LEDs at real timing (48 MHz, 2-lane barrel): a 0 is a 0.42 us
    high, a 1 an 0.83 us high, GRB order; two LEDs, a reset, one more frame."""
    img, s = src("ws2812.setl", 0)
    yield b.host.load_image(img)
    A, B = 10, 10                                   # ticks of 41.7 ns
    yield b.host.config_lane(0, start=s["ws2812"], ta=A - 1, tb=B - 1, msb=True,
                             outmap=["uo0"], outinit=0)
    t0 = b.cycle
    leds = [0x10, 0x80, 0xFF, 0x00, 0x5A, 0xA5]      # G R B, G R B
    yield b.host.push(0, leds[:4])
    yield b.host.run(1)
    yield b.wait(2 * 8 * 30)
    yield b.host.push(0, leds[4:])
    yield b.wait(3000 * 2)                           # > 50 us low: reset
    yield b.host.push(0, [0x01, 0x02, 0x03])
    yield b.wait(3000 * 2)
    w = pd.Wave(b.la.edges("uo0", t0))
    highs = [n for s0, n in w.pulses(1)]
    bits = [1 if h > 2 * (A + B // 2) else 0 for h in highs]
    got = [sum(bits[8 * k + i] << (7 - i) for i in range(8)) for k in range(len(bits) // 8)]
    assert got == leds + [0x01, 0x02, 0x03], (got, sorted(set(highs)))
    b.judge("ws2812", {"DIN": "uo0"}, "rgb_led_ws281x:din=DIN", "rgb_led_ws281x=rgb",
            [f"#{r:02x}{g:02x}{bl:02x}" for g, r, bl in zip(got[0::3], got[1::3], got[2::3])],
            ns_per_cycle=1000 / 48, t0=t0, pattern=r"^rgb_led_ws281x-1: (.*)$")


@protocol
def jtag_idcode(b):
    """JTAG: the chip is the probe (lane 0: TCK, TMS, TDI out, TDO in); host
    software turns TAP navigation into FIFO bytes.  Test-Logic-Reset, then a
    32-bit DR scan reads IDCODE from a testbench TAP."""
    from setl import jtag
    img, s = src("jtag.setl", 0)
    yield b.host.load_image(img)
    yield b.host.config_lane(0, start=s["jtag"], ta=3, msb=True,
                             outmap=["uo2", "uo3", "uo4"], outinit=0)
    states = []
    b.spawn(pd.jtag_tap(b, "uo2", "uo3", "uo4", 1, 0x4BA00477, log=states), "tap")
    t0 = b.cycle
    yield b.host.run(1)
    seq, first = jtag.read_idcode_sequence()
    txb = jtag.pack(seq)
    rx = []
    for i in range(0, len(txb), 4):
        yield b.host.push(0, txb[i:i + 4])
        yield b.wait(4 * 2 * 16 * 4 + 100)
        st = yield b.host.status(0)
        rx += list((yield b.host.pop(0, st["rx"])))
    bits = jtag.unpack(rx, len(seq))
    idcode = sum(v << i for i, v in enumerate(bits[first:first + 32]))
    assert idcode == 0x4BA00477, hex(idcode)
    assert len(states) == len(seq) and states[-1] == "RTI", states
    b.judge("jtag", {"TCK": "uo2", "TMS": "uo3", "TDI": "uo4", "TDO": "ui1"},
            "jtag:tck=TCK:tms=TMS:tdi=TDI:tdo=TDO", "jtag",
            ["TEST-LOGIC-RESET", "RUN-TEST/IDLE", "SELECT-DR-SCAN", "CAPTURE-DR", "SHIFT-DR",
             "EXIT1-DR", f"DR TDO: {idcode:032b} ({idcode:#x}), 32 bits", "UPDATE-DR",
             "RUN-TEST/IDLE"], t0=t0,
            pattern=r"^jtag-1: (.*)$")


@protocol
def modbus_rtu(b):
    """Modbus RTU at 19200 baud (real timing): a Read Holding Registers request
    with its CRC-16 appended on chip (the CRC unit, poly 0xA001)."""
    img, s = src("modbus_tx.setl", 0)
    yield b.host.load_image(img)
    bit = 1250                                      # ticks: 2500 clocks = 19200 baud
    yield b.host.config_lane(0, start=s["modbus_tx"], ta=bit - 1, outmap=["uo0"], ctrl=isa.CTRL_CRC)
    yield b.host.config_crc(0, poly=0xA001, init=0xFFFF, residue=0)
    frame = [0x01, 0x03, 0x00, 0x00, 0x00, 0x0A]
    t0 = b.cycle
    yield b.host.push(0, frame[:4])
    yield b.host.run(1)
    yield b.wait(2 * 10 * bit * 2)
    yield b.host.push(0, frame[4:])                 # a frame ends when the FIFO runs dry
    yield b.wait(2 * 10 * bit * 9)
    got = [g[1] for g in pd.uart_decode(b.la.edges("uo0", t0), 2 * bit)]
    assert got == frame + [0xC5, 0xCD], [hex(x) for x in got]
    b.judge("modbus", {"TX": "uo0"}, "uart:tx=TX:baudrate=19200,modbus", "modbus",
            ["Slave ID: 1", "Function 3: Read Holding Registers", "Start at address 0x0 / 30001",
             "Read 10 units of data", "CRC correct"],
            ns_per_cycle=1000 / 48, t0=t0, pattern=r"^modbus-1: (.*)$")


@protocol
def swd_dpidr(b):
    """SWD: the chip is the probe (lane 0: SWCLK, open-drain SWDIO); line
    reset, JTAG-to-SWD switch, line reset, then a DPIDR read with its ACK and
    parity from a testbench debug port."""
    from setl import swd
    img, s = src("swd.setl", 0)
    yield b.host.load_image(img)
    yield b.host.config_lane(0, start=s["swd"], ta=3, msb=True,
                             outmap=["uo2", ("uio1", "od")], outinit=0b0010)
    log, errors = [], []
    b.spawn(pd.swd_target(b, "uo2", 1, 0x2BA01477, log, errors), "dp")
    t0 = b.cycle
    yield b.host.run(1)
    cyc = swd.line_reset() + swd.drive(swd.JTAG_TO_SWD) + swd.line_reset() + swd.drive([0, 0])
    rd, ack_at = swd.read_sequence(0, 0)
    ack_at += len(cyc)
    cyc += rd + swd.drive([0, 0])
    txb = swd.pack(cyc)
    rx = []
    for i in range(0, len(txb), 4):
        yield b.host.push(0, txb[i:i + 4])
        yield b.wait(4 * 4 * 16 * 2 + 150)
        st = yield b.host.status(0)
        rx += list((yield b.host.pop(0, st["rx"])))
    bits = swd.unpack(rx, len(cyc))
    ack, data, parity = swd.parse_read(bits, ack_at)
    assert not errors, errors
    assert ack == 0b001 and data == 0x2BA01477, (ack, hex(data))
    assert parity == bin(data).count("1") & 1
    b.judge("swd", {"SWCLK": "uo2", "SWDIO": "uio1"}, "swd:swclk=SWCLK:swdio=SWDIO", "swd",
            ["LINERESET", "JTAG->SWD", "LINERESET", "IDCODE", "OK", f"{data:#x}"], t0=t0,
            pattern=r"^swd-1: (.*)$")


@protocol
def usb_low_speed(b):
    """USB low speed at exactly 1.5 Mb/s (48 MHz, 2 lanes, 16 ticks a bit):
    lane 0 sends DATA0 with a SETUP payload, an ACK and DATA1, with SYNC, NRZI,
    bit stuffing, CRC-16 and EOP made on chip; lane 1 receives them on chip
    (clock recovery) and checks the CRC."""
    tx, txs = src("usb_ls_tx_48mhz.setl", 0)
    rx, rxs = src("usb_ls_rx.setl", 256)
    yield b.host.load_image({**tx, **rx})
    usb = 6 << 4
    yield b.host.config_lane(0, start=txs["usb_ls_tx"], ta=16 - 7, tb=16 - 6,
                             outmap=["uo0", "uo1"], outinit=0b0010, ctrl=isa.CTRL_CRC | usb)
    yield b.host.config_lane(1, start=rxs["usb_ls_rx"], ta=16 - 5, tb=6,
                             ctrl=isa.CTRL_CRC | isa.CTRL_CRC_IN | usb)
    yield b.host.config_crc(0, poly=0xA001, init=0xFFFF)
    yield b.host.config_crc(1, poly=0xA001, init=0xFFFF, residue=0xB001)
    t0 = b.cycle
    yield b.host.run(0b11)
    PID = lambda p: p | ((~p & 0xF) << 4)
    data = [0x80, 0x06, 0x00, 0x01, 0xFF, 0xFF, 0x40, 0x00]
    for pid, payload, hs in ((PID(0x3), data, False), (PID(0x2), [], True), (PID(0xB), [0x5A], False)):
        yield b.host.write_reg(isa.G_HFLAG, 1 if hs else 0)
        yield b.host.push(0, [pid] + payload)       # the whole packet fits in the FIFO
        yield b.wait(32 * (8 * (len(payload) + 4) + 20))
        expect = [pid] + payload
        if not hs:
            crc = pd.usb_crc16(payload)
            expect += [crc & 0xFF, crc >> 8]
        st = yield b.host.status(1)
        got = list((yield b.host.pop(1, st["rx"])))
        assert got == [0x80] + expect, ([hex(x) for x in got], [hex(x) for x in expect])
        assert (yield b.host.status(1))["event"] == 0, "on-chip receiver: CRC error"
    b.judge("usb_ls", {"DP": "uo0", "DM": "uo1"},
            "usb_signalling:dp=DP:dm=DM:signalling=low-speed,usb_packet", "usb_packet",
            # a wrong CRC would read "CRC16 ERROR"
            ["PID: DATA0"] + [f"Databyte: {v:02X}" for v in data] +
            [f"CRC16: 0x{pd.usb_crc16(data):04X}", "PID: ACK", "PID: DATA1", "Databyte: 5A",
             f"CRC16: 0x{pd.usb_crc16([0x5A]):04X}"],
            ns_per_cycle=1000 / 48, t0=t0, pattern=r"^usb_packet-1: (.*)$")


@protocol
def spi_modes(b):
    """The SPI controller in all four modes against a testbench target: three
    bytes out, three in, CS held for the whole transfer."""
    img, s = src("spi_ctrl.setl", 0)
    yield b.host.load_image(img)
    for mode in range(4):
        cpol, cpha = mode >> 1, mode & 1
        received, frames, stop = [], [0], [False]
        yield b.host.run(0)
        yield b.host.config_lane(0, start=s["spi_cpha1" if cpha else "spi_cpha0"], ta=3, msb=True,
                                 outmap=[("uo2", "pp", bool(cpol)), "uo3", "uo4"], outinit=0b1100)
        h = b.spawn(pd.spi_target(b, "uo2", "uo3", "uo4", 1, cpol, cpha,
                                  [0xC3 ^ mode, 0x5A, 0x81], received, frames, stop), f"tgt{mode}")
        yield b.wait(20)
        t0 = b.cycle
        yield b.host.push(0, [0x9E, 0x01 + mode, 0xF0])
        yield b.host.run(1)
        yield b.wait(2 * 4 * 2 * 8 * 3 + 400)
        assert received == [0x9E, 0x01 + mode, 0xF0] and frames[0] == 1, (mode, received, frames)
        assert list((yield b.host.pop(0, 3))) == [0xC3 ^ mode, 0x5A, 0x81], mode
        stop[0] = True
        yield b.until(b.done(h), 100, "the target to stop")
        b.judge(f"spi_mode{mode}", {"CLK": "uo2", "MOSI": "uo3", "CS": "uo4", "MISO": "ui1"},
                f"spi:clk=CLK:mosi=MOSI:miso=MISO:cs=CS:cpol={cpol}:cpha={cpha}",
                "spi=mosi-data:miso-data",
                [f"{0xC3 ^ mode:02X}", "9E", "5A", f"{0x01 + mode:02X}", "81", "F0"], t0=t0,  # MISO, MOSI
                pattern=r"^spi-1: (.*)$")


@protocol
def i2c_eeprom(b):
    """The I2C controller and a testbench 24xx EEPROM: a page write of two
    bytes, setting the address pointer, a sequential read of three, and a
    wrong address that must be NACKed (a host event)."""
    img, s = src("i2c_ctrl.setl", 0)
    yield b.host.load_image(img)
    mem, log = bytearray(256), []
    mem[0x12] = 0x42
    b.spawn(pd.eeprom24_device(b, 0, 1, 0x50, mem, log), "eeprom")
    yield b.host.config_lane(0, start=s["i2c"], ta=15, tb=7, msb=True,
                             outmap=[("uio0", "od"), ("uio1", "od")], match=0x01, mask=0x01)
    t0 = b.cycle
    yield b.host.run(1)
    yield b.host.push(0, [0x50 << 1, 0x10, 0xDE, 0xAD])
    yield b.wait(3000)
    assert bytes(mem[0x10:0x12]) == b"\xde\xad", log
    yield b.host.push(0, [0x50 << 1, 0x10])
    yield b.wait(2500)
    yield b.host.push(0, [(0x50 << 1) | 1, 0, 0, 0])
    yield b.wait(4000)
    assert list((yield b.host.pop(0, 3))) == [0xDE, 0xAD, 0x42], log
    assert (yield b.host.status(0))["event"] == 0
    yield b.host.push(0, [0x33 << 1, 0x00])
    yield b.wait(2000)
    assert (yield b.host.status(0))["event"] == 1, "a NACKed address must raise an event"
    b.judge("i2c_eeprom", {"SCL": "uio0", "SDA": "uio1"}, "i2c:scl=SCL:sda=SDA,eeprom24xx",
            "eeprom24xx", ["Page write (addr=10, 2 bytes): DE AD", "R/W bit: read",
                           "Warning: No reply from slave!"], t0=t0, pattern=r"^eeprom24xx-1: (.*)$")
    # sigrok's eeprom24xx decoder annotates no read that follows a separate
    # pointer write, so the read data is judged by the plain I2C decoder
    b.judge("i2c_eeprom_read", {"SCL": "uio0", "SDA": "uio1"}, "i2c:scl=SCL:sda=SDA",
            "i2c=address-read:data-read", ["Address read: 50", "Data read: DE", "Data read: AD",
                                           "Data read: 42"], t0=t0, pattern=r"^i2c-1: (.*)$")


# ------------------------------------------------------------------ the blind trial
# Protocols written blind (docs/blind/): each test/blind_<name>.py is the
# author's own file, unchanged; registering it here puts it in every run
# (model, RTL lockstep, IHP SRAM models, gate level, sigrok).
def _load_blind():
    import glob
    import importlib
    import os
    only = os.environ.get("SPLICE_BLIND_ONLY")       # e.g. while new authors are writing
    for f in sorted(glob.glob(os.path.join(os.path.dirname(__file__), "blind_*.py"))):
        name = os.path.basename(f)[6:-3]
        if only is not None and name not in only.split(","):
            continue
        mod = importlib.import_module(os.path.basename(f)[:-3])
        for n, fn in mod.TESTS.items():
            TESTS["blind_" + n] = fn


_load_blind()
