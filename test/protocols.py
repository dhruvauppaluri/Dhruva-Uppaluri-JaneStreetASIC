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
