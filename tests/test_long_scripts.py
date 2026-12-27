"""
Script lengths of 253 bytes and more take a three-byte compact size.

0.3.0 wrote one byte: wrong digests for 253-255, ValueError or struct.error
from 256. The expected bytes are built here from the BIP text.
"""

import hashlib
import struct

import pytest
from bitcoinutils.script import Script
from bitcoinutils.transactions import Transaction, TxInput, TxOutput

from btcaaron.bip118 import msg118
from btcaaron.sigmsg import compute_sigmsg_preimage

P2TR = Script(["OP_1", "11" * 32])


def _cs(n):
    return bytes([n]) if n < 0xFD else b"\xfd" + struct.pack("<H", n)


def _long_script(size):
    # OP_RETURN + PUSHDATA1/2 + data
    n = size - 3 if size - 3 <= 0xFF else size - 4
    s = Script(["OP_RETURN", "ab" * n])
    assert len(s.to_bytes()) == size
    return s


def _tx(out_script):
    return Transaction([TxInput("22" * 32, 0)], [TxOutput(1000, out_script)], has_segwit=True)


def _sha_output(script):
    raw = script.to_bytes()
    return hashlib.sha256(struct.pack("<Q", 1000) + _cs(len(raw)) + raw).digest()


SIZES = [252, 253, 255, 256, 300]


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("sighash", [0x00, 0x03])
def test_sigmsg_output_script(size, sighash):
    s = _long_script(size)
    msg = compute_sigmsg_preimage(_tx(s), 0, [P2TR], [2000], sighash=sighash)
    assert _sha_output(s) in msg


@pytest.mark.parametrize("size", SIZES)
def test_sigmsg_spent_script(size):
    s = _long_script(size)
    raw = s.to_bytes()
    msg = compute_sigmsg_preimage(_tx(P2TR), 0, [s], [2000])
    assert hashlib.sha256(_cs(len(raw)) + raw).digest() in msg


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("hash_type", [0x41, 0x43, 0xC1, 0xC3])
def test_bip118_output_script(size, hash_type):
    s = _long_script(size)
    assert _sha_output(s) in msg118(_tx(s), 0, [P2TR], [2000], hash_type)
