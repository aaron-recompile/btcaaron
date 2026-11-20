"""
PSBTs built by btcaaron, read and signed by Bitcoin Core.

Core signs a key-path input from the PSBT's PSBT_IN_TAP_INTERNAL_KEY and
PSBT_IN_TAP_MERKLE_ROOT alone, so a wrong merkle root gives a signature for
the wrong output key and the spend is rejected.
"""

import pytest

from btcaaron import Key, TapTree

FUND = 50_000
SEND = 49_000


@pytest.fixture(scope="module")
def alice():
    return Key.generate("regtest")


def _program(alice, n):
    t = TapTree(internal_key=alice, network="regtest")
    for i in range(n):
        t.hashlock(f"secret{i}", label=f"h{i}")
    return t.build()


def _keypath_psbt(node, program):
    txid, vout, sats = node.fund(program.address, FUND)
    return (program.keypath()
            .from_utxo(txid, vout, sats=sats)
            .to(node.wallet("getnewaddress"), SEND)
            .to_psbt())


@pytest.mark.parametrize("n", [0, 1, 2, 3, 4, 5])
def test_core_decodes_taproot_fields(node, alice, n):
    program = _program(alice, n)
    psbt = _keypath_psbt(node, program)
    inp = node.rpc("decodepsbt", psbt.to_base64())["inputs"][0]
    assert inp["taproot_internal_key"] == program.internal_key
    if n:
        assert inp["taproot_merkle_root"] == program.merkle_root
    assert inp["witness_utxo"]["scriptPubKey"]["address"] == program.address


@pytest.mark.parametrize("n", [0, 1, 2, 3, 4, 5])
def test_core_signs_keypath_from_psbt(node, alice, n):
    program = _program(alice, n)
    psbt = _keypath_psbt(node, program)
    signed = node.rpc("descriptorprocesspsbt", psbt.to_base64(),
                      [f"tr({alice.wif})"], "DEFAULT", True, True)
    assert signed["complete"]
    node.broadcast_and_confirm(signed["hex"])


@pytest.mark.parametrize("n", [2, 3])
def test_core_finalizes_btcaaron_signature(node, alice, n):
    program = _program(alice, n)
    psbt = _keypath_psbt(node, program)
    psbt.sign_with(alice, 0)
    done = node.rpc("finalizepsbt", psbt.to_base64())
    assert done["complete"]
    node.broadcast_and_confirm(done["hex"])
