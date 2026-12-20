"""Constrained-random lockstep co-simulation (RTL only).

Each seed builds random programs for all eight lanes, a random configuration
(barrel width, dividers, bit order, pin maps incl. open-drain and inversion,
match/mask), drives random pin activity and random host traffic (FIFO pushes
and pops, host flags, program rewrites while running, lane stop/restart), and
compares the RTL against the Python golden model on every output and every
internal lane register, every cycle.

SETL_SEEDS=N (default 16), SETL_CYCLES=N (default 40000), SETL_SEED0=first seed.
"""
import os
import random

import cocotb
from cocotb.triggers import ClockCycles

from harness import Harness, AHost, GATES
from setl import isa

SEEDS = int(os.environ.get("SETL_SEEDS", "16"))
CYCLES = int(os.environ.get("SETL_CYCLES", "40000"))
SEED0 = int(os.environ.get("SETL_SEED0", "1"))
REGION = 24  # states per lane


# SETL 2 special ops (tape, pointer, counter, bit engine hand-offs and control)
SETL2_OPS = [0x106, 0x107, 0x10E, 0x10F, 0x110, 0x111, 0x112, 0x113, 0x114, 0x115, 0x116,
             0x120, 0x121, 0x122, 0x123, 0x124, 0x125, 0x126, 0x128, 0x129, 0x12A,
             0x130, 0x130, 0x131, 0x132, 0x133, 0x134, 0x135]


def rand_record(rng, base):
    w_sel = rng.choices(range(16), weights=[8, 10, 3, 3, 1, 4, 3, 3, 3, 4, 1, 1, 1, 1, 1, 0.2])[0]
    b_sel = rng.randrange(16)
    return isa.pack(
        t1=base + rng.randrange(REGION), t0=base + rng.randrange(REGION),
        w_inv=int(w_sel != 0 and rng.random() < 0.15), w_sel=w_sel,
        b_inv=rng.randrange(2), b_sel=b_sel,
        isel=rng.choice([0, 1, 2, 3, 4, 0, 1, 2, 8, 9, 10, 11, 16, 17, 18, 24, 25, 26, 27, 30, 31]),
        omask=rng.randrange(16), oval=rng.randrange(16),
        sout_en=rng.randrange(2), sout=rng.randrange(4), sh=rng.randrange(2),
        fifo=rng.randrange(4), cnt=rng.randrange(4), tmr=rng.randrange(4),
        flag=rng.randrange(4), xop=rng.choice([0, 0, 0, 1, 2, 3]),
        imm=(rng.choice(SETL2_OPS) if rng.random() < 0.45 else
             rng.choice([0, 1, 2, 3, 5, 8, 0x100, 0x101, 0x102, 0x103, 0x104, 0x105, rng.randrange(512)]))
            if rng.random() < 0.9 else rng.randrange(16),
    )


def rand_omap(rng):
    if rng.random() < 0.2:
        return isa.OMAP_NONE
    pin = rng.choice(list(range(7)) + list(range(8, 16)))
    return (pin | (isa.OMAP_OD if rng.random() < 0.3 else 0) | (isa.OMAP_INV if rng.random() < 0.2 else 0)
            | (isa.OMAP_OE if rng.random() < 0.2 else 0))


async def run_seed(dut, seed):
    rng = random.Random(seed)
    h = Harness(dut, cosim=True)
    await h.start()
    host = AHost(h)

    image = {}
    for lane in range(8):
        base = lane * 32
        for a in range(REGION):
            image[base + a] = rand_record(rng, base)
    # backdoor load (the SPI load path is covered by the directed tests)
    with open("backdoor.hex", "w") as fh:
        for a in range(isa.NWORDS):
            fh.write(f"{image.get(a, 0):016x}\n")
            h.model.mem[a] = image.get(a, 0)
    dut.user_project.core.mem.bd_load.value = 1
    await ClockCycles(dut.clk, 1)
    dut.user_project.core.mem.bd_load.value = 0
    await host.set_lanes(rng.choice([2, 4, 8, 8]))
    await host.write_tape(0, bytes(rng.randrange(256) for _ in range(256)))
    for lane in range(8):
        pg, l = lane >> 2, lane & 3
        cfg = [rng.randrange(256), (lane * 32 + rng.randrange(REGION)) & 0xFF, 0,
               rng.choice([0, 0, 0, 1, 2]),
               rng.randrange(12), 0, rng.randrange(12), 0,
               *[rand_omap(rng) for _ in range(4)],
               rng.randrange(16), rng.randrange(256), rng.randrange(256)]
        await host.write_regs(l * 16, cfg, page=pg)
        await host.write_regs(isa.G_CRC + 8 * l, [rng.randrange(256) for _ in range(8)], page=pg)
        await host.push(lane, [rng.randrange(256) for _ in range(rng.randrange(4))])
        # SETL 2: tape pages, links, CRC width and a random bit engine (often on)
        await host.config_tape(lane, pbase=rng.randrange(2), lbase=rng.randrange(2),
                               ptr=rng.randrange(512))
        if rng.random() < 0.3:
            await host.link(lane, rng.randrange(8))
        if lane < isa.NFULL:
            await host.xreg(lane, isa.X_CRCW, rng.choice([4, 7, 14, 15, 15, 31]))
            await host.write_regs(isa.X_CRCHI + 8 * lane, [rng.randrange(256) for _ in range(8)], page=2)
            await host.config_be(lane, rng.randrange(256) & ~(0 if rng.random() < 0.6 else 1),
                                 ctrl2=rng.randrange(32), per=rng.choice([0, 1, 3, 4, 7, 12]),
                                 isel=rng.randrange(32), csel=rng.randrange(32),
                                 sync=rng.randrange(256), smask=rng.choice([0, 0x80, 0xC0, 0xFF]),
                                 crcskip=rng.randrange(3), idle=rng.choice([0, 1, 2]))
    await host.write_reg(isa.G_HFLAG, rng.randrange(16))
    await host.write_reg(isa.G_HFLAG, rng.randrange(16), page=1)

    async def pins():
        while True:
            await ClockCycles(dut.clk, rng.choice([1, 2, 3, 5, 8, 13]))
            h.ui = rng.randrange(32)
            h.ext = rng.randrange(256) | rng.randrange(256)  # bias towards released

    task = cocotb.start_soon(pins())
    await host.run_all(0xFF)
    end = h.cycle + CYCLES
    last_pc = [None] * 8
    while h.cycle < end:
        # coverage direction: a lane that has not changed state since the last
        # look is parked on a condition that may never come -- restart it,
        # sometimes from a different start state
        m = h.model
        stuck = [i for i, L in enumerate(m.lanes)
                 if (m.run >> i) & 1 and L.valid and L.pc == last_pc[i]]
        last_pc = [L.pc for L in m.lanes]
        if stuck and rng.random() < 0.7:
            for i in stuck:
                if rng.random() < 0.5:
                    await host.write_regs((i & 3) * 16 + isa.R_START_LO,
                                          [i * 32 + rng.randrange(REGION), 0], page=i >> 2)
            mask = sum(1 << i for i in stuck)
            await host.run_all(m.run & ~mask & 0xFF)
            await host.run_all((m.run | mask) & 0xFF)
            h.model.cov["restarts"] = h.model.cov.get("restarts", 0) + len(stuck)
            continue
        op = rng.choices(range(10), weights=[3, 2, 1, 2, 4, 1, 1, 4, 2, 2])[0]
        lane = rng.randrange(8)
        if op == 0:
            await host.push(lane, [rng.randrange(256) for _ in range(rng.randrange(1, 3))])
        elif op == 1:
            await host.pop(lane, rng.randrange(1, 3))
        elif op == 2:
            await host.write_reg(isa.G_HFLAG, rng.randrange(16), page=rng.randrange(2))
        elif op == 3:
            a = lane * 32 + rng.randrange(REGION)
            await host.load_image({a: rand_record(rng, lane * 32)})
        elif op == 4:
            await host.run_all(rng.randrange(256))
        elif op == 5:
            await host.write_reg(isa.G_STATUS + (lane & 3), 0xC0, page=lane >> 2)
        elif op == 6:
            await host.read_regs(isa.G_STATUS, 4, page=lane >> 2)
            if rng.random() < 0.3:     # host rewrites a CRC register while lanes run
                await host.write_reg(isa.G_CRC + 8 * (lane & 3) + rng.randrange(8), rng.randrange(256),
                                     page=lane >> 2)
        elif op == 8:                  # host writes the tape while lanes use it
            await host.write_tape(rng.randrange(512), [rng.randrange(256)])
        elif op == 9:                  # engine control, link or pointer changes on the fly
            r = rng.choice([isa.X_BE_CTRL, isa.X_LINK, isa.X_PTR_LO, isa.X_BE_STAT, isa.X_BE_PER_LO])
            await host.xreg(lane, r, rng.randrange(256))
        else:
            await ClockCycles(dut.clk, rng.randrange(100, 1500))
    task.cancel()
    h.stop()
    cov = " ".join(f"{k}={v}" for k, v in sorted(h.model.cov.items()))
    dut._log.info(f"seed {seed}: {h.cycle} cycles, {h.mismatches} mismatches; coverage {cov}")
    h.check()


if not GATES:
    @cocotb.test()
    async def test_random_cosim(dut):
        for s in range(SEED0, SEED0 + SEEDS):
            await run_seed(dut, s)
