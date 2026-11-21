"""
btcaaron.psbt - Partially Signed Bitcoin Transaction (BIP 174 + BIP 371 Taproot)

PSBT v0 for Taproot: create, sign, finalize, extract.
Compatible with hardware wallets and other BIP 174 implementations.
"""

import base64
import struct
from typing import Dict, List, Optional, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from .key import Key

# BIP 174 key types
PSBT_GLOBAL_UNSIGNED_TX = 0x00
PSBT_IN_WITNESS_UTXO = 0x01
PSBT_IN_FINAL_SCRIPTWITNESS = 0x08
# BIP 371 Taproot
PSBT_IN_TAP_KEY_SIG = 0x13
PSBT_IN_TAP_SCRIPT_SIG = 0x14
PSBT_IN_TAP_LEAF_SCRIPT = 0x15
PSBT_IN_TAP_INTERNAL_KEY = 0x17
PSBT_IN_TAP_MERKLE_ROOT = 0x18

PSBT_GLOBAL_VERSION = 0xFB
PSBT_IN_SIGHASH_TYPE = 0x03

# Taproot sighash types (BIP 341). DEFAULT gives a 64-byte signature, the
# others a 65-byte one with the type appended.
SIGHASH_DEFAULT = 0x00
SIGHASH_ALL = 0x01
SIGHASH_NONE = 0x02
SIGHASH_SINGLE = 0x03
SIGHASH_ANYONECANPAY = 0x80
_TAPROOT_SIGHASHES = {0x00, 0x01, 0x02, 0x03, 0x81, 0x82, 0x83}
PSBT_MAGIC = b"psbt\xff"

# A map is an ordered list of (key, value) pairs; key[0] is the key type.
KeyValue = Tuple[bytes, bytes]


def _encode_varint(n: int) -> bytes:
    """Compact size encoding (BIP 174)."""
    if n < 0xfd:
        return struct.pack("B", n)
    elif n <= 0xffff:
        return b"\xfd" + struct.pack("<H", n)
    elif n <= 0xffffffff:
        return b"\xfe" + struct.pack("<I", n)
    else:
        return b"\xff" + struct.pack("<Q", n)


def _tapscript_pubkey_order(script_bytes: bytes) -> List[bytes]:
    """Extract 32-byte pubkeys from tapscript in appearance order (for MULTISIG witness ordering)."""
    order: List[bytes] = []
    i = 0
    while i < len(script_bytes):
        if script_bytes[i] == 0x20 and i + 33 <= len(script_bytes):  # OP_PUSH32
            order.append(script_bytes[i + 1 : i + 33])
            i += 33
        elif script_bytes[i] <= 0x4b:  # OP_1-OP_PUSHBYTES_75
            i += 1 + script_bytes[i]
        elif script_bytes[i] == 0x4c:  # OP_PUSHDATA1
            if i + 2 <= len(script_bytes):
                n = script_bytes[i + 1]
                if n == 32 and i + 34 <= len(script_bytes):
                    order.append(script_bytes[i + 2 : i + 34])
                i += 2 + n
            else:
                i += 1
        elif script_bytes[i] == 0x4d:  # OP_PUSHDATA2
            if i + 3 <= len(script_bytes):
                n = struct.unpack_from("<H", script_bytes, i + 1)[0]
                if n == 32 and i + 35 <= len(script_bytes):
                    order.append(script_bytes[i + 3 : i + 35])
                i += 3 + n
            else:
                i += 1
        else:
            i += 1
    return order


def _decode_varint(data: bytes, offset: int) -> Tuple[int, int]:
    """Decode compact size, return (value, bytes_consumed)."""
    if offset >= len(data):
        return 0, 0
    b = data[offset]
    if b < 0xfd:
        return b, 1
    elif b == 0xfd:
        return struct.unpack_from("<H", data, offset + 1)[0], 3
    elif b == 0xfe:
        return struct.unpack_from("<I", data, offset + 1)[0], 5
    else:
        return struct.unpack_from("<Q", data, offset + 1)[0], 9


def _read_key_value(data: bytes, offset: int) -> Tuple[Optional[Tuple[bytes, bytes]], int]:
    """Read one key-value pair. Returns ((key, value), new_offset) or (None, new_offset) on separator."""
    if offset >= len(data):
        return None, offset
    key_len, n = _decode_varint(data, offset)
    offset += n
    if key_len == 0:
        return None, offset
    key = data[offset : offset + key_len]
    offset += key_len
    val_len, n = _decode_varint(data, offset)
    offset += n
    value = data[offset : offset + val_len]
    offset += val_len
    return (key, value), offset


def _read_compact(data: bytes, offset: int) -> Tuple[int, int]:
    """Compact size at offset -> (value, new_offset); raises on truncation."""
    if offset >= len(data):
        raise ValueError("Invalid PSBT: unexpected end of data")
    b = data[offset]
    width = {0xFD: 2, 0xFE: 4, 0xFF: 8}.get(b, 0)
    if offset + 1 + width > len(data):
        raise ValueError("Invalid PSBT: unexpected end of data")
    if not width:
        return b, offset + 1
    return int.from_bytes(data[offset + 1: offset + 1 + width], "little"), offset + 1 + width


def _read_map(data: bytes, offset: int) -> Tuple[List[KeyValue], int]:
    """Read one key-value map up to its 0x00 separator. Rejects duplicates and truncation."""
    pairs: List[KeyValue] = []
    seen = set()
    while True:
        key_len, offset = _read_compact(data, offset)
        if key_len == 0:
            return pairs, offset
        if offset + key_len > len(data):
            raise ValueError("Invalid PSBT: key runs past end of data")
        key = data[offset: offset + key_len]
        offset += key_len
        val_len, offset = _read_compact(data, offset)
        if offset + val_len > len(data):
            raise ValueError("Invalid PSBT: value runs past end of data")
        value = data[offset: offset + val_len]
        offset += val_len
        if key in seen:
            raise ValueError(f"Invalid PSBT: duplicate key {key.hex()}")
        seen.add(key)
        pairs.append((key, value))


def _kv(key: bytes, value: bytes) -> bytes:
    return _encode_varint(len(key)) + key + _encode_varint(len(value)) + value


def _key_ok(key: bytes, sizes) -> bool:
    return len(key) - 1 in sizes


# Allowed key-data sizes (bytes after the type byte) and, where fixed, value sizes.
_GLOBAL_KEYS = {0x00: {0}, 0x01: {78}, 0x02: {0}, 0x03: {0}, 0x04: {0}, 0x05: {0},
                0x06: {0}, 0xFB: {0}}
_INPUT_KEYS = {0x00: {0}, 0x01: {0}, 0x02: {33, 65}, 0x03: {0}, 0x04: {0}, 0x05: {0},
               0x06: {33, 65}, 0x07: {0}, 0x08: {0}, 0x0E: {0}, 0x0F: {0}, 0x10: {0},
               0x11: {0}, 0x12: {0}, 0x13: {0}, 0x14: {64}, 0x16: {32}, 0x17: {0}, 0x18: {0}}
_OUTPUT_KEYS = {0x00: {0}, 0x01: {0}, 0x02: {33, 65}, 0x03: {0}, 0x04: {0}, 0x05: {0},
                0x06: {0}, 0x07: {32}}
# Fixed value sizes (BIP 174 / 370 / 371).
_VALUE_SIZES = {"global": {0x02: 4, 0x03: 4, 0x06: 1, 0xFB: 4},
                "input": {0x03: 4, 0x0E: 32, 0x0F: 4, 0x10: 4, 0x11: 4, 0x12: 4, 0x17: 32, 0x18: 32},
                "output": {0x03: 8, 0x05: 32}}
_V2_ONLY = {"global": {0x02, 0x03, 0x04, 0x05, 0x06}, "input": {0x0E, 0x0F, 0x10, 0x11, 0x12},
            "output": {0x03, 0x04}}


def _check_map(pairs: List[KeyValue], table: dict, kind: str, version: int) -> None:
    for key, value in pairs:
        kt = key[0]
        if version == 0 and kt in _V2_ONLY[kind]:
            raise ValueError(f"Invalid PSBT: {kind} key 0x{kt:02x} is PSBTv2-only")
        if version == 2 and kind == "global" and kt == 0x00:
            raise ValueError("Invalid PSBT: PSBTv2 must not have an unsigned tx")
        if kt in table and not _key_ok(key, table[kt]):
            raise ValueError(f"Invalid PSBT: bad key length for {kind} key 0x{kt:02x}")
        if kind == "input" and kt == 0x15 and (len(key) < 34 or (len(key) - 34) % 32):
            raise ValueError("Invalid PSBT: bad control block in PSBT_IN_TAP_LEAF_SCRIPT")
        if kind == "input" and kt in (0x13, 0x14) and len(value) not in (64, 65):
            raise ValueError("Invalid PSBT: Taproot signature must be 64 or 65 bytes")
        if kind in ("input", "output") and ((kind, kt) in (("input", 0x17), ("input", 0x18),
                                                            ("output", 0x05))) and len(value) != 32:
            raise ValueError(f"Invalid PSBT: {kind} key 0x{kt:02x} value must be 32 bytes")
        size = _VALUE_SIZES[kind].get(kt)
        if size is not None and len(key) == 1 and len(value) != size:
            raise ValueError(f"Invalid PSBT: {kind} key 0x{kt:02x} value must be {size} bytes")
        if kind == "global" and kt in (0x04, 0x05) and _read_compact(value, 0)[1] != len(value):
            raise ValueError(f"Invalid PSBT: bad count in global key 0x{kt:02x}")
        if kind == "input" and kt == 0x01:
            if len(value) < 9:
                raise ValueError("Invalid PSBT: witness UTXO too short")
            n, off = _read_compact(value, 8)
            if off + n != len(value):
                raise ValueError("Invalid PSBT: witness UTXO script length mismatch")
        if kind == "input" and kt == 0x08:
            _decode_witness(value)
        if kind == "input" and kt == 0x06 or kind == "output" and kt == 0x02:
            _check_bip32_value(value, f"{kind} BIP 32 derivation")
        if kind == "input" and kt == 0x16 or kind == "output" and kt == 0x07:
            _check_tap_bip32_value(value, f"{kind} Taproot BIP 32 derivation")
        if kind == "output" and kt == 0x06:
            _check_tap_tree(value)
        if kind == "input" and kt == 0x11:
            if len(value) != 4 or int.from_bytes(value, "little") < 500_000_000:
                raise ValueError("Invalid PSBT: PSBT_IN_REQUIRED_TIME_LOCKTIME below 500000000")
        if kind == "input" and kt == 0x12:
            h = int.from_bytes(value, "little") if len(value) == 4 else -1
            if not 0 < h < 500_000_000:
                raise ValueError("Invalid PSBT: PSBT_IN_REQUIRED_HEIGHT_LOCKTIME out of range")



def _check_bip32_value(value: bytes, what: str) -> None:
    """<4-byte fingerprint> <4-byte index>* (BIP 174)."""
    if len(value) < 4 or len(value) % 4:
        raise ValueError(f"Invalid PSBT: bad {what} value length")


def _check_tap_bip32_value(value: bytes, what: str) -> None:
    """<compact n> <32-byte leaf hash>*n <4-byte fingerprint> <4-byte index>* (BIP 371)."""
    n, off = _read_compact(value, 0)
    rest = len(value) - off - 32 * n
    if rest < 4 or rest % 4:
        raise ValueError(f"Invalid PSBT: bad {what} value length")


def _check_tap_tree(value: bytes) -> None:
    """PSBT_OUT_TAP_TREE: {<depth> <leaf version> <compact len> <script>}* forming one complete tree."""
    off, stack = 0, []
    if not value:
        raise ValueError("Invalid PSBT: empty PSBT_OUT_TAP_TREE")
    while off < len(value):
        if off + 2 > len(value):
            raise ValueError("Invalid PSBT: truncated PSBT_OUT_TAP_TREE")
        depth, leaf_ver = value[off], value[off + 1]
        if depth > 128 or leaf_ver & 1:
            raise ValueError("Invalid PSBT: bad depth or leaf version in PSBT_OUT_TAP_TREE")
        n, off = _read_compact(value, off + 2)
        if off + n > len(value):
            raise ValueError("Invalid PSBT: truncated PSBT_OUT_TAP_TREE")
        off += n
        # Leaves arrive in depth-first order; merge siblings as Core's TaprootBuilder does.
        if stack == [0]:
            raise ValueError("Invalid PSBT: PSBT_OUT_TAP_TREE has leaves after a complete tree")
        stack.append(depth)
        while len(stack) >= 2 and stack[-1] == stack[-2] and stack[-1] > 0:
            d = stack.pop()
            stack[-1] = d - 1
    if stack != [0]:
        raise ValueError("Invalid PSBT: PSBT_OUT_TAP_TREE does not form a complete tree")


def _global_version(pairs: List[KeyValue]) -> int:
    for key, value in pairs:
        if key == bytes([PSBT_GLOBAL_VERSION]):
            if len(value) != 4:
                raise ValueError("Invalid PSBT: PSBT_GLOBAL_VERSION must be 4 bytes")
            return int.from_bytes(value, "little")
    return 0


def _split_maps(b64: str):
    """Decode base64 and return (version, raw, global_pairs, offset)."""
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:
        raise ValueError("Invalid PSBT: not base64")
    if not raw.startswith(PSBT_MAGIC):
        raise ValueError("Invalid PSBT: bad magic")
    pairs, offset = _read_map(raw, len(PSBT_MAGIC))
    return _global_version(pairs), raw, pairs, offset


def _parse_unsigned_tx(data: bytes) -> dict:
    """Strict non-witness transaction parse (BIP 174 unsigned tx)."""
    off = 4
    n_in, off = _read_compact(data, off)
    ins = []
    for _ in range(n_in):
        if off + 36 > len(data):
            raise ValueError("Invalid PSBT: truncated unsigned tx")
        txid = data[off: off + 32][::-1].hex()
        vout = int.from_bytes(data[off + 32: off + 36], "little")
        slen, off = _read_compact(data, off + 36)
        if slen:
            raise ValueError("Invalid PSBT: unsigned tx input has a scriptSig")
        if off + 4 > len(data):
            raise ValueError("Invalid PSBT: truncated unsigned tx")
        ins.append((txid, vout, data[off: off + 4]))
        off += 4
    n_out, off = _read_compact(data, off)
    outs = []
    for _ in range(n_out):
        if off + 8 > len(data):
            raise ValueError("Invalid PSBT: truncated unsigned tx")
        amount = int.from_bytes(data[off: off + 8], "little", signed=True)
        slen, off = _read_compact(data, off + 8)
        outs.append((amount, data[off: off + slen]))
        off += slen
    if off + 4 != len(data):
        raise ValueError("Invalid PSBT: unsigned tx is not in non-witness serialization")
    return {"version": data[:4], "inputs": ins, "outputs": outs, "locktime": data[off:]}


def _bu_tx(parsed: dict):
    from bitcoinutils.transactions import Transaction, TxInput, TxOutput
    from bitcoinutils.script import Script
    txins = [TxInput(t, v, sequence=seq) for t, v, seq in parsed["inputs"]]
    txouts = [TxOutput(a, Script.from_raw(spk.hex()) if spk else Script([])) for a, spk in parsed["outputs"]]
    tx = Transaction(txins, txouts, locktime=parsed["locktime"], version=parsed["version"],
                     has_segwit=True)
    return tx


def _decode_witness(value: bytes) -> List[bytes]:
    n, off = _read_compact(value, 0)
    stack = []
    for _ in range(n):
        ln, off = _read_compact(value, off)
        if off + ln > len(value):
            raise ValueError("Invalid PSBT: truncated final script witness")
        stack.append(value[off: off + ln])
        off += ln
    if off != len(value):
        raise ValueError("Invalid PSBT: trailing bytes in final script witness")
    return stack


def _apply_input_pair(inp: "PsbtInput", key: bytes, value: bytes) -> bool:
    """Interpret a Taproot/witness input pair btcaaron models; False = keep as raw."""
    kt = key[0]
    if len(key) == 1 and kt == PSBT_IN_WITNESS_UTXO:
        amt = struct.unpack_from("<q", value, 0)[0]
        script_len, off = _read_compact(value, 8)
        inp.witness_utxo = (amt, value[off: off + script_len])
    elif len(key) == 1 and kt == PSBT_IN_TAP_INTERNAL_KEY:
        inp.tap_internal_key = value
    elif len(key) == 1 and kt == PSBT_IN_TAP_MERKLE_ROOT:
        inp.tap_merkle_root = value
    elif len(key) == 1 and kt == PSBT_IN_TAP_KEY_SIG:
        inp.tap_key_sig = value
    elif len(key) == 1 and kt == PSBT_IN_FINAL_SCRIPTWITNESS:
        inp.final_script_witness = _decode_witness(value)
    elif kt == PSBT_IN_TAP_LEAF_SCRIPT and inp.tap_leaf_script is None:
        # Value is <script> <leaf version>; extra leaves stay in .unknown.
        inp.tap_leaf_script = (value[:-1], key[1:])
    elif kt == PSBT_IN_TAP_SCRIPT_SIG:
        inp.tap_script_sigs[(key[1:33], key[33:65])] = value
    else:
        return False
    return True


def _encode_input_pairs(inp: "PsbtInput") -> List[bytes]:
    parts = []
    if inp.witness_utxo:
        amt, spk = inp.witness_utxo
        parts.append(_kv(bytes([PSBT_IN_WITNESS_UTXO]),
                         struct.pack("<q", amt) + _encode_varint(len(spk)) + spk))
    if inp.tap_internal_key:
        parts.append(_kv(bytes([PSBT_IN_TAP_INTERNAL_KEY]), inp.tap_internal_key))
    if inp.tap_merkle_root is not None and len(inp.tap_merkle_root) == 32:
        parts.append(_kv(bytes([PSBT_IN_TAP_MERKLE_ROOT]), inp.tap_merkle_root))
    if inp.tap_leaf_script:
        script, cb = inp.tap_leaf_script
        # BIP 371 value: script followed by the leaf version (from the control block).
        parts.append(_kv(bytes([PSBT_IN_TAP_LEAF_SCRIPT]) + cb, script + bytes([cb[0] & 0xFE])))
    if inp.tap_key_sig:
        parts.append(_kv(bytes([PSBT_IN_TAP_KEY_SIG]), inp.tap_key_sig))
    for (pk, lh), sig in inp.tap_script_sigs.items():
        parts.append(_kv(bytes([PSBT_IN_TAP_SCRIPT_SIG]) + pk + lh, sig))
    if inp.final_script_witness:
        val = _encode_varint(len(inp.final_script_witness))
        for item in inp.final_script_witness:
            val += _encode_varint(len(item)) + item
        parts.append(_kv(bytes([PSBT_IN_FINAL_SCRIPTWITNESS]), val))
    parts.extend(_kv(k, v) for k, v in inp.unknown)
    return parts




def _taproot_output_key(internal_xonly: bytes, merkle_root: Optional[bytes]) -> Tuple[bytes, int]:
    """BIP 341 output key (x-only, y parity) for an internal key and optional script tree root."""
    from bitcoinutils.schnorr import G, n, lift_x, point_add, point_mul
    from .tree import tapmath
    P = lift_x(int.from_bytes(internal_xonly, "big"))
    if P is None:
        raise ValueError("Invalid internal key: not on the curve")
    t = int.from_bytes(tapmath.tagged_hash("TapTweak", internal_xonly + (merkle_root or b"")), "big")
    if t >= n:
        raise ValueError("Invalid Taproot tweak")
    Q = point_add(P, point_mul(G, t))
    return Q[0].to_bytes(32, "big"), Q[1] & 1


def _check_commitment(inp: "PsbtInput", index: int, leaf: Optional[Tuple[bytes, bytes]]) -> None:
    """Refuse to sign unless the PSBT's Taproot data commits to the output being spent."""
    from .tree import tapmath
    _, spk = inp.witness_utxo
    if len(spk) != 34 or spk[:2] != b"\x51\x20":
        raise ValueError(f"Input {index} is not a P2TR output")
    output_x = spk[2:]
    if leaf is None:
        if not inp.tap_internal_key:
            raise ValueError(f"Input {index}: no PSBT_IN_TAP_INTERNAL_KEY, cannot check the output key")
        q, _ = _taproot_output_key(inp.tap_internal_key, inp.tap_merkle_root)
        if q != output_x:
            raise ValueError(f"Input {index}: internal key and merkle root do not match the output key")
        return
    script, cb = leaf
    internal, path = cb[1:33], cb[33:]
    node = tapmath.tapleaf_hash(script, cb[0] & 0xFE)
    for i in range(0, len(path), 32):
        node = tapmath.tapbranch_hash(node, path[i:i + 32])
    if inp.tap_internal_key and inp.tap_internal_key != internal:
        raise ValueError(f"Input {index}: control block internal key differs from PSBT_IN_TAP_INTERNAL_KEY")
    if inp.tap_merkle_root and inp.tap_merkle_root != node:
        raise ValueError(f"Input {index}: control block path does not lead to PSBT_IN_TAP_MERKLE_ROOT")
    q, parity = _taproot_output_key(internal, node)
    if q != output_x or parity != cb[0] & 1:
        raise ValueError(f"Input {index}: leaf script and control block do not match the output key")


def _resolve_sighash(inp: "PsbtInput", index: int, n_outputs: int, sighash: Optional[int]) -> int:
    """Pick the sighash type, honoring PSBT_IN_SIGHASH_TYPE (BIP 174)."""
    field = next((v for k, v in inp.unknown if k == bytes([PSBT_IN_SIGHASH_TYPE])), None)
    required = int.from_bytes(field, "little") if field is not None else None
    if sighash is None:
        sighash = required if required is not None else SIGHASH_DEFAULT
    elif required is not None and sighash != required:
        raise ValueError(f"Input {index}: PSBT_IN_SIGHASH_TYPE is 0x{required:02x}, "
                         f"refusing to sign with 0x{sighash:02x}")
    if sighash not in _TAPROOT_SIGHASHES:
        raise ValueError(f"Invalid Taproot sighash type 0x{sighash:02x}")
    if sighash & 0x03 == SIGHASH_SINGLE and index >= n_outputs:
        raise ValueError(f"Input {index}: SIGHASH_SINGLE needs a matching output")
    if required is None and sighash != SIGHASH_DEFAULT:
        # Record the type so finalizers (Core included) accept the 65-byte signature.
        inp.unknown.append((bytes([PSBT_IN_SIGHASH_TYPE]), sighash.to_bytes(4, "little")))
    return sighash


def _sig_sighash(sig: bytes) -> int:
    return SIGHASH_DEFAULT if len(sig) == 64 else sig[64]


def _leaf_scripts(inp: "PsbtInput") -> List[Tuple[bytes, bytes]]:
    """All (script, control_block) leaves on an input: the modeled one, then raw extras."""
    leaves = [inp.tap_leaf_script] if inp.tap_leaf_script else []
    leaves += [(v[:-1], k[1:]) for k, v in inp.unknown if k[0] == PSBT_IN_TAP_LEAF_SCRIPT]
    return leaves


def _sign_input(inputs: List["PsbtInput"], tx, key: "Key", index: int,
                keypath: Optional[bool], sighash: Optional[int] = None) -> None:
    """
    Taproot-sign one input. keypath=None picks the path: a leaf whose script
    contains the key is signed by script path; otherwise the key must be the
    internal key and the key path is signed (tweaked with PSBT_IN_TAP_MERKLE_ROOT).

    Before signing, the PSBT's Taproot data is checked against the output
    being spent (see _check_commitment); a mismatch raises ValueError.
    sighash: one of the SIGHASH_* values (ANYONECANPAY may be OR'ed in);
    default is PSBT_IN_SIGHASH_TYPE if present, else SIGHASH_DEFAULT.
    """
    from bitcoinutils.script import Script
    from .tree import tapmath

    psbtin = inputs[index]
    if not psbtin.witness_utxo:
        raise ValueError(f"Missing witness UTXO for input {index}")
    script_pub_keys, amounts = [], []
    for inp in inputs:
        if not inp.witness_utxo:
            raise ValueError("Taproot signing needs the witness UTXO of every input")
        amt, spk = inp.witness_utxo
        amounts.append(amt)
        try:
            script_pub_keys.append(Script.from_raw(spk.hex(), has_segwit=True))
        except Exception:
            script_pub_keys.append(Script([spk.hex()]))

    xonly = bytes.fromhex(key.xonly)
    leaves = [l for l in _leaf_scripts(psbtin) if b"\x20" + xonly in l[0]]
    if keypath is None:
        keypath = not leaves
    sighash = _resolve_sighash(psbtin, index, len(tx.outputs), sighash)
    if not keypath:
        if not leaves:
            raise ValueError(f"Key {key.xonly[:16]}... is not in any leaf script of input {index}")
        script_bytes, control_block = leaves[0]
        _check_commitment(psbtin, index, leaves[0])
        if psbtin._tapleaf_script_obj is not None and psbtin.tap_leaf_script == leaves[0]:
            tapleaf = psbtin._tapleaf_script_obj
        else:
            tapleaf = Script.from_raw(script_bytes.hex(), has_segwit=True)
        sig = key._internal.sign_taproot_input(
            tx, index, script_pub_keys, amounts,
            script_path=True, tapleaf_script=tapleaf, tweak=False, sighash=sighash)
        leaf_hash = tapmath.tapleaf_hash(script_bytes, control_block[0] & 0xFE)
        psbtin.tap_script_sigs[(xonly, leaf_hash)] = sig if isinstance(sig, bytes) else bytes.fromhex(sig)
        return
    if psbtin.tap_internal_key and psbtin.tap_internal_key != xonly:
        raise ValueError(f"Key {key.xonly[:16]}... is not the internal key of input {index}")
    _check_commitment(psbtin, index, None)
    scripts_for_tweak = (getattr(psbtin, '_tapleaf_scripts_for_tweak', None)
                         or psbtin.tap_merkle_root or [])
    sig = key._internal.sign_taproot_input(
        tx, index, script_pub_keys, amounts,
        script_path=False, tapleaf_scripts=scripts_for_tweak, sighash=sighash)
    psbtin.tap_key_sig = sig if isinstance(sig, bytes) else bytes.fromhex(sig)


def _final_witness(inp: "PsbtInput", index: int) -> List[bytes]:
    """Witness for a signed Taproot input (key path, or the first signed leaf)."""
    from .tree import tapmath
    field = next((v for k, v in inp.unknown if k == bytes([PSBT_IN_SIGHASH_TYPE])), None)
    if field is not None:
        required = int.from_bytes(field, "little")
        sigs = ([inp.tap_key_sig] if inp.tap_key_sig else []) + list(inp.tap_script_sigs.values())
        if any(_sig_sighash(sig) != required for sig in sigs):
            raise ValueError(f"Cannot finalize input {index}: signature sighash differs "
                             f"from PSBT_IN_SIGHASH_TYPE 0x{required:02x}")
    if inp.tap_key_sig:
        return [inp.tap_key_sig]
    for script_bytes, control_block in _leaf_scripts(inp):
        leaf_hash = tapmath.tapleaf_hash(script_bytes, control_block[0] & 0xFE)
        sigs_by_pk = {pk: sig for (pk, lh), sig in inp.tap_script_sigs.items() if lh == leaf_hash}
        if not sigs_by_pk:
            continue
        # For MULTISIG: witness order = last pubkey's sig first (CHECKSIGADD LIFO)
        pubkey_order = _tapscript_pubkey_order(script_bytes)
        if pubkey_order:
            sigs = [sigs_by_pk[pk] for pk in reversed(pubkey_order) if pk in sigs_by_pk]
        else:
            sigs = list(sigs_by_pk.values())
        return sigs + [script_bytes, control_block]
    raise ValueError(f"Cannot finalize input {index}: missing signature")


def _as_value_error(fn):
    """Malformed input must surface as ValueError, never as struct/index errors."""
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (struct.error, IndexError, OverflowError) as e:
            raise ValueError(f"Invalid PSBT: malformed field ({e})") from None
    return wrapper


def decode_psbt(b64: str):
    """Parse a PSBT of either version; returns Psbt (v0) or PsbtV2."""
    version = _split_maps(b64)[0]
    if version == 0:
        return Psbt.from_base64(b64)
    if version == 2:
        return PsbtV2.from_base64(b64)
    raise ValueError(f"Invalid PSBT: unsupported version {version}")


class PsbtInput:
    """Per-input PSBT data (Taproot)."""

    def __init__(self):
        self.witness_utxo: Optional[Tuple[int, bytes]] = None  # (amount, script_pubkey)
        self.tap_internal_key: Optional[bytes] = None
        self.tap_merkle_root: Optional[bytes] = None  # BIP 371: 32 bytes (empty = key-path no tree)
        self.tap_leaf_script: Optional[Tuple[bytes, bytes]] = None  # (script_bytes, control_block_bytes)
        self.tap_key_sig: Optional[bytes] = None
        self.tap_script_sigs: Dict[Tuple[bytes, bytes], bytes] = {}  # (xonly_pubkey, leaf_hash): sig
        self.final_script_witness: Optional[List[bytes]] = None
        # Pairs btcaaron does not interpret (BIP 32 paths, non-witness UTXO, ...),
        # kept in order and written back unchanged.
        self.unknown: List[KeyValue] = []
        # For signing: store script object when from SpendBuilder (avoids re-parse)
        self._tapleaf_script_obj = None


class PsbtOutput:
    """Per-output PSBT data. Output fields are passed through unchanged."""

    def __init__(self):
        self.unknown: List[KeyValue] = []


class Psbt:
    """
    Partially Signed Bitcoin Transaction (BIP 174 + BIP 371 Taproot).

    Example:
        psbt = (program.spend("2of2").from_utxo(...).to(...)).to_psbt()
        psbt.sign_with(alice_key, 0)
        psbt.sign_with(bob_key, 0)
        psbt.finalize()
        tx = psbt.extract_transaction()
    """

    def __init__(self, tx):
        self.tx = tx
        self.inputs: List[PsbtInput] = [PsbtInput() for _ in tx.inputs]
        self.outputs: List[PsbtOutput] = [PsbtOutput() for _ in tx.outputs]
        self.unknown_global: List[KeyValue] = []

    @classmethod
    @_as_value_error
    def from_base64(cls, b64: str) -> "Psbt":
        """Decode a PSBTv0 from base64 (BIP 174). Fields btcaaron does not use are kept."""
        version, raw, gpairs, offset = _split_maps(b64)
        if version != 0:
            raise ValueError(f"Invalid PSBT: version {version}, expected 0 (use PsbtV2)")
        _check_map(gpairs, _GLOBAL_KEYS, "global", 0)
        unsigned = [v for k, v in gpairs if k == bytes([PSBT_GLOBAL_UNSIGNED_TX])]
        if not unsigned:
            raise ValueError("Invalid PSBT: missing unsigned tx")
        parsed = _parse_unsigned_tx(unsigned[0])
        psbt = cls(_bu_tx(parsed))
        psbt.unknown_global = [(k, v) for k, v in gpairs if k != bytes([PSBT_GLOBAL_UNSIGNED_TX])]

        for inp in psbt.inputs:
            pairs, offset = _read_map(raw, offset)
            _check_map(pairs, _INPUT_KEYS, "input", 0)
            inp.unknown = [(k, v) for k, v in pairs if not _apply_input_pair(inp, k, v)]
        for out in psbt.outputs:
            pairs, offset = _read_map(raw, offset)
            _check_map(pairs, _OUTPUT_KEYS, "output", 0)
            out.unknown = pairs
        if offset != len(raw):
            raise ValueError("Invalid PSBT: trailing data")
        return psbt

    def to_base64(self) -> str:
        """Encode PSBT to base64."""
        unsigned = self.tx.to_bytes(False)
        parts = [PSBT_MAGIC, _kv(bytes([PSBT_GLOBAL_UNSIGNED_TX]), unsigned)]
        parts.extend(_kv(k, v) for k, v in self.unknown_global)
        parts.append(b"\x00")
        for inp in self.inputs:
            parts.extend(_encode_input_pairs(inp))
            parts.append(b"\x00")
        outputs = self.outputs + [PsbtOutput() for _ in range(len(self.tx.outputs) - len(self.outputs))]
        for out in outputs[:len(self.tx.outputs)]:
            parts.extend(_kv(k, v) for k, v in out.unknown)
            parts.append(b"\x00")
        return base64.b64encode(b"".join(parts)).decode("ascii")

    def sign_with(self, key: "Key", input_index: int = 0, *, keypath: Optional[bool] = None,
                  sighash: Optional[int] = None) -> None:
        """Add a Taproot signature for an input (see _sign_input for path, sighash and checks)."""
        _sign_input(self.inputs, self.tx, key, input_index, keypath, sighash)

    def finalize(self) -> None:
        """Build final witnesses."""
        from bitcoinutils.transactions import TxWitnessInput

        while len(self.tx.witnesses) < len(self.tx.inputs):
            self.tx.witnesses.append(TxWitnessInput([]))
        for i, inp in enumerate(self.inputs):
            inp.final_script_witness = _final_witness(inp, i)
            self.tx.witnesses[i] = TxWitnessInput([w.hex() for w in inp.final_script_witness])

    def extract_transaction(self):
        """Return the finalized transaction."""
        return self.tx

    def to_v2(self) -> "PsbtV2":
        """Convert v0 PSBT to v2 (BIP 370) format."""
        return PsbtV2.from_psbt_v0(self)


# ═══════════════════════════════════════════════════════════════════════════════
# PSBT v2 (BIP 370) - Skeleton
# ═══════════════════════════════════════════════════════════════════════════════
# v2 removes unsigned_tx from Global; tx fields live in per-input/output maps.
# BIP 371 Taproot fields unchanged. Enables incremental tx construction.
# ═══════════════════════════════════════════════════════════════════════════════

# BIP 370 Global key types
PSBT_GLOBAL_TX_VERSION = 0x02
PSBT_GLOBAL_FALLBACK_LOCKTIME = 0x03
PSBT_GLOBAL_INPUT_COUNT = 0x04
PSBT_GLOBAL_OUTPUT_COUNT = 0x05

# BIP 370 Input key types (transaction structure)
PSBT_IN_PREVIOUS_TXID = 0x0e
PSBT_IN_OUTPUT_INDEX = 0x0f
PSBT_IN_SEQUENCE = 0x10

# BIP 370 Output key types
PSBT_OUT_AMOUNT = 0x03
PSBT_OUT_SCRIPT = 0x04


class PsbtV2Input(PsbtInput):
    """Per-input PSBT v2 data: tx fields + BIP 371 Taproot."""

    def __init__(self):
        super().__init__()
        self.previous_txid: Optional[bytes] = None
        self.output_index: Optional[int] = None
        self.sequence: int = 0xFFFFFFFF
        self._write_sequence = True  # False when parsed without PSBT_IN_SEQUENCE


class PsbtV2Output:
    """Per-output PSBT v2 data."""

    def __init__(self):
        self.amount: int = 0
        self.script_pubkey: bytes = b""
        self.unknown: List[KeyValue] = []


class PsbtV2:
    """
    PSBT Version 2 (BIP 370).

    Tx structure lives in per-input/output maps instead of global unsigned_tx.
    Supports incremental construction: add_input() / add_output() after creation.

    Example (via builder):
        psbt = program.spend("2of2").from_utxo(...).to(...).to_psbt_v2()
        psbt.sign_with(alice, 0)
        psbt.sign_with(bob, 0)
        psbt.finalize()
        tx = psbt.extract_transaction()

    Example (incremental):
        v2 = PsbtV2()
        v2.add_input(prev_txid, vout, amount, script_pubkey, tap_internal_key=..., tap_leaf_script=...)
        v2.add_output(500, output_script_pubkey)
        v2.sign_with(alice, 0)
        v2.sign_with(bob, 0)
        v2.finalize()
        tx = v2.extract_transaction()
    """

    def __init__(self):
        self.tx_version: int = 2
        self.fallback_locktime: int = 0
        self._write_fallback = True  # False when parsed without PSBT_GLOBAL_FALLBACK_LOCKTIME
        self.inputs: List[PsbtV2Input] = []
        self.outputs: List[PsbtV2Output] = []
        self.unknown_global: List[KeyValue] = []

    def add_input(
        self,
        prev_txid: str,
        output_index: int,
        amount_sats: int,
        script_pubkey: bytes,
        *,
        sequence: int = 0xFFFFFFFF,
        tap_internal_key: Optional[bytes] = None,
        tap_merkle_root: Optional[bytes] = None,
        tap_leaf_script: Optional[Tuple[bytes, bytes]] = None,
        _tapleaf_script_obj=None,
        _tapleaf_scripts_for_tweak=None,
    ) -> "PsbtV2":
        """
        Add an input (incremental construction).
        prev_txid: 64-char hex; amount_sats > 0; script_pubkey: raw bytes.
        """
        if len(prev_txid) != 64 or not all(c in "0123456789abcdefABCDEF" for c in prev_txid):
            raise ValueError("prev_txid must be 64 hex chars")
        if amount_sats <= 0:
            raise ValueError("amount_sats must be positive")
        if not script_pubkey:
            raise ValueError("script_pubkey cannot be empty")
        inp = PsbtV2Input()
        inp.previous_txid = bytes.fromhex(prev_txid) if isinstance(prev_txid, str) else prev_txid
        inp.output_index = output_index
        inp.sequence = sequence
        inp.witness_utxo = (amount_sats, script_pubkey)
        if tap_internal_key:
            inp.tap_internal_key = tap_internal_key[:32]
        if tap_merkle_root is not None and len(tap_merkle_root) == 32:
            inp.tap_merkle_root = tap_merkle_root
        if tap_leaf_script:
            inp.tap_leaf_script = tap_leaf_script
        if _tapleaf_script_obj is not None:
            inp._tapleaf_script_obj = _tapleaf_script_obj
        if _tapleaf_scripts_for_tweak is not None:
            inp._tapleaf_scripts_for_tweak = _tapleaf_scripts_for_tweak
        self.inputs.append(inp)
        return self

    def add_output(self, amount_sats: int, script_pubkey: bytes) -> "PsbtV2":
        """Add an output (incremental construction). amount_sats > 0; script_pubkey: raw bytes."""
        if amount_sats <= 0:
            raise ValueError("amount_sats must be positive")
        if not script_pubkey:
            raise ValueError("script_pubkey cannot be empty")
        out = PsbtV2Output()
        out.amount = amount_sats
        out.script_pubkey = script_pubkey
        self.outputs.append(out)
        return self

    @classmethod
    def from_psbt_v0(cls, psbt: Psbt) -> "PsbtV2":
        """Create PsbtV2 from a v0 Psbt."""
        v2 = cls()
        bu_tx = psbt.tx
        ver = getattr(bu_tx, "version", 2)
        v2.tx_version = struct.unpack("<I", ver)[0] if isinstance(ver, bytes) else int(ver)
        lock = getattr(bu_tx, "locktime", 0)
        v2.fallback_locktime = struct.unpack("<I", lock)[0] if isinstance(lock, bytes) else int(lock)
        for i, inp in enumerate(psbt.inputs):
            v2in = PsbtV2Input()
            v2in.witness_utxo = inp.witness_utxo
            v2in.tap_internal_key = inp.tap_internal_key
            v2in.tap_merkle_root = inp.tap_merkle_root
            v2in.tap_leaf_script = inp.tap_leaf_script
            v2in.tap_key_sig = inp.tap_key_sig
            v2in.tap_script_sigs = dict(inp.tap_script_sigs)
            v2in.final_script_witness = inp.final_script_witness
            v2in.unknown = list(inp.unknown)
            v2in._tapleaf_script_obj = inp._tapleaf_script_obj
            if hasattr(inp, '_tapleaf_scripts_for_tweak'):
                v2in._tapleaf_scripts_for_tweak = inp._tapleaf_scripts_for_tweak
            bu_in = bu_tx.inputs[i]
            v2in.previous_txid = bytes.fromhex(bu_in.txid) if isinstance(bu_in.txid, str) else bu_in.txid
            v2in.output_index = bu_in.txout_index
            seq = bu_in.sequence
            v2in.sequence = struct.unpack("<I", seq)[0] if isinstance(seq, bytes) else seq
            v2.inputs.append(v2in)
        for out in bu_tx.outputs:
            v2out = PsbtV2Output()
            v2out.amount = out.amount
            spk = getattr(out, "script_pubkey", None) or getattr(out, "script_pub_key", None)
            v2out.script_pubkey = spk.to_bytes() if hasattr(spk, "to_bytes") else bytes.fromhex(spk.to_hex())
            v2.outputs.append(v2out)
        return v2

    @classmethod
    def from_v0_base64(cls, b64: str) -> "PsbtV2":
        """Parse v0 PSBT from base64, return as PsbtV2. For interop with v0-only tools."""
        psbt = Psbt.from_base64(b64)
        return cls.from_psbt_v0(psbt)

    @classmethod
    @_as_value_error
    def from_base64(cls, b64: str) -> "PsbtV2":
        """Decode a PSBTv2 (BIP 370) from base64. Fields btcaaron does not use are kept."""
        version, raw, gpairs, offset = _split_maps(b64)
        if version != 2:
            raise ValueError(f"Invalid PSBT: version {version}, expected 2 (use Psbt)")
        _check_map(gpairs, _GLOBAL_KEYS, "global", 2)
        g = {k[0]: v for k, v in gpairs if len(k) == 1}
        for kt, name in ((PSBT_GLOBAL_TX_VERSION, "PSBT_GLOBAL_TX_VERSION"),
                         (PSBT_GLOBAL_INPUT_COUNT, "PSBT_GLOBAL_INPUT_COUNT"),
                         (PSBT_GLOBAL_OUTPUT_COUNT, "PSBT_GLOBAL_OUTPUT_COUNT")):
            if kt not in g:
                raise ValueError(f"Invalid PSBT v2: missing {name}")
        v2 = cls()
        v2.tx_version = struct.unpack("<I", g[PSBT_GLOBAL_TX_VERSION])[0]
        v2._write_fallback = PSBT_GLOBAL_FALLBACK_LOCKTIME in g
        if v2._write_fallback:
            v2.fallback_locktime = struct.unpack("<I", g[PSBT_GLOBAL_FALLBACK_LOCKTIME])[0]
        n_in = _read_compact(g[PSBT_GLOBAL_INPUT_COUNT], 0)[0]
        n_out = _read_compact(g[PSBT_GLOBAL_OUTPUT_COUNT], 0)[0]
        modeled = {PSBT_GLOBAL_VERSION, PSBT_GLOBAL_TX_VERSION, PSBT_GLOBAL_FALLBACK_LOCKTIME,
                   PSBT_GLOBAL_INPUT_COUNT, PSBT_GLOBAL_OUTPUT_COUNT}
        v2.unknown_global = [(k, v) for k, v in gpairs if not (len(k) == 1 and k[0] in modeled)]

        for _ in range(n_in):
            pairs, offset = _read_map(raw, offset)
            _check_map(pairs, _INPUT_KEYS, "input", 2)
            inp = PsbtV2Input()
            inp._write_sequence = False
            rest = []
            for k, v in pairs:
                if len(k) == 1 and k[0] == PSBT_IN_PREVIOUS_TXID:
                    inp.previous_txid = v[::-1]  # stored in display order
                elif len(k) == 1 and k[0] == PSBT_IN_OUTPUT_INDEX:
                    inp.output_index = struct.unpack("<I", v)[0]
                elif len(k) == 1 and k[0] == PSBT_IN_SEQUENCE:
                    inp.sequence = struct.unpack("<I", v)[0]
                    inp._write_sequence = True
                elif not _apply_input_pair(inp, k, v):
                    rest.append((k, v))
            if inp.previous_txid is None or inp.output_index is None:
                raise ValueError("Invalid PSBT v2: input missing PSBT_IN_PREVIOUS_TXID or PSBT_IN_OUTPUT_INDEX")
            inp.unknown = rest
            v2.inputs.append(inp)
        for _ in range(n_out):
            pairs, offset = _read_map(raw, offset)
            _check_map(pairs, _OUTPUT_KEYS, "output", 2)
            out = PsbtV2Output()
            amount = script = None
            for k, v in pairs:
                if len(k) == 1 and k[0] == PSBT_OUT_AMOUNT:
                    amount = struct.unpack("<q", v)[0]
                elif len(k) == 1 and k[0] == PSBT_OUT_SCRIPT:
                    script = v
                else:
                    out.unknown.append((k, v))
            if amount is None or script is None:
                raise ValueError("Invalid PSBT v2: output missing PSBT_OUT_AMOUNT or PSBT_OUT_SCRIPT")
            out.amount, out.script_pubkey = amount, script
            v2.outputs.append(out)
        if offset != len(raw):
            raise ValueError("Invalid PSBT: trailing data")
        return v2

    def to_base64(self) -> str:
        """Encode PSBT v2 to base64."""
        parts = [PSBT_MAGIC,
                 _kv(bytes([PSBT_GLOBAL_TX_VERSION]), struct.pack("<I", int(self.tx_version or 2)))]
        if self._write_fallback:
            parts.append(_kv(bytes([PSBT_GLOBAL_FALLBACK_LOCKTIME]),
                             struct.pack("<I", int(self.fallback_locktime))))
        parts += [_kv(bytes([PSBT_GLOBAL_INPUT_COUNT]), _encode_varint(len(self.inputs))),
                 _kv(bytes([PSBT_GLOBAL_OUTPUT_COUNT]), _encode_varint(len(self.outputs))),
                 _kv(bytes([PSBT_GLOBAL_VERSION]), struct.pack("<I", 2))]
        parts.extend(_kv(k, v) for k, v in self.unknown_global)
        parts.append(b"\x00")
        for inp in self.inputs:
            if inp.previous_txid:
                # BIP 370: standard (serialized) byte order, not display order.
                parts.append(_kv(bytes([PSBT_IN_PREVIOUS_TXID]), inp.previous_txid[::-1]))
            if inp.output_index is not None:
                parts.append(_kv(bytes([PSBT_IN_OUTPUT_INDEX]), struct.pack("<I", inp.output_index)))
            if inp._write_sequence:
                parts.append(_kv(bytes([PSBT_IN_SEQUENCE]), struct.pack("<I", inp.sequence)))
            parts.extend(_encode_input_pairs(inp))
            parts.append(b"\x00")
        for out in self.outputs:
            parts.append(_kv(bytes([PSBT_OUT_AMOUNT]), struct.pack("<q", out.amount)))
            parts.append(_kv(bytes([PSBT_OUT_SCRIPT]), out.script_pubkey))
            parts.extend(_kv(k, v) for k, v in out.unknown)
            parts.append(b"\x00")
        return base64.b64encode(b"".join(parts)).decode("ascii")

    def _build_tx(self, fill_witnesses: bool = True):
        """Build bitcoinutils Transaction from v2 maps. For signing, use fill_witnesses=False."""
        from bitcoinutils.transactions import Transaction, TxInput, TxOutput, TxWitnessInput
        from bitcoinutils.script import Script

        txins = []
        for inp in self.inputs:
            txid_hex = inp.previous_txid.hex() if inp.previous_txid else "0" * 64
            seq = inp.sequence if inp.sequence is not None else 0xFFFFFFFF
            seq_bytes = struct.pack("<I", seq)
            txin = TxInput(txid_hex, inp.output_index or 0, sequence=seq_bytes)
            txins.append(txin)
        txouts = []
        for out in self.outputs:
            try:
                spk = Script.from_raw(out.script_pubkey.hex(), has_segwit=True)
            except Exception:
                spk = Script([out.script_pubkey.hex()])
            txouts.append(TxOutput(out.amount, spk))
        tx = Transaction(txins, txouts, has_segwit=True)
        while len(tx.witnesses) < len(tx.inputs):
            tx.witnesses.append(TxWitnessInput([]))
        if fill_witnesses:
            for i, inp in enumerate(self.inputs):
                if inp.final_script_witness:
                    stack = [w.hex() if isinstance(w, bytes) else w for w in inp.final_script_witness]
                    tx.witnesses[i] = TxWitnessInput(stack)
        return tx

    def sign_with(self, key: "Key", input_index: int = 0, *, keypath: Optional[bool] = None,
                  sighash: Optional[int] = None) -> None:
        """Add a Taproot signature for an input (same rules as Psbt.sign_with)."""
        _sign_input(self.inputs, self._build_tx(fill_witnesses=False), key, input_index,
                    keypath, sighash)

    def finalize(self) -> None:
        """Build final witnesses (same logic as Psbt.finalize)."""
        for i, inp in enumerate(self.inputs):
            inp.final_script_witness = _final_witness(inp, i)

    def extract_transaction(self):
        """Assemble bitcoinutils Transaction from v2 maps."""
        return self._build_tx(fill_witnesses=True)
