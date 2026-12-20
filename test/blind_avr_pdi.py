"""Blind trial: AVR PDI (Atmel ATxmega Program and Debug Interface).

The chip is the PDI *programmer*: programs/blind/avr_pdi.setl runs a
programming session from the tape with no host in the loop.  Lane 1 drives
PDI_CLK on the target's RESET pin (uo0, 1 MHz at 48 MHz: TA = 11, 24 ticks of
41.7 ns); lane 0 drives PDI_DATA (uio0, open drain), computes the even
parity of every frame in its CRC unit, turns the line round for the target's
answers, captures them in its RX FIFO and polls the NVM-enable bit.

The target is an ATxmega128A1 model written here (`Xmega`): it samples DATA
on rising PDI_CLK edges, drives it after falling edges, checks parity and
both stop bits of every frame, decodes LDS/LD/STS/ST/LDCS/STCS/REPEAT/KEY,
waits its guard time before answering and reports a collision if the
programmer drives DATA while the target owns it.

Session (the tape script): STCS CTRL 0x07 (guard time 2 bits), STCS RESET
0x59, KEY (NVM key), LDCS STATUS polled until NVMEN (the target sets it on
the second poll), ST ptr 0x01000090, REPEAT 2, LD *(ptr++) (the 3-byte
device ID), STS NVM.CMD 0x43, LDS NVM.STATUS, STCS RESET 0x00.  Then the
programmer clocks 16 idle bits and parks PDI_CLK high.

Judged by sigrok's avr_pdi decoder at real time (20.83 ns per clock).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from protobench import src  # noqa: E402
from setl import isa  # noqa: E402

NS = 20.83                    # ns per clock at 48 MHz
TA = 11                       # PDI_CLK half period - 1, in ticks: 1 MHz
NVM_KEY = 0x1289AB45CDD888FF
DEVID = 0x01000090            # MCU.DEVID0 in the PDI address space (data space + 0x01000000)
NVM_CMD = 0x010001CA
NVM_STATUS = 0x010001CF


def script():
    """The tape: segments H = (n << 2) | kind (0 send, 1 receive, 3 receive and
    poll: continue at J unless the last byte matches MATCH/MASK), H=0 ends."""
    t = bytearray()

    def send(*bs):
        t.extend([len(bs) << 2] + list(bs))

    key = list(NVM_KEY.to_bytes(8, "little"))
    send(0xC2, 0x07,                              # STCS CTRL: guard time 2 bits
         0xC1, 0x59,                              # STCS RESET: hold the target in reset
         0xE0, *key)                              # KEY: enable the NVM interface
    poll = len(t)
    send(0x80)                                    # LDCS STATUS
    t.extend([(1 << 2) | 3, poll])                # receive 1, poll NVMEN, else back to `poll`
    send(0x6B, *DEVID.to_bytes(4, "little"),      # ST ptr, a4
         0xA0, 0x02,                              # REPEAT i1: 2 (3 accesses)
         0x24)                                    # LD *(ptr++), m1
    t.append((3 << 2) | 1)                        # receive the 3 ID bytes
    send(0x4C, *NVM_CMD.to_bytes(4, "little"), 0x43,      # STS a4, i1: NVM.CMD = 0x43
         0x0C, *NVM_STATUS.to_bytes(4, "little"))         # LDS a4, m1: NVM.STATUS
    t.append((1 << 2) | 1)
    send(0xC1, 0x00)                              # STCS RESET: release
    t.append(0)                                   # end
    assert len(t) <= 256
    return bytes(t) + bytes(256 - len(t))         # the whole page, no X bytes


class Xmega:
    """A PDI target on uo0 (PDI_CLK) and uio0 (PDI_DATA, open drain)."""

    GUARD = {0: 128, 1: 64, 2: 32, 3: 16, 4: 8, 5: 4, 6: 2, 7: 2}

    def __init__(self, b, nvmen_after=2):
        self.b = b
        self.mem = {DEVID: 0x1E, DEVID + 1: 0x97, DEVID + 2: 0x4C, NVM_STATUS: 0x00}
        self.cs = {0: 0x00, 1: 0x00, 2: 0x00}     # STATUS, RESET, CTRL
        self.ptr = 0
        self.rep = 0
        self.key = None
        self.nvmen_after = nvmen_after              # STATUS reads before NVMEN shows
        self.polls = 0
        self.rx_bytes = []                          # every byte the programmer sent
        self.tx_bytes = []                          # every byte we answered
        self.errors = []
        self.insn = None                            # generator parsing the current instruction
        self.tx_bits = []                           # bits to drive, one per falling edge
        self.driving = False

    # ---- the PDI layer: one generator per instruction, fed byte by byte
    def _instruction(self, op):
        opc, a32, a10 = op >> 5, (op >> 2) & 3, op & 3
        rep, self.rep = self.rep, 0
        out = []
        if opc == 0:                                # LDS
            addr = 0
            for i in range(a32 + 1):
                addr |= (yield) << (8 * i)
            out = [self.mem.get(addr + i, 0xFF) for i in range(a10 + 1)]
        elif opc == 1:                              # LD
            for _ in range(rep + 1):
                for i in range(a10 + 1):
                    out.append(self.mem.get(self.ptr + (i if a32 == 0 else 0), 0xFF))
                    if a32 == 1:
                        self.ptr += 1
        elif opc == 2:                              # STS
            addr = 0
            for i in range(a32 + 1):
                addr |= (yield) << (8 * i)
            for i in range(a10 + 1):
                self.mem[addr + i] = yield
        elif opc == 3:                              # ST
            for _ in range(rep + 1):
                v = []
                for _ in range(a10 + 1):
                    v.append((yield))
                if a32 == 2:
                    self.ptr = int.from_bytes(v, "little")
                else:
                    for i, x in enumerate(v):
                        self.mem[self.ptr + i] = x
                    if a32 == 1:
                        self.ptr += len(v)
        elif opc == 4:                              # LDCS
            reg = op & 15
            if reg == 0:
                self.polls += 1
                if self.key == NVM_KEY and self.polls >= self.nvmen_after:
                    self.cs[0] |= 0x02              # NVMEN
            out = [self.cs.get(reg, 0)]
        elif opc == 5:                              # REPEAT
            self.rep = 0
            for i in range(a10 + 1):
                self.rep |= (yield) << (8 * i)
        elif opc == 6:                              # STCS
            self.cs[op & 15] = yield
            if (op & 15) == 1:
                self.cs[1] = 1 if self.cs[1] == 0x59 else 0
        else:                                       # KEY
            self.key = 0
            for i in range(8):
                self.key |= (yield) << (8 * i)
        return out

    def _byte(self, v):
        self.rx_bytes.append(v)
        if self.insn is None:
            self.insn = self._instruction(v)
            try:
                next(self.insn)
                return
            except StopIteration as e:
                self.insn = None
                self._answer(e.value)
                return
        try:
            self.insn.send(v)
        except StopIteration as e:
            self.insn = None
            self._answer(e.value)

    def _answer(self, data):
        if not data:
            return
        self.tx_bytes += data
        bits = [1] * self.GUARD[self.cs[2] & 7]
        for v in data:
            d = [(v >> i) & 1 for i in range(8)]
            bits += [0] + d + [sum(d) & 1, 1, 1]
        self.tx_bits = bits

    # ---- the physical layer
    def run(self):
        p = self.b.pins
        clk = p.line("uo0")
        frame = None                                # bits of the frame being received
        while True:
            yield (lambda c=clk: p.line("uo0") != c)
            clk = p.line("uo0")
            if clk == 0:                            # falling edge: our turn to drive
                if self.tx_bits:
                    yield 2                         # output delay after the edge
                    self.driving = True
                    p.drive(0, self.tx_bits.pop(0), who="dev")
                elif self.driving:
                    self.driving = False
                    p.drive(0, 1, who="dev")
                continue
            d = p.line("uio0")                      # rising edge: sample
            if self.driving:
                want = (p.agents.get("dev", 0xFF)) & 1
                if d != want:
                    self.errors.append(f"collision at clock {self.b.cycle}")
                continue
            if frame is None:
                if d == 0:
                    frame = []
                continue
            frame.append(d)
            if len(frame) == 11:
                v = sum(x << i for i, x in enumerate(frame[:8]))
                if (sum(frame[:8]) + frame[8]) & 1:
                    self.errors.append(f"parity error on {v:#04x}")
                if frame[9] != 1 or frame[10] != 1:
                    self.errors.append(f"stop bit error on {v:#04x}")
                frame = None
                self._byte(v)


def test_avr_pdi(b):
    image, syms = src("blind/avr_pdi.setl", 0)
    tape = script()
    yield b.host.load_image(image)
    yield b.host.write_tape(0, tape)
    yield b.host.set_lanes(2)
    # lane 0: DATA open drain on uio0, BUSY on uo1; LSB first; CRC = parity
    yield b.host.config_crc(0, poly=0x0001, init=0)
    yield b.host.config_lane(0, start=syms["pdi"], msb=False,
                             outmap=[("uio0", "od", False), "uo1"], outinit=0b0011,
                             match=0x02, mask=0x02, ctrl=isa.CTRL_CRC)
    yield b.host.config_tape(0, pbase=0, lbase=0, ptr=0)
    # lane 1: PDI_CLK on uo0 (the target's RESET pin), idle high
    yield b.host.config_lane(1, start=syms["pdiclk"], ta=TA, outmap=["uo0"], outinit=1)
    dev = Xmega(b)
    b.spawn(dev.run(), "xmega")
    yield b.wait(400)
    t0 = b.cycle
    yield b.wait(200)                               # idle bus before the session
    yield b.host.run(0b11)
    while True:
        yield b.wait(4000)
        st = yield b.host.status(0)
        if st["event"]:
            break
        assert b.cycle - t0 < 3_000_000, "the session did not finish"
    yield b.wait(2000)

    assert not dev.errors, dev.errors
    key = list(NVM_KEY.to_bytes(8, "little"))
    sent = [0xC2, 0x07, 0xC1, 0x59, 0xE0, *key, 0x80, 0x80,
            0x6B, 0x90, 0x00, 0x00, 0x01, 0xA0, 0x02, 0x24,
            0x4C, 0xCA, 0x01, 0x00, 0x01, 0x43, 0x0C, 0xCF, 0x01, 0x00, 0x01, 0xC1, 0x00]
    assert dev.rx_bytes == sent, [hex(x) for x in dev.rx_bytes]
    assert dev.tx_bytes == [0x00, 0x02, 0x1E, 0x97, 0x4C, 0x00], dev.tx_bytes
    assert dev.mem[NVM_CMD] == 0x43 and dev.cs[1] == 0 and dev.cs[2] == 0x07
    st = yield b.host.status(0)
    got = yield b.host.pop(0, st["rx"])
    assert list(got) == [0x00, 0x02, 0x1E, 0x97, 0x4C, 0x00], list(got)

    # PDI_CLK: 1 MHz while the session runs, parked high (RESET released) after it
    clk = b.la.edges("uo0", t0)
    falls = [c for c, v in clk if v == 0]
    per = {falls[i + 1] - falls[i] for i in range(len(falls) - 1)}
    assert per == {2 * 2 * (TA + 1)}, per
    assert clk[-1][1] == 1 and b.pins.line("uo1") == 0
    # DATA changes only in the low half of PDI_CLK (never at a rising edge)
    rises = [c for c, v in clk if v == 1]
    for c, v in b.la.edges("uio0", t0)[1:]:
        assert all(abs(c - r) > 4 for r in rises), f"DATA moved at clock {c}, next to a rising edge"

    b.judge("avr_pdi", {"reset": "uo0", "data": "uio0"}, "avr_pdi:reset=reset:data=data",
            "avr_pdi=cmd-data",
            ["STCS ctrl 0x07", "STCS reset 0x59", "KEY 0x1289ab45cdd888ff",
             "LDCS status 0x00", "LDCS status 0x02", "ST ptr 0x01000090", "REPEAT 0x02",
             "LD *(ptr++) 0x1e 0x97 0x4c", "STS 0x010001ca 0x43", "LDS 0x010001cf 0x00",
             "STCS reset 0x00"],
            ns_per_cycle=NS, t0=t0)


TESTS = {"avr_pdi": test_avr_pdi}
