"""
BIP 174 / 370 / 371 parser test vectors (tests/vectors/psbt_vectors.json,
extracted by tools/gen_psbt_vectors.py).

Invalid PSBTs must be rejected. Valid PSBTs must parse, and writing them
back must keep every key-value pair of every map (order may change).
"""

import base64
import json
from pathlib import Path

import pytest

from btcaaron.psbt import PSBT_MAGIC, _read_map, decode_psbt

VECTORS = json.loads((Path(__file__).parent / "vectors" / "psbt_vectors.json").read_text())


def _maps(b64):
    raw = base64.b64decode(b64)
    offset = len(PSBT_MAGIC)
    maps = []
    while offset < len(raw):
        pairs, offset = _read_map(raw, offset)
        maps.append(sorted(pairs))
    return maps


def _id(v):
    return f"bip{v['bip']}-{v['case'][:60]}"


@pytest.mark.parametrize("v", [v for v in VECTORS if not v["valid"]], ids=_id)
def test_invalid_rejected(v):
    with pytest.raises(ValueError):
        decode_psbt(v["base64"])


@pytest.mark.parametrize("v", [v for v in VECTORS if v["valid"]], ids=_id)
def test_valid_roundtrip(v):
    psbt = decode_psbt(v["base64"])
    assert _maps(psbt.to_base64()) == _maps(v["base64"])


def test_vector_counts():
    # Guard against the extractor silently missing a section.
    by = {(b, ok): sum(1 for v in VECTORS if v["bip"] == b and v["valid"] == ok)
          for b in (174, 370, 371) for ok in (True, False)}
    assert all(n > 0 for n in by.values()), by
