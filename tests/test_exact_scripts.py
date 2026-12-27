"""Scripts read from a PSBT must come out byte for byte.

bitcoin-utils parses scripts into operations and serializes them again, which
rewrites non-minimal pushes, truncated pushes and unknown operations. Up to
0.4.0 btcaaron signed the rewritten transaction.
"""
import base64
import struct

import pytest

from btcaaron import Key, TapTree
from btcaaron.psbt import Psbt, PsbtV2
from btcaaron.script.script import ExactScript, Script

D, H = bytes(range(32)), bytes(range(20))
SCRIPTS = {
    "p2tr": b"\x51\x20" + D,
    "p2wpkh": b"\x00\x14" + H,
    "p2pkh": b"\x76\xa9\x14" + H + b"\x88\xac",
    "op_return_80": b"\x6a\x4c\x50" + bytes(80),
    "pushdata1_for_32": b"\x6a\x4c\x20" + D,
    "pushdata2_for_32": b"\x6a\x4d\x20\x00" + D,
    "unknown_ops": b"\xb3\xcc\xce",
    "truncated_push": b"\x51\x28" + D,
    "op_return_300": b"\x6a\x4d\x2c\x01" + bytes(300),
    "empty": b"",
}


def compact(n):
    return bytes([n]) if n < 253 else b"\xfd" + struct.pack("<H", n)


def psbt_paying(spk):
    key = Key.from_hex("11" * 32)
    prog = TapTree(internal_key=key, network="regtest").hashlock("s", label="h").build()
    raw = base64.b64decode(prog.keypath().from_utxo("aa" * 32, 0, sats=10000)
                           .to(prog.address, 9000).to_psbt().to_base64())
    n = raw[7]
    tx = raw[8:8 + n]
    i = tx.index(struct.pack("<q", 9000)) + 8
    new = tx[:i] + compact(len(spk)) + spk + tx[i + 1 + tx[i]:]
    return key, new, base64.b64encode(raw[:7] + compact(len(new)) + new + raw[8 + n:]).decode()


@pytest.mark.parametrize("name", SCRIPTS)
def test_output_script_survives_v0(name):
    spk = SCRIPTS[name]
    key, unsigned, b64 = psbt_paying(spk)
    psbt = Psbt.from_base64(b64)
    assert psbt.to_base64() == b64
    psbt.sign_with(key, 0)
    psbt.finalize()
    signed = bytes.fromhex(psbt.extract_transaction().serialize())
    assert compact(len(spk)) + spk + b"\x01\x40" in signed


@pytest.mark.parametrize("name", SCRIPTS)
def test_output_script_survives_v2(name):
    spk = SCRIPTS[name]
    key, _, b64 = psbt_paying(spk)
    v2 = PsbtV2.from_base64(PsbtV2.from_psbt_v0(Psbt.from_base64(b64)).to_base64())
    assert v2.outputs[0].script_pubkey == spk
    v2.sign_with(key, 0)
    v2.finalize()
    assert compact(len(spk)) + spk + b"\x01\x40" in bytes.fromhex(v2.extract_transaction().serialize())


@pytest.mark.parametrize("name", SCRIPTS)
def test_exact_script(name):
    raw = SCRIPTS[name]
    s = ExactScript(raw)
    assert s.to_bytes() == raw and ExactScript.copy(s) == s
    assert Script.from_hex(raw.hex()).to_hex() == raw.hex()
