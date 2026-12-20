"""One protocol test, two backends.

A protocol test is a generator function `t(b)` that drives the chip through a
`Bench`.  It yields operations; the backend performs them and sends results back:

    yield b.wait(n)                       # n clocks
    yield b.until(pred, limit)            # until pred() is true (checked each clock)
    st = yield b.host.status(0)           # any Setl host method (tools/setl/host.py)

Devices outside the chip are generator BFMs started with `b.spawn(gen)`.  A BFM
yields an int (clocks to wait) or a predicate (resume once it is true) and reads
and drives the pins through `b.pins`.  Every pin change is recorded by a logic
analyzer (`b.la`), so transmitters are checked after the fact by independent
decoders working on edge lists, as sigrok would.

Backends:
  * `run_model(t)`: the golden model alone (`tools/setl/model.py`), fast; used by
    `test_protocols_model.py` (pytest).
  * `run_rtl(dut, t)`: the RTL under cocotb (`test_protocols.py`), with the golden
    model in lockstep: every output and every lane register is compared on
    every clock (harness.py).
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
from setl import isa, model  # noqa: E402
from setl.asm import assemble  # noqa: E402
from setl.host import Setl  # noqa: E402
from setl.simbus import ModelBus  # noqa: E402

PROG = os.path.join(os.path.dirname(__file__), "..", "programs")
X = isa.PAGE_X


def src(name, org=0, **subst):
    """Assemble programs/<name> at word `org`, after plain-text substitutions."""
    with open(os.path.join(PROG, name)) as f:
        t = f.read()
    for a, v in subst.items():
        t = t.replace(a, v)
    image, syms, _ = assemble(f".org {org}\n" + t)
    return image, syms


class Pins:
    """The world outside the chip, as BFMs see and drive it."""

    def __init__(self):
        self.ui = 0            # ui[4:0] (ui[7:5] are the host SPI)
        self.ext = 0xFF        # main external open-drain drive on uio (1 = released)
        self.agents = {}       # more open-drain drivers on uio: name -> byte
        self.uo = 0            # chip outputs, as of this clock
        self.uio_out = 0
        self.uio_oe = 0

    def uio_bus(self):
        v = (self.uio_out | (~self.uio_oe & 0xFF)) & self.ext
        for a in self.agents.values():
            v &= a
        return v & 0xFF

    def line(self, pin):
        """Level of a pin name: 'uo3', 'uio1' (bus: chip AND every driver) or 'ui0'."""
        if pin.startswith("uio"):
            return (self.uio_bus() >> int(pin[3:])) & 1
        if pin.startswith("uo"):
            return (self.uo >> int(pin[2:])) & 1
        return (self.ui >> int(pin[2:])) & 1

    def set_ui(self, bit, v):
        assert 0 <= bit < 5, "ui[7:5] belong to the host SPI"
        self.ui = (self.ui & ~(1 << bit)) | ((v & 1) << bit)

    def drive(self, bit, v, who=None):
        """Open-drain drive of uio[bit]: 0 pulls low, 1 releases."""
        if who is None:
            self.ext = (self.ext & ~(1 << bit)) | ((v & 1) << bit)
        else:
            cur = self.agents.get(who, 0xFF)
            self.agents[who] = (cur & ~(1 << bit)) | ((v & 1) << bit)

    def release(self, who):
        self.agents.pop(who, None)


class Analyzer:
    """Records (clock, ui, uo, uio bus) whenever any of them changes."""

    def __init__(self):
        self.rec = []
        self.last = None

    def sample(self, cyc, p):
        s = (p.ui & 0x1F, p.uo & 0x7F, p.uio_bus())
        if s != self.last:
            self.rec.append((cyc,) + s)
            self.last = s

    def edges(self, pin, start=0):
        """[(clock, level)] of one pin from clock `start`: the level at `start`
        first, then every change."""
        if pin.startswith("uio"):
            k, b = 3, int(pin[3:])
        elif pin.startswith("uo"):
            k, b = 2, int(pin[2:])
        else:
            k, b = 1, int(pin[2:])
        out = []
        lvl = None
        for r in self.rec:
            v = (r[k] >> b) & 1
            if r[0] <= start:
                lvl = v
                continue
            if not out:
                out.append((start, lvl if lvl is not None else v))
            if v != out[-1][1]:
                out.append((r[0], v))
        if not out:
            out.append((start, lvl if lvl is not None else 0))
        return out


class _Bfm:
    def __init__(self, gen, name):
        self.gen = gen
        self.name = name
        self.at = 0            # resume at this clock
        self.pred = None
        self.done = False
        self.result = None


class _HostOps:
    def __getattr__(self, name):
        def op(*a, **k):
            return ("host", name, a, k)
        return op


class BenchTimeout(AssertionError):
    pass


class Bench:
    def __init__(self):
        self.pins = Pins()
        self.la = Analyzer()
        self.cycle = 0
        self.bfms = []
        self.host = _HostOps()
        self.backend = None

    # ---- operations a test yields
    @staticmethod
    def wait(n):
        return ("cycles", int(n))

    @staticmethod
    def until(pred, limit=200_000, what="condition"):
        return ("until", pred, limit, what)

    def spawn(self, gen, name="bfm"):
        h = _Bfm(gen, name)
        h.at = self.cycle
        self.bfms.append(h)
        return h

    def done(self, *hs):
        return lambda: all(h.done for h in hs)

    def judge(self, name, signals, decoder, ann, expect, ns_per_cycle=1.0, t0=0, unit="ns",
              pattern=r"^\S+-\d+: (.*)$", tail_ns=0):
        """Hand this test's waveform to an outside decoder (sigrok; test/sigrok_judge.py).
        signals: {VCD name: pin}; decoder: sigrok-cli -P spec using those names;
        ann: the -A annotation filter; expect: the values the decoder must report,
        in order (strings), matched as whole words; pattern: how to pull a value
        out of each output line.  ns_per_cycle is per *clock* (20.83 at 48 MHz),
        not per lane tick.  The waveform starts at cycle t0 with each signal's
        level there: leave the bus idle for a while after t0, or a decoder that
        waits for an idle level may miss the first transaction.  Use unit="us"
        for slow protocols (captures of many milliseconds).
        Only active when SPLICE_JUDGE names a directory (on the model backend)."""
        import json
        d = os.environ.get("SPLICE_JUDGE")
        if not d or self.backend != "model":
            return
        os.makedirs(d, exist_ok=True)
        scale = {"ns": 1.0, "us": 1000.0}[unit]
        lines = ["$timescale 1 " + unit + " $end", "$scope module splice $end"]
        ids = {}
        for k, n in enumerate(signals):
            ids[n] = chr(33 + k)
            lines.append(f"$var wire 1 {ids[n]} {n} $end")
        lines += ["$upscope $end", "$enddefinitions $end"]
        ev = {}
        for n, pin in signals.items():
            for c, v in self.la.edges(pin, t0):
                t = round((c - t0) * ns_per_cycle / scale)
                ev.setdefault(t, []).append(f"{v}{ids[n]}")
        end = round(((self.cycle - t0) * ns_per_cycle + tail_ns) / scale)
        for t in sorted(ev):
            lines.append(f"#{t}")
            lines += ev[t]
        lines.append(f"#{end}")
        with open(os.path.join(d, name + ".vcd"), "w") as f:
            f.write("\n".join(lines) + "\n")
        with open(os.path.join(d, name + ".json"), "w") as f:
            json.dump({"decoder": decoder, "ann": ann, "expect": list(expect),
                       "pattern": pattern}, f)

    # ---- called by the backends once per clock, after the outputs are read
    def pre_cycle(self):
        for h in self.bfms:
            if h.done:
                continue
            if h.pred is not None:
                if not h.pred():
                    continue
                h.pred = None
            elif self.cycle < h.at:
                continue
            try:
                r = next(h.gen)
            except StopIteration as e:
                h.done = True
                h.result = e.value
                continue
            if callable(r):
                h.pred = r
            else:
                h.at = self.cycle + max(1, int(r))
        self.la.sample(self.cycle, self.pins)


# ------------------------------------------------------------------ model backend
class _ModelBackend(ModelBus):
    def __init__(self, bench):
        super().__init__(chip=model.Chip())
        self.b = bench

    def step(self, n=1):
        b, c, p = self.b, self.chip, self.b.pins
        for _ in range(n):
            p.uo, p.uio_out, p.uio_oe = c.outputs()
            b.pre_cycle()
            c.step(p.ui & 0x1F, p.uio_bus())
            b.cycle += 1
            self.cycles += 1


def run_model(test):
    b = Bench()
    be = _ModelBackend(b)
    b.backend = "model"
    host = Setl(be.xfer)
    g = test(b)
    val = None
    while True:
        try:
            op = g.send(val)
        except StopIteration as e:
            return e.value
        val = None
        if op[0] == "cycles":
            be.step(op[1])
        elif op[0] == "until":
            _, pred, limit, what = op
            t0 = b.cycle
            while not pred():
                if b.cycle - t0 > limit:
                    raise BenchTimeout(f"timed out after {limit} clocks waiting for {what}")
                be.step(1)
            val = b.cycle - t0
        elif op[0] == "host":
            _, name, a, k = op
            val = getattr(host, name)(*a, **k)
        else:
            raise ValueError(op)


# ------------------------------------------------------------------ RTL backend
async def run_rtl(dut, test):
    from cocotb.triggers import ClockCycles
    from harness import Harness, AHost

    h = Harness(dut)
    b = Bench()
    b.backend = "rtl"
    p = b.pins

    def pre(hh):
        p.uo, p.uio_out, p.uio_oe = hh.uo, hh.uio_out, hh.uio_oe
        b.pre_cycle()
        hh.ui = p.ui & 0x1F
        hh.ext = p.ext
        hh.agents = dict(p.agents)
        b.cycle += 1

    h.pre_cycle = pre
    await h.start()
    host = AHost(h)
    g = test(b)
    val = None
    while True:
        try:
            op = g.send(val)
        except StopIteration as e:
            h.check()
            return e.value
        val = None
        if op[0] == "cycles":
            await ClockCycles(dut.clk, op[1])
        elif op[0] == "until":
            _, pred, limit, what = op
            t0 = b.cycle
            while not pred():
                if b.cycle - t0 > limit:
                    raise BenchTimeout(f"timed out after {limit} clocks waiting for {what}")
                await ClockCycles(dut.clk, 1)
            val = b.cycle - t0
        elif op[0] == "host":
            _, name, a, k = op
            val = await getattr(host, name)(*a, **k)
        else:
            raise ValueError(op)
