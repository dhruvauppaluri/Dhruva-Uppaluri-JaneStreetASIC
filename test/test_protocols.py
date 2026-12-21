"""The protocol library on the RTL, with the golden model in lockstep on every
clock (protocols.py has the tests; test_protocols_model.py runs them on the model
alone).

SPLICE_SET=library runs only the library, SPLICE_SET=blind only the blind-trial
protocols (CI runs the two halves as parallel jobs); unset runs both.
SPLICE_SHARD=i/n then keeps every n-th of those, starting at the i-th (1-based),
so a long set can be split across jobs."""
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
_shard = os.environ.get("SPLICE_SHARD", "1/1")
_si, _sn = (int(x) for x in _shard.split("/"))
if not 1 <= _si <= _sn:
    raise ValueError(f"SPLICE_SHARD={_shard!r}: use i/n with 1 <= i <= n")
_names = [n for n in sorted(TESTS)
          if not _set or (_set == "blind") == n.startswith("blind_")]
for _n in _names[_si - 1::_sn]:
    globals()[f"test_{_n}"] = _make(_n, TESTS[_n])
