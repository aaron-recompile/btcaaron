#!/usr/bin/env python3
"""
Extract the parser test vectors from BIP 174, 370 and 371.

    python tools/gen_psbt_vectors.py [DIR_WITH_MEDIAWIKI_FILES]

Reads bip-0174/0370/0371.mediawiki (downloaded from github.com/bitcoin/bips
when no directory is given) and writes tests/vectors/psbt_vectors.json with
every "valid" / "invalid" PSBT case: {bip, valid, case, base64}.
Signer, combiner and finalizer vectors are not included.
"""

import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tests" / "vectors" / "psbt_vectors.json"
URL = "https://raw.githubusercontent.com/bitcoin/bips/master/bip-{}.mediawiki"


def load(bip, src):
    if src:
        return (Path(src) / f"bip-{bip}.mediawiki").read_text()
    with urllib.request.urlopen(URL.format(bip), timeout=30) as r:
        return r.read().decode()


def extract(bip, text):
    text = text[text.index("==Test Vectors=="):]
    cases, valid = [], None
    case = None
    for line in text.splitlines():
        low = line.lower()
        if "following are invalid psbts" in low:
            valid = False
        elif "following are valid psbts" in low:
            valid = True
        elif valid is not None and line.startswith("=") and "test vectors" not in low:
            valid = None  # next section (signer, combiner, ...)
        if valid is None:
            continue
        m = re.match(r"\*\s*Case:\s*(.*)", line)
        if m:
            case = re.sub(r"</?tt>", "", m.group(1)).strip()
            continue
        m = re.search(r"Base64 String:\s*<pre>([A-Za-z0-9+/=]+)", line)
        if m and case:
            cases.append({"bip": int(bip), "valid": valid, "case": case, "base64": m.group(1)})
            case = None
    return cases


def main(src=None):
    vectors = []
    for bip in ("0174", "0370", "0371"):
        vectors += extract(bip, load(bip, src))
    OUT.write_text(json.dumps(vectors, indent=1) + "\n")
    for bip in (174, 370, 371):
        v = [x for x in vectors if x["bip"] == bip]
        print(f"BIP {bip}: {sum(x['valid'] for x in v)} valid, {sum(not x['valid'] for x in v)} invalid")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
