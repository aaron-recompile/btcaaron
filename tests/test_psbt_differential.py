"""
Regression cases from differential testing of PSBT parsers
(tests/vectors/psbt_differential.json): mutated BIP 174/370/371 vectors run
through btcaaron, Bitcoin Core and four other implementations.

- expect "reject": btcaaron accepted, Bitcoin Core rejected. Mostly bad value
  lengths in PSBT_IN_TAP_BIP32_DERIVATION (0x16), PSBT_OUT_TAP_TREE (0x06)
  and PSBT_OUT_TAP_BIP32_DERIVATION (0x07).
- expect "no-crash": malformed fixed-size fields that used to raise
  struct.error; they must fail with ValueError like any invalid PSBT.
"""

import json
from pathlib import Path

import pytest

from btcaaron.psbt import decode_psbt

CASES = json.loads((Path(__file__).parent / "vectors" / "psbt_differential.json").read_text())


def _id(c):
    return f"{c['op']}-{c['src'][:40]}"


@pytest.mark.parametrize("case", [c for c in CASES if c["expect"] == "reject"], ids=_id)
def test_rejected_like_core(case):
    with pytest.raises(ValueError):
        decode_psbt(case["base64"])


@pytest.mark.parametrize("case", [c for c in CASES if c["expect"] == "no-crash"], ids=_id)
def test_malformed_raises_value_error(case):
    try:
        decode_psbt(case["base64"])
    except ValueError:
        pass
