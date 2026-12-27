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
    else:
        assert "taproot_merkle_root" not in inp
    assert inp["witness_utxo"]["scriptPubKey"]["address"] == program.address


@pytest.mark.parametrize("n", [0, 1, 2, 3, 4, 5])
def test_core_signs_keypath_from_psbt(node, alice, n):
    program = _program(alice, n)
    psbt = _keypath_psbt(node, program)
    signed = node.rpc("descriptorprocesspsbt", psbt.to_base64(),
                      [f"tr({alice.wif})"], "DEFAULT", True, True)
    assert signed["complete"]
    node.broadcast_and_confirm(signed["hex"])


@pytest.mark.parametrize("n", [0, 1, 2, 3])
def test_core_finalizes_btcaaron_signature(node, alice, n):
    program = _program(alice, n)
    psbt = _keypath_psbt(node, program)
    psbt.sign_with(alice, 0)
    done = node.rpc("finalizepsbt", psbt.to_base64())
    assert done["complete"]
    node.broadcast_and_confirm(done["hex"])


def _desc(node, d):
    return node.rpc("getdescriptorinfo", d)["descriptor"]


def test_core_wallet_psbt_survives_btcaaron(node):
    """Fields btcaaron does not model (BIP 32 paths, non-witness UTXO, output maps) are kept."""
    from btcaaron.psbt import Psbt
    dest = node.wallet("getnewaddress", "", "bech32m")
    core = node.wallet("walletcreatefundedpsbt", [], [{dest: 0.001}], 0, {}, True)["psbt"]
    again = Psbt.from_base64(core).to_base64()
    assert node.rpc("decodepsbt", again) == node.rpc("decodepsbt", core)


def test_two_output_psbt(node, alice):
    """Every output gets its own map; Core rejected btcaaron PSBTs with 2+ outputs before."""
    program = _program(alice, 3)
    txid, vout, sats = node.fund(program.address, FUND)
    psbt = (program.keypath().from_utxo(txid, vout, sats=sats)
            .to(node.wallet("getnewaddress"), 20_000)
            .to(program.address, SEND - 20_000)
            .to_psbt())
    assert len(node.rpc("decodepsbt", psbt.to_base64())["outputs"]) == 2
    psbt.sign_with(alice, 0)
    done = node.rpc("finalizepsbt", psbt.to_base64())
    assert done["complete"]
    node.broadcast_and_confirm(done["hex"])


def test_core_signs_script_path(node):
    """Core reads PSBT_IN_TAP_LEAF_SCRIPT from btcaaron and signs that leaf."""
    a, b, c = (Key.generate("regtest") for _ in range(3))
    program = (TapTree(internal_key=a, network="regtest")
               .checksig(b, label="b").checksig(c, label="c")).build()
    pubdesc = _desc(node, f"tr({a.xonly},{{pk({b.xonly}),pk({c.xonly})}})")
    assert node.rpc("deriveaddresses", pubdesc)[0] == program.address
    txid, vout, sats = node.fund(program.address, FUND)
    psbt = (program.spend("b").from_utxo(txid, vout, sats=sats)
            .to(node.wallet("getnewaddress"), SEND).to_psbt())
    inp = node.rpc("decodepsbt", psbt.to_base64())["inputs"][0]
    assert inp["taproot_scripts"][0]["script"] == program.leaf("b").script_hex
    signed = node.rpc("descriptorprocesspsbt", psbt.to_base64(),
                      [f"tr({a.xonly},{{pk({b.wif}),pk({c.xonly})}})"], "DEFAULT", True, True)
    assert signed["complete"]
    node.broadcast_and_confirm(signed["hex"])


@pytest.mark.parametrize("tree", [False, True])
def test_btcaaron_signs_core_psbt(node, tree):
    """A PSBT created and updated by Core, key-path signed by btcaaron.

    With a script tree the tweak must come from PSBT_IN_TAP_MERKLE_ROOT,
    since nothing else in the PSBT tells btcaaron about the tree.
    """
    from btcaaron.psbt import Psbt
    a, b, c = (Key.generate("regtest") for _ in range(3))
    t = TapTree(internal_key=a, network="regtest")
    if tree:
        t.checksig(b, label="b").checksig(c, label="c")
        pubdesc = _desc(node, f"tr({a.xonly},{{pk({b.xonly}),pk({c.xonly})}})")
    else:
        pubdesc = _desc(node, f"tr({a.xonly})")
    program = t.build()
    txid, vout, sats = node.fund(program.address, FUND)
    core = node.rpc("createpsbt", [{"txid": txid, "vout": vout}],
                    [{node.wallet("getnewaddress"): SEND / 1e8}])
    core = node.rpc("utxoupdatepsbt", core, [pubdesc])
    psbt = Psbt.from_base64(core)
    assert (psbt.inputs[0].tap_merkle_root is not None) == tree
    psbt.sign_with(a, 0)
    done = node.rpc("finalizepsbt", psbt.to_base64())
    assert done["complete"]
    node.broadcast_and_confirm(done["hex"])


SIGHASHES = [0x00, 0x01, 0x02, 0x03, 0x81, 0x82, 0x83]


@pytest.mark.parametrize("sighash", SIGHASHES, ids=lambda h: f"0x{h:02x}")
@pytest.mark.parametrize("path", ["keypath", "scriptpath"])
def test_core_accepts_every_sighash(node, sighash, path):
    """btcaaron signs two inputs with each Taproot sighash type; Core's mempool verifies them."""
    a, b = Key.generate("regtest"), Key.generate("regtest")
    program = TapTree(internal_key=a, network="regtest").checksig(b, label="b").build()
    utxos = [node.fund(program.address, FUND) for _ in range(2)]
    builder = program.keypath() if path == "keypath" else program.spend("b")
    psbt = (builder.from_utxos(utxos)
            .to(node.wallet("getnewaddress"), SEND)
            .to(node.wallet("getnewaddress"), SEND)
            .to_psbt())
    signer = a if path == "keypath" else b
    for i in range(2):
        psbt.sign_with(signer, i, sighash=sighash)
    done = node.rpc("finalizepsbt", psbt.to_base64())
    assert done["complete"]
    node.broadcast_and_confirm(done["hex"])


@pytest.mark.parametrize("sighash", [0x01, 0x83], ids=lambda h: f"0x{h:02x}")
def test_core_psbt_with_sighash_type(node, sighash):
    """Core sets PSBT_IN_SIGHASH_TYPE; btcaaron follows it without being told."""
    from btcaaron.psbt import Psbt
    a = Key.generate("regtest")
    program = TapTree(internal_key=a, network="regtest").build()
    txid, vout, sats = node.fund(program.address, FUND)
    names = {0x01: "ALL", 0x83: "SINGLE|ANYONECANPAY"}
    core = node.rpc("createpsbt", [{"txid": txid, "vout": vout}],
                    [{node.wallet("getnewaddress"): SEND / 1e8}])
    core = node.rpc("descriptorprocesspsbt", core, [_desc(node, f"tr({a.xonly})")],
                    names[sighash], True, False)["psbt"]
    assert node.rpc("decodepsbt", core)["inputs"][0]["sighash"] == names[sighash]
    psbt = Psbt.from_base64(core)
    psbt.sign_with(a, 0)
    assert psbt.inputs[0].tap_key_sig[-1] == sighash
    done = node.rpc("finalizepsbt", psbt.to_base64())
    assert done["complete"]
    node.broadcast_and_confirm(done["hex"])


def test_refuses_core_psbt_with_wrong_merkle_root(node):
    """A Core PSBT whose merkle root was swapped for another tree's is not signed."""
    from btcaaron.psbt import Psbt
    a, b, c = (Key.generate("regtest") for _ in range(3))
    program = TapTree(internal_key=a, network="regtest").checksig(b, label="b").build()
    other = TapTree(internal_key=a, network="regtest").checksig(c, label="c").build()
    txid, vout, sats = node.fund(program.address, FUND)
    core = node.rpc("createpsbt", [{"txid": txid, "vout": vout}],
                    [{node.wallet("getnewaddress"): SEND / 1e8}])
    core = node.rpc("utxoupdatepsbt", core, [_desc(node, f"tr({a.xonly},pk({b.xonly}))")])
    psbt = Psbt.from_base64(core)
    psbt.inputs[0].tap_merkle_root = other.merkle_root_bytes()
    with pytest.raises(ValueError, match="do not match the output key"):
        psbt.sign_with(a, 0, keypath=True)


# scriptPubKey sizes around the one-byte / three-byte compact-size boundary
@pytest.mark.parametrize("data_len,spk_len", [(249, 252), (250, 253), (253, 256), (400, 404)])
@pytest.mark.parametrize("path", ["keypath", "scriptpath"])
def test_core_accepts_long_output_script(node, path, data_len, spk_len):
    """Signatures over an output script of 253 bytes or more are valid in a block."""
    from btcaaron.psbt import Psbt
    a, b = Key.generate("regtest"), Key.generate("regtest")
    program = TapTree(internal_key=a, network="regtest").checksig(b, label="b").build()
    txid, vout, sats = node.fund(program.address, FUND)
    core = node.rpc("createpsbt", [{"txid": txid, "vout": vout}],
                    [{node.wallet("getnewaddress"): 40_000 / 1e8}, {"data": "ab" * data_len}])
    tx = node.rpc("decodepsbt", core)["tx"]
    assert len(tx["vout"][1]["scriptPubKey"]["hex"]) // 2 == spk_len
    psbt = Psbt.from_base64(core)
    donor = (program.keypath() if path == "keypath" else program.spend("b"))
    donor = donor.from_utxo(txid, vout, sats=sats).to(node.wallet("getnewaddress"), SEND).to_psbt()
    psbt.inputs[0] = donor.inputs[0]
    psbt.sign_with(a if path == "keypath" else b, 0)
    done = node.rpc("finalizepsbt", psbt.to_base64())
    assert done["complete"]
    # generateblock checks consensus only, so relay limits on OP_RETURN size do not matter
    block = node.rpc("generateblock", node.wallet("getnewaddress"), [done["hex"]])["hash"]
    assert len(node.rpc("getblock", block)["tx"]) == 2
