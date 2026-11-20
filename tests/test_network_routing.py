"""
Each chain is routed to its own endpoints; nothing here touches the network.

Before this, signet, testnet4 and testnet5 programs were all labelled
"testnet" and broadcast to the testnet3 APIs.
"""

import pytest

from btcaaron import Key, TapTree
from btcaaron.errors import BroadcastError
from btcaaron.key import set_network
from btcaaron.network import (BlockstreamProvider, MempoolProvider,
                              Testnet5Provider, providers_for)

WIF = "cRxebG1hY6vVgS9CSLNaEbEJaXkpZvc6nFeqqGT7v6gcW7MbzKNT"


def _tx(network):
    key = Key.from_wif(WIF)
    program = TapTree(internal_key=key, network=network).hashlock("x", label="h").build()
    return program, (program.spend("h")
                     .from_utxo("ab" * 32, 0, sats=10_000)
                     .to(program.address, 9_000)
                     .unlock(preimage="x")
                     .build())


@pytest.mark.parametrize("network,chain,order", [
    ("testnet", "testnet3", ["mempool", "blockstream"]),
    ("testnet3", "testnet3", ["mempool", "blockstream"]),
    ("testnet4", "testnet4", ["mempool"]),
    ("signet", "signet", ["mempool", "blockstream"]),
    ("testnet5", "testnet5", []),
    ("regtest", "regtest", []),
])
def test_chain_and_plan(network, chain, order):
    program, tx = _tx(network)
    assert program.chain == chain
    assert tx.broadcast_plan()["provider_order"] == order


def test_testnet_family_shares_address_rules():
    addrs = {_tx(n)[0].address for n in ("testnet", "testnet4", "testnet5", "signet")}
    assert len(addrs) == 1 and addrs.pop().startswith("tb1p")


@pytest.mark.parametrize("network,url", [
    ("testnet", "https://mempool.space/testnet/api"),
    ("testnet4", "https://mempool.space/testnet4/api"),
    ("signet", "https://mempool.space/signet/api"),
])
def test_mempool_urls(network, url):
    assert MempoolProvider(network=network).base_url == url


def test_blockstream_has_no_testnet4():
    with pytest.raises(ValueError):
        BlockstreamProvider(network="testnet4")
    assert BlockstreamProvider(network="signet").base_url == "https://blockstream.info/signet/api"


def test_testnet5_uses_read_only_provider():
    (p,) = providers_for("testnet5")
    assert isinstance(p, Testnet5Provider)
    with pytest.raises(ValueError):
        p.broadcast("00")


@pytest.mark.parametrize("network", ["testnet5", "regtest"])
def test_no_public_broadcast(network):
    _, tx = _tx(network)
    with pytest.raises(BroadcastError):
        tx.broadcast()


def test_rpc_broadcast():
    _, tx = _tx("testnet5")
    calls = []

    def rpc(method, *params):
        calls.append((method, params))
        return tx.txid

    assert tx.broadcast(rpc=rpc) == tx.txid
    assert calls == [("sendrawtransaction", (tx.hex,))]
    assert "order=rpc" in tx.broadcast(rpc=rpc, dry_run=True)


def test_rpc_broadcast_still_guards_mainnet():
    try:
        key = Key.generate("mainnet")
        program = TapTree(internal_key=key, network="mainnet").build()
        tx = (program.keypath().from_utxo("ab" * 32, 0, sats=10_000)
              .to(program.address, 9_000).sign(key).build())
        with pytest.raises(BroadcastError):
            tx.broadcast(rpc=lambda *a: "never")
    finally:
        set_network("testnet")
