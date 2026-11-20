"""
Throwaway bitcoind -regtest for end-to-end tests.

Each test session starts its own node with a temporary datadir and free
ports, and removes both afterwards. Nothing touches an existing node or the
default regtest ports. Tests are skipped when no bitcoind is found; set
BTCAARON_BITCOIND to point at a specific binary.
"""

import base64
import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

import pytest

# Default regtest ports, plus ports other local projects use.
RESERVED_PORTS = {18443, 18444, 18743, 18744}


def _bitcoind():
    return os.environ.get("BTCAARON_BITCOIND") or shutil.which("bitcoind")


def _free_port():
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in RESERVED_PORTS:
            return port


class RpcError(Exception):
    def __init__(self, error):
        super().__init__(error.get("message"))
        self.code = error.get("code")


class RegtestNode:
    def __init__(self, binary):
        self.datadir = tempfile.mkdtemp(prefix="btcaaron-regtest-")
        self.rpcport = _free_port()
        self.p2pport = _free_port()
        user, password = "btcaaron", secrets.token_hex(16)
        self._auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        self.proc = subprocess.Popen(
            [binary, "-regtest", f"-datadir={self.datadir}",
             f"-port={self.p2pport}", f"-rpcport={self.rpcport}",
             "-rpcbind=127.0.0.1", "-rpcallowip=127.0.0.1",
             f"-rpcuser={user}", f"-rpcpassword={password}",
             "-listen=0", "-dnsseed=0", "-fixedseeds=0",
             "-txindex=1", "-fallbackfee=0.0001", "-printtoconsole=0"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._wait_ready()
        self.rpc("createwallet", "w")
        self.mine(101)

    def _wait_ready(self, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("bitcoind exited during startup")
            try:
                self.rpc("getblockchaininfo")
                return
            except (OSError, RpcError):
                time.sleep(0.25)
        raise RuntimeError("bitcoind did not become ready")

    def rpc(self, method, *params, wallet=None):
        url = f"http://127.0.0.1:{self.rpcport}/"
        if wallet:
            url += f"wallet/{wallet}"
        body = json.dumps({"jsonrpc": "1.0", "id": "t",
                           "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(url, body, {"Authorization": self._auth,
                                                 "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                reply = json.load(r)
        except urllib.error.HTTPError as e:
            reply = json.load(e)
        if reply.get("error"):
            raise RpcError(reply["error"])
        return reply["result"]

    def wallet(self, method, *params):
        return self.rpc(method, *params, wallet="w")

    def mine(self, n=1):
        addr = self.wallet("getnewaddress")
        return self.rpc("generatetoaddress", n, addr)

    def fund(self, address, sats):
        """Pay `sats` to `address`, confirm it, return (txid, vout, sats)."""
        txid = self.wallet("sendtoaddress", address, sats / 1e8)
        self.mine(1)
        tx = self.rpc("getrawtransaction", txid, 1)
        for out in tx["vout"]:
            if out["scriptPubKey"].get("address") == address:
                return txid, out["n"], sats
        raise AssertionError("funding output not found")

    def broadcast_and_confirm(self, tx_hex):
        txid = self.rpc("sendrawtransaction", tx_hex)
        self.mine(1)
        assert self.rpc("getrawtransaction", txid, 1)["confirmations"] == 1
        return txid

    def stop(self):
        try:
            self.rpc("stop")
            self.proc.wait(timeout=30)
        except Exception:
            self.proc.kill()
            self.proc.wait()
        shutil.rmtree(self.datadir, ignore_errors=True)


@pytest.fixture(scope="session")
def node():
    binary = _bitcoind()
    if not binary:
        pytest.skip("bitcoind not found (set BTCAARON_BITCOIND)")
    n = RegtestNode(binary)
    yield n
    n.stop()
