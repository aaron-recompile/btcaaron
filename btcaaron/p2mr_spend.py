"""
btcaaron.p2mr_spend - BIP 360 P2MR spending: signature message, BIP 340
signatures and a small reference validator for one P2MR input.

Standard library only, raw-bytes based (no bitcoin-utils objects), so the
signature message can be checked byte for byte against the BIP 360 vectors.

BIP 360 says the common signature message for P2MR "is exactly the same
procedure" as BIP 342's, i.e. BIP 341 SigMsg with ext_flag = 1 followed by
tapleaf_hash || key_version (0x00) || codesep_pos.

The validator implements BIP 360 "Script Validation" in full for the witness /
annex / control block / Merkle part. Tapscript execution is a deliberately
small subset (pushes, OP_1..16, CHECKSIG/CHECKSIGVERIFY/CHECKSIGADD, VERIFY,
EQUAL(VERIFY), DROP, DUP, SHA256, RETURN, plus the OP_SUCCESSx pre-scan); any
other opcode raises :class:`Unsupported` rather than guessing.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from .tree.p2mr import ANNEX_TAG, P2MRError, verify_control_block
from .tree.tapmath import LEAF_VERSION, compact_size, tagged_hash, tapleaf_hash

SIGHASH_DEFAULT = 0x00
SIGHASH_ALL = 0x01
SIGHASH_NONE = 0x02
SIGHASH_SINGLE = 0x03
SIGHASH_ANYONECANPAY = 0x80
VALID_HASH_TYPES = (0x00, 0x01, 0x02, 0x03, 0x81, 0x82, 0x83)


class Unsupported(Exception):
    """The mini interpreter does not implement this opcode."""


# ---------------------------------------------------------------------------
# Transactions (raw)
# ---------------------------------------------------------------------------

def _read_cs(b: bytes, i: int) -> Tuple[int, int]:
    n = b[i]
    if n < 0xFD:
        return n, i + 1
    if n == 0xFD:
        return struct.unpack_from("<H", b, i + 1)[0], i + 3
    if n == 0xFE:
        return struct.unpack_from("<I", b, i + 1)[0], i + 5
    return struct.unpack_from("<Q", b, i + 1)[0], i + 9


@dataclass
class TxIn:
    txid_le: bytes  # 32 bytes, internal byte order
    vout: int
    script_sig: bytes
    sequence: int
    witness: List[bytes] = field(default_factory=list)


@dataclass
class TxOut:
    amount: int
    script_pubkey: bytes


@dataclass
class Tx:
    version: int
    inputs: List[TxIn]
    outputs: List[TxOut]
    locktime: int

    @classmethod
    def parse(cls, raw: bytes) -> "Tx":
        i = 0
        version = struct.unpack_from("<i", raw, i)[0]
        i += 4
        segwit = raw[i] == 0 and raw[i + 1] == 1
        if segwit:
            i += 2
        n_in, i = _read_cs(raw, i)
        ins = []
        for _ in range(n_in):
            txid = raw[i:i + 32]
            vout = struct.unpack_from("<I", raw, i + 32)[0]
            i += 36
            sl, i = _read_cs(raw, i)
            ss = raw[i:i + sl]
            i += sl
            seq = struct.unpack_from("<I", raw, i)[0]
            i += 4
            ins.append(TxIn(txid, vout, ss, seq))
        n_out, i = _read_cs(raw, i)
        outs = []
        for _ in range(n_out):
            amt = struct.unpack_from("<q", raw, i)[0]
            i += 8
            sl, i = _read_cs(raw, i)
            outs.append(TxOut(amt, raw[i:i + sl]))
            i += sl
        if segwit:
            for tin in ins:
                n, i = _read_cs(raw, i)
                for _ in range(n):
                    l, i = _read_cs(raw, i)
                    tin.witness.append(raw[i:i + l])
                    i += l
        locktime = struct.unpack_from("<I", raw, i)[0]
        i += 4
        if i != len(raw):
            raise ValueError("trailing bytes in transaction")
        return cls(version, ins, outs, locktime)

    def serialize(self, with_witness: bool = True) -> bytes:
        has_w = with_witness and any(t.witness for t in self.inputs)
        b = struct.pack("<i", self.version)
        if has_w:
            b += b"\x00\x01"
        b += compact_size(len(self.inputs))
        for t in self.inputs:
            b += t.txid_le + struct.pack("<I", t.vout) + compact_size(len(t.script_sig)) + t.script_sig
            b += struct.pack("<I", t.sequence)
        b += compact_size(len(self.outputs))
        for o in self.outputs:
            b += struct.pack("<q", o.amount) + compact_size(len(o.script_pubkey)) + o.script_pubkey
        if has_w:
            for t in self.inputs:
                b += compact_size(len(t.witness))
                for w in t.witness:
                    b += compact_size(len(w)) + w
        b += struct.pack("<I", self.locktime)
        return b


def _sha(b: bytes) -> bytes:
    return hashlib.sha256(b).digest()


def _ser_out(o: TxOut) -> bytes:
    return struct.pack("<q", o.amount) + compact_size(len(o.script_pubkey)) + o.script_pubkey


# ---------------------------------------------------------------------------
# Signature message (BIP 341 SigMsg + BIP 342 extension)
# ---------------------------------------------------------------------------

def sigmsg(
    tx: Tx,
    idx: int,
    spent_spks: Sequence[bytes],
    amounts: Sequence[int],
    hash_type: int,
    leaf_hash: bytes,
    annex: Optional[bytes] = None,
    codesep_pos: int = 0xFFFFFFFF,
) -> bytes:
    """Return epoch(0x00) || SigMsg(hash_type, ext_flag=1) || ext. Raises on bad hash_type."""
    if hash_type not in VALID_HASH_TYPES:
        raise P2MRError("invalid hash type")
    out_type = SIGHASH_ALL if hash_type == 0 else hash_type & 3
    acp = bool(hash_type & SIGHASH_ANYONECANPAY)
    m = bytes([0, hash_type]) + struct.pack("<i", tx.version) + struct.pack("<I", tx.locktime)
    if not acp:
        m += _sha(b"".join(t.txid_le + struct.pack("<I", t.vout) for t in tx.inputs))
        m += _sha(b"".join(struct.pack("<q", a) for a in amounts))
        m += _sha(b"".join(compact_size(len(s)) + s for s in spent_spks))
        m += _sha(b"".join(struct.pack("<I", t.sequence) for t in tx.inputs))
    if out_type == SIGHASH_ALL:
        m += _sha(b"".join(_ser_out(o) for o in tx.outputs))
    spend_type = 2 + (1 if annex is not None else 0)  # ext_flag = 1
    m += bytes([spend_type])
    if acp:
        t = tx.inputs[idx]
        m += t.txid_le + struct.pack("<I", t.vout)
        m += struct.pack("<q", amounts[idx])
        m += compact_size(len(spent_spks[idx])) + spent_spks[idx]
        m += struct.pack("<I", t.sequence)
    else:
        m += struct.pack("<I", idx)
    if annex is not None:
        m += _sha(compact_size(len(annex)) + annex)
    if out_type == SIGHASH_SINGLE:
        if idx >= len(tx.outputs):
            raise P2MRError("invalid hash type")  # BIP 341: SINGLE needs output idx; Core: SCHNORR_SIG_HASHTYPE
        m += _sha(_ser_out(tx.outputs[idx]))
    m += leaf_hash + b"\x00" + struct.pack("<I", codesep_pos)
    return m


def sighash(*args, **kwargs) -> bytes:
    return tagged_hash("TapSighash", sigmsg(*args, **kwargs))


# ---------------------------------------------------------------------------
# BIP 340 (pure Python reference arithmetic; test use only, not constant time)
# ---------------------------------------------------------------------------

_P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_G = (
    0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
    0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8,
)


def _add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    if p1[0] == p2[0] and p1[1] != p2[1]:
        return None
    if p1 == p2:
        lam = 3 * p1[0] * p1[0] * pow(2 * p1[1], _P - 2, _P) % _P
    else:
        lam = (p2[1] - p1[1]) * pow(p2[0] - p1[0], _P - 2, _P) % _P
    x3 = (lam * lam - p1[0] - p2[0]) % _P
    return (x3, (lam * (p1[0] - x3) - p1[1]) % _P)


def _mul(p, n):
    r = None
    for i in range(256):
        if (n >> i) & 1:
            r = _add(r, p)
        p = _add(p, p)
    return r


def _lift_x(x: int):
    if x >= _P:
        return None
    y_sq = (pow(x, 3, _P) + 7) % _P
    y = pow(y_sq, (_P + 1) // 4, _P)
    if pow(y, 2, _P) != y_sq:
        return None
    return (x, y if y & 1 == 0 else _P - y)


def schnorr_pubkey(seckey: bytes) -> bytes:
    d = int.from_bytes(seckey, "big")
    if not (1 <= d < _N):
        raise ValueError("bad secret key")
    return _mul(_G, d)[0].to_bytes(32, "big")


def schnorr_sign(msg: bytes, seckey: bytes, aux: bytes = b"\x00" * 32) -> bytes:
    d0 = int.from_bytes(seckey, "big")
    if not (1 <= d0 < _N):
        raise ValueError("bad secret key")
    P = _mul(_G, d0)
    d = d0 if P[1] % 2 == 0 else _N - d0
    t = (d ^ int.from_bytes(tagged_hash("BIP0340/aux", aux), "big")).to_bytes(32, "big")
    px = P[0].to_bytes(32, "big")
    k0 = int.from_bytes(tagged_hash("BIP0340/nonce", t + px + msg), "big") % _N
    if k0 == 0:
        raise ValueError("nonce is zero")
    R = _mul(_G, k0)
    k = k0 if R[1] % 2 == 0 else _N - k0
    rx = R[0].to_bytes(32, "big")
    e = int.from_bytes(tagged_hash("BIP0340/challenge", rx + px + msg), "big") % _N
    return rx + ((k + e * d) % _N).to_bytes(32, "big")


def schnorr_verify(msg: bytes, pubkey: bytes, sig: bytes) -> bool:
    if len(pubkey) != 32 or len(sig) != 64:
        return False
    P = _lift_x(int.from_bytes(pubkey, "big"))
    r = int.from_bytes(sig[:32], "big")
    s = int.from_bytes(sig[32:], "big")
    if P is None or r >= _P or s >= _N:
        return False
    e = int.from_bytes(tagged_hash("BIP0340/challenge", sig[:32] + pubkey + msg), "big") % _N
    R = _add(_mul(_G, s), _mul(P, _N - e))
    return R is not None and R[1] % 2 == 0 and R[0] == r


# ---------------------------------------------------------------------------
# Minimal validator for one P2MR input
# ---------------------------------------------------------------------------

_OP_SUCCESS = set([80, 98] + list(range(126, 130)) + list(range(131, 135)) + [137, 138, 141, 142]
                  + list(range(149, 154)) + list(range(187, 255)))


def _parse_script(script: bytes) -> List[Tuple[int, Optional[bytes]]]:
    ops, i = [], 0
    while i < len(script):
        op = script[i]
        i += 1
        if 1 <= op <= 0x4B:
            n = op
        elif op == 0x4C:
            n, i = script[i], i + 1
        elif op == 0x4D:
            n, i = struct.unpack_from("<H", script, i)[0], i + 2
        elif op == 0x4E:
            n, i = struct.unpack_from("<I", script, i)[0], i + 4
        else:
            ops.append((op, None))
            continue
        if i + n > len(script):
            raise P2MRError("bad push")
        ops.append((op, script[i:i + n]))
        i += n
    return ops


def _cast_bool(b: bytes) -> bool:
    for i, c in enumerate(b):
        if c != 0:
            return not (i == len(b) - 1 and c == 0x80)
    return False


def _scan_success(script: bytes) -> bool:
    """BIP 342: any OP_SUCCESSx while decoding -> unconditional success.

    Note: BIP 342 says decoding failure *after* an OP_SUCCESS still succeeds;
    we scan opcode by opcode and stop at the first OP_SUCCESS.
    """
    i = 0
    while i < len(script):
        op = script[i]
        i += 1
        if op in _OP_SUCCESS:
            return True
        if 1 <= op <= 0x4B:
            i += op
        elif op == 0x4C:
            if i >= len(script):
                return False
            i += 1 + script[i]
        elif op == 0x4D:
            if i + 2 > len(script):
                return False
            i += 2 + struct.unpack_from("<H", script, i)[0]
        elif op == 0x4E:
            if i + 4 > len(script):
                return False
            i += 4 + struct.unpack_from("<I", script, i)[0]
    return False


def verify_p2mr_input(tx: Tx, idx: int, spent_spks: Sequence[bytes], amounts: Sequence[int]) -> None:
    """Validate input ``idx`` against BIP 360. Returns None or raises P2MRError/Unsupported."""
    spk = spent_spks[idx]
    if not (len(spk) == 34 and spk[0] == 0x52 and spk[1] == 0x20):
        raise P2MRError("not a P2MR output")
    q = spk[2:]
    w = list(tx.inputs[idx].witness)
    if len(w) == 0:
        raise P2MRError("empty witness")
    if len(w) < 2:
        raise P2MRError("fewer than two witness elements")
    if len(w) == 2 and len(w[-1]) > 0 and w[-1][0] == ANNEX_TAG:
        raise P2MRError("annex with fewer than two remaining witness elements")
    annex = None
    if len(w) >= 3 and len(w[-1]) > 0 and w[-1][0] == ANNEX_TAG:
        annex = w.pop()
    script, cb = w[-2], w[-1]
    stack = w[:-2]
    v = verify_control_block(q, script, cb)
    if v != LEAF_VERSION:
        return  # unknown leaf version: unencumbered
    if _scan_success(script):
        return
    lh = tapleaf_hash(script, v)
    # sigops budget: 50 + serialized witness size; each non-empty-sig CHECKSIG costs 50
    wit_size = len(compact_size(len(tx.inputs[idx].witness))) + sum(
        len(compact_size(len(x))) + len(x) for x in tx.inputs[idx].witness)
    budget = 50 + wit_size

    def check_sig(sig: bytes, pk: bytes) -> bool:
        nonlocal budget
        if len(pk) == 0:
            raise P2MRError("empty pubkey")
        if len(sig) == 0:
            return False
        budget -= 50
        if budget < 0:
            raise P2MRError("sigops budget exceeded")
        if len(pk) != 32:
            return True  # unknown pubkey type: success (BIP 342)
        if len(sig) == 64:
            ht = SIGHASH_DEFAULT
        elif len(sig) == 65:
            ht = sig[64]
            if ht == 0x00:
                raise P2MRError("invalid hash type")
        else:
            raise P2MRError("invalid signature size")
        msg = sighash(tx, idx, spent_spks, amounts, ht, lh, annex)
        if not schnorr_verify(msg, pk, sig[:64]):
            raise P2MRError("invalid signature")
        return True

    st = list(stack)
    for op, data in _parse_script(script):
        if data is not None:
            st.append(data)
        elif op == 0x00:
            st.append(b"")
        elif 0x51 <= op <= 0x60:
            st.append(bytes([op - 0x50]))
        elif op == 0x4F:
            st.append(b"\x81")
        elif op in (0xAC, 0xAD):  # CHECKSIG, CHECKSIGVERIFY
            if len(st) < 2:
                raise P2MRError("missing signature")
            pk, sig = st.pop(), st.pop()
            ok = check_sig(sig, pk)
            if op == 0xAD:
                if not ok:
                    raise P2MRError("CHECKSIGVERIFY failed")
            else:
                st.append(b"\x01" if ok else b"")
        elif op == 0xBA:  # CHECKSIGADD
            if len(st) < 3:
                raise P2MRError("stack underflow")
            pk, n, sig = st.pop(), st.pop(), st.pop()
            ni = int.from_bytes(n, "little") if n else 0
            st.append(bytes([ni + (1 if check_sig(sig, pk) else 0)]))
        elif op == 0x69:  # VERIFY
            if not st or not _cast_bool(st.pop()):
                raise P2MRError("VERIFY failed")
        elif op in (0x87, 0x88):  # EQUAL, EQUALVERIFY
            if len(st) < 2:
                raise P2MRError("stack underflow")
            a, b = st.pop(), st.pop()
            if op == 0x88:
                if a != b:
                    raise P2MRError("EQUALVERIFY failed")
            else:
                st.append(b"\x01" if a == b else b"")
        elif op == 0x75:  # DROP
            if not st:
                raise P2MRError("stack underflow")
            st.pop()
        elif op == 0x76:  # DUP
            if not st:
                raise P2MRError("stack underflow")
            st.append(st[-1])
        elif op == 0xA8:  # SHA256
            if not st:
                raise P2MRError("stack underflow")
            st.append(_sha(st.pop()))
        elif op == 0x6A:
            raise P2MRError("OP_RETURN")
        else:
            raise Unsupported(f"opcode 0x{op:02x} not implemented in mini interpreter")
    if len(st) != 1 or not _cast_bool(st[0]):
        raise P2MRError("script did not leave exactly one true element")
