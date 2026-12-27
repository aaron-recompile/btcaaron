"""
btcaaron.tree.p2mr - BIP 360 Pay-to-Merkle-Root (P2MR) construction.

Written from the text of BIP 360 v0.13.0. P2MR is the BIP 341 script tree with
the internal key and the TapTweak step removed:

* Merkle root: the BIP 341 tree (TapLeaf for a leaf, TapBranch for a branch),
  computed with :mod:`btcaaron.tree.tapmath`.
* scriptPubKey: ``OP_2 OP_PUSHBYTES_32 <root>`` (witness version 2).
* Address: bech32m, witness version 2 (``bc1z`` / ``tb1z`` / ``bcrt1z``).
* Control block: ``(leaf_version | 1) || 32*m byte Merkle path``, 0 <= m <= 128.
* Witness: ``stack... || script || control block [|| annex]``.

Standard library only. A script tree is given in the same shape as the BIP 360
test vectors: a leaf is a dict ``{"script": hex-or-bytes, "leafVersion": int}``,
a branch is a list or tuple of exactly two subtrees.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from .tapmath import LEAF_VERSION, tagged_hash, tapbranch_hash, tapleaf_hash

WITNESS_VERSION = 2
OP_2 = 0x52
MAX_DEPTH = 128  # BIP 360: m is an integer between 0 and 128, inclusive
ANNEX_TAG = 0x50

HRP = {"mainnet": "bc", "testnet": "tb", "signet": "tb", "testnet4": "tb", "regtest": "bcrt"}

ScriptTree = Union[Dict[str, Any], List[Any], Tuple[Any, Any]]


class P2MRError(ValueError):
    """Raised for trees, control blocks or witnesses that P2MR does not allow."""


# ---------------------------------------------------------------------------
# Leaves and the tree
# ---------------------------------------------------------------------------

def _leaf_fields(leaf: Dict[str, Any]) -> Tuple[bytes, int]:
    script = leaf.get("script", None)
    if script is None:
        raise P2MRError("leaf has no 'script'")
    if isinstance(script, str):
        script = bytes.fromhex(script)
    elif not isinstance(script, (bytes, bytearray)):
        raise P2MRError("leaf 'script' must be hex or bytes")
    version = leaf.get("leafVersion", leaf.get("leaf_version", LEAF_VERSION))
    if not isinstance(version, int) or not (0 <= version <= 0xFE):
        raise P2MRError(f"leaf version out of range: {version!r}")
    if version & 1:
        # BIP 341/360: the leaf version is c[0] & 0xfe, so it is always even.
        raise P2MRError(f"leaf version must be even, got 0x{version:02x}")
    return bytes(script), version


def leaf_hash(leaf: Dict[str, Any]) -> bytes:
    """TapLeaf hash of one leaf. An empty script is allowed (BIP 341 does)."""
    script, version = _leaf_fields(leaf)
    return tapleaf_hash(script, version)


def _is_leaf(node: Any) -> bool:
    return isinstance(node, dict)


def _check_branch(node: Any) -> None:
    if not isinstance(node, (list, tuple)):
        raise P2MRError(f"invalid tree node: {type(node).__name__}")
    if len(node) != 2:
        raise P2MRError(f"a branch must have exactly 2 children, got {len(node)}")


def merkle_root(tree: ScriptTree) -> bytes:
    """Merkle root of a P2MR script tree. Raises if any leaf is deeper than 128."""
    if tree is None:
        raise P2MRError("P2MR requires a script tree with at least one leaf")

    def rec(node: Any, depth: int) -> bytes:
        if _is_leaf(node):
            return leaf_hash(node)
        _check_branch(node)
        if depth + 1 > MAX_DEPTH:
            raise P2MRError(f"leaf deeper than {MAX_DEPTH}: control block would be invalid")
        return tapbranch_hash(rec(node[0], depth + 1), rec(node[1], depth + 1))

    return rec(tree, 0)


@dataclass(frozen=True)
class P2MRLeafInfo:
    """One leaf of a built tree, in left-to-right (declaration) order."""

    index: int
    script: bytes
    leaf_version: int
    leaf_hash: bytes
    path: Tuple[bytes, ...]  # sibling hashes, leaf -> root (control block order)

    @property
    def depth(self) -> int:
        return len(self.path)

    @property
    def control_block(self) -> bytes:
        return control_block(self.leaf_version, self.path)


def walk(tree: ScriptTree) -> Tuple[bytes, List[P2MRLeafInfo]]:
    """Return (root, leaves). Each leaf carries its Merkle path (leaf -> root)."""
    if tree is None:
        raise P2MRError("P2MR requires a script tree with at least one leaf")
    out: List[Tuple[bytes, int, bytes, List[bytes]]] = []

    def rec(node: Any, depth: int) -> Tuple[bytes, List[int]]:
        # returns (node hash, indices into `out` of the leaves below this node)
        if _is_leaf(node):
            script, version = _leaf_fields(node)
            h = tapleaf_hash(script, version)
            out.append((script, version, h, []))
            return h, [len(out) - 1]
        _check_branch(node)
        if depth + 1 > MAX_DEPTH:
            raise P2MRError(f"leaf deeper than {MAX_DEPTH}: control block would be invalid")
        lh, li = rec(node[0], depth + 1)
        rh, ri = rec(node[1], depth + 1)
        for i in li:
            out[i][3].append(rh)
        for i in ri:
            out[i][3].append(lh)
        return tapbranch_hash(lh, rh), li + ri

    root, _ = rec(tree, 0)
    leaves = [
        P2MRLeafInfo(i, s, v, h, tuple(p)) for i, (s, v, h, p) in enumerate(out)
    ]
    return root, leaves


def control_block(leaf_version: int, path: Sequence[bytes]) -> bytes:
    """BIP 360 control block: (leaf_version | 1) || path. Parity bit always 1."""
    if leaf_version & 1 or not (0 <= leaf_version <= 0xFE):
        raise P2MRError(f"bad leaf version 0x{leaf_version:02x}")
    if len(path) > MAX_DEPTH:
        raise P2MRError(f"Merkle path of {len(path)} > {MAX_DEPTH} hashes")
    for h in path:
        if len(h) != 32:
            raise P2MRError("Merkle path elements must be 32 bytes")
    return bytes([leaf_version | 1]) + b"".join(path)


def script_pubkey(root: bytes) -> bytes:
    """OP_2 OP_PUSHBYTES_32 <root>."""
    if len(root) != 32:
        raise P2MRError("P2MR witness program must be 32 bytes")
    return bytes([OP_2, 0x20]) + root


# ---------------------------------------------------------------------------
# Spend-side control block check (BIP 360 "Script Validation")
# ---------------------------------------------------------------------------

def root_from_control_block(script: bytes, cb: bytes) -> Tuple[bytes, int]:
    """Compute (r, v) from a script and control block, failing as BIP 360 says."""
    if len(cb) < 1 or (len(cb) - 1) % 32 != 0 or (len(cb) - 1) // 32 > MAX_DEPTH:
        raise P2MRError("invalid control block size")
    if cb[0] & 1 != 1:
        raise P2MRError("invalid control byte")
    v = cb[0] & 0xFE
    k = tapleaf_hash(script, v)
    for j in range((len(cb) - 1) // 32):
        e = cb[1 + 32 * j: 33 + 32 * j]
        k = tagged_hash("TapBranch", k + e) if k < e else tagged_hash("TapBranch", e + k)
    return k, v


def verify_control_block(program: bytes, script: bytes, cb: bytes) -> int:
    """Return the leaf version if the control block commits ``script`` to ``program``."""
    r, v = root_from_control_block(script, cb)
    if r != program:
        raise P2MRError("witness program mismatch")
    return v


# ---------------------------------------------------------------------------
# Witness assembly
# ---------------------------------------------------------------------------

def build_witness(
    stack: Sequence[bytes], script: bytes, cb: bytes, annex: Optional[bytes] = None
) -> List[bytes]:
    """stack items || script || control block [|| annex]."""
    w = [bytes(x) for x in stack] + [bytes(script), bytes(cb)]
    if annex is not None:
        if len(annex) == 0 or annex[0] != ANNEX_TAG:
            raise P2MRError("annex must start with 0x50")
        w.append(bytes(annex))
    return w


# ---------------------------------------------------------------------------
# Bech32m (BIP 350), witness version 2
# ---------------------------------------------------------------------------

_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_BECH32M_CONST = 0x2BC830A3


def _polymod(values: Sequence[int]) -> int:
    gen = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    chk = 1
    for v in values:
        b = chk >> 25
        chk = ((chk & 0x1FFFFFF) << 5) ^ v
        for i in range(5):
            if (b >> i) & 1:
                chk ^= gen[i]
    return chk


def _hrp_expand(hrp: str) -> List[int]:
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def _convertbits(data: Sequence[int], frombits: int, tobits: int, pad: bool) -> Optional[List[int]]:
    acc = bits = 0
    ret: List[int] = []
    maxv = (1 << tobits) - 1
    for value in data:
        if value < 0 or value >> frombits:
            return None
        acc = (acc << frombits) | value
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if pad:
        if bits:
            ret.append((acc << (tobits - bits)) & maxv)
    elif bits >= frombits or ((acc << (tobits - bits)) & maxv):
        return None
    return ret


def encode_address(program: bytes, hrp: str = "bc") -> str:
    """bech32m address for witness version 2 and a 32-byte program."""
    if len(program) != 32:
        raise P2MRError("P2MR witness program must be 32 bytes")
    data = [WITNESS_VERSION] + _convertbits(program, 8, 5, True)
    values = _hrp_expand(hrp) + data
    pm = _polymod(values + [0] * 6) ^ _BECH32M_CONST
    checksum = [(pm >> 5 * (5 - i)) & 31 for i in range(6)]
    return hrp + "1" + "".join(_CHARSET[d] for d in data + checksum)


def decode_address(addr: str) -> Tuple[str, int, bytes]:
    """Return (hrp, witness version, program); raises on any bech32m error."""
    if addr.lower() != addr and addr.upper() != addr:
        raise P2MRError("mixed case")
    addr = addr.lower()
    pos = addr.rfind("1")
    if pos < 1 or pos + 7 > len(addr) or len(addr) > 90:
        raise P2MRError("bad separator / length")
    hrp, rest = addr[:pos], addr[pos + 1:]
    if any(c not in _CHARSET for c in rest):
        raise P2MRError("bad character")
    data = [_CHARSET.find(c) for c in rest]
    if _polymod(_hrp_expand(hrp) + data) != _BECH32M_CONST:
        raise P2MRError("bad bech32m checksum")
    ver, prog5 = data[0], data[1:-6]
    prog = _convertbits(prog5, 5, 8, False)
    if prog is None or ver > 16 or not (2 <= len(prog) <= 40):
        raise P2MRError("bad witness program")
    return hrp, ver, bytes(prog)


# ---------------------------------------------------------------------------
# High-level object
# ---------------------------------------------------------------------------

class P2MRProgram:
    """A built P2MR output: root, scriptPubKey, address and per-leaf spend data."""

    def __init__(self, tree: ScriptTree, network: str = "mainnet", internal_pubkey: Any = None):
        if internal_pubkey is not None:
            raise P2MRError("P2MR does not support internal pubkeys")
        if tree is None:
            raise P2MRError("P2MR requires a script tree with at least one leaf")
        if network not in HRP:
            raise P2MRError(f"unknown network {network!r}")
        self.tree = tree
        self.network = network
        self.root, self.leaves = walk(tree)

    @property
    def script_pubkey(self) -> bytes:
        return script_pubkey(self.root)

    @property
    def address(self) -> str:
        return encode_address(self.root, HRP[self.network])

    def leaf(self, index: int) -> P2MRLeafInfo:
        return self.leaves[index]

    def control_block(self, index: int) -> bytes:
        return self.leaves[index].control_block

    def witness(self, index: int, stack: Sequence[bytes] = (), annex: Optional[bytes] = None) -> List[bytes]:
        lf = self.leaves[index]
        return build_witness(stack, lf.script, lf.control_block, annex)

    def __repr__(self) -> str:
        return f"P2MRProgram(root={self.root.hex()}, leaves={len(self.leaves)}, network={self.network})"
