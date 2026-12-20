"""Run one blind-trial protocol: its test on the golden model, then its
waveform through sigrok's decoder.

    cd test && python3 run_blind.py <name>        # test/blind_<name>.py

test/blind_<name>.py defines TESTS = {"<name>": generator_test}; the test
drives the chip through protobench (see protocols.py for the conventions)
and calls b.judge(...) with the sigrok decoder that must read its pins.
RTL with the golden model in lockstep:
    make COCOTB_TEST_MODULES=test_blind BLIND=<name>
"""
import importlib
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(__file__))
import protobench as pb  # noqa: E402
import sigrok_judge as sj  # noqa: E402


def main(name):
    mod = importlib.import_module(f"blind_{name}")
    for t, fn in mod.TESTS.items():
        pb.run_model(fn)
        print(f"model: {t} passed")
    sj.ensure_image() if not sj.shutil.which("sigrok-cli") else None
    with tempfile.TemporaryDirectory() as d:
        os.environ["SPLICE_JUDGE"] = d
        for fn in mod.TESTS.values():
            pb.run_model(fn)
        rows = sj.judge(d)
    if not rows:
        print("sigrok: the test made no b.judge(...) call")
        return 1
    bad = 0
    for j, dec, ok, n, got, want, raw in rows:
        print(f"sigrok: {j} ({dec}): {'pass' if ok else 'FAIL'}; expected {want}; decoded {got[:40]}")
        bad += not ok
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
