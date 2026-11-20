"""
Throwaway bitcoind -regtest for end-to-end tests.

Each test session starts its own node (tools/regtest_node.py) and removes
it afterwards. Nothing touches an existing node or the default regtest
ports. Tests are skipped when no bitcoind is found; set BTCAARON_BITCOIND
to point at a specific binary.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
from regtest_node import RegtestNode, find_bitcoind  # noqa: E402


@pytest.fixture(scope="session")
def node():
    binary = find_bitcoind()
    if not binary:
        pytest.skip("bitcoind not found (set BTCAARON_BITCOIND)")
    n = RegtestNode(binary)
    yield n
    n.stop()
