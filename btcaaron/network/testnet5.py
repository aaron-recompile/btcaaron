"""
btcaaron.network.testnet5 - testnet5.com explorer provider

The testnet5.com API (https://api.testnet5.com/explorer/v1) is read-only:
it serves UTXOs and transactions but has no broadcast endpoint. Broadcast
testnet5 transactions through a node, e.g. Transaction.broadcast(rpc=...).
"""

from typing import List, Dict, Optional
import requests

from .provider import Provider

TIMEOUT = 10


class Testnet5Provider(Provider):
    """Read-only provider for testnet5 (UTXO lookup via testnet5.com)."""

    network = "testnet5"
    base_url = "https://api.testnet5.com/explorer/v1"

    def broadcast(self, tx_hex: str) -> Optional[str]:
        raise ValueError(
            "testnet5.com API is read-only; broadcast through a testnet5 node "
            "(Transaction.broadcast(rpc=...))"
        )

    def get_utxos(self, address: str) -> List[Dict]:
        try:
            response = requests.get(f"{self.base_url}/address/{address}/utxo",
                                    timeout=TIMEOUT)
            if response.status_code == 200:
                # Same shape as the esplora providers: txid / vout / value.
                return [{"txid": u["txid"], "vout": u["n"], "value": u["value"]}
                        for u in response.json().get("utxos", [])]
        except Exception:
            pass
        return []

    def get_tx(self, txid: str) -> Optional[Dict]:
        try:
            response = requests.get(f"{self.base_url}/tx/{txid}", timeout=TIMEOUT)
            if response.status_code == 200:
                return response.json()
        except Exception:
            pass
        return None

    def get_fee_estimate(self, target_blocks: int = 6) -> float:
        # Blocks are mostly empty; the minimum relay fee is enough.
        return 1.0
