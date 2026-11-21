"""
PSBT signing rules: sighash selection and the commitment check that runs
before any signature is made. Bitcoin Core cross-checks are in
tests/regtest/test_psbt_core.py.
"""

import pytest

from btcaaron import Key, TapTree
from btcaaron.psbt import (PSBT_IN_SIGHASH_TYPE, SIGHASH_ALL, SIGHASH_ANYONECANPAY,
                           SIGHASH_DEFAULT, SIGHASH_NONE, SIGHASH_SINGLE, Psbt)

ALICE = "cRxebG1hY6vVgS9CSLNaEbEJaXkpZvc6nFeqqGT7v6gcW7MbzKNT"
BOB = "cSNdLFDf3wjx1rswNL2jKykbVkC6o56o5nYZi4FUkWKjFn2Q5DSG"
ALL_TYPES = [SIGHASH_DEFAULT, SIGHASH_ALL, SIGHASH_NONE, SIGHASH_SINGLE,
             SIGHASH_ALL | SIGHASH_ANYONECANPAY, SIGHASH_NONE | SIGHASH_ANYONECANPAY,
             SIGHASH_SINGLE | SIGHASH_ANYONECANPAY]


@pytest.fixture
def keys():
    return Key.from_wif(ALICE), Key.from_wif(BOB)


def _program(alice, bob):
    return (TapTree(internal_key=alice).checksig(bob, label="bob")
            .hashlock("x", label="h").hashlock("y", label="h2")).build()


def _psbt(program, leaf=None):
    b = program.keypath() if leaf is None else program.spend(leaf)
    return (b.from_utxo("ab" * 32, 0, sats=20_000)
            .to(program.address, 19_000).to_psbt())


@pytest.mark.parametrize("sighash", ALL_TYPES)
@pytest.mark.parametrize("leaf", [None, "bob"])
def test_signature_carries_sighash(keys, sighash, leaf):
    alice, bob = keys
    p = _program(alice, bob)
    psbt = _psbt(p, leaf)
    psbt.sign_with(alice if leaf is None else bob, 0, sighash=sighash)
    inp = psbt.inputs[0]
    sig = inp.tap_key_sig if leaf is None else next(iter(inp.tap_script_sigs.values()))
    if sighash == SIGHASH_DEFAULT:
        assert len(sig) == 64
    else:
        assert len(sig) == 65 and sig[-1] == sighash


def test_psbt_sighash_field_is_followed(keys):
    alice, bob = keys
    psbt = _psbt(_program(alice, bob))
    psbt.inputs[0].unknown.append((bytes([PSBT_IN_SIGHASH_TYPE]), (0x83).to_bytes(4, "little")))
    psbt.sign_with(alice, 0)
    assert psbt.inputs[0].tap_key_sig[-1] == 0x83
    with pytest.raises(ValueError, match="PSBT_IN_SIGHASH_TYPE"):
        psbt.sign_with(alice, 0, sighash=SIGHASH_ALL)


@pytest.mark.parametrize("bad", [0x04, 0x80, 0x84, 0xFF])
def test_invalid_sighash(keys, bad):
    alice, bob = keys
    with pytest.raises(ValueError):
        _psbt(_program(alice, bob)).sign_with(alice, 0, sighash=bad)


def test_single_needs_an_output(keys):
    alice, bob = keys
    p = _program(alice, bob)
    psbt = (p.keypath().from_utxos([("ab" * 32, 0, 10_000), ("cd" * 32, 1, 10_000)])
            .to(p.address, 19_000).to_psbt())
    psbt.sign_with(alice, 0, sighash=SIGHASH_SINGLE)
    with pytest.raises(ValueError, match="SIGHASH_SINGLE"):
        psbt.sign_with(alice, 1, sighash=SIGHASH_SINGLE)


# ── commitment checks ────────────────────────────────────────────────

def _flip(b, i=-1):
    b = bytearray(b)
    b[i] ^= 1
    return bytes(b)


def _reparse(psbt):
    return Psbt.from_base64(psbt.to_base64())


@pytest.mark.parametrize("tamper", ["merkle_root", "internal_key", "output", "drop_root",
                                    "not_p2tr", "no_internal_key"])
def test_keypath_refuses_mismatched_commitment(keys, tamper):
    alice, bob = keys
    psbt = _reparse(_psbt(_program(alice, bob)))
    inp = psbt.inputs[0]
    amount, spk = inp.witness_utxo
    if tamper == "merkle_root":
        inp.tap_merkle_root = _flip(inp.tap_merkle_root)
    elif tamper == "internal_key":
        inp.tap_internal_key = bytes.fromhex(bob.xonly)
    elif tamper == "output":
        inp.witness_utxo = (amount, _flip(spk))
    elif tamper == "drop_root":
        inp.tap_merkle_root = None
    elif tamper == "not_p2tr":
        inp.witness_utxo = (amount, bytes.fromhex("0014") + bytes(20))
    elif tamper == "no_internal_key":
        inp.tap_internal_key = None
    with pytest.raises(ValueError):
        psbt.sign_with(alice, 0, keypath=True)
    assert psbt.inputs[0].tap_key_sig is None


@pytest.mark.parametrize("tamper", ["path", "parity", "internal", "script", "root_field"])
def test_scriptpath_refuses_mismatched_commitment(keys, tamper):
    alice, bob = keys
    psbt = _reparse(_psbt(_program(alice, bob), "bob"))
    inp = psbt.inputs[0]
    script, cb = inp.tap_leaf_script
    if tamper == "path":
        cb = _flip(cb)
    elif tamper == "parity":
        cb = _flip(cb, 0)
    elif tamper == "internal":
        cb = cb[:1] + bytes.fromhex(bob.xonly) + cb[33:]
    elif tamper == "script":
        script = script + b"\x75\x51"  # OP_DROP OP_1 appended, still contains bob's key
    inp.tap_leaf_script = (script, cb)
    if tamper == "root_field":
        inp.tap_merkle_root = bytes(32)
    with pytest.raises(ValueError):
        psbt.sign_with(bob, 0)
    assert not psbt.inputs[0].tap_script_sigs


def test_untampered_psbt_still_signs(keys):
    alice, bob = keys
    for leaf, key in ((None, alice), ("bob", bob)):
        psbt = _reparse(_psbt(_program(alice, bob), leaf))
        psbt.sign_with(key, 0)
        psbt.finalize()
