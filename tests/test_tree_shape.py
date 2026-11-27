"""
Merkle root, address, control blocks and drawing must describe the same tree.

Since 1.0 every tree uses one shape: "pairwise" by default, or "balanced"
(0.2.2-0.3.0 behaviour for trees without RawScript leaves) on request.
These tests pin both shapes against independent computations.
"""

import pytest

from btcaaron import Key, TapTree
from btcaaron.script import RawScript

ALICE_WIF = "cRxebG1hY6vVgS9CSLNaEbEJaXkpZvc6nFeqqGT7v6gcW7MbzKNT"


@pytest.fixture(scope="module")
def alice():
    return Key.from_wif(ALICE_WIF)


def _hashlock_tree(key, n, shape="pairwise"):
    t = TapTree(internal_key=key, shape=shape)
    for i in range(n):
        t.hashlock(f"secret{i}", label=f"h{i}")
    return t.build()


def _raw_tree(key, program):
    t = TapTree(internal_key=key)
    for label in program.leaves:
        t.custom(RawScript(program.leaf(label).script_hex), label=label)
    return t.build()


def _address_from_root(key, root):
    return key._internal_pub.get_taproot_address(root).to_string()


@pytest.mark.parametrize("n", [1, 2, 3, 4, 5, 6, 7, 8])
def test_merkle_root_matches_address(alice, n):
    p = _hashlock_tree(alice, n)
    assert _address_from_root(alice, p.merkle_root_bytes()) == p.address
    assert p.merkle_root == p.merkle_root_bytes().hex()


@pytest.mark.parametrize("n", [1, 2, 3, 4, 5, 6, 7, 8])
def test_merkle_root_matches_address_rawscript(alice, n):
    p = _raw_tree(alice, _hashlock_tree(alice, n))
    assert _address_from_root(alice, p.merkle_root_bytes()) == p.address


@pytest.mark.parametrize("n", [3, 5])
def test_psbt_carries_committed_root(alice, n):
    p = _hashlock_tree(alice, n)
    psbt = (p.spend("h0")
            .from_utxo("aa" * 32, 0, sats=10_000)
            .to(p.address, 9_000)
            .unlock(preimage="secret0")
            .to_psbt())
    assert _address_from_root(alice, psbt.inputs[0].tap_merkle_root) == p.address


def test_keypath_only_has_no_root(alice):
    p = TapTree(internal_key=alice).build()
    assert p.merkle_root is None
    assert p.merkle_root_bytes() == bytes(32)


def test_visualize_three_leaves_balanced(alice):
    p = _hashlock_tree(alice, 3, shape="balanced")
    assert p.visualize() == (
        "Merkle Root\n"
        "├── [h0]\n"
        "└── Branch\n"
        "    ├── [h1]\n"
        "    └── [h2]"
    )


def test_visualize_three_leaves_rawscript(alice):
    p = _raw_tree(alice, _hashlock_tree(alice, 3))
    assert p.visualize() == (
        "Merkle Root\n"
        "├── Branch\n"
        "│   ├── [h0]\n"
        "│   └── [h1]\n"
        "└── [h2]"
    )


@pytest.mark.parametrize("n", [1, 5, 8])
def test_visualize_lists_every_leaf(alice, n):
    viz = _hashlock_tree(alice, n).visualize()
    for i in range(n):
        assert f"[h{i}]" in viz


@pytest.mark.parametrize("n", range(1, 10))
def test_one_shape_for_all_leaf_kinds(alice, n):
    """Standard and RawScript leaves give the same address (they differed in 0.3.0)."""
    std = _hashlock_tree(alice, n)
    assert _raw_tree(alice, std).address == std.address


@pytest.mark.parametrize("n", range(1, 10))
def test_balanced_matches_0_3_0(alice, n):
    """shape="balanced" reproduces 0.2.2-0.3.0 addresses, computed here by bitcoin-utils."""
    def nest(scripts):
        if len(scripts) == 1:
            return scripts[0]
        mid = len(scripts) // 2
        return [nest(scripts[:mid]), nest(scripts[mid:])]

    p = _hashlock_tree(alice, n, shape="balanced")
    expected = alice._internal_pub.get_taproot_address(nest(p._scripts)).to_string()
    assert p.address == expected


@pytest.mark.parametrize("n", range(1, 10))
def test_pairwise_matches_0_3_0_rawscript_trees(alice, n):
    """RawScript trees (e.g. the Braidpool RCA tree on signet) keep their 0.3.0 address."""
    from btcaaron.tree import tapmath
    p = _raw_tree(alice, _hashlock_tree(alice, n))
    root = tapmath.compute_merkle_root(p._leaf_hashes)  # the 0.3.0 algorithm
    assert p.address == _address_from_root(alice, root)


@pytest.mark.parametrize("shape", ["pairwise", "balanced"])
@pytest.mark.parametrize("n", [3, 5, 6, 7])
def test_control_blocks_lead_to_the_root(alice, shape, n):
    from btcaaron.tree import tapmath
    p = _hashlock_tree(alice, n, shape=shape)
    for i in range(n):
        cb = bytes.fromhex(p.control_block(i))
        node = p._leaf_hashes[i]
        for j in range(33, len(cb), 32):
            node = tapmath.tapbranch_hash(node, cb[j:j + 32])
        assert node == p.merkle_root_bytes()


def test_tapscript_v2_leaf_control_block(alice):
    from btcaaron.tree.tapmath import LEAF_VERSION_TAPSCRIPT_V2
    p = (TapTree(internal_key=alice)
         .custom(RawScript("51"), label="v2", leaf_version=LEAF_VERSION_TAPSCRIPT_V2)
         .hashlock("x", label="h")).build()
    assert bytes.fromhex(p.control_block("v2"))[0] & 0xFE == LEAF_VERSION_TAPSCRIPT_V2
    assert bytes.fromhex(p.control_block("h"))[0] & 0xFE == 0xC0


def test_unknown_shape_rejected(alice):
    with pytest.raises(ValueError):
        TapTree(internal_key=alice, shape="huffman")
