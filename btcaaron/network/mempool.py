"""
btcaaron.network.mempool - Mempool.space provider
"""

from typing import List, Dict, Optional
import requests

from .provider import Provider
from ..key import normalize_chain

TIMEOUT = 5


class MempoolProvider(Provider):
    """Mempool.space API provider."""
    
    BASE_URLS = {
        "mainnet": "https://mempool.space/api",
        "testnet3": "https://mempool.space/testnet/api",
        "testnet4": "https://mempool.space/testnet4/api",
        "signet": "https://mempool.space/signet/api",
    }

    def __init__(self, network: str = "testnet"):
        self.network = normalize_chain(network)
        if self.network not in self.BASE_URLS:
            raise ValueError(
                f"Unsupported network for MempoolProvider: {network}. "
                f"Use one of: {', '.join(self.BASE_URLS)}."
            )
        self.base_url = self.BASE_URLS[self.network]
    
    def broadcast(self, tx_hex: str) -> Optional[str]:
        try:
            response = requests.post(
                f"{self.base_url}/tx",
                data=tx_hex,
                timeout=TIMEOUT,
                headers={'Content-Type': 'text/plain'}
            )
            if response.status_code == 200:
                txid = response.text.strip()
                if len(txid) == 64:
                    return txid
            # Surface API error for debugging
            raise ValueError(f"HTTP {response.status_code}: {response.text[:200]}")
        except requests.RequestException as e:
            raise ValueError(str(e))
    
    def get_utxos(self, address: str) -> List[Dict]:
        try:
            response = requests.get(
                f"{self.base_url}/address/{address}/utxo",
                timeout=TIMEOUT
            )
            if response.status_code == 200:
                return response.json()
        except Exception:
            pass
        return []
    
    def get_fee_estimate(self, target_blocks: int = 6) -> float:
        try:
            response = requests.get(
                f"{self.base_url}/v1/fees/recommended",
                timeout=TIMEOUT
            )
            if response.status_code == 200:
                data = response.json()
                if target_blocks <= 1:
                    return data.get("fastestFee", 10)
                elif target_blocks <= 3:
                    return data.get("halfHourFee", 5)
                else:
                    return data.get("hourFee", 2)
        except Exception:
            pass
        return 5.0
