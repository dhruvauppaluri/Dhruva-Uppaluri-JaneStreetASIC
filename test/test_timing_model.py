"""The timing listing (tools/setl/timing.py) against the golden model.

`python3 -m setl.asm prog.setl -t` claims an exact duration for every state.
These tests run programs on the model and check that the spacing of the pin
edges they produce equals the listing's prediction, to the clock, across
barrel widths, dividers and timer values.  Run: python3 -m pytest -q
test_timing_model.py
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
from protobench import run_model, src  # noqa: E402
from setl import timing  # noqa: E402

CASES = [(lanes, div) for lanes in (2, 4, 8) for div in (0, 2)]


def spacings(edges):
    return [b[0] - a[0] for a, b in zip(edges[1:], edges[2:])]


@pytest.mark.parametrize("lanes,div", CASES)
def test_carrier(lanes, div):
    ta, tb = 7, 12
    image, syms = src("carrier.setl", 0)

    def t(b):
        yield b.host.load_image(image)
        yield b.host.set_lanes(lanes)
        yield b.host.config_lane(0, start=syms["carrier"], ta=ta, tb=tb, div=div, outmap=["uo0"])
        t0 = b.cycle
        yield b.host.run(1)
        yield b.wait(12 * (ta + tb + 2) * lanes * (div + 1))
        return b.la.edges("uo0", t0)

    e = run_model(t)
    clk = timing.tick_clocks(lanes, div)
    hi = timing.path_ticks(image, syms, ["k_hi"], ta, tb) * clk
    lo = timing.path_ticks(image, syms, ["k_lo"], ta, tb) * clk
    sp = spacings(e)
    assert len(sp) >= 8
    for i, s in enumerate(sp):
        level_before = e[i + 1][1]
        assert s == (hi if level_before else lo), (i, s, hi, lo)


@pytest.mark.parametrize("lanes,div", CASES)
def test_uart_bits(lanes, div):
    ta = 9
    image, syms = src("uart_tx.setl", 0)

    def t(b):
        yield b.host.load_image(image)
        yield b.host.set_lanes(lanes)
        yield b.host.config_lane(0, start=syms["uart_tx"], ta=ta, div=div, outmap=["uo0"])
        yield b.host.push(0, [0x55])          # start bit, then 1 0 1 0 ...: an edge every bit
        t0 = b.cycle
        yield b.host.run(1)
        yield b.wait(12 * (ta + 1) * lanes * (div + 1))
        return b.la.edges("uo0", t0)

    e = run_model(t)
    clk = timing.tick_clocks(lanes, div)
    bit = timing.path_ticks(image, syms, ["tx_bit"], ta) * clk
    start = timing.path_ticks(image, syms, ["tx_start"], ta) * clk
    falls = [c for c, v in e[1:] if v == 0]
    rises = [c for c, v in e[1:] if v == 1]
    # start bit (tx_start), then 8 data bits each lasting one tx_bit state
    assert rises[0] - falls[0] == start
    changes = [c for c, _ in e[1:]]
    assert all(b2 - b1 == bit for b1, b2 in zip(changes[1:9], changes[2:10])), changes


@pytest.mark.parametrize("v", [0, 1, 3])
def test_servo_pulse(v):
    """A data-dependent path: the high pulse is s_frame, s_new, s_v, s_z and
    v passes through s_u (timer=U, an immediate)."""
    ta, tb, lanes = 20, 50, 2
    image, syms = src("servo_pwm.setl", 0)

    def t(b):
        yield b.host.load_image(image)
        yield b.host.config_lane(0, start=syms["servo_pwm"], ta=ta, tb=tb, outmap=["uo0"])
        yield b.host.push(0, [v])
        t0 = b.cycle
        yield b.host.run(1)
        yield b.wait(2 * (ta + tb + 400) * lanes)
        return b.la.edges("uo0", t0)

    e = run_model(t)
    clk = timing.tick_clocks(lanes, 0)
    path = ["s_frame", "s_new", "s_v", "s_z"] + ["s_u"] * v
    high = timing.path_ticks(image, syms, path, ta, tb) * clk
    rise = next(c for c, lv in e[1:] if lv == 1)
    fall = next(c for c, lv in e[1:] if lv == 0 and c > rise)
    assert fall - rise == high, (fall - rise, high)


def test_listing_text():
    image, syms = src("uart_tx.setl", 0)
    txt = timing.annotate(image, syms, ta=9, lanes=2, mhz=48)
    assert "TA+1 = 10" in txt and "until TX FIFO byte" in txt
