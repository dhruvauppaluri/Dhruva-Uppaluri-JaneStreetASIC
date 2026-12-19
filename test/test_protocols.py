"""The protocol library on the RTL, with the golden model in lockstep on every
clock (protocols.py has the tests; test_protocols_model.py runs them on the model
alone)."""
import cocotb

from protobench import run_rtl
from protocols import TESTS


def _make(name, fn):
    async def t(dut):
        await run_rtl(dut, fn)
    t.__name__ = t.__qualname__ = f"test_{name}"
    t.__doc__ = fn.__doc__
    return cocotb.test()(t)


for _n, _f in sorted(TESTS.items()):
    globals()[f"test_{_n}"] = _make(_n, _f)
