"""A blind-trial protocol on the RTL with the golden model in lockstep:
make COCOTB_TEST_MODULES=test_blind BLIND=<name>"""
import importlib
import os

import cocotb

from protobench import run_rtl

_mod = importlib.import_module("blind_" + os.environ["BLIND"])


def _make(name, fn):
    async def t(dut):
        await run_rtl(dut, fn)
    t.__name__ = t.__qualname__ = f"test_{name}"
    t.__doc__ = fn.__doc__
    return cocotb.test()(t)


for _n, _f in sorted(_mod.TESTS.items()):
    globals()[f"test_{_n}"] = _make(_n, _f)
