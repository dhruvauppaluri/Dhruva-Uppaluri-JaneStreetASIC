# SPDX-License-Identifier: MIT

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge


async def step(dut):
    """One cycle, sample on the falling edge (half of the 20 ns period).

    RTL NBA updates at the posedge. The IHP post-P&R netlist drives ``uio_oe``
    through flop CLK-to-Q plus Map A overlay NAND/INV and hold-delay cells.
    Sampling 1 ns after the rising edge raced that path, so ``DIR 0xFF`` still
    read as reset ``0x00`` (~3681 ns into the GL check). Driving on the falling
    edge matches ``tiny_tapeout_wrapper_tb``.
    """
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)


def write_ui(dut, ui, **bits):
    """Update a Python shadow copy of ui_in, then poke the DUT."""
    for name, value in bits.items():
        index = {"data": 0, "shift": 1, "commit": 2, "run": 3,
                 "target": 4, "restart": 5}[name]
        if value:
            ui |= 1 << index
        else:
            ui &= ~(1 << index)
    dut.ui_in.value = ui
    return ui


async def load_word(dut, word, ui):
    for bit_index in range(15, -1, -1):
        ui = write_ui(dut, ui, data=(word >> bit_index) & 1, shift=1)
        await step(dut)
        ui = write_ui(dut, ui, shift=0)

    ui = write_ui(dut, ui, commit=1)
    await step(dut)
    ui = write_ui(dut, ui, commit=0)
    # Loader registers WE on commit; this edge performs the IMEM write.
    await step(dut)
    return ui


@cocotb.test()
async def serial_load_and_execute(dut):
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())

    dut.ena.value = 1
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    ui = write_ui(dut, 0)

    for _ in range(10):
        await step(dut)
    dut.rst_n.value = 1
    await step(dut)

    for word in [0x20FF, 0x10A5, 0x3002, 0x105A, 0xF000]:
        ui = await load_word(dut, word, ui)

    # Restart the loader address, select the classifier target, and load
    # weights for score = 4*pin0_edges - pin0_high_cycles - 8.
    ui = write_ui(dut, ui, restart=1)
    await step(dut)
    ui = write_ui(dut, ui, restart=0, target=1)
    for word in [0x0004, 0x00FF, 0x0000, 0x0000, 0xFFF8]:
        ui = await load_word(dut, word, ui)

    ui = write_ui(dut, ui, target=0, run=1)

    await step(dut)
    assert int(dut.uio_oe.value) == 0xFF
    assert int(dut.uo_out.value) & 0x1F == 1

    await step(dut)
    assert int(dut.uio_out.value) == 0xA5

    await step(dut)
    assert int(dut.uo_out.value) & 0x40

    await step(dut)
    assert int(dut.uio_out.value) == 0xA5
    await step(dut)
    assert not (int(dut.uo_out.value) & 0x40)

    await step(dut)
    assert int(dut.uio_out.value) == 0x5A
    await step(dut)
    assert int(dut.uo_out.value) & 0x20

    # Complete the first idle window and its four scoring cycles.
    for _ in range(25 + 4):
        await step(dut)
    assert not (int(dut.uo_out.value) & 0x80)

    # Align to a new feature window, then toggle pin zero every clock.
    for _ in range(28):
        await step(dut)
    for _ in range(32):
        dut.uio_in.value = int(dut.uio_in.value) ^ 0x01
        await step(dut)
    for _ in range(4):
        await step(dut)
    assert int(dut.uo_out.value) & 0x80
