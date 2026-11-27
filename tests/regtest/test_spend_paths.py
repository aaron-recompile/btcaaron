"""
Every spend path, confirmed by a real bitcoind on regtest.

Keys are generated per run. Trees with 3 and 5 leaves cover the
non-power-of-two shapes on both build paths (bitcoin-utils and tapmath).
"""

import pytest

from btcaaron import Key, TapTree
from btcaaron.script import RawScript

FUND = 50_000
SEND = 49_000


@pytest.fixture(scope="module")
def keys():
    return {name: Key.generate("regtest") for name in ("alice", "bob", "carol")}


def _four_leaf(keys):
    return (TapTree(internal_key=keys["alice"], network="regtest")
            .hashlock("helloworld", label="hash")
            .multisig(2, [keys["alice"], keys["bob"]], label="2of2")
            .timelock(blocks=2, then=keys["bob"], label="csv")
            .checksig(keys["bob"], label="bob")
            ).build()


def _spend(node, program, leaf, keys, dest, preimage="helloworld"):
    utxo = node.fund(program.address, FUND)
    if leaf is None:
        b = program.keypath().sign(keys["alice"])
    else:
        b = program.spend(leaf)
        kind = program.leaf(leaf).script_type
        if kind == "HASHLOCK":
            b = b.unlock(preimage=preimage)
        elif kind == "MULTISIG":
            b = b.sign(keys["alice"], keys["bob"])
        elif kind == "CSV_TIMELOCK":
            node.mine(2)
            b = b.sign(keys["bob"])
        else:
            b = b.sign(keys["bob"])
    tx = b.from_utxo(*utxo[:2], sats=utxo[2]).to(dest, SEND).build()
    return node.broadcast_and_confirm(tx.hex)


@pytest.mark.parametrize("leaf", ["hash", "2of2", "csv", "bob", None])
def test_four_leaf_paths(node, keys, leaf):
    program = _four_leaf(keys)
    assert program.address.startswith("bcrt1p")
    _spend(node, program, leaf, keys, node.wallet("getnewaddress"))


@pytest.mark.parametrize("n", [3, 5])
def test_odd_trees_every_leaf(node, keys, n):
    t = TapTree(internal_key=keys["alice"], network="regtest")
    for i in range(n):
        t.hashlock(f"secret{i}", label=f"h{i}")
    program = t.build()
    dest = node.wallet("getnewaddress")
    for i in range(n):
        _spend(node, program, f"h{i}", keys, dest, preimage=f"secret{i}")
    _spend(node, program, None, keys, dest)


@pytest.mark.parametrize("n", [3, 5])
def test_odd_rawscript_trees_every_leaf(node, keys, n):
    # Same leaf scripts as above, forced through the tapmath path.
    t = TapTree(internal_key=keys["alice"], network="regtest")
    for i in range(n):
        t.hashlock(f"secret{i}", label=f"h{i}")
    std = t.build()
    t = TapTree(internal_key=keys["alice"], network="regtest")
    for i in range(n):
        t.custom(RawScript(std.leaf(f"h{i}").script_hex), label=f"h{i}")
    program = t.build()
    dest = node.wallet("getnewaddress")
    for i in range(n):
        utxo = node.fund(program.address, FUND)
        preimage = f"secret{i}".encode().hex()
        tx = (program.spend(f"h{i}")
              .from_utxo(*utxo[:2], sats=utxo[2])
              .to(dest, SEND)
              .unlock_with([preimage])
              .build())
        node.broadcast_and_confirm(tx.hex)
    _spend(node, program, None, keys, dest)


@pytest.mark.parametrize("n", [3, 5])
def test_balanced_trees_every_leaf(node, keys, n):
    """Outputs built with 0.2.2-0.3.0 (balanced shape) stay spendable."""
    t = TapTree(internal_key=keys["alice"], network="regtest", shape="balanced")
    for i in range(n):
        t.hashlock(f"secret{i}", label=f"h{i}")
    program = t.build()
    dest = node.wallet("getnewaddress")
    for i in range(n):
        _spend(node, program, f"h{i}", keys, dest, preimage=f"secret{i}")
    _spend(node, program, None, keys, dest)
