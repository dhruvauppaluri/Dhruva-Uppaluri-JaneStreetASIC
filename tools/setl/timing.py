"""Exact timing of a SETL program, read off the assembled records.

Each state's duration is derived from its 64-bit record (not from the source
text), so the listing shows what the hardware will do:

* a state without a wait lasts 1 tick;
* `timer=N ... wait timer` lasts N+1 ticks; `timer=TA` / `timer=TB` last
  TA+1 / TB+1 ticks (the lane's registers, given with --ta / --tb);
* a state that waits on a pin, an edge, a FIFO, the counter or a match lasts
  "until" that event (edges: at least 2 ticks, since an edge is never seen on
  the entry tick); `edge_or_timer` is bounded by its timeout.

A tick is N x (DIV+1) clocks, with N = 2, 4 or 8 lanes on the barrel, and a
pin changes one clock after the tick that sets it (the output flop), so the
spacing between two pin changes is exact.

`path_ticks` sums a straight path of deterministic states, which is how a bit
time or a whole frame is read off a listing (`python3 -m setl.asm prog.setl -l
--ta 15 --path s1,s2,s3`).
"""
from . import isa

COND_NAME = {v: k for k, v in isa.COND.items()}
TMR_SRC = {isa.TMR_TA: "TA", isa.TMR_TB: "TB"}


def state_ticks(word, ta=None, tb=None):
    """(ticks, text): ticks is an int when the duration is fixed, else None;
    text describes it (e.g. '16', 'TA+1 = 16', 'until pin', 'TB+1 or edge')."""
    f = isa.unpack(word)
    w, inv = COND_NAME.get(f["w_sel"], "?"), f["w_inv"]
    if w == "always":
        return (None, "halts here") if inv else (1, "1")
    if w == "never":
        return (1, "1") if inv else (None, "halts here")
    if w in ("timer", "edge_or_timer") and not inv:
        if f["tmr"] == isa.TMR_IMM:
            n, sym = f["imm"] + 1, f"{f['imm'] + 1}"
        elif f["tmr"] in TMR_SRC:
            reg = TMR_SRC[f["tmr"]]
            val = ta if f["tmr"] == isa.TMR_TA else tb
            n = None if val is None else val + 1
            sym = f"{reg}+1" + ("" if n is None else f" = {n}")
        else:
            n, sym = None, "rest of the timer"
        if w == "timer":
            return (n, sym)
        return (None, f"edge, or {sym}")
    what = {"pin": "pin high", "rise": "rising edge", "fall": "falling edge",
            "edge": "an edge", "txready": "TX FIFO byte", "rxfull": "RX FIFO full",
            "cnt0": "counter = 0", "match": "match", "bit": "SR bit",
            "hflag": "host flag", "crcok": "CRC ok", "ones": "run length",
            "timer": "timer", "edge_or_timer": "edge or timer"}.get(w, w)
    if inv:
        what = {"pin high": "pin low"}.get(what, "not " + what)
    if f["w_sel"] in (isa.COND["pin"],) and f["isel"] in (30, 31):
        # waiting on a constant input: forever or immediately
        level = f["isel"] == 31
        return (1, "1") if level != bool(inv) else (None, "halts here")
    note = " (>= 2)" if w in ("rise", "fall", "edge") else ""
    return (None, f"until {what}{note}")


def tick_clocks(lanes=2, div=0):
    return lanes * (div + 1)


def annotate(image, symbols, ta=None, tb=None, lanes=2, div=0, mhz=None):
    """Lines 'addr label: ticks (time)  -> next' for every record."""
    names = {}
    for k, v in symbols.items():
        names[v] = k        # the last label (the state's own, not the program's)
    clk = tick_clocks(lanes, div)
    out = [f"; timing: 1 tick = {clk} clocks"
           + (f" = {1000.0 * clk / mhz:.2f} ns at {mhz:g} MHz" if mhz else "")
           + f" ({lanes}-lane barrel, DIV={div}); pins change 1 clock after their tick"]
    for a in sorted(image):
        f = isa.unpack(image[a])
        n, txt = state_ticks(image[a], ta, tb)
        t = ""
        if n is not None and mhz:
            t = f"  = {_fmt_time(n * clk / mhz)}"
        b = COND_NAME.get(f["b_sel"], "?")
        if b == "always" and not f["b_inv"]:
            nxt = names.get(f["t1"], f"{f['t1']:03x}")
        else:
            t1 = names.get(f["t1"], f"{f['t1']:03x}")
            t0 = names.get(f["t0"], f"{f['t0']:03x}")
            nxt = f"{'!' if f['b_inv'] else ''}{b} ? {t1} : {t0}"
        out.append(f"{a:03x} {names.get(a, ''):<12} {txt:<22}{t:<14} -> {nxt}")
    return "\n".join(out)


def path_ticks(image, symbols, path, ta=None, tb=None):
    """Total ticks along a list of state labels; raises if any state on the
    path has no fixed duration."""
    total = 0
    for lab in path:
        n, txt = state_ticks(image[symbols[lab]], ta, tb)
        if n is None:
            raise ValueError(f"state {lab} has no fixed duration ({txt})")
        total += n
    return total


def _fmt_time(us):
    if us >= 1000:
        return f"{us / 1000:.3f} ms"
    if us >= 1:
        return f"{us:.3f} us"
    return f"{us * 1000:.1f} ns"
