"""SETL 2 tests: the features added by the second core, the tapes, the links
and the bit engines.  As in test.py, each test drives the chip only through the
host SPI port and its pins, checks the pins with an independent protocol model
(bfm.py), and on RTL runs compares every output and every lane register (bit
engines included) against the golden model on every clock.
"""
import os
import random
import zlib

import cocotb
from cocotb.triggers import ClockCycles

from harness import Harness, AHost
import bfm
from setl import isa
from setl.asm import assemble

PROG = os.path.join(os.path.dirname(__file__), "..", "programs")
X = isa.PAGE_X


def src(name, org=0, **subst):
    with open(os.path.join(PROG, name)) as f:
        t = f.read()
    for a, b in subst.items():
        t = t.replace(a, b)
    return assemble(f".org {org}\n" + t)


async def setup(dut):
    h = Harness(dut)
    await h.start()
    return h, AHost(h)


PID = lambda p: p | ((~p & 0xF) << 4)


@cocotb.test()
async def test_setl2_registers_and_tapes(dut):
    """Page 2 registers, both record memories, both tapes, PTR, RUNALL."""
    h, host = await setup(dut)
    assert await host.read_reg(isa.X_ID2, page=X) == isa.CHIP_ID2
    assert await host.read_reg(isa.G_VERSION) == isa.CHIP_VERSION
    assert await host.read_reg(isa.G_ID, page=1) == isa.CHIP_ID
    await host.write_regs(0x10 * 5 + isa.X_BE_PER_LO, [0x34, 0x12, 0x07, 0x09, 0xD5, 0xFF], page=X)
    assert list(await host.read_regs(0x10 * 5 + isa.X_BE_PER_LO, 6, page=X)) == \
        [0x34, 0x12, 0x07, 0x09, 0xD5, 0xFF]
    assert await host.xread(6, isa.X_CRCW) == 15          # 16-bit CRC by default
    # both record memories, independently
    a = {0: 0x0123456789ABCDEF, 511: 0x5A5A5A5AA5A5A5A5}
    b = {0: 0xFEDCBA9876543210, 300: 0x1111222233334444}
    await host.load_image(a, core=0)
    await host.load_image(b, core=1)
    for w, v in a.items():
        assert await host.read_word(w, core=0) == v
    for w, v in b.items():
        assert await host.read_word(w, core=1) == v
    # both tapes, byte-granular, independently
    await host.write_tape(0, 0x10, b"tape-A")
    await host.write_tape(1, 0x7FA, b"tape-B")
    assert bytes(await host.read_tape(0, 0x10, 6)) == b"tape-A"
    assert bytes(await host.read_tape(1, 0x7FA, 6)) == b"tape-B"
    assert bytes(await host.read_tape(1, 0x10, 6)) != b"tape-A"
    await host.config_tape(3, pbase=5, lbase=2, ptr=0x5A7)
    assert await host.xread(3, isa.X_PTR_LO) == 0xA7
    assert await host.xread(3, isa.X_PTR_HI) == 0x05
    assert await host.xread(3, isa.X_TAPE) == 0x25
    # a 32-bit CRC register through both pages
    await host.config_crc32(6, poly=0x04C11DB7, init=0xFFFFFFFF, residue=0xC704DD7B)
    assert list(await host.read_regs(isa.X_CRCHI + 8 * 6, 6, page=X)) == \
        [0xC1, 0x04, 0xFF, 0xFF, 0x04, 0xC7]
    await host.run_all(0x00)
    assert await host.read_reg(isa.X_RUNALL, page=X) == 0
    h.check()


@cocotb.test()
async def test_eight_lanes_at_once(dut):
    """Both cores in 4-lane mode, all eight lanes started in the same clock by
    RUNALL: four UART transmitters at four bit rates on uo0-uo3, and four UART
    receivers on the other lanes reading those pins back on chip."""
    h, host = await setup(dut)
    tx, txs, _ = src("uart_tx.setl", 0)
    rxs = []
    img = dict(tx)
    for k in range(2):
        r, rs, _ = src("uart_rx.setl", 16 + 16 * k, **{".pin rx ui0": f".pin rx uo{k}"})
        img.update(r)
        rxs.append(rs)
    imgb = dict(tx)
    rxsb = []
    for k in range(2):
        r, rs, _ = src("uart_rx.setl", 16 + 16 * k, **{".pin rx ui0": f".pin rx uo{k + 2}"})
        imgb.update(r)
        rxsb.append(rs)
    await host.load_image(img, core=0)
    await host.load_image(imgb, core=1)
    await host.set_modes(True, True)
    bits = {0: 12, 1: 16, 4: 20, 5: 24}                   # ticks per bit, per transmitter
    pins = {0: "uo0", 1: "uo1", 4: "uo2", 5: "uo3"}
    for t, b in bits.items():
        await host.config_lane(t, start=txs["uart_tx"], ta=b - 1, outmap=[pins[t]])
        r = t + 2                                         # receiver lane: 2, 3, 6, 7
        rs = (rxs if t < 4 else rxsb)[t & 1]
        await host.config_lane(r, start=rs["uart_rx"], ta=b - 1, tb=round(1.5 * b) - 2)
    msgs = {0: b"lane0", 1: b"LANE1", 4: b"lane4", 5: b"LANE5"}
    for t, m in msgs.items():
        await host.push(t, m)
    await host.run_all(0xFF)
    await ClockCycles(dut.clk, 4 * 24 * 10 * 6 + 2000)
    for t, m in msgs.items():
        r = t + 2
        st = await host.status(r)
        got = bytes(await host.pop(r, st["rx"]))
        assert got == m and st["event"] == 0, (r, got, st)
    h.check()


async def usb_fs_setup(host, tx_lane=0, rx_lane=1):
    tx, txs, _ = src("usb_fs_tx.setl", 0)
    rx, rxs, _ = src("usb_fs_rx.setl", 32)
    await host.load_image({**tx, **rx}, core=tx_lane >> 2)
    usb = isa.CTRL_CRC | (6 << 4)
    await host.config_lane(tx_lane, start=txs["usb_fs_tx"], outmap=["uo0", "uo1"], outinit=0b0001,
                           ctrl=usb, match=0x02, mask=0x03)
    await host.config_crc(tx_lane, poly=0xA001, init=0xFFFF)
    await host.config_be(tx_lane, isa.BE_EN | isa.BE_NRZI | isa.BE_STUFF | isa.BE_DIFF | isa.BE_SE0,
                         ctrl2=isa.BE2_IDLE1 | isa.BE2_CRCINV, per=3)
    await host.config_lane(rx_lane, start=rxs["usb_fs_rx"], ta=30, ctrl=usb)
    await host.config_crc(rx_lane, poly=0xA001, init=0xFFFF, residue=0xB001)
    await host.config_be(rx_lane, isa.BE_RX | isa.BE_NRZI | isa.BE_STUFF | isa.BE_SE0 | isa.BE_HUNT,
                         per=3, isel=isa.PINS["uo0"], sync=0x80, smask=0xC0, crcskip=1)


@cocotb.test()
async def test_usb_full_speed(dut):
    """USB full speed, 12 Mb/s at the 48 MHz sign-off clock (4 clocks a bit):
    lane 0 sends packets with all line coding on chip (NRZI, stuffing, CRC-16,
    SE0 end of packet, D+/D- pair) from a 12-record program; an independent
    decoder checks every edge on the 4-clock grid.  Lane 1 receives the same
    packets through the pin readback with DPLL clock recovery, SYNC hunt,
    un-stuffing and a CRC check (11 records)."""
    h, host = await setup(dut)
    await usb_fs_setup(host)
    await host.run(0b11)
    data = [0x80, 0x06, 0x00, 0x01, 0xFF, 0xFF, 0x40, 0x00]      # GET_DESCRIPTOR, stuffing-prone
    cases = [(PID(0x3), data), (PID(0x2), []), (PID(0xB), [0x5A]), (PID(0x3), [0xFF] * 12)]
    for pid, payload in cases:
        await host.push(0, [pid] + payload)                       # the whole packet is queued...
        cap = cocotb.start_soon(bfm.usb_ls_capture(h, dp=0, dm=1, period=4, j=(1, 0)))
        await host.write_reg(isa.G_HFLAG, 1)                      # ...then released
        pkt, problems = await cap
        await host.write_reg(isa.G_HFLAG, 0)
        assert not problems, problems
        expect = [pid] + payload
        if pid != PID(0x2):
            crc = bfm.usb_crc16(payload)
            expect += [crc & 0xFF, crc >> 8]
        assert pkt == expect, ([hex(x) for x in pkt], [hex(x) for x in expect])
        await ClockCycles(dut.clk, 200)
        n = (await host.status(1))["rx"]
        got = list(await host.pop(1, n))
        assert got == expect, ([hex(x) for x in got], [hex(x) for x in expect])
        assert (await host.status(1))["event"] == 0, "on-chip receiver reported a CRC error"
    h.check()


@cocotb.test()
async def test_usb_fs_rx_clock_recovery(dut):
    """The full-speed receiver against a testbench transmitter whose bit period
    wanders by +-1 clock (the DPLL resyncs on every edge), with a corrupted
    packet that must be flagged."""
    h, host = await setup(dut)
    rx, rxs, _ = src("usb_fs_rx.setl", 32)
    await host.load_image(rx)
    usb = isa.CTRL_CRC | (6 << 4)
    await host.config_lane(1, start=rxs["usb_fs_rx"], ta=60, ctrl=usb)
    await host.config_crc(1, poly=0xA001, init=0xFFFF, residue=0xB001)
    # 8 clocks a bit here so that +-1 clock is a 12.5 % instantaneous error
    await host.config_be(1, isa.BE_RX | isa.BE_NRZI | isa.BE_STUFF | isa.BE_SE0 | isa.BE_HUNT,
                         per=7, isel=isa.PINS["ui0"], sync=0x80, smask=0xC0, crcskip=1)
    h.set_ui(0, 1)                                    # J: D+ high, D- low
    h.set_ui(1, 0)
    await host.run(0b10)
    rng = random.Random(cocotb.RANDOM_SEED)

    async def send(payload, flip=None):
        bits = [0, 0, 0, 0, 0, 0, 0, 1]                   # SYNC
        crc = bfm.usb_crc16(payload[1:])
        body = payload + [crc & 0xFF, crc >> 8]
        for i, by in enumerate(body):
            for j in range(8):
                b = (by >> j) & 1
                if flip == (i, j):
                    b ^= 1
                bits.append(b)
        seq, ones = [], 0
        for b in bits:                                    # bit stuffing: a 0 after six 1s
            seq.append(b)
            ones = ones + 1 if b else 0
            if ones == 6:
                seq.append(0)
                ones = 0
        line = 1
        for b in seq:                                     # NRZI: a 0 is a transition
            if b == 0:
                line ^= 1
            h.set_ui(0, line)
            h.set_ui(1, 1 - line)
            await ClockCycles(dut.clk, 8 + rng.choice((-1, 0, 0, 1)))
        h.set_ui(0, 0)
        h.set_ui(1, 0)
        await ClockCycles(dut.clk, 16)                    # SE0, SE0
        h.set_ui(0, 1)
        await ClockCycles(dut.clk, 120)                   # J, and the receiver re-arms

    pkt = [PID(0x3), 0x12, 0xFF, 0xFF, 0x00, 0x7E]
    await send(pkt)
    n = (await host.status(1))["rx"]
    crc = bfm.usb_crc16(pkt[1:])
    assert list(await host.pop(1, n)) == pkt + [crc & 0xFF, crc >> 8]
    assert (await host.status(1))["event"] == 0
    await send(pkt, flip=(3, 5))                          # one bit of data corrupted
    n = (await host.status(1))["rx"]
    await host.pop(1, n)
    assert (await host.status(1))["event"] == 1, "corrupted packet not flagged"
    h.check()


@cocotb.test()
async def test_ethernet_10base_t(dut):
    """10BASE-T: a 60-byte frame streamed from tape A by lane 0 (core A) with
    Manchester coding and the CRC-32 FCS on chip at 4 clocks a bit (10 Mb/s at
    40 MHz), checked by an independent Manchester decoder and zlib.crc32; lane 4
    (core B) receives it through the pin readback, hunts the SFD, checks the FCS
    and writes the whole frame into tape B at the line rate."""
    h, host = await setup(dut)
    tx, txs, _ = src("eth_tx.setl", 0)
    rx, rxs, _ = src("eth_rx.setl", 0)
    await host.load_image(tx, core=0)
    await host.load_image(rx, core=1)
    frame = bytes([0xFF] * 6 + [0x02, 0x00, 0x5E, 0x10, 0x00, 0x01] + [0x08, 0x06]) + \
        bytes(range(0x30, 0x30 + 46))
    await host.write_tape(0, 0, bytes([len(frame)]) + frame)
    await host.config_lane(0, start=txs["eth_tx"], outmap=["uo0", "uo1"], outinit=0, ctrl=isa.CTRL_CRC)
    await host.config_crc32(0, poly=0xEDB88320, init=0xFFFFFFFF)
    await host.config_be(0, isa.BE_EN | isa.BE_MANCH | isa.BE_DIFF, ctrl2=isa.BE2_CRCINV, per=3)
    await host.config_lane(4, start=rxs["eth_rx"], ctrl=isa.CTRL_CRC)
    await host.config_crc32(4, poly=0xEDB88320, init=0xFFFFFFFF, residue=0xDEBB20E3)
    await host.config_be(4, isa.BE_RX | isa.BE_MANCH | isa.BE_HUNT, per=3,
                         isel=isa.PINS["uo0"], sync=0xD5, smask=0xFF, idle=1)
    await host.config_tape(4, pbase=0)
    await host.run_all(0x11)
    cap = cocotb.start_soon(bfm.manchester_capture(h, pin=0, period=4))
    await host.write_reg(isa.G_HFLAG, 1)
    bits, problems = await cap
    assert not problems, problems[:5]
    wire = bytes(bfm.bits_to_bytes(bits))
    fcs = zlib.crc32(frame).to_bytes(4, "little")
    assert wire == bytes([0x55] * 7 + [0xD5]) + frame + fcs, wire.hex()
    await ClockCycles(dut.clk, 100)
    n = await host.xread(4, isa.X_PTR_LO)
    assert n == len(frame) + 4, n
    assert bytes(await host.read_tape(1, 0, n)) == frame + fcs
    assert (await host.read_reg(isa.X_FLAGS, page=X)) & 0x10, "receiver did not accept the FCS"
    assert (await host.status(4))["event"] == 0
    h.check()


@cocotb.test()
async def test_link_bridge_hostless(dut):
    """A protocol bridge with no host in the data path: lane 4 (core B) receives
    UART at one bit rate, its RX FIFO is linked to lane 0's TX FIFO (core A),
    and lane 0 retransmits at another rate.  The host only configures."""
    h, host = await setup(dut)
    rx, rxs, _ = src("uart_rx.setl", 0)
    tx, txs, _ = src("uart_tx.setl", 0)
    await host.load_image(rx, core=1)
    await host.load_image(tx, core=0)
    slow, fast = 30, 9                                    # ticks per bit; 2-lane barrels
    await host.config_lane(4, start=rxs["uart_rx"], ta=slow - 1, tb=round(1.5 * slow) - 2)
    await host.config_lane(0, start=txs["uart_tx"], ta=fast - 1, outmap=["uo0"])
    await host.link(0, 4)
    h.set_ui(0, 1)
    await host.run_all(0x11)
    msg = b"bridged\x00\xff"
    got = cocotb.start_soon(bfm.uart_recv(dut.clk, lambda: h.uo_level(0), 2 * fast, len(msg)))
    await bfm.uart_send(dut.clk, lambda v: h.set_ui(0, v), 2 * slow, msg)
    assert bytes(await got) == msg
    h.check()


I2C_LUT = {0xA0: 0x80, 0xA1: 0x02}        # address byte -> class (write to / read from 0x50)


async def i2c_session(c):
    A = 0x50
    out = []

    async def rd(p, n):
        await c.start()
        assert await c.write(A << 1)
        assert await c.write(p)
        await c.restart()
        assert await c.write((A << 1) | 1)
        out.append([await c.read(i < n - 1) for i in range(n)])
        await c.stop()

    await rd(0x00, 4)
    await rd(0x0F, 1)
    await c.start()
    assert await c.write(A << 1)
    for b in (0x10, 0x5A, 0x5B):
        assert await c.write(b)
    await c.stop()
    await rd(0x10, 2)
    return out


@cocotb.test()
async def test_i2c_learn_and_become(dut):
    """The chip learns an I2C device and then becomes it, with no host in the
    loop.  Phase 1: lane 0 listens to a controller talking to a real device and
    writes everything it sees into a tape page (a tape lookup classifies each
    address byte).  Phase 2: the device is unplugged and lane 1 serves the same
    tape page as an I2C target; the controller gets identical answers, and a
    held-out access pattern (crossing reads, a new write) works too."""
    h, host = await setup(dut)
    ln, lns, _ = src("i2c_learn.setl", 0)
    ee, ees, _ = src("i2c_eeprom.setl", 128)
    await host.load_image({**ln, **ee})
    lut = bytearray(256)
    for a, v in I2C_LUT.items():
        lut[a] = v
    await host.write_tape(0, 0x000, bytes(lut))                  # LBASE page 0
    await host.config_lane(0, start=lns["i2c_learn"], msb=True, match=0x02, mask=0x02)
    await host.config_tape(0, pbase=1, lbase=0)                  # learned registers: page 1
    await host.config_lane(1, start=ees["i2c_eeprom"], msb=True,
                           outmap=[("uio1", "od")], match=0x50 << 1, mask=0xFE)
    await host.config_tape(1, pbase=1)
    sensor = bfm.I2cTarget(h, scl=0, sda=1, addr=0x50, who="sensor")
    sensor.mem[0:4] = bytes([0x12, 0x34, 0x56, 0x78])
    sensor.mem[0x0F] = 0x33
    stask = cocotb.start_soon(sensor.run())
    mcu = bfm.I2cController(h, scl=0, sda=1, half=24, who="mcu")
    await host.run(0b01)
    real = await i2c_session(mcu)
    assert real == [[0x12, 0x34, 0x56, 0x78], [0x33], [0x5A, 0x5B]], real
    learned = bytes(await host.read_tape(0, 0x100, 0x12))
    assert learned[0:4] == bytes([0x12, 0x34, 0x56, 0x78]) and learned[0x0F] == 0x33 and \
        learned[0x10:0x12] == bytes([0x5A, 0x5B]), learned.hex()
    # ---- unplug the device; the chip becomes it ----
    stask.cancel()
    h.release("sensor")
    await host.run(0b10)
    fake = await i2c_session(mcu)
    assert fake == real, (fake, real)
    other = bfm.I2cController(h, scl=0, sda=1, half=31, who="mcu2",
                              jitter=5, rng=random.Random(cocotb.RANDOM_SEED))
    h.release("mcu")
    A = 0x50
    await other.start()
    assert await other.write(A << 1)
    assert await other.write(0x02)
    await other.restart()
    assert await other.write((A << 1) | 1)
    assert [await other.read(i < 2) for i in range(3)] == [0x56, 0x78, 0x00]
    await other.stop()
    await other.start()
    assert not await other.write(0x51 << 1), "an absent address was acknowledged"
    await other.stop()
    h.check()


@cocotb.test()
async def test_identify_protocol(dut):
    """Which protocol is on this wire?  Eight lanes run eight hypotheses on the
    same input at once: UART receivers at four bit rates (each flags framing
    errors) and, on core B, a Manchester receiver hunting a sync byte.  A UART
    stream leaves exactly one UART hypothesis clean; a Manchester frame wakes
    only the Manchester lane."""
    h, host = await setup(dut)
    rates = [10, 13, 17, 22]                            # ticks per bit (4-lane barrel)
    img = {}
    syms = []
    for k in range(4):
        r, rs, _ = src("uart_rx.setl", 16 * k)
        img.update(r)
        syms.append(rs)
    await host.load_image(img, core=0)
    erx = """
.lane man
arm:  be on
wt:   in brdy wait pin
      des push   goto wt
"""
    m_img, m_sym, _ = assemble(erx)
    await host.load_image(m_img, core=1)
    await host.set_mode4(True, core=0)
    for k, b in enumerate(rates):
        await host.config_lane(k, start=syms[k]["uart_rx"], ta=b - 1, tb=round(1.5 * b) - 2)
    await host.config_lane(4, start=m_sym["man"])
    await host.config_be(4, isa.BE_RX | isa.BE_MANCH | isa.BE_HUNT, per=7, isel=isa.PINS["ui0"],
                         sync=0xD5, smask=0xFF)
    h.set_ui(0, 1)
    await host.run_all(0x1F)

    async def verdict():
        out = []
        for k in range(4):
            st = await host.status(k)
            got = bytes(await host.pop(k, st["rx"]))
            out.append((got, st["event"]))
            await host.clear_event(k)
        st = await host.status(4)
        await host.pop(4, st["rx"])
        return out, st["rx"]

    true_rate = 2                                        # index into rates
    msg = bytes([0x41, 0x0F, 0xF0, 0x81, 0x7E, 0x00, 0xFF, 0x3C, 0xC3, 0x99, 0x66, 0x55])
    await bfm.uart_send(dut.clk, lambda v: h.set_ui(0, v), 4 * rates[true_rate], msg)
    await ClockCycles(dut.clk, 4 * 30 * 12)
    uart, man = await verdict()
    clean = [k for k, (got, ev) in enumerate(uart) if got == msg and not ev]
    assert clean == [true_rate], uart
    assert man == 0, f"Manchester lane woke on UART ({man} bytes)"
    # a Manchester frame: preamble, SFD, payload, at 8 clocks a bit
    bits = []
    for by in [0x55] * 3 + [0xD5, 0xC0, 0xDE]:
        bits += [(by >> j) & 1 for j in range(8)]
    h.set_ui(0, 0)
    await ClockCycles(dut.clk, 40)
    for b in bits:
        h.set_ui(0, 1 - b)
        await ClockCycles(dut.clk, 4)
        h.set_ui(0, b)
        await ClockCycles(dut.clk, 4)
    h.set_ui(0, 0)
    await ClockCycles(dut.clk, 200)
    st = await host.status(4)
    assert list(await host.pop(4, st["rx"])) == [0xC0, 0xDE]
    h.check()
