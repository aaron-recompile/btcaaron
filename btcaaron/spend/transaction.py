"""
btcaaron.spend.transaction - Transaction

Represents a built transaction ready for broadcast.
"""

from typing import Optional, TYPE_CHECKING, Dict, List

if TYPE_CHECKING:
    from bitcoinutils.transactions import Transaction as BUTransaction
    from ..tree.program import TaprootProgram
    from ..tree.leaf import LeafDescriptor
    from ..explain.transaction import TransactionExplanation


class Transaction:
    """
    Built Transaction (Immutable)
    
    Represents a signed transaction ready for broadcast.
    """
    
    def __init__(self, bu_tx: "BUTransaction", program: "TaprootProgram",
                 leaf: Optional["LeafDescriptor"], input_sats: int):
        """Internal constructor. Use SpendBuilder.build()."""
        self._tx = bu_tx
        self._program = program
        self._leaf = leaf
        self._input_sats = input_sats
    
    @property
    def txid(self) -> str:
        """Transaction ID (little-endian hex)"""
        return self._tx.get_txid()
    
    @property
    def hex(self) -> str:
        """Raw transaction hex"""
        return self._tx.serialize()
    
    @property
    def size(self) -> int:
        """Transaction size in bytes"""
        return len(self.hex) // 2
    
    @property
    def vsize(self) -> int:
        """Virtual size in vbytes"""
        # Simplified: actual vsize calculation is more complex
        return self._tx.get_vsize() if hasattr(self._tx, 'get_vsize') else self.size
    
    @property
    def fee(self) -> int:
        """Transaction fee in satoshis"""
        output_total = sum(out.amount for out in self._tx.outputs)
        return self._input_sats - output_total
    
    @property
    def fee_rate(self) -> float:
        """Fee rate in sat/vB"""
        return self.fee / self.vsize if self.vsize > 0 else 0

    def _broadcast_network(self) -> str:
        """Chain this transaction belongs to (selects public API endpoints)."""
        program = self._program
        return getattr(program, "chain", None) or getattr(program, "_network", "testnet")

    def broadcast_plan(self, provider: str = "auto") -> Dict[str, object]:
        """
        Return a side-effect-free plan for broadcast routing.
        """
        from ..network.utxo import providers_for

        if provider not in {"auto", "mempool", "blockstream"}:
            raise ValueError(f"Unsupported provider: {provider}")
        network = self._broadcast_network()
        names = {"MempoolProvider": "mempool", "BlockstreamProvider": "blockstream"}
        available = [names[p.__class__.__name__] for p in providers_for(network)
                     if p.__class__.__name__ in names]
        if provider == "auto":
            provider_order = available
        else:
            provider_order = [provider] if provider in available else []
        return {
            "network": network,
            "provider": provider,
            "provider_order": provider_order,
            "txid": self.txid,
            "vsize": self.vsize,
            "fee": self.fee,
        }

    def broadcast(
        self,
        *,
        provider: str = "auto",
        explain: bool = False,
        allow_mainnet: bool = False,
        dry_run: bool = False,
        rpc=None,
    ) -> str:
        """
        Broadcast transaction to the network.

        Public APIs by chain: mempool.space for mainnet, testnet3, testnet4
        and signet; blockstream.info for mainnet, testnet3 and signet.
        regtest and testnet5 (whose public API is read-only) need a node.

        Args:
            provider: "mempool" | "blockstream" | "auto"
            explain: Print explanation before broadcasting
            allow_mainnet: Must be True to broadcast on mainnet
            dry_run: If True, do not broadcast; return planning string
            rpc: Optional node RPC callable, rpc(method, *params). When given,
                 the transaction is sent with sendrawtransaction instead of a
                 public API (any chain, including regtest and testnet5).

        Returns:
            Transaction ID if successful, or dry-run plan string
        """
        if explain:
            print(self.explain().to_text())

        from ..network.mempool import MempoolProvider
        from ..network.blockstream import BlockstreamProvider
        from ..errors import BroadcastError

        if provider not in {"auto", "mempool", "blockstream"}:
            raise BroadcastError(f"Unsupported provider: {provider}")

        plan = self.broadcast_plan(provider=provider)
        network = plan["network"]

        if dry_run:
            route = "rpc" if rpc is not None else ",".join(plan["provider_order"])
            return (
                f"DRY_RUN network={network} provider={provider} "
                f"order={route} txid={self.txid}"
            )

        if network == "mainnet" and not allow_mainnet:
            raise BroadcastError(
                "Mainnet broadcast is disabled by default. "
                "Re-run with allow_mainnet=True after manual review."
            )

        if rpc is not None:
            try:
                return rpc("sendrawtransaction", self.hex)
            except Exception as e:
                raise BroadcastError(f"Node broadcast failed: {e}")

        if network == "regtest":
            raise BroadcastError(
                "Regtest transactions should be broadcast via local node RPC "
                "(broadcast(rpc=...)), not public explorer APIs."
            )
        if not plan["provider_order"]:
            raise BroadcastError(
                f"No public broadcast API for {network}; pass rpc=... to use a node."
            )

        classes = {"mempool": MempoolProvider, "blockstream": BlockstreamProvider}
        providers = [classes[name](network=network) for name in plan["provider_order"]]

        errors = []
        for p in providers:
            try:
                result = p.broadcast(self.hex)
                if result:
                    return result
            except Exception as e:
                errors.append(f"{p.__class__.__name__}: {e}")
        err_msg = "All broadcast attempts failed"
        if errors:
            err_msg += f" ({'; '.join(errors)})"
        raise BroadcastError(err_msg)
    
    def explain(self) -> "TransactionExplanation":
        """
        Get structured explanation of this transaction.
        """
        from ..explain.transaction import TransactionExplanation
        return TransactionExplanation(self)
    
    def __repr__(self) -> str:
        return f"Transaction(txid={self.txid[:16]}..., fee={self.fee} sats)"
