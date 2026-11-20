"""
btcaaron.network.utxo - UTXO fetch and selection utilities

Reusable for legacy quick_transfer and v0.2 SpendBuilder flows.
"""

from typing import List, Dict, Optional

from .mempool import MempoolProvider
from .blockstream import BlockstreamProvider
from .testnet5 import Testnet5Provider
from ..key import normalize_chain


def providers_for(network: str) -> list:
    """Public API providers for a chain, in the order they are tried."""
    chain = normalize_chain(network)
    if chain == "testnet5":
        return [Testnet5Provider()]
    out = []
    for cls in (MempoolProvider, BlockstreamProvider):
        if chain in cls.BASE_URLS:
            out.append(cls(network=chain))
    return out


def fetch_utxos(
    address: str,
    network: str = "testnet",
    debug: bool = False
) -> List[Dict]:
    """
    Fetch UTXOs for an address from available APIs.

    Tries Mempool first, then Blockstream (testnet5: testnet5.com).

    Args:
        address: Bitcoin address to query
        network: "testnet" (testnet3), "testnet4", "testnet5", "signet" or "mainnet"
        debug: Print progress to stdout

    Returns:
        List of dicts: [{"txid", "vout", "amount"}, ...]
    """
    for provider in providers_for(network):
        try:
            raw = provider.get_utxos(address)
            if raw:
                utxos = [
                    {
                        "txid": u["txid"],
                        "vout": u["vout"],
                        "amount": u.get("value", u.get("amount", 0)),
                    }
                    for u in raw
                ]
                if debug:
                    total = sum(u["amount"] for u in utxos)
                    print(f"  Fetched {len(utxos)} UTXOs, total: {total:,} sats")
                return utxos
        except Exception:
            continue
    if debug:
        print("  All UTXO providers failed")
    return []


def select_utxos(
    utxos: List[Dict],
    target_sats: int,
    strategy: str = "largest_first"
) -> List[Dict]:
    """
    Select UTXOs to cover target amount.

    Args:
        utxos: List of {"txid", "vout", "amount"}
        target_sats: Minimum total needed (e.g. amount + fee)
        strategy: "largest_first" (greedy by amount) or "smallest_first"

    Returns:
        Selected UTXOs sufficient for target, or empty if insufficient.
    """
    if not utxos:
        return []
    total = sum(u["amount"] for u in utxos)
    if total < target_sats:
        return []

    reverse = strategy == "largest_first"
    sorted_utxos = sorted(utxos, key=lambda x: x["amount"], reverse=reverse)

    selected = []
    acc = 0
    for u in sorted_utxos:
        selected.append(u)
        acc += u["amount"]
        if acc >= target_sats:
            return selected
    return []
