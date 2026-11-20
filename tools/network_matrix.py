#!/usr/bin/env python3
"""
Feature x network matrix: run btcaaron spends on real test networks.

    python tools/network_matrix.py all            # every network, in parallel
    python tools/network_matrix.py testnet4       # one network
    python tools/network_matrix.py verify         # re-check confirmations, rebuild report
    python tools/network_matrix.py report         # rebuild docs/NETWORK_MATRIX.md
    python tools/network_matrix.py testnet4 --resume RUN_ID STEP TXID:VOUT SATS

One funding UTXO hops through the features, one transaction per feature,
and what is left goes back to the funding source. Public networks are
reached through public APIs (mempool.space, blockstream.info, testnet5.com);
testnet5 and Inquisition signet are broadcast through a node with btcrun,
because testnet5.com is read-only and covenant spends are non-standard
outside Inquisition. Each transaction is cross-checked by a second source.

Funding sources (test coins only, never mainnet):
  regtest       throwaway bitcoind (tools/regtest_node.py)
  signet        btcrun "inquisition" wallet (same chain as default signet)
  inquisition   btcrun "inquisition" wallet
  testnet3      the public book test key used in tests/ (bare P2TR)
  testnet4      the public book test key used in tests/ (P2PKH)
  testnet5      the testnet5 bank key (P2WPKH), read from
                $BTCAARON_T5_KEYS (default ~/projects/testnet5/taproot/secrets/t5_keys.json)

Per-run keys are written to $BTCAARON_MATRIX_KEYS (default
~/projects/btcaaron-next/data/matrix_keys/, mode 0600) so an interrupted
run can be recovered. Private keys are never printed.
"""

import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

from bitcoinutils.keys import P2pkhAddress, P2trAddress, P2wpkhAddress, PrivateKey  # noqa: E402
from bitcoinutils.script import Script  # noqa: E402
from bitcoinutils.transactions import Transaction as BUTx, TxInput, TxOutput, TxWitnessInput  # noqa: E402

from btcaaron import Key, TapTree  # noqa: E402
from btcaaron.key import set_network  # noqa: E402
from btcaaron.network import fetch_utxos, providers_for  # noqa: E402
from btcaaron.script.templates import (inq_cat_hashlock_script,  # noqa: E402
                                       inq_ctv_program_for_output,
                                       inq_internalkey_equal_program)

NETWORKS = ["regtest", "signet", "inquisition", "testnet3", "testnet4", "testnet5"]
FEATURES = [
    ("utxo_lookup", "UTXO lookup via public API"),
    ("keypath", "Key-path spend"),
    ("hashlock", "Hashlock leaf"),
    ("multisig", "2-of-2 CHECKSIGADD leaf"),
    ("checksig", "CHECKSIG leaf"),
    ("odd_tree", "3-leaf tree, middle leaf"),
    ("psbt", "PSBT sign / finalize / extract"),
    ("csv", "CSV timelock leaf (2 blocks)"),
    ("cat", "OP_CAT leaf"),
    ("ctv", "OP_CHECKTEMPLATEVERIFY leaf"),
    ("internalkey", "OP_INTERNALKEY leaf"),
]
COVENANTS = {"cat", "ctv", "internalkey"}

RESULTS = ROOT / "docs" / "network_matrix"
DOC = ROOT / "docs" / "NETWORK_MATRIX.md"
KEYDIR = Path(os.environ.get("BTCAARON_MATRIX_KEYS",
                             Path.home() / "projects" / "btcaaron-next" / "data" / "matrix_keys"))
T5_KEYS = Path(os.environ.get("BTCAARON_T5_KEYS",
                              Path.home() / "projects" / "testnet5" / "taproot" / "secrets" / "t5_keys.json"))
BOOK_ALICE = "cRxebG1hY6vVgS9CSLNaEbEJaXkpZvc6nFeqqGT7v6gcW7MbzKNT"  # public, tests/test_btcaaron_v02.py
BOOK_BOB = "cSNdLFDf3wjx1rswNL2jKykbVkC6o56o5nYZi4FUkWKjFn2Q5DSG"

ESPLORA = {
    "testnet3": ["https://mempool.space/testnet/api", "https://blockstream.info/testnet/api"],
    "testnet4": ["https://mempool.space/testnet4/api"],
    "signet": ["https://mempool.space/signet/api", "https://blockstream.info/signet/api"],
}


def log(net, msg):
    print(f"[{datetime.now():%H:%M:%S}] {net:11} {msg}", flush=True)


def btcrun(instance):
    """RPC callable backed by `btcrun <instance> rpc`."""
    def rpc(method, *params):
        args = [json.dumps(p) for p in params]
        r = subprocess.run(["btcrun", instance, "rpc", method, *args],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip()[:300])
        return json.loads(r.stdout)
    return rpc


def spk(address):
    if address.startswith(("tb1p", "bcrt1p")):
        return P2trAddress(address).to_script_pub_key()
    if address.startswith(("tb1q", "bcrt1q")):
        return P2wpkhAddress(address).to_script_pub_key()
    return P2pkhAddress(address).to_script_pub_key()


# ── networks ──────────────────────────────────────────────────────────

class Net:
    """How to fund, broadcast, cross-check and wait on one network."""
    name = chain = ""
    fee = 200
    fund_sats = 6000
    public_lookup = True

    def broadcast(self, tx):
        return tx.broadcast()

    def broadcast_hex(self, tx_hex):
        for p in providers_for(self.chain):
            try:
                return p.broadcast(tx_hex)
            except Exception as e:
                last = e
        raise RuntimeError(f"broadcast failed: {last}")

    def crosscheck(self, txid):
        """Second, independent source that sees the transaction."""
        raise NotImplementedError

    def confirmations(self, txid):
        raise NotImplementedError

    def wait_confirmations(self, txid, n, timeout=7200):
        deadline = time.time() + timeout
        while time.time() < deadline:
            c = self.confirmations(txid)
            if c >= n:
                return c
            time.sleep(30)
        raise TimeoutError(f"{txid} did not reach {n} confirmations")

    def close(self):
        pass


class EsploraNet(Net):
    """Broadcast through btcaaron's public providers; check with the others."""

    def _get(self, path):
        last = None
        for base in ESPLORA[self.chain]:
            try:
                r = requests.get(base + path, timeout=15)
                if r.status_code == 200:
                    return r
                last = f"HTTP {r.status_code}"
            except requests.RequestException as e:
                last = str(e)
        raise RuntimeError(last)

    def confirmations(self, txid):
        st = self._get(f"/tx/{txid}/status").json()
        if not st.get("confirmed"):
            return 0
        tip = int(self._get("/blocks/tip/height").text)
        return tip - st["block_height"] + 1

    def crosscheck(self, txid):
        bases = ESPLORA[self.chain]
        if len(bases) < 2:
            return "none (mempool.space is the only public API; no synced node)"
        for _ in range(12):
            r = requests.get(f"{bases[1]}/tx/{txid}", timeout=15)
            if r.status_code == 200:
                return bases[1].split("/")[2]
            time.sleep(5)
        raise RuntimeError(f"{bases[1]} does not see {txid}")


class Testnet3(EsploraNet):
    name = chain = "testnet3"

    def fund(self, address, sats):
        bob = Key.from_wif(BOOK_BOB)
        src = TapTree(internal_key=bob, network="testnet").build()
        utxos = sorted(fetch_utxos(src.address, network="testnet3"), key=lambda u: -u["amount"])
        u = utxos[0]
        tx = (src.keypath().from_utxo(u["txid"], u["vout"], sats=u["amount"])
              .to(address, sats).to(src.address, u["amount"] - sats - self.fee)
              .sign(bob).build())
        return self.broadcast(tx), 0, sats

    def return_address(self):
        return TapTree(internal_key=Key.from_wif(BOOK_BOB), network="testnet").build().address


class Testnet4(EsploraNet):
    name = chain = "testnet4"
    fee = 150

    def _src(self):
        priv = PrivateKey(BOOK_ALICE)
        return priv, priv.get_public_key().get_address().to_string()

    def fund(self, address, sats):
        priv, addr = self._src()
        utxos = fetch_utxos(addr, network="testnet4")
        total = sum(u["amount"] for u in utxos)
        fee = 150 * len(utxos) + 100
        sats = total - fee
        if sats < 2000:
            raise RuntimeError(f"testnet4 source has {total} sats; needs a faucet")
        tx = BUTx([TxInput(u["txid"], u["vout"]) for u in utxos], [TxOutput(sats, spk(address))])
        pub = priv.get_public_key()
        for i, txin in enumerate(tx.inputs):
            sig = priv.sign_input(tx, i, P2pkhAddress(addr).to_script_pub_key())
            txin.script_sig = Script([sig, pub.to_hex()])
        return self.broadcast_hex(tx.serialize()), 0, sats

    def return_address(self):
        return self._src()[1]


class Signet(EsploraNet):
    name = chain = "signet"

    def __init__(self):
        self.node = btcrun("inquisition")

    def fund(self, address, sats):
        txid = self.node("sendtoaddress", address, sats / 1e8)
        tx = self.node("getrawtransaction", txid, True)
        vout = next(o["n"] for o in tx["vout"] if o["scriptPubKey"].get("address") == address)
        return txid, vout, sats

    def return_address(self):
        return self.node("getnewaddress", "btcaaron-matrix", "bech32m")

    def crosscheck(self, txid):
        for _ in range(12):
            try:
                self.node("getmempoolentry", txid)
                return "Inquisition node (btcrun)"
            except RuntimeError:
                try:
                    if self.node("gettransaction", txid):
                        return "Inquisition node (btcrun)"
                except RuntimeError:
                    pass
            time.sleep(5)
        return super().crosscheck(txid)


class Inquisition(Signet):
    name = "inquisition"
    chain = "signet"
    public_lookup = False

    def broadcast(self, tx):
        return tx.broadcast(rpc=self.node)

    def broadcast_hex(self, tx_hex):
        return self.node("sendrawtransaction", tx_hex)

    def crosscheck(self, txid):
        # Covenant spends are non-standard for mempool.space's node, so the
        # public check only works once mined; record what the node sees now.
        self.node("getmempoolentry", txid)
        return "Inquisition node; mempool.space after mining"


class Testnet5(Net):
    name = chain = "testnet5"
    api = "https://api.testnet5.com/explorer/v1"

    def __init__(self):
        self.node = btcrun("testnet5")
        keys = json.loads(T5_KEYS.read_text())
        self._bank = PrivateKey(keys["dave"])

    def _bank_addr(self):
        return self._bank.get_public_key().get_segwit_address().to_string()

    def broadcast(self, tx):
        return tx.broadcast(rpc=self.node)

    def broadcast_hex(self, tx_hex):
        return self.node("sendrawtransaction", tx_hex)

    def fund(self, address, sats):
        addr = self._bank_addr()
        u = max(fetch_utxos(addr, network="testnet5"), key=lambda x: x["amount"])
        pub = self._bank.get_public_key()
        tx = BUTx([TxInput(u["txid"], u["vout"])],
                  [TxOutput(sats, spk(address)), TxOutput(u["amount"] - sats - self.fee, spk(addr))],
                  has_segwit=True)
        code = Script(["OP_DUP", "OP_HASH160", pub.to_hash160(), "OP_EQUALVERIFY", "OP_CHECKSIG"])
        sig = self._bank.sign_segwit_input(tx, 0, code, u["amount"])
        tx.witnesses.append(TxWitnessInput([sig, pub.to_hex()]))
        return self.broadcast_hex(tx.serialize()), 0, sats

    def return_address(self):
        return self._bank_addr()

    def crosscheck(self, txid):
        for _ in range(12):
            r = requests.get(f"{self.api}/tx/{txid}", timeout=15)
            if r.status_code == 200:
                return "testnet5.com API"
            time.sleep(5)
        raise RuntimeError(f"testnet5.com does not see {txid}")

    def confirmations(self, txid):
        return self.node("getrawtransaction", txid, True).get("confirmations", 0)


class Regtest(Net):
    name = chain = "regtest"
    public_lookup = False

    def __init__(self):
        from regtest_node import RegtestNode, find_bitcoind
        binary = find_bitcoind()
        if not binary:
            raise RuntimeError("bitcoind not found")
        self.n = RegtestNode(binary)

    def broadcast(self, tx):
        return tx.broadcast(rpc=self.n.rpc)

    def broadcast_hex(self, tx_hex):
        return self.n.rpc("sendrawtransaction", tx_hex)

    def fund(self, address, sats):
        txid = self.n.wallet("sendtoaddress", address, sats / 1e8)
        tx = self.n.rpc("getrawtransaction", txid, 1)
        vout = next(o["n"] for o in tx["vout"] if o["scriptPubKey"].get("address") == address)
        return txid, vout, sats

    def return_address(self):
        return self.n.wallet("getnewaddress")

    def crosscheck(self, txid):
        self.n.rpc("getmempoolentry", txid)
        return "node mempool"

    def confirmations(self, txid):
        return self.n.rpc("getrawtransaction", txid, 1).get("confirmations", 0)

    def wait_confirmations(self, txid, n, timeout=60):
        c = 0
        while c < n:
            self.n.mine(1)
            c = self.n.rpc("getrawtransaction", txid, 1).get("confirmations", 0)
        return c

    def close(self):
        self.n.stop()


NET_CLASSES = {"regtest": Regtest, "signet": Signet, "inquisition": Inquisition,
               "testnet3": Testnet3, "testnet4": Testnet4, "testnet5": Testnet5}


# ── run ───────────────────────────────────────────────────────────────

def save_keys(net, keys, run_id):
    KEYDIR.mkdir(parents=True, exist_ok=True)
    path = KEYDIR / f"{run_id}-{net}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({k: v.wif for k, v in keys.items()}, f)
    return path


STEPS = ["keypath", "hashlock", "multisig", "checksig", "odd_tree", "psbt",
         "cat", "ctv", "internalkey", "csv"]


def _retry(fn, *args):
    """Public APIs sit behind several nodes; a child sent right after its
    parent can briefly look like a missing input. Retry those."""
    for attempt in range(8):
        try:
            return fn(*args)
        except Exception as e:
            if "missingorspent" not in str(e) or attempt == 7:
                raise
            time.sleep(5)


def run(name, resume=None):
    """resume: dict(run_id, step, utxo=(txid, vout), value) to continue a run."""
    net = NET_CLASSES[name]()
    set_network("regtest" if name == "regtest" else "testnet")
    tn = "regtest" if name == "regtest" else net.chain
    if resume:
        run_id = resume["run_id"]
        keys = {k: Key.from_wif(w) for k, w in
                json.loads((KEYDIR / f"{run_id}-{name}.json").read_text()).items()}
        prev = json.loads((RESULTS / f"{name}.json").read_text())
        assert prev["run_id"] == run_id, "results file belongs to another run"
        cells = prev["cells"]
    else:
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        keys = {k: Key.generate(tn) for k in ("k0", "a", "b", "c", "ik")}
        save_keys(name, keys, run_id)
        cells = {}
    out = {"network": name, "chain": net.chain, "run_id": run_id, "cells": cells}
    if resume:
        out["resumed"] = f"from {resume['step']} at {resume['utxo'][0]}:{resume['utxo'][1]}"

    def record(feature, txid=None, via=None, check=None, note=None, status="pass"):
        cells[feature] = {k: v for k, v in dict(status=status, txid=txid, via=via,
                                                  crosscheck=check, note=note).items() if v}
        log(name, f"{feature:12} {status} {txid or ''} {note or ''}")
        write(out)

    via = "node rpc (btcrun)" if name in ("inquisition", "testnet5") else (
        "node rpc" if name == "regtest" else "public API")
    fee = net.fee
    covenants = name == "inquisition"

    K = TapTree(internal_key=keys["k0"], network=tn).build()
    P4 = (TapTree(internal_key=keys["a"], network=tn)
          .hashlock("helloworld", label="hash")
          .multisig(2, [keys["a"], keys["b"]], label="2of2")
          .timelock(blocks=2, then=keys["b"], label="csv")
          .checksig(keys["b"], label="bob")).build()
    t3 = TapTree(internal_key=keys["a"], network=tn)
    for i in range(3):
        t3.hashlock(f"secret{i}", label=f"h{i}")
    P3 = t3.build()
    K2 = TapTree(internal_key=keys["c"], network=tn).build()
    cat_parts = (b"btc", b"aaron")
    Pcat = (TapTree(internal_key=keys["a"], network=tn)
            .custom(inq_cat_hashlock_script(hashlib.sha256(b"".join(cat_parts)).digest()),
                    label="cat")).build()
    Pik = inq_internalkey_equal_program(keys["ik"], network=tn)

    def ctv_program(v_in):
        # Commits to one output paying v_in - fee to the INTERNALKEY program.
        return inq_ctv_program_for_output(keys["a"], v_in - fee, spk(Pik.address).to_hex(),
                                          network=tn)[0]

    def hop(feature, program, leaf, utxo, value, dest_addr, *, sign=(), preimage=None,
            witness=None, sequence=None):
        b = program.keypath() if leaf is None else program.spend(leaf)
        b = b.from_utxo(utxo[0], utxo[1], sats=value).to(dest_addr, value - fee)
        if preimage is not None:
            b = b.unlock(preimage=preimage)
        if witness is not None:
            b = b.unlock_with(witness)
        if sequence is not None:
            b = b.sequence(sequence)
        if sign:
            b = b.sign(*sign)
        tx = b.build()
        txid = _retry(net.broadcast, tx)
        assert txid == tx.txid, (txid, tx.txid)
        record(feature, txid, via, net.crosscheck(txid))
        return (txid, 0), value - fee

    def step_psbt(u, value):
        dest = Pcat.address if covenants else P4.address
        psbt = K2.keypath().from_utxo(u[0], u[1], sats=value).to(dest, value - fee).to_psbt()
        psbt.sign_with(keys["c"], 0)
        psbt.finalize()
        txid = _retry(net.broadcast_hex, psbt.extract_transaction().serialize())
        record("psbt", txid, via, net.crosscheck(txid))
        return (txid, 0), value - fee

    def step_csv(u, value):
        log(name, "waiting for 2 confirmations before the CSV spend")
        net.wait_confirmations(u[0], 2)
        return hop("csv", P4, "csv", u, value, net.return_address(), sign=[keys["b"]])

    steps = {
        "keypath": lambda u, v: hop("keypath", K, None, u, v, P4.address, sign=[keys["k0"]]),
        "hashlock": lambda u, v: hop("hashlock", P4, "hash", u, v, P4.address, preimage="helloworld"),
        "multisig": lambda u, v: hop("multisig", P4, "2of2", u, v, P4.address,
                                     sign=[keys["a"], keys["b"]]),
        "checksig": lambda u, v: hop("checksig", P4, "bob", u, v, P3.address, sign=[keys["b"]]),
        "odd_tree": lambda u, v: hop("odd_tree", P3, "h1", u, v, K2.address, preimage="secret1"),
        "psbt": step_psbt,
        "cat": lambda u, v: hop("cat", Pcat, "cat", u, v, ctv_program(v - fee).address,
                                witness=[p.hex() for p in cat_parts]),
        "ctv": lambda u, v: hop("ctv", ctv_program(v), "ctv", u, v, Pik.address,
                                witness=[], sequence=0xFFFFFFFF),
        "internalkey": lambda u, v: hop("internalkey", Pik, "internalkey", u, v, P4.address,
                                        witness=[]),
        "csv": step_csv,
    }

    u = value = step = None
    try:
        if resume:
            u, value = tuple(resume["utxo"]), resume["value"]
            todo = STEPS[STEPS.index(resume["step"]):]
        else:
            u, value = fund_and_lookup(name, net, K, record)
            todo = STEPS
        for step in todo:
            if step in COVENANTS and not covenants:
                record(step, status="n/a", note="opcode only active on Inquisition signet")
                continue
            u, value = steps[step](u, value)
        log(name, "waiting for the last spend to confirm")
        net.wait_confirmations(u[0], 1)
        out["finished"] = True
        out.pop("error", None)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"[:400]
        if u:
            # Resume with: --resume <run_id> <step> <txid:vout> <value>
            out["stopped_at"] = {"step": step, "utxo": f"{u[0]}:{u[1]}", "value": value}
        log(name, f"ERROR {out['error']}")
    finally:
        write(out)
        net.close()
    return out


def fund_and_lookup(name, net, K, record):
    txid, vout, value = net.fund(K.address, net.fund_sats)
    log(name, f"funded {K.address} with {value} sats: {txid}")
    if not net.public_lookup:
        record("utxo_lookup", status="n/a",
               note="regtest has no public API" if name == "regtest"
               else "same chain as the signet column")
        return (txid, vout), value
    # The key-path hop spends the outpoint as the public API reports it.
    # testnet5.com lists confirmed outputs only, so this can take a block.
    deadline = time.time() + 3600
    found = None
    while time.time() < deadline and not found:
        found = [x for x in fetch_utxos(K.address, network=net.chain)
                 if x["txid"] == txid and x["amount"] == value]
        if not found:
            time.sleep(20)
    if not found:
        raise RuntimeError("public API never listed the funding output")
    record("utxo_lookup", txid, providers_for(net.chain)[0].__class__.__name__,
           note=f"found {txid[:8]}:{found[0]['vout']} ({value} sats)")
    return (found[0]["txid"], found[0]["vout"]), value


def write(out):
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"{out['network']}.json").write_text(json.dumps(out, indent=2) + "\n")


CONFIRM_API = {"testnet3": "https://mempool.space/testnet/api",
               "testnet4": "https://mempool.space/testnet4/api",
               "signet": "https://mempool.space/signet/api",
               "inquisition": "https://mempool.space/signet/api",
               "testnet5": "https://api.testnet5.com/explorer/v1"}


def verify():
    """Re-check every recorded txid on a public explorer and store the block height."""
    for n, api in CONFIRM_API.items():
        p = RESULTS / f"{n}.json"
        if not p.exists():
            continue
        d = json.loads(p.read_text())
        for feature, c in d["cells"].items():
            if not c.get("txid"):
                continue
            r = requests.get(f"{api}/tx/{c['txid']}", timeout=15)
            if r.status_code != 200:
                c["confirmed"] = f"not found ({r.status_code})"
                continue
            t = r.json()
            st = t.get("status", t)
            height = st.get("block_height") or st.get("height")
            if height:
                c["confirmed"] = f"block {height}"
            else:
                c["confirmed"] = "confirmed" if st.get("confirmed") else "unconfirmed"
            time.sleep(0.5)
        d["verified_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
        p.write_text(json.dumps(d, indent=2) + "\n")
        print(n, {f: c.get("confirmed") for f, c in d["cells"].items() if c.get("txid")})


def report():
    rows = ["| Feature | " + " | ".join(NETWORKS) + " |",
            "|---|" + "---|" * len(NETWORKS)]
    data = {}
    for n in NETWORKS:
        p = RESULTS / f"{n}.json"
        data[n] = json.loads(p.read_text()) if p.exists() else {"cells": {}}
    explorers = {"testnet3": "https://mempool.space/testnet/tx/",
                 "testnet4": "https://mempool.space/testnet4/tx/",
                 "signet": "https://mempool.space/signet/tx/",
                 "inquisition": "https://mempool.space/signet/tx/",
                 "testnet5": "https://testnet5.com/explorer/tx/"}
    for key, label in FEATURES:
        cells = []
        for n in NETWORKS:
            c = data[n]["cells"].get(key)
            if not c:
                cells.append("not run")
                continue
            s = {"pass": "pass", "fail": "**fail**", "n/a": "n/a"}[c["status"]]
            conf = c.get("confirmed", "")
            if c["status"] == "pass" and conf and not conf.startswith(("block", "confirmed")):
                s += f" ({conf})"
            if c.get("txid") and n in explorers:
                s += f" [`{c['txid'][:8]}`]({explorers[n]}{c['txid']})"
            elif c.get("txid"):
                s += f" `{c['txid'][:8]}`"
            cells.append(s)
        rows.append(f"| {label} | " + " | ".join(cells) + " |")
    notes = []
    for n in NETWORKS:
        d = data[n]
        if d.get("error"):
            notes.append(f"- {n}: stopped with `{d['error']}`")
        elif d.get("run_id"):
            notes.append(f"- {n}: run {d['run_id']}" + ("" if d.get("finished") else " (unfinished)"))
    DOC.write_text("# Network matrix\n\n"
                   "Generated by `python tools/network_matrix.py all` (then `verify`). Each "
                   "cell is one transaction built by btcaaron and accepted by the network; "
                   "\"(unconfirmed)\" means accepted but not yet mined when last verified. "
                   "Raw results, including cross-checks, are in `docs/network_matrix/`. "
                   "regtest txids come from a throwaway node and are not public.\n\n"
                   + "\n".join(rows) + "\n\n" + "\n".join(notes) + "\n")
    print(DOC.read_text())


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if argv[0] == "report":
        report()
        return 0
    if argv[0] == "verify":
        verify()
        report()
        return 0
    if "--resume" in argv:
        # network_matrix.py <net> --resume <run_id> <step> <txid:vout> <sats>
        net_name, _, run_id, step, outpoint, sats = argv
        txid, vout = outpoint.split(":")
        out = run(net_name, dict(run_id=run_id, step=step, utxo=(txid, int(vout)),
                                 value=int(sats)))
        return 0 if out.get("finished") else 1
    names = NETWORKS if argv[0] == "all" else argv
    unknown = set(names) - set(NETWORKS)
    if unknown:
        print(f"unknown network(s): {', '.join(sorted(unknown))}")
        return 2
    if len(names) == 1:
        out = run(names[0])
        return 0 if out.get("finished") else 1
    procs = [subprocess.Popen([sys.executable, __file__, n]) for n in names]
    codes = [p.wait() for p in procs]
    verify()
    report()
    return 0 if not any(codes) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
