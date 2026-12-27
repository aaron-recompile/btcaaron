"""
BIP 360 (P2MR) official test vectors against btcaaron.tree.p2mr / btcaaron.p2mr_spend.

Vectors: tests/vectors/bip360/*.json, copied verbatim from bitcoin/bips
(commit in tests/vectors/bip360/SOURCE.txt). Every vector produces one or more
named checks; each check is a separate pytest case so a failure names exactly
which field of which vector disagrees.

Run:  python3 -m pytest -q tests/test_p2mr_vectors.py
Or:   python3 tests/test_p2mr_vectors.py   (prints a PASS/FAIL table)
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Callable, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from btcaaron.tree.p2mr import P2MRError, P2MRProgram, leaf_hash  # noqa: E402
from btcaaron import p2mr_spend as ps  # noqa: E402

VDIR = Path(os.environ.get("P2MR_VECTOR_DIR", Path(__file__).parent / "vectors" / "bip360"))


def _load(name):
    return json.loads((VDIR / name).read_text())


def _leaves_in_order(tree):
    if isinstance(tree, dict):
        return [tree]
    out = []
    for t in tree:
        out.extend(_leaves_in_order(t))
    return out


Check = Tuple[str, Callable[[], None]]


def _construction_checks(fname: str) -> List[Check]:
    checks: List[Check] = []
    for v in _load(fname)["test_vectors"]:
        vid, g, im, ex = v["id"], v["given"], v.get("intermediary", {}), v["expected"]
        base = f"{fname}:{vid}"

        if "error" in ex:
            def c(g=g, ex=ex):
                try:
                    P2MRProgram(g.get("scriptTree"), internal_pubkey=g.get("internalPubkey"))
                except P2MRError as e:
                    assert str(e) == ex["error"], f"error text {str(e)!r} != {ex['error']!r}"
                    return
                raise AssertionError("no error raised")
            checks.append((base + ":error", c))
            continue

        prog = P2MRProgram(g["scriptTree"])

        def leaf_hashes(prog=prog, g=g, im=im):
            got = [leaf_hash(l).hex() for l in _leaves_in_order(g["scriptTree"])]
            assert got == im["leafHashes"], f"{got} != {im['leafHashes']}"
            got2 = [l.leaf_hash.hex() for l in prog.leaves]
            assert got2 == im["leafHashes"]

        def root(prog=prog, im=im):
            assert prog.root.hex() == im["merkleRoot"], prog.root.hex()

        def spk(prog=prog, ex=ex):
            assert prog.script_pubkey.hex() == ex["scriptPubKey"], prog.script_pubkey.hex()

        def addr(prog=prog, ex=ex):
            assert prog.address == ex["bip350Address"], prog.address

        def cbs(prog=prog, ex=ex):
            got = [l.control_block.hex() for l in prog.leaves]
            assert got == ex["scriptPathControlBlocks"], f"{got} != {ex['scriptPathControlBlocks']}"

        checks += [(base + ":leafHashes", leaf_hashes), (base + ":merkleRoot", root),
                   (base + ":scriptPubKey", spk)]
        if "bip350Address" in ex:
            checks.append((base + ":bip350Address", addr))
        if "scriptPathControlBlocks" in ex:
            checks.append((base + ":controlBlocks", cbs))
    return checks


def _spending_checks() -> List[Check]:
    d = _load("p2mr_spending.json")
    checks: List[Check] = []
    for gi, grp in enumerate(d["scriptPathSpending"]):
        tx = ps.Tx.parse(bytes.fromhex(grp["given"]["rawUnsignedTx"]))
        spks = [bytes.fromhex(u["scriptPubKey"]) for u in grp["given"]["utxosSpent"]]
        amts = [u["amountSats"] for u in grp["given"]["utxosSpent"]]
        for inp in grp["inputSpending"]:
            g, im, ex = inp["given"], inp["intermediary"], inp["expected"]
            idx = g["txinIndex"]
            base = f"spending[{gi}].in{idx}"
            prog = P2MRProgram(g["scriptTree"])
            ids = [l.get("id") for l in _leaves_in_order(g["scriptTree"])]
            lf = prog.leaf(ids.index(g["leafId"]))
            annex = bytes.fromhex(g["annex"]) if g.get("annex") else None

            def c_leaf(lf=lf, im=im):
                assert lf.leaf_hash.hex() == im["leafHash"]

            def c_root(prog=prog, im=im, spk=spks[idx]):
                assert prog.root.hex() == im["merkleRoot"]
                assert prog.script_pubkey == spk, "root does not match utxosSpent scriptPubKey"

            def c_cb(lf=lf, im=im):
                assert lf.control_block.hex() == im["controlBlock"], lf.control_block.hex()

            checks += [(base + ":leafHash", c_leaf), (base + ":merkleRoot", c_root),
                       (base + ":controlBlock", c_cb)]

            if g.get("hashType") is not None:
                ht = g["hashType"]

                def c_msg(tx=tx, idx=idx, ht=ht, lf=lf, annex=annex, im=im, spks=spks, amts=amts):
                    m = ps.sigmsg(tx, idx, spks, amts, ht, lf.leaf_hash, annex)
                    assert m.hex() == im["sigMsg"], m.hex()

                def c_hash(tx=tx, idx=idx, ht=ht, lf=lf, annex=annex, im=im, spks=spks, amts=amts):
                    h = ps.sighash(tx, idx, spks, amts, ht, lf.leaf_hash, annex)
                    assert h.hex() == im["sigHash"], h.hex()

                checks += [(base + ":sigMsg", c_msg), (base + ":sigHash", c_hash)]

                if g.get("privkey"):
                    def c_sig(g=g, im=im, ex=ex, ht=ht):
                        sig = ps.schnorr_sign(bytes.fromhex(im["sigHash"]), bytes.fromhex(g["privkey"]))
                        if ht != 0:
                            sig += bytes([ht])
                        assert sig.hex() == ex["witness"][0], sig.hex()
                    checks.append((base + ":signature(BIP340,aux=0)", c_sig))

            def c_wit(prog=prog, lf=lf, ex=ex, annex=annex):
                stack = [bytes.fromhex(x) for x in ex["witness"][: len(ex["witness"]) - 2 - (1 if annex else 0)]]
                w = prog.witness(lf.index, stack, annex)
                assert [x.hex() for x in w] == ex["witness"], [x.hex() for x in w]
            checks.append((base + ":witness", c_wit))

        signed = ps.Tx.parse(bytes.fromhex(grp["auxiliary"]["fullySignedTx"]))

        def c_full(signed=signed, grp=grp, spks=spks, amts=amts):
            for inp in grp["inputSpending"]:
                i = inp["given"]["txinIndex"]
                assert [w.hex() for w in signed.inputs[i].witness] == inp["expected"]["witness"], f"in{i} witness"
                ps.verify_p2mr_input(signed, i, spks, amts)
        checks.append((f"spending[{gi}]:fullySignedTx validates", c_full))

    for v in d["invalidSpending"]:
        def c_inv(v=v):
            g = v["given"]
            tx = ps.Tx.parse(bytes.fromhex(g["rawTx"]))
            us = g["utxosSpent"] if "utxosSpent" in g else [g["utxoSpent"]]
            idx = g.get("txinIndex", 0)
            try:
                ps.verify_p2mr_input(tx, idx, [bytes.fromhex(u["scriptPubKey"]) for u in us],
                                     [u["amountSats"] for u in us])
            except P2MRError as e:
                assert str(e) == v["expected"]["error"], f"rejected for {str(e)!r}, vector says {v['expected']['error']!r}"
                return
            raise AssertionError("accepted an invalid spend")
        checks.append((f"invalid:{v['id']}", c_inv))
    return checks


def all_checks() -> List[Check]:
    return (_construction_checks("p2mr_construction.json")
            + _construction_checks("p2mr_pqc_construction.json")
            + _spending_checks())


def run_all():
    rows = []
    for name, fn in all_checks():
        try:
            fn()
            rows.append((name, "PASS", ""))
        except Exception as e:  # noqa: BLE001
            rows.append((name, "FAIL", f"{type(e).__name__}: {e}"))
    return rows


try:
    import pytest

    @pytest.mark.parametrize("name,fn", all_checks(), ids=[n for n, _ in all_checks()])
    def test_bip360_vector(name, fn):
        fn()
except ImportError:  # pragma: no cover
    pass


if __name__ == "__main__":
    rows = run_all()
    for n, s, r in rows:
        print(f"{s}  {n}  {r}")
    npass = sum(1 for _, s, _ in rows if s == "PASS")
    print(f"\n{npass}/{len(rows)} checks passed")
    sys.exit(0 if npass == len(rows) else 1)
