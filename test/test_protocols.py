"""The protocol library on the RTL, with the golden model in lockstep on every
clock (protocols.py has the tests; test_protocols_model.py runs them on the model
alone).

SPLICE_SET=library runs only the library, SPLICE_SET=blind only the blind-trial
protocols (CI runs the two halves as parallel jobs); unset runs both."""
import os

import cocotb

from protobench import run_rtl
from protocols import TESTS


def _make(name, fn):
    async def t(dut):
        await run_rtl(dut, fn)
    t.__name__ = t.__qualname__ = f"test_{name}"
    t.__doc__ = fn.__doc__
    return cocotb.test()(t)


_set = os.environ.get("SPLICE_SET", "")
if _set not in ("", "library", "blind"):
    raise ValueError(f"SPLICE_SET={_set!r}: use library, blind or leave it unset")
for _n, _f in sorted(TESTS.items()):
    if _set and (_set == "blind") != _n.startswith("blind_"):
        continue
    globals()[f"test_{_n}"] = _make(_n, _f)
