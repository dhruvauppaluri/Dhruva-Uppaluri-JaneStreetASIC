"""The protocol library on the golden model alone (fast): pytest test/test_protocols_model.py"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from protobench import run_model  # noqa: E402
from protocols import TESTS  # noqa: E402


@pytest.mark.parametrize("name", sorted(TESTS))
def test_protocol(name):
    run_model(TESTS[name])
