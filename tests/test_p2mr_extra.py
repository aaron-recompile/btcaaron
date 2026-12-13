"""
P2MR (BIP 360) boundary tests and regression tests for the sigmsg.py fixes.

* depth 128 accepted, 129 refused (also when the deep leaf is not the one spent)
* empty leaf script allowed (BIP 341), odd leaf version refused
* the example address in BIP 360 "Address Format" decodes to witness v2 / 32 bytes
* witness sizes match the BIP 360 "Transaction Size and Fees" formulas, m = 0..10
* btcaaron.sigmsg (bitcoin-utils based) reproduces every BIP 360 sigMsg vector,
  including the annex one (annex support added on this branch)
* btcaaron.sigmsg uses CompactSize for output / prevout script lengths (>= 253 bytes)
"""

import json
from pathlib import Path

import pytest
from bitcoinutils.script import Script
from bitcoinutils.setup import setup
from bitcoinutils.transactions import Transaction, TxInput, TxOutput

from btcaaron import p2mr_spend as ps
from btcaaron.sigmsg import compute_sigmsg_preimage
from btcaaron.tree import p2mr as P
from btcaaron.tree.tapmath import compact_size

A = {"leafVersion": 0xC0, "script": "51"}
B = {"leafVersion": 0xC0, "script": "52"}


def chain(depth, leaf=A):
    t = leaf
    for _ in range(depth):
        t = [t, B]
    return t


@pytest.fixture(autouse=True)
def _net():
    setup("testnet")


def test_depth_128_ok_129_refused():
    root, leaves = P.walk(chain(128))
    assert len(leaves[0].control_block) == 1 + 32 * 128
    assert P.verify_control_block(root, b"\x51", leaves[0].control_block) == 0xC0
    with pytest.raises(P.P2MRError):
        P.walk(chain(129))
    with pytest.raises(P.P2MRError):
        P.walk([B, chain(128)])  # shallow spend leaf, sibling subtree reaches 129


def test_control_block_checks():
    root, leaves = P.walk([A, B])
    cb = leaves[0].control_block
    with pytest.raises(P.P2MRError, match="invalid control byte"):
        P.verify_control_block(root, b"\x51", bytes([cb[0] & 0xFE]) + cb[1:])
    with pytest.raises(P.P2MRError, match="invalid control block size"):
        P.verify_control_block(root, b"\x51", cb + b"\x00")
    with pytest.raises(P.P2MRError, match="invalid control block size"):
        P.verify_control_block(root, b"\x51", bytes([0xC1]) + b"\x00" * 32 * 129)


def test_empty_leaf_and_odd_version():
    t = [{"leafVersion": 0xC0, "script": ""}, A]
    root, leaves = P.walk(t)
    assert P.verify_control_block(root, b"", leaves[0].control_block) == 0xC0
    with pytest.raises(P.P2MRError):
        P.merkle_root([{"leafVersion": 0xC1, "script": "51"}, A])
    with pytest.raises(P.P2MRError):
        P.merkle_root([A, B, A])


def test_bip_example_address_and_networks():
    hrp, ver, prog = P.decode_address("bc1zzmv50jjgxxhww6ve4g5zpewrkjqhr06fyujpm20tuezdlxmfphcqfc80ve")
    assert (hrp, ver, len(prog)) == ("bc", 2, 32)
    assert P.encode_address(prog, "bc") == "bc1zzmv50jjgxxhww6ve4g5zpewrkjqhr06fyujpm20tuezdlxmfphcqfc80ve"
    p = P.P2MRProgram(A, network="regtest")
    assert p.address.startswith("bcrt1z")
    assert P.P2MRProgram(A, network="testnet").address.startswith("tb1z")
    assert P.decode_address(p.address)[2] == p.root


@pytest.mark.parametrize("m", range(0, 11))
def test_witness_size_formula(m):
    pk = ps.schnorr_pubkey(b"\x01" * 32)
    t = chain(m, {"leafVersion": 0xC0, "script": "20" + pk.hex() + "ac"})
    w = P.P2MRProgram(t).witness(0, [b"\x00" * 64])
    size = len(compact_size(len(w)) + b"".join(compact_size(len(x)) + x for x in w))
    assert size == (103 + 32 * m if m <= 7 else 105 + 32 * m)
    cbt = 33 + 32 * m
    p2tr = 1 + 65 + 35 + len(compact_size(cbt)) + cbt
    assert p2tr - size == (34 if m == 7 else 32)


def _leaves(t):
    return [t] if isinstance(t, dict) else [x for s in t for x in _leaves(s)]


def test_legacy_sigmsg_reproduces_p2mr_vectors():
    d = json.loads((Path(__file__).parent / "vectors" / "bip360" / "p2mr_spending.json").read_text())
    n = 0
    for g in d["scriptPathSpending"]:
        tx = Transaction.from_raw(g["given"]["rawUnsignedTx"])
        spks = [Script.from_raw(u["scriptPubKey"]) for u in g["given"]["utxosSpent"]]
        amts = [u["amountSats"] for u in g["given"]["utxosSpent"]]
        for inp in g["inputSpending"]:
            gv = inp["given"]
            if gv["hashType"] is None:
                continue
            lf = [x for x in _leaves(gv["scriptTree"]) if x["id"] == gv["leafId"]][0]
            m = compute_sigmsg_preimage(
                tx, gv["txinIndex"], spks, amts, ext_flag=1, script=Script.from_raw(lf["script"]),
                leaf_ver=lf["leafVersion"], sighash=gv["hashType"],
                annex=bytes.fromhex(gv["annex"]) if gv["annex"] else None)
            assert m.hex() == inp["intermediary"]["sigMsg"]
            n += 1
    assert n == 10


@pytest.mark.parametrize("n", [252, 253, 254, 256, 300, 10000])
def test_sigmsg_long_output_script_compactsize(n):
    data = b"\x6a\x4d" + (n - 4).to_bytes(2, "little") + b"\xab" * (n - 4)
    tx = Transaction([TxInput("aa" * 32, 0)], [TxOutput(1000, Script.from_raw(data.hex()))])
    raw = ps.Tx.parse(bytes.fromhex(tx.serialize()))
    spk_in = Script.from_raw("5220" + "11" * 32)
    good = ps.sigmsg(raw, 0, [bytes.fromhex(spk_in.to_hex())], [5000], 0, ps.tapleaf_hash(b"\x51", 0xC0))
    old = compute_sigmsg_preimage(tx, 0, [spk_in], [5000], ext_flag=1, script=Script.from_raw("51"), sighash=0)
    assert old == good


def test_spend_roundtrip_sign_and_verify():
    sk = bytes(range(1, 33))
    leaf = {"leafVersion": 0xC0, "script": "20" + ps.schnorr_pubkey(sk).hex() + "ac"}
    prog = P.P2MRProgram([leaf, chain(5)], network="regtest")
    tx = ps.Tx(2, [ps.TxIn(b"\x22" * 32, 1, b"", 0xFFFFFFFD)], [ps.TxOut(9000, b"\x51")], 0)
    for ht in (0x00, 0x01, 0x02, 0x03, 0x81, 0x82, 0x83):
        for annex in (None, b"\x50\x01"):
            msg = ps.sighash(tx, 0, [prog.script_pubkey], [10000], ht, prog.leaf(0).leaf_hash, annex)
            sig = ps.schnorr_sign(msg, sk) + (bytes([ht]) if ht else b"")
            tx.inputs[0].witness = prog.witness(0, [sig], annex)
            ps.verify_p2mr_input(tx, 0, [prog.script_pubkey], [10000])
            bad = bytearray(sig)
            bad[5] ^= 1
            tx.inputs[0].witness = prog.witness(0, [bytes(bad)], annex)
            with pytest.raises(P.P2MRError, match="invalid signature"):
                ps.verify_p2mr_input(tx, 0, [prog.script_pubkey], [10000])
