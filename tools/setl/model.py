"""Cycle-accurate golden model of the SETL 2 chip core (everything except the
host SPI shell).  The RTL is checked against this model cycle by cycle, so
this file *is* the executable specification.

SETL 2 runs eight lanes from one 512 x 64 record memory on the original
deterministic barrel, now 2, 4 or 8 slots wide (a lane fetches a record only in
its own slot, and the data is back before its next slot).  Lanes 0-3 are full
lanes and lanes 4-7 light lanes (no bit engine).  New:

    * a *bit engine*: a programmable serializer/deserializer that runs at the
      full clock rate (NRZ / NRZI / Manchester, bit stuffing, CRC at bit rate,
      DPLL clock recovery, sync-pattern hunt, SE0 / idle end of frame,
      external-clock mode, clock output), fed and drained by the state graph;
    * tape access: byte reads, writes and table lookups in a 2 KB tape SRAM,
      issued in the lane's own slot (so no stalls, as for records);
    * a CRC/LFSR of programmable width up to 32 bits;
    * a link: the lane's TX FIFO can be fed by any lane's RX FIFO.

Usage:
    chip = Chip()
    chip.load(image)                # dict addr -> 64-bit word (core A records)
    chip.write_reg(addr, val) ...   # same register map as the SPI host (page 0)
    for _ in range(n):
        uo, uio_out, uio_oe = chip.outputs()
        chip.step(ui_in, uio_in)
"""
from . import isa

# byte tags in the TX holding register: data (through the CRC), raw (not), clr
# (raw, and the CRC restarts from INIT at the start of this byte), crc (the next CRC byte)
TAG_DATA, TAG_RAW, TAG_CLR, TAG_CRC = 0, 1, 2, 3


class Fifo:
    DEPTH = 16

    def __init__(self, depth=16):
        self.DEPTH = depth
        self.q = []

    @property
    def level(self):
        return len(self.q)


def crc_step(crc, b, poly, left, width):
    mask = (1 << width) - 1
    if left:
        fb = ((crc >> (width - 1)) & 1) ^ b
        crc = (crc << 1) ^ (poly if fb else 0)
    else:
        fb = (crc & 1) ^ b
        crc = (crc >> 1) ^ (poly if fb else 0)
    return crc & mask


def run_step(ones, run_bit, b, runlen, any_pol):
    """The ones/identical-run counter after one more bit `b`."""
    if not runlen:
        return ones, run_bit
    if any_pol:
        if ones == 0 or b != run_bit:
            return 1, b
        return min(ones + 1, 15), run_bit
    return (min(ones + 1, 15) if b else 0), run_bit


def bit(v, i):
    return (v >> (i & 31)) & 1


class Engine:
    """Per-lane bit engine: configuration and dynamic state."""

    DYN = ("active", "ph", "S", "sc", "stag", "H", "hv", "htag", "line", "mbit", "eopph",
           "D", "dc", "DH", "dhv", "W", "synced", "prevlvl", "qc", "crc_on", "bytecnt", "eop")

    def __init__(self):
        # configuration (host registers; EN/RX/STUFF are also written by lane ops)
        self.ctrl = 0
        self.ctrl2 = 0
        self.per = 0
        self.isel = 0
        self.csel = 0
        self.sync = 0
        self.smask = 0
        self.crcskip = 0
        self.idle = 0
        # sticky status
        self.ovr = 0
        self.serr = 0
        # input history: tracks the inputs every clock, enabled or not
        self.rlast = 0
        self.clast = 0
        # derived from PER one clock late (registered in the RTL)
        self.mid = 0     # (PER + 1) >> 1: Manchester TX mid-bit
        self.ign = 0     # 3/4 bit - 1: Manchester RX ignore window
        self.reset(0)

    def reset(self, idle_lvl):
        self.active = 0
        self.ph = 0
        self.S = 0
        self.sc = 0
        self.stag = 0
        self.H = 0
        self.hv = 0
        self.htag = 0
        self.line = idle_lvl
        self.mbit = 0
        self.eopph = 0
        self.D = 0
        self.dc = 0
        self.DH = 0
        self.dhv = 0
        self.W = 0
        self.synced = 0
        self.prevlvl = 0
        self.qc = 0
        self.crc_on = 0
        self.bytecnt = 0
        self.eop = 0

    @property
    def en(self):
        return self.ctrl & isa.BE_EN

    @property
    def rx(self):
        return (self.ctrl >> 1) & 1

    def brdy(self):
        if not self.en:
            return 0
        return self.dhv if self.rx else 1 - self.hv

    def bend(self):
        if not self.en:
            return 0
        return self.eop if self.rx else int(not self.active and not self.hv)

    def slots(self, slot_val):
        """Effective output slots (the engine overrides slots 0 and 1 in TX)."""
        if not self.en or self.rx:
            return slot_val
        se0 = self.eopph in (1, 2)
        s0 = 0 if se0 else self.line
        v = (slot_val & ~1) | s0
        if self.ctrl & isa.BE_DIFF:
            s1 = 0 if se0 else 1 - self.line
            v = (v & ~2) | (s1 << 1)
        elif self.ctrl2 & isa.BE2_CLKOUT:
            ck = int(bool(self.active) and (self.ctrl2 & 3) == 0 and self.ph <= (self.per >> 1))
            v = (v & ~2) | (ck << 1)
        return v


class Lane:
    def __init__(self, idx):
        self.idx = idx          # global lane number 0-7
        # lanes 0-3 are full lanes: a bit engine, a CRC of up to 32 bits, an 8-deep
        # TX and a 16-deep RX FIFO.  Lanes 4-7 are light: state graph, tape and
        # links, a 16-bit CRC, 4-deep FIFOs (they run in 8-lane mode).
        self.full = idx < 4
        # config
        self.msb = 0
        self.ctrl = 0
        self.poly = 0
        self.crc_init = 0
        self.crc_res = 0
        self.crcw = 15
        self.crc = 0
        self.crc_hold = 0
        self.ones = 0
        self.run_bit = 0
        self.start = 0
        self.div = 0
        self.ta = 0
        self.tb = 0
        self.omap = [isa.OMAP_NONE] * 4
        self.outinit = 0xF
        self.match = 0
        self.mask = 0
        self.link = 0
        self.pbase = 0
        self.lbase = 0
        self.ptr = 0
        # state
        self.rec = 0
        self.pc = 0
        self.valid = False
        self.pending = False
        self.first = False
        self.last = 0
        self.timer = 0
        self.cnt = 0
        self.sr = 0
        self.dcnt = 0
        self.slot_val = 0xF
        self.flag = 0
        self.sw = 0          # stopwatch: counts ticks, saturates at 0xFFFF
        self.tdat = 0        # tape read data waiting for the next tick
        self.tload = 0
        self.tx = Fifo(8 if self.full else 4)
        self.rx = Fifo(16 if self.full else 4)
        self.event = 0
        self.ovf = 0
        self.be = Engine()

    def restart(self):
        self.pc = self.start
        self.valid = self.pending = self.first = False
        self.last = 0
        self.timer = self.cnt = self.sr = self.dcnt = 0
        self.slot_val = self.outinit
        self.flag = 0
        self.sw = 0
        self.ones = 0
        self.crc_hold = 0
        self.run_bit = 0
        self.tload = 0

    @property
    def width(self):
        return self.crcw + 1


def cond_value(sel, c):
    return [
        1,
        c["timer0"],
        c["cnt0"],
        c["txready"],
        c["rxfull"],
        c["pin"],
        c["rise"],
        c["fall"],
        c["rise"] | c["fall"],
        c["rise"] | c["fall"] | c["timer0"],
        c["match"],
        c["bit"],
        c["hflag"],
        c["crcok"],
        c["ones"],
        0,
    ][sel]


SER_TAG = {0x20: TAG_DATA, 0x21: TAG_RAW, 0x22: TAG_CLR, 0x23: TAG_CRC, 0x24: TAG_DATA, 0x25: TAG_RAW,
           0x26: TAG_CLR}


class Core:
    def __init__(self, cid=0):
        self.cid = cid
        self.mem = [0] * isa.NWORDS
        self.tape = bytearray(isa.TAPE_BYTES)
        self.lanes = [Lane(i) for i in range(isa.NLANES_ALL)]
        self.mode4 = 0
        self.mode8 = 0
        self.run = 0
        self.hflag = 0
        self.slot = 0
        self.rd_valid = False
        self.rd_lane = 0
        self.dout = 0
        self.t_valid = False     # tape read data returns to a lane next clock
        self.t_lane = 0
        self.t_dout = 0


class Chip:
    def __init__(self):
        self.cores = [Core(0)]
        self.lanes = self.cores[0].lanes
        self.s1 = 0  # {uio, ui} first sync stage (16 bits)
        self.s2 = 0
        self.cycle = 0
        self.uo_q = 0       # registered pins (uo is also read back into the lanes)
        self.uio_q = 0
        self.oe_q = 0
        self._writes = []
        self._mem_writes = []
        self._cfg_writes = []
        self._host_pop = None
        self.cov = {}  # coverage counters (informational)

    # legacy single-core view (core A)
    @property
    def mem(self):
        return self.cores[0].mem

    @property
    def slot(self):
        return self.cores[0].slot

    @slot.setter
    def slot(self, v):
        self.cores[0].slot = v

    @property
    def mode4(self):
        return self.cores[0].mode4

    @property
    def run(self):
        return self.cores[0].run

    # ---------------------------------------------------------------- host
    def load(self, image, core=0):
        for a, w in image.items():
            self.cores[core].mem[a] = w

    def write_reg(self, addr, val, page=0):
        """Host register write.  Queued and applied at the clock edge that
        ends the current cycle (same as the RTL strobe)."""
        self._writes.append((page, addr, val & 0xFF))

    def write_mem_byte(self, byte_addr, val, page=0):
        """Host memory byte write, applied at the end of the current cycle.
        Page 0: records; page 2: tape."""
        self._mem_writes.append((page, byte_addr, val & 0xFF))

    def _apply_write(self, page, addr, val):
        if page in (isa.PAGE_A, isa.PAGE_B):
            self._apply_core_write(self.cores[0], page, addr, val)
        elif page == isa.PAGE_X:
            self._apply_x_write(addr, val)

    def _apply_core_write(self, C, grp, addr, val):
        """Pages 0 and 1: the original register map, of lanes 0-3 and of lanes 4-7."""
        if addr < 0x40:
            L = C.lanes[4 * grp + (addr >> 4)]
            r = addr & 0xF
            if r == isa.R_CTRL:
                L.msb = val & 1
                L.ctrl = val
            elif r == isa.R_START_LO:
                L.start = (L.start & 0x100) | val
            elif r == isa.R_START_HI:
                L.start = (L.start & 0xFF) | ((val & 1) << 8)
            elif r == isa.R_DIV:
                L.div = val
            elif r == isa.R_TA_LO:
                L.ta = (L.ta & 0xFF00) | val
            elif r == isa.R_TA_HI:
                L.ta = (L.ta & 0xFF) | (val << 8)
            elif r == isa.R_TB_LO:
                L.tb = (L.tb & 0xFF00) | val
            elif r == isa.R_TB_HI:
                L.tb = (L.tb & 0xFF) | (val << 8)
            elif isa.R_OMAP0 <= r < isa.R_OMAP0 + 4:
                L.omap[r - isa.R_OMAP0] = val & 0xFF
            elif r == isa.R_OUTINIT:
                L.outinit = val & 0xF
                if not (C.run >> L.idx) & 1:   # a stopped lane drives it at once
                    L.slot_val = val & 0xF
            elif r == isa.R_MATCH:
                L.match = val
            elif r == isa.R_MASK:
                L.mask = val
            elif r == isa.R_FIFO:
                self._host_push = (L.idx, val)
        elif addr == isa.G_CTRL:
            if grp == 0:
                self._cfg_writes.append(val & 3)  # slot sequencing uses the old mode this cycle
        elif addr == isa.G_RUN:
            cur = C.run if self._host_run is None else self._host_run
            self._host_run = (cur & ~(0xF << 4 * grp)) | ((val & 0xF) << 4 * grp)
        elif addr == isa.G_HFLAG:
            C.hflag = (C.hflag & ~(0xF << 4 * grp)) | ((val & 0xF) << 4 * grp)
        elif isa.G_STATUS <= addr < isa.G_STATUS + 4:
            L = C.lanes[4 * grp + addr - isa.G_STATUS]
            self._host_clr = (L.idx, val)
        elif isa.G_CRC <= addr < isa.G_CRC + 32:
            L = C.lanes[4 * grp + ((addr - isa.G_CRC) >> 3)]
            r = addr & 7
            name = ("poly", "crc_init", "crc_res", "crc")[r >> 1]
            sh = 8 * (r & 1)
            if name == "crc":
                self._host_crc = (L.idx, sh, val)   # one byte, after the lane's own update
            else:
                cur = getattr(L, name)
                setattr(L, name, (cur & ~(0xFF << sh)) | (val << sh))

    def _apply_x_write(self, addr, val):
        if addr < 0x80:
            L = self.lanes[addr >> 4]
            E = L.be
            r = addr & 0xF
            if not L.full and r not in (isa.X_LINK, isa.X_TAPE, isa.X_PTR_LO, isa.X_PTR_HI):
                return                       # a light lane has no engine and a 16-bit CRC
            if r == isa.X_BE_CTRL:
                self._host_bectrl = (L.idx, val)
            elif r == isa.X_BE_CTRL2:
                E.ctrl2 = val
            elif r == isa.X_BE_PER_LO:
                E.per = (E.per & 0xFF00) | val
            elif r == isa.X_BE_PER_HI:
                E.per = (E.per & 0xFF) | (val << 8)
            elif r == isa.X_BE_ISEL:
                E.isel = val & 0x1F
            elif r == isa.X_BE_CSEL:
                E.csel = val & 0x1F
            elif r == isa.X_BE_SYNC:
                E.sync = val
            elif r == isa.X_BE_SMASK:
                E.smask = val
            elif r == isa.X_BE_CRCSKIP:
                E.crcskip = val & 0xF
            elif r == isa.X_BE_IDLE:
                E.idle = val
            elif r == isa.X_LINK:
                L.link = val & 0xF
            elif r == isa.X_TAPE:
                L.pbase = val & 7
                L.lbase = (val >> 4) & 7
            elif r == isa.X_PTR_LO:
                self._host_ptr = (L.idx, 0, val)
            elif r == isa.X_PTR_HI:
                self._host_ptr = (L.idx, 1, val)
            elif r == isa.X_CRCW:
                L.crcw = val & 0x1F
            elif r == isa.X_BE_STAT:
                self._host_bclr = (L.idx, val)
        elif addr < 0xC0:
            L = self.lanes[(addr - 0x80) >> 3]
            r = addr & 7
            if not L.full:
                return
            name = ("poly", "crc_init", "crc_res", "crc")[r >> 1]
            sh = 16 + 8 * (r & 1)
            if name == "crc":
                self._host_crc = (L.idx, sh, val)
            else:
                cur = getattr(L, name)
                setattr(L, name, (cur & ~(0xFF << sh)) | (val << sh))
        elif addr == isa.X_RUNALL:
            self._host_run = val & 0xFF
        elif addr == isa.X_MODE:
            self._cfg_writes.append(val & 3)

    # ------------------------------------------------------------- outputs
    def outputs(self):
        """The pins: (uo[6:0], uio_out, uio_oe), registered one clock after the router."""
        return self.uo_q, self.uio_q, self.oe_q

    def route(self):
        """Combinational pin-router output (what the pin registers load)."""
        uo = 0
        uio_out = 0
        uio_oe = 0
        for L in self.lanes:
            sv = L.be.slots(L.slot_val)
            for k in range(4):
                m = L.omap[k]
                pin = m & 0x1F
                od = (m >> 5) & 1
                inv = (m >> 6) & 1
                v = ((sv >> k) & 1) ^ inv
                if pin <= 6:
                    uo |= v << pin
                elif 8 <= pin <= 15:
                    b = pin - 8
                    if m & isa.OMAP_OE:
                        # tri-state: slot k+1 enables the driver; with OD also set, slot 3 does
                        en_slot = 3 if od else (k + 1) % 4
                        uio_out |= v << b
                        uio_oe |= ((sv >> en_slot) & 1) << b
                    elif od:
                        uio_oe |= (1 - v) << b
                    else:
                        uio_out |= v << b
                        uio_oe |= 1 << b
        return uo, uio_out, uio_oe

    def in_vec(self, L):
        # the chip's own outputs are read back one clock late (registered), so
        # the pin router is not on the lane's critical path
        v = self.s2 & 0xFFFF
        v |= (self.uo_q & 0x7F) << 16
        v |= self.lanes[L.idx ^ 4].flag << 23
        for M in self.lanes[L.idx & 4:(L.idx & 4) + 4]:
            v |= M.flag << (24 + (M.idx & 3))
        v |= L.be.brdy() << 28
        v |= L.be.bend() << 29
        v |= 1 << 31
        return v

    # ---------------------------------------------------------------- step
    def step(self, ui_in=0, uio_in=0):
        invecs = [self.in_vec(L) for L in self.lanes]
        pre = [(L.be.en, (L.be.ctrl2 >> 3) & 1) for L in self.lanes]
        pre_per = [L.be.per for L in self.lanes]
        uo_now, uio_now, oe_now = self.route()
        updates = []
        mem_reqs = [None, None]   # per core: (lane, addr)
        tape_reqs = [None, None]  # per core: (lane, byte_addr, we, data)

        for C in self.cores:
            nl = 8 if C.mode8 else 4 if C.mode4 else 2
            for L in C.lanes:
                u = {}
                p = L.idx
                me = (C.slot == p) and p < nl
                runbit = (C.run >> p) & 1
                if C.rd_valid and C.rd_lane == p and L.pending:
                    u.update(rec=C.dout, valid=True, pending=False, first=True)
                if C.t_valid and C.t_lane == p:
                    u.update(tdat=C.t_dout, tload=1)
                if me and runbit and not L.valid and not L.pending:
                    mem_reqs[C.cid] = (p, L.pc)
                    u.update(pending=True)
                elif me and runbit and L.valid and not L.pending:
                    if L.dcnt != 0:
                        u.update(dcnt=L.dcnt - 1)
                    else:
                        u.update(dcnt=L.div)
                        req, treq = self._tick(C, L, invecs[L.idx], u)
                        if req is not None:
                            mem_reqs[C.cid] = (p, req)
                        if treq is not None:
                            tape_reqs[C.cid] = (p,) + treq
                updates.append(u)

        # bit engines: every clock, on top of this clock's lane actions
        for L, u in zip(self.lanes, updates):
            self._engine(L, invecs[L.idx], u)

        # host register writes (they take effect at the end of this clock)
        self._host_push = self._host_clr = self._host_crc = None
        self._host_ptr = self._host_bclr = self._host_bectrl = None
        self._host_run = None
        writes, self._writes = self._writes, []
        for pg, a, v in writes:
            self._apply_write(pg, a, v)
        hp, hclr, hrun = self._host_push, self._host_clr, self._host_run
        hpop, self._host_pop = self._host_pop, None
        hcrc, hptr, hbclr, hbectrl = self._host_crc, self._host_ptr, self._host_bclr, self._host_bectrl

        # links: a lane's TX FIFO fed from another lane's RX FIFO (one byte a clock;
        # if several lanes name the same source, the lowest-numbered one gets it)
        link_moves = []
        taken = set()
        for L in self.lanes:
            if not L.link & 8:
                continue
            S = self.lanes[L.link & 7]
            if S.idx in taken or not S.rx.q or len(L.tx.q) >= L.tx.DEPTH:
                continue
            if (hp is not None and hp[0] == L.idx) or (hpop is not None and hpop == S.idx):
                continue
            taken.add(S.idx)
            link_moves.append((S, L, S.rx.q[0]))

        # commit lane updates
        for L, u in zip(self.lanes, updates):
            pop = u.pop("_pop", False)
            push = u.pop("_push", None)
            ev = u.pop("_event", False)
            ovf = u.pop("_ovf", False)
            ctrl_op = u.pop("_bectrl", None)
            ptr = u.pop("_ptr", None)
            eng = u.pop("_eng", {})
            set_ovr = eng.pop("_set_ovr", False)
            set_serr = eng.pop("_set_serr", False)
            if "_ta" in u:
                L.ta = u.pop("_ta")
            if "_tb" in u:
                L.tb = u.pop("_tb")
            for k, v in u.items():
                setattr(L, k, v)
            if ptr is not None:
                L.ptr = ptr
            for k, v in eng.items():
                setattr(L.be, k, v)
            if hbectrl is not None and hbectrl[0] == L.idx:
                L.be.ctrl = hbectrl[1]
            if ctrl_op is not None:          # a lane op wins over a host write
                L.be.ctrl = ctrl_op
            if pop:
                L.tx.q.pop(0)
            if push is not None:
                L.rx.q.append(push)
            if ev:
                L.event = 1
            if ovf:
                L.ovf = 1
            if hcrc is not None and hcrc[0] == L.idx:
                sh = hcrc[1]
                L.crc = (L.crc & ~(0xFF << sh)) | (hcrc[2] << sh)
            if hptr is not None and hptr[0] == L.idx:
                if hptr[1]:
                    L.ptr = (L.ptr & 0xFF) | ((hptr[2] & 7) << 8)
                else:
                    L.ptr = (L.ptr & 0x700) | hptr[2]
            if set_ovr:
                L.be.ovr = 1
            elif hbclr is not None and hbclr[0] == L.idx and hbclr[1] & 0x08:
                L.be.ovr = 0
            if set_serr:
                L.be.serr = 1
            elif hbclr is not None and hbclr[0] == L.idx and hbclr[1] & 0x10:
                L.be.serr = 0
            if hp is not None and hp[0] == L.idx and len(L.tx.q) < L.tx.DEPTH:
                L.tx.q.append(hp[1])
            if hpop is not None and hpop == L.idx and L.rx.q:
                L.rx.q.pop(0)
            if hclr is not None and hclr[0] == L.idx:
                if hclr[1] & 0x40 and not ev:
                    L.event = 0
                if hclr[1] & 0x80 and not ovf:
                    L.ovf = 0
        for S, L, b in link_moves:
            S.rx.q.pop(0)
            L.tx.q.append(b)
        for L, (en0, idle0), per in zip(self.lanes, pre, pre_per):
            if not en0:                  # a disabled engine is held in reset
                L.be.reset(idle0)
            if L.full:
                L.be.mid = (per + 1) >> 1
                L.be.ign = max((((per + 1) * 3) >> 2) - 1, 0)
            L.be.rlast = bit(invecs[L.idx], L.be.isel)   # input history, every clock
            L.be.clast = bit(invecs[L.idx], L.be.csel)

        # memory pipelines
        for C in self.cores:
            r = mem_reqs[C.cid]
            if r is not None:
                C.rd_valid, C.rd_lane = True, r[0]
                C.dout = C.mem[r[1]]
            else:
                C.rd_valid = False
            t = tape_reqs[C.cid]
            if t is not None and not t[2]:
                C.t_valid, C.t_lane = True, t[0]
                C.t_dout = C.tape[t[1]]
            else:
                C.t_valid = False
            if t is not None and t[2]:
                C.tape[t[1]] = t[3]

        C = self.cores[0]
        if hrun is not None:
            for L in C.lanes:
                if (hrun >> L.idx) & 1 and not (C.run >> L.idx) & 1:
                    L.restart()
                    L.be.reset((L.be.ctrl2 >> 3) & 1)
            C.run = hrun

        C.slot = (C.slot + 1) & 7 if C.mode8 else (C.slot + 1) & 3 if C.mode4 else (C.slot ^ 1) & 1
        for v in self._cfg_writes:
            C.mode4, C.mode8 = v & 1, (v >> 1) & 1
        self._cfg_writes = []
        for pg, ba, v in self._mem_writes:
            if pg == isa.MPAGE_REC:
                sh = (7 - (ba & 7)) * 8
                w = (ba >> 3) & (isa.NWORDS - 1)
                m = C.mem
                m[w] = (m[w] & ~(0xFF << sh)) | (v << sh)
            elif pg == isa.MPAGE_TAPE:
                C.tape[ba & (isa.TAPE_BYTES - 1)] = v
        self._mem_writes = []
        self.uo_q = uo_now & 0x7F
        self.uio_q = uio_now
        self.oe_q = oe_now
        self.s2 = self.s1
        self.s1 = (ui_in & 0xFF) | ((uio_in & 0xFF) << 8)
        self.cycle += 1

    def host_pop(self, lane):
        """Pop the RX FIFO (side effect of a host FIFO read); returns the head."""
        L = self.lanes[lane]
        head = L.rx.q[0] if L.rx.q else 0
        self._host_pop = lane
        return head

    # ---------------------------------------------------------------- lane
    def _tick(self, C, L, invec, u):
        f = isa.unpack(L.rec)
        act = L.first
        cur = (invec >> f["isel"]) & 1
        E = L.be

        tx_avail = len(L.tx.q) != 0
        ld = act and f["fifo"] == isa.FIFO_LDI
        special = ld and (f["imm"] >> 8) & 1
        sp = f["imm"] & 0xFF if special else -1
        ser = special and 0x20 <= sp <= 0x26
        ser_pop = special and sp in (0x24, 0x25, 0x26)
        ser_ok = ser and bool(E.en) and not E.rx and not E.hv and (tx_avail or not ser_pop)
        des = special and sp in (0x28, 0x29, 0x2A)
        des_push = special and sp == 0x29
        pop = (act and f["fifo"] == isa.FIFO_POP and tx_avail) or (ser_pop and ser_ok)
        push_req = (act and f["fifo"] == isa.FIFO_PUSH) or des_push
        push_ok = push_req and len(L.rx.q) < L.rx.DEPTH

        # SR pipeline inside one tick: (tape data) -> load (pop/ld/special) -> out bit -> shift
        if act and f["fifo"] == isa.FIFO_POP and tx_avail:
            sr0 = L.tx.q[0]
        elif ld and not special:
            sr0 = f["imm"] & 0xFF
        elif sp in (0, 1, 6, 7):
            sr0 = (L.crc >> (8 * {0: 0, 1: 1, 6: 2, 7: 3}[sp])) & 0xFF
        elif sp in (4, 5, 0x0E, 0x0F):
            sr0 = (~L.crc >> (8 * {4: 0, 5: 1, 0x0E: 2, 0x0F: 3}[sp])) & 0xFF
        elif sp == 0x16:
            sr0 = L.cnt
        elif sp == 0x28:
            sr0 = E.DH
        else:
            sr0 = L.tdat if L.tload else L.sr
        outbit = (sr0 >> 7) & 1 if L.msb else sr0 & 1
        if L.msb:
            shifted = ((sr0 << 1) & 0xFF) | cur
        else:
            shifted = (sr0 >> 1) | (cur << 7)
        sr_n = shifted if (act and f["sh"]) else sr0

        # CRC / ones-run assist (fed on every shift by the out bit or the in bit);
        # while the bit engine is on, it owns them instead
        did_shift = act and f["sh"] and not E.en
        b = cur if L.ctrl & isa.CTRL_CRC_IN else outbit
        crc_n = L.crc_init if sp == 2 else L.crc
        hold_n = 0 if sp == 2 else (1 if sp in (4, 5, 0x0E, 0x0F) else L.crc_hold)
        if did_shift and L.ctrl & isa.CTRL_CRC and not hold_n:
            crc_n = crc_step(crc_n, b, L.poly, L.ctrl & isa.CTRL_CRC_LEFT, L.width)
        # run counter: `ones clr` accounts for an inserted stuff bit of the
        # opposite polarity (USB: a 0 ends the run of 1s; CAN: it starts a run of 1)
        runlen = (L.ctrl >> 4) & 7
        any_pol = (L.ctrl >> 7) & 1
        if sp == 3:
            ones_n, rb_n = (1 if any_pol else 0), 1 - L.run_bit
        else:
            ones_n, rb_n = L.ones, L.run_bit
        if did_shift:
            ones_n, rb_n = run_step(ones_n, rb_n, b, runlen, any_pol)

        cnt_n = L.cnt
        if act:
            if f["cnt"] == isa.CNT_DEC:
                cnt_n = (L.cnt - 1) & 0xFF
            elif f["cnt"] == isa.CNT_LDI:
                cnt_n = f["imm"] & 0xFF
            elif f["cnt"] == isa.CNT_INC:
                cnt_n = (L.cnt + 1) & 0xFF
        if sp == 0x15:
            cnt_n = sr_n

        if act and f["tmr"] != isa.TMR_NONE:
            timer_n = {isa.TMR_TA: L.ta, isa.TMR_TB: L.tb, isa.TMR_IMM: f["imm"]}[f["tmr"]]
        else:
            timer_n = L.timer - 1 if L.timer else 0

        slot_n = L.slot_val
        if act:
            slot_n = (slot_n & ~f["omask"] | (f["oval"] & f["omask"])) & 0xF
            if f["sout_en"]:
                k = f["sout"]
                slot_n = (slot_n & ~(1 << k)) | (outbit << k)
        flag_n = L.flag
        if act and f["flag"] == isa.FLAG_SET:
            flag_n = 1
        elif act and f["flag"] == isa.FLAG_CLR:
            flag_n = 0

        c = {
            "timer0": int(timer_n == 0),
            "cnt0": int(cnt_n == 0),
            "txready": int(len(L.tx.q) - int(pop) != 0),
            "rxfull": int(len(L.rx.q) + int(push_ok) == L.rx.DEPTH),
            "pin": cur,
            "rise": int((not L.first) and L.last == 0 and cur == 1),
            "fall": int((not L.first) and L.last == 1 and cur == 0),
            "match": int(((sr_n ^ L.match) & L.mask) == 0),
            "bit": (sr_n >> 7) & 1 if L.msb else sr_n & 1,
            "hflag": (C.hflag >> L.idx) & 1,
            "crcok": int(crc_n == L.crc_res),
            "ones": int(runlen != 0 and ones_n == runlen),
        }
        cv = self.cov
        cv["tick"] = cv.get("tick", 0) + 1
        if act:
            cv["entry"] = cv.get("entry", 0) + 1
            for k in ("sh", "sout_en"):
                if f[k]:
                    cv[k] = cv.get(k, 0) + 1
            for k in ("fifo", "cnt", "tmr", "flag"):
                if f[k]:
                    cv[f"{k}{f[k]}"] = cv.get(f"{k}{f[k]}", 0) + 1
            if special:
                cv[f"sp{sp:02x}"] = cv.get(f"sp{sp:02x}", 0) + 1
        if not L.first and (c["rise"] or c["fall"]):
            cv["edge"] = cv.get("edge", 0) + 1
        wait = cond_value(f["w_sel"], c) ^ f["w_inv"]
        if wait:
            k = f"exit_w{f['w_sel']}"
            cv[k] = cv.get(k, 0) + 1
        br = cond_value(f["b_sel"], c) ^ f["b_inv"]
        nxt = f["t1"] if br else f["t0"]

        # stopwatch and the timing-learning ops (they write the lane's TA/TB registers)
        if act and f["xop"] == isa.XOP_SWCLR:
            sw_n = 0
        else:
            sw_n = min(L.sw + 1, 0xFFFF)
        if act and f["xop"] == isa.XOP_TASW:
            u["_ta"] = L.sw
        elif act and f["xop"] == isa.XOP_TBSW:
            u["_tb"] = (L.sw + (L.sw >> 1)) & 0xFFFF

        u.update(sr=sr_n, cnt=cnt_n, timer=timer_n, slot_val=slot_n, flag=flag_n, last=cur, sw=sw_n,
                 crc=crc_n, ones=ones_n, crc_hold=hold_n, run_bit=rb_n, tload=0)
        if pop:
            u["_pop"] = True
        if push_req and not push_ok:
            self.cov["rx_overflow"] = self.cov.get("rx_overflow", 0) + 1
        if push_ok:
            u["_push"] = E.DH if des_push else sr_n
        if push_req and not push_ok:
            u["_ovf"] = True
        if act and f["flag"] == isa.FLAG_EVENT:
            u["_event"] = True

        # tape: at most one access per tick, in the lane's own slot
        treq = None
        tmask = isa.TAPE_BYTES - 1
        if sp == 0x10:
            treq = (L.ptr, 0, 0)
            u["_ptr"] = (L.ptr + 1) & tmask
        elif sp == 0x11:
            treq = (L.ptr, 1, sr_n)
            u["_ptr"] = (L.ptr + 1) & tmask
        elif sp == 0x2A:
            treq = (L.ptr, 1, E.DH)
            u["_ptr"] = (L.ptr + 1) & tmask
        elif sp == 0x14:
            treq = ((L.lbase << 8) | sr_n, 0, 0)
        elif sp == 0x12:
            u["_ptr"] = (L.pbase << 8) | sr_n
        elif sp == 0x13:
            u["_ptr"] = L.pbase << 8

        # bit engine hand-offs (the engine step applies them, see _engine)
        if ser:
            u["_ser"] = (ser_ok, L.tx.q[0] if ser_pop and tx_avail else sr_n, SER_TAG[sp])
        if des:
            u["_des"] = True
        if special and 0x30 <= sp <= 0x35 and L.full:
            ctrl = E.ctrl
            if sp == 0x30:
                ctrl |= isa.BE_EN
            elif sp == 0x31:
                ctrl &= ~isa.BE_EN
            elif sp == 0x32:
                ctrl |= isa.BE_STUFF
            elif sp == 0x33:
                ctrl &= ~isa.BE_STUFF
            elif sp == 0x34:
                ctrl |= isa.BE_RX
            else:
                ctrl &= ~isa.BE_RX
            u["_bectrl"] = ctrl & 0xFF

        req = None
        if wait:
            # every exit fetches, even back into the same state: the record
            # returns before the lane's next slot, so the pins cannot tell, and
            # the fetch path needs no next-state comparison
            u.update(first=False, valid=False, pending=True, pc=nxt)
            req = nxt
        else:
            u["first"] = False
        return req, treq

    # ---------------------------------------------------------- bit engine
    def _engine(self, L, invec, u):
        """One clock of the lane's bit engine.  While the engine is on it owns
        the lane's CRC and run counter: it starts from their register values,
        and its result replaces whatever the lane's tick did to them."""
        E = L.be
        ser = u.pop("_ser", None)
        des = u.pop("_des", False)
        g = {}
        if ser is not None and not ser[0] and L.full:
            g["_set_ovr"] = True              # `ser` with the holding register full: dropped
        if not E.en:
            u["_eng"] = g
            return
        crc, hold, ones, rb = L.crc, L.crc_hold, L.ones, L.run_bit
        runlen = (L.ctrl >> 4) & 7
        any_pol = (L.ctrl >> 7) & 1
        crc_en = L.ctrl & isa.CTRL_CRC
        left = L.ctrl & isa.CTRL_CRC_LEFT
        W = L.width
        stuff = (E.ctrl & isa.BE_STUFF) and runlen
        code = (E.ctrl >> 2) & 3
        clk = E.ctrl2 & 3
        idle_lvl = (E.ctrl2 >> 3) & 1
        msb = L.msb

        if not E.rx:
            active, ph, S, sc, stag = E.active, E.ph, E.S, E.sc, E.stag
            hv, H, htag = E.hv, E.H, E.htag
            line, mbit, eopph = E.line, E.mbit, E.eopph
            if clk:
                cin = bit(invec, E.csel)
                cedge = (cin and not E.clast) if clk == 1 else (E.clast and not cin)
                strobe = bool((hv and not active) or (active and cedge))
            elif not active:
                strobe = bool(hv)
                ph = 0
            elif ph == 0:
                strobe = True
            else:
                strobe = False
                if code == 2 and ph == E.mid:
                    line = mbit
                ph -= 1
            if strobe:
                ph = E.per if not clk else 0
                bv = None
                if eopph == 1:
                    eopph = 2
                elif eopph == 2:
                    eopph = 3
                    line = idle_lvl
                elif eopph == 3:
                    eopph = 0
                    active = 0
                    line = idle_lvl
                elif stuff and ones == runlen:
                    bv = (1 - rb) if any_pol else 0
                    ones, rb = (1 if any_pol else 0), bv
                elif sc > 0 or hv:
                    if sc == 0:
                        S, stag, sc, hv = H, htag, 8, 0
                        if stag == TAG_CLR:
                            crc = L.crc_init
                        elif stag == TAG_CRC:
                            if left:          # top byte of the 8/16/24/32-bit register
                                S = (crc >> (8 * (L.crcw >> 3))) & 0xFF
                                crc = (crc << 8) & ((1 << W) - 1)
                            else:
                                S = crc & 0xFF
                                crc = crc >> 8
                            if E.ctrl2 & isa.BE2_CRCINV:
                                S ^= 0xFF
                    if msb:
                        bv, S = (S >> 7) & 1, (S << 1) & 0xFF
                    else:
                        bv, S = S & 1, S >> 1
                    sc -= 1
                    if stag == TAG_DATA and crc_en and not hold:
                        crc = crc_step(crc, bv, L.poly, left, W)
                    ones, rb = run_step(ones, rb, bv, runlen, any_pol)
                elif active and E.ctrl & isa.BE_SE0 and not clk:
                    eopph = 1
                else:
                    active = 0
                    line = idle_lvl
                if bv is not None:
                    active, mbit = 1, bv
                    if code == 0:
                        line = bv
                    elif code == 1:
                        line = line if bv else 1 - line
                    else:
                        line = 1 - bv
            if ser is not None and ser[0]:
                hv, H, htag = 1, ser[1], ser[2]
            g.update(active=active, ph=ph, S=S, sc=sc, stag=stag, hv=hv, H=H, htag=htag,
                     line=line, mbit=mbit, eopph=eopph)
        else:
            active, ph, D, dc, DH, dhv = E.active, E.ph, E.D, E.dc, E.DH, E.dhv
            Wd, synced, prevlvl, qc = E.W, E.synced, E.prevlvl, E.qc
            crc_on, bytecnt, eop = E.crc_on, E.bytecnt, E.eop
            inb = bit(invec, E.isel)
            inb2 = bit(invec, E.isel + 1)
            hunt = E.ctrl & isa.BE_HUNT
            bv = None
            if clk:
                cin = bit(invec, E.csel)
                cedge = (cin and not E.clast) if clk == 1 else (E.clast and not cin)
                if cedge:
                    active = 1
                    bv = inb
            elif not eop:
                edge = inb != E.rlast
                if E.ctrl & isa.BE_SE0 and active and not inb and not inb2:
                    eop, active = 1, 0
                else:
                    if active:
                        qc = 0 if edge else min(qc + 1, 4095)
                        if E.idle and (qc >> 4) >= E.idle:
                            eop, active = 1, 0
                    if not eop:
                        if code != 2:
                            if not active:
                                if edge:
                                    active, ph, prevlvl, qc = 1, E.per >> 1, E.rlast, 0
                            elif edge:
                                ph = E.per >> 1
                            elif ph == 0:
                                ph = E.per
                                bv = inb if code == 0 else int(inb == prevlvl)
                                prevlvl = inb
                            else:
                                ph -= 1
                        else:
                            ign = E.ign
                            if not active:
                                if edge:
                                    active, ph, qc = 1, ign, 0
                                    bv = inb
                            elif edge and ph == 0:
                                ph = ign
                                bv = inb
                            elif ph > 0:
                                ph -= 1
            if des:
                dhv = 0
            if bv is not None:
                if stuff and ones == runlen:
                    if bv != ((1 - rb) if any_pol else 0):
                        g["_set_serr"] = True
                    ones, rb = (1 if any_pol else 0), bv
                else:
                    ones, rb = run_step(ones, rb, bv, runlen, any_pol)
                    if (crc_on or not (hunt or E.crcskip)) and crc_en and not hold:
                        crc = crc_step(crc, bv, L.poly, left, W)
                    if hunt and not synced:
                        Wd = ((Wd << 1) | bv) & 0xFF if msb else (Wd >> 1) | (bv << 7)
                        if ((Wd ^ E.sync) & E.smask) == 0:
                            synced, dc, bytecnt = 1, 0, 0
                            if E.crcskip == 0:
                                crc, crc_on = L.crc_init, 1
                    else:
                        D = ((D << 1) | bv) & 0xFF if msb else (D >> 1) | (bv << 7)
                        dc += 1
                        if dc == 8:
                            if dhv:
                                g["_set_ovr"] = True
                            DH, dhv, dc = D, 1, 0
                            bytecnt = min(bytecnt + 1, 15)
                            if not crc_on and E.crcskip and bytecnt == E.crcskip:
                                crc, crc_on = L.crc_init, 1
            g.update(active=active, ph=ph, D=D, dc=dc, DH=DH, dhv=dhv, W=Wd, synced=synced,
                     prevlvl=prevlvl, qc=qc, crc_on=crc_on, bytecnt=bytecnt, eop=eop)
        u["crc"] = crc
        u["ones"] = ones
        u["run_bit"] = rb
        u["_eng"] = g
