"""
btcaaron.spend.builder - SpendBuilder

SpendBuilder provides a fluent interface for constructing spending transactions.
"""

from typing import List, Optional, Tuple, Union, TYPE_CHECKING, Sequence

from ..key import Key
from .transaction import Transaction

if TYPE_CHECKING:
    from ..tree.program import TaprootProgram
    from ..tree.leaf import LeafDescriptor

# UTXO as (txid, vout, sats)
UTXO = Tuple[str, int, int]

# External input descriptor
ExternalInput = Tuple[str, int, int, str, Optional[Key], object]


class SpendBuilder:
    """
    Transaction Spend Builder (Mutable)
    
    Fluent interface for building spending transactions.
    
    Example (single UTXO):
        tx = (program.spend("hash")
            .from_utxo("abc123...", 0, sats=1200)
            .to("tb1p...", 666)
            .unlock(preimage="secret")
            .build())
    
    Example (multiple UTXOs):
        tx = (program.spend("hash")
            .from_utxos([("abc123...", 0, 800), ("def456...", 1, 400)])
            .to("tb1p...", 1000)
            .unlock(preimage="secret")
            .build())
    """
    
    def __init__(
        self,
        program: "TaprootProgram",
        leaf: Optional["LeafDescriptor"],
        is_keypath: bool,
        leaves: Optional[Sequence["LeafDescriptor"]] = None,
    ):
        """
        Internal constructor. Use program.spend() or program.keypath().
        ``leaves`` (multi script-path): one leaf per input, e.g. OP_CTV with per-input n_in.
        """
        self._program = program
        self._leaf = leaf
        self._leaves: Optional[List["LeafDescriptor"]] = (
            list(leaves) if leaves is not None else None
        )
        self._is_keypath = is_keypath
        if not is_keypath and leaf is not None and self._leaves is not None:
            raise ValueError("Specify either leaf or leaves, not both")
        if not is_keypath and leaf is None and self._leaves is None:
            raise ValueError("Script path requires leaf or leaves")
        
        # Transaction data: list of (txid, vout, sats)
        self._utxos: List[UTXO] = []

        # External inputs from other addresses (appended after program UTXOs)
        self._external_inputs: List[ExternalInput] = []
        
        self._outputs: List[tuple] = []  # [(address, sats), ...]
        
        # Unlock data
        self._preimage: Optional[str] = None
        self._signatures: List[Key] = []
        self._custom_witness: Optional[List[str]] = None
        
        # Transaction options
        self._sequence: Optional[int] = None  # Custom nSequence value
    
    # ══════════════════════════════════════════════════════════════
    # Input
    # ══════════════════════════════════════════════════════════════
    
    def from_utxo(self, txid: str, vout: int = None, *, sats: int) -> "SpendBuilder":
        """
        Specify a single input UTXO.
        
        Args:
            txid: Transaction ID (can be "txid:vout" format)
            vout: Output index (if not in txid string)
            sats: Amount in satoshis
        """
        if ":" in txid and vout is None:
            txid, vout_str = txid.split(":")
            vout = int(vout_str)
        
        self._utxos = [(txid, vout, sats)]
        return self
    
    def from_utxos(self, utxos: Union[List[UTXO], List[Tuple[str, int, int]]]) -> "SpendBuilder":
        """
        Specify multiple input UTXOs.
        
        Args:
            utxos: List of (txid, vout, sats). Example:
                [("abc123...", 0, 1200), ("def456...", 1, 800)]
        """
        self._utxos = [(str(txid), int(vout), int(sats)) for txid, vout, sats in utxos]
        return self
    
    def add_external_input(
        self,
        txid: str,
        vout: int,
        sats: int,
        *,
        script_pubkey_hex: str,
        sign_keypath: Optional[Key] = None,
        keypath_tweak=None,
    ) -> "SpendBuilder":
        """
        Append an input from a different address (not this program's P2TR).

        The input appears **after** all program UTXOs in the transaction.
        Its scriptPubKey and amount are included in the sighash preimage
        arrays so that APO / BIP341 digests for the program inputs remain
        correct.

        Args:
            txid: Funding transaction ID
            vout: Output index
            sats: Amount in satoshis
            script_pubkey_hex: The full scriptPubKey of this UTXO (hex)
            sign_keypath: If provided, sign this input via Taproot key-path.
                          If None the witness slot is left empty -- caller
                          must fill it manually on the raw tx after build().
            keypath_tweak: Script tree or merkle root for key-path tweak.
                           Pass ``program._tree`` or ``program._merkle_root``
                           when the external UTXO has a TapTree (not bare P2TR).
                           None means bare P2TR (no tweak).
        """
        self._external_inputs.append(
            (txid, vout, sats, script_pubkey_hex, sign_keypath, keypath_tweak)
        )
        return self

    # ══════════════════════════════════════════════════════════════
    # Output
    # ══════════════════════════════════════════════════════════════
    
    def to(self, address: str, sats: int) -> "SpendBuilder":
        """
        Add an output.
        
        Args:
            address: Destination address
            sats: Amount in satoshis
        """
        self._outputs.append((address, sats))
        return self
    
    # ══════════════════════════════════════════════════════════════
    # Transaction Options
    # ══════════════════════════════════════════════════════════════
    
    def sequence(self, value: int) -> "SpendBuilder":
        """
        Set custom nSequence value for the input.
        
        Common values:
            0xffffffff  — Final, RBF disabled
            0xfffffffd  — RBF enabled (default for non-timelock)
            
        For CSV_TIMELOCK scripts, nSequence is set automatically
        from the timelock parameters. This method overrides that.
        
        Args:
            value: nSequence as integer (e.g. 0xffffffff)
        """
        self._sequence = value
        return self
    
    # ══════════════════════════════════════════════════════════════
    # Unlock / Sign
    # ══════════════════════════════════════════════════════════════
    
    def unlock(self, *, preimage: str = None, **kwargs) -> "SpendBuilder":
        """
        Provide unlock data (for non-signature scripts like HASHLOCK).
        
        Args:
            preimage: For HASHLOCK scripts
        """
        if preimage is not None:
            self._preimage = preimage
        return self
    
    def sign(self, *keys: Key) -> "SpendBuilder":
        """
        Provide signing keys.
        
        For MULTISIG: order doesn't matter, will be sorted internally.
        For CSV_TIMELOCK: nSequence is set automatically.
        For KEYPATH: key should be the internal key.
        """
        self._signatures.extend(keys)
        return self
    
    def unlock_with(self, witness_elements: List[str]) -> "SpendBuilder":
        """
        Manually provide witness stack (for CUSTOM scripts).
        
        Args:
            witness_elements: List of hex strings for witness stack
        """
        self._custom_witness = witness_elements
        return self
    
    # ══════════════════════════════════════════════════════════════
    # Build
    # ══════════════════════════════════════════════════════════════
    
    def build(self) -> Transaction:
        """
        Build the final transaction.
        
        Returns:
            Transaction object ready for broadcast
        """
        from ..errors import BuildError
        
        # Validate inputs
        if not self._utxos:
            raise BuildError("No UTXO specified. Call .from_utxo() or .from_utxos() first.")
        if not self._outputs:
            raise BuildError("No outputs specified. Call .to() first.")
        
        # Build transaction based on spend type
        if self._is_keypath:
            return self._build_keypath()
        else:
            return self._build_script_path()

    def to_psbt(self):
        """
        Build unsigned transaction as PSBT for multi-party signing.
        
        Returns:
            Psbt object (call .sign_with(), .finalize(), .extract_transaction())
        """
        from ..errors import BuildError
        from ..psbt import Psbt, PsbtInput

        if not self._utxos:
            raise BuildError("No UTXO specified. Call .from_utxo() or .from_utxos() first.")
        if not self._outputs:
            raise BuildError("No outputs specified. Call .to() first.")

        tx = self._build_unsigned_tx()
        psbt = Psbt(tx)

        script_pub_key = self._program._addr_obj.to_script_pub_key()
        spk_bytes = script_pub_key.to_bytes()

        for i, (txid, vout, sats) in enumerate(self._utxos):
            inp = psbt.inputs[i]
            inp.witness_utxo = (sats, spk_bytes)
            inp.tap_internal_key = bytes.fromhex(self._program._internal_key.xonly)
            # BIP 371: no PSBT_IN_TAP_MERKLE_ROOT for an output without a script tree.
            if self._program.num_leaves:
                inp.tap_merkle_root = self._program.merkle_root_bytes()

            if self._is_keypath:
                scripts_for_tweak = (
                    self._program._merkle_root
                    if getattr(self._program, '_use_tapmath', False)
                    else self._program._tree
                )
                if scripts_for_tweak is not None:
                    inp._tapleaf_scripts_for_tweak = scripts_for_tweak
                else:
                    inp._tapleaf_scripts_for_tweak = []
            else:
                leaf_list = (
                    self._leaves
                    if self._leaves is not None
                    else [self._leaf] * len(self._utxos)
                )
                lf = leaf_list[i]
                script = self._program._scripts[lf.index]
                script_bytes = (
                    script.to_bytes() if hasattr(script, 'to_bytes')
                    else bytes.fromhex(script.to_hex())
                )
                cb_hex = self._program.control_block(lf.index)
                inp.tap_leaf_script = (script_bytes, bytes.fromhex(cb_hex))
                inp._tapleaf_script_obj = script

        return psbt

    def to_psbt_v2(self):
        """
        Build unsigned transaction as PSBT v2 (BIP 370) for multi-party signing.

        Returns:
            PsbtV2 object (call .sign_with(), .finalize(), .extract_transaction())
        """
        from ..errors import BuildError
        from ..psbt import Psbt, PsbtV2

        if not self._utxos:
            raise BuildError("No UTXO specified. Call .from_utxo() or .from_utxos() first.")
        if not self._outputs:
            raise BuildError("No outputs specified. Call .to() first.")

        psbt_v0 = self.to_psbt()
        return PsbtV2.from_psbt_v0(psbt_v0)

    def _build_unsigned_tx(self):
        """Build transaction structure without signing (for PSBT)."""
        from bitcoinutils.transactions import Transaction as BUTransaction
        from bitcoinutils.transactions import TxInput, TxOutput, Sequence
        from bitcoinutils.constants import TYPE_RELATIVE_TIMELOCK
        import struct

        txins = []
        for txid, vout, sats in self._utxos:
            if self._is_keypath:
                txin = TxInput(txid, vout)
                if self._sequence is not None:
                    txin.sequence = struct.pack('<I', self._sequence)
            else:
                leaf_head = self._leaves[0] if self._leaves else self._leaf
                if self._sequence is not None:
                    txin = TxInput(txid, vout)
                    txin.sequence = struct.pack('<I', self._sequence)
                elif leaf_head.script_type == "CSV_TIMELOCK":
                    seq = Sequence(TYPE_RELATIVE_TIMELOCK, leaf_head.params["sequence_value"])
                    txin = TxInput(txid, vout, sequence=seq.for_input_sequence())
                else:
                    txin = TxInput(txid, vout)
                    txin.sequence = struct.pack('<I', 0xfffffffd)
            txins.append(txin)

        for ext_txid, ext_vout, _ext_sats, _spk_hex, _sign_key, _tweak in self._external_inputs:
            txin = TxInput(ext_txid, ext_vout)
            txin.sequence = struct.pack('<I', 0xfffffffd)
            txins.append(txin)

        txouts = []
        for addr_str, sats in self._outputs:
            addr_obj = self._address_from_string(addr_str)
            txouts.append(TxOutput(sats, addr_obj.to_script_pub_key()))

        return BUTransaction(txins, txouts, has_segwit=True)
    
    def _build_keypath(self) -> Transaction:
        """Build key-path spending transaction."""
        from bitcoinutils.transactions import Transaction as BUTransaction
        from bitcoinutils.transactions import TxInput, TxOutput, TxWitnessInput
        from bitcoinutils.script import Script as BUScript
        import struct
        
        # Create inputs
        txins = []
        script_pub_keys = []
        amounts = []
        for txid, vout, sats in self._utxos:
            txin = TxInput(txid, vout)
            if self._sequence is not None:
                txin.sequence = struct.pack('<I', self._sequence)
            txins.append(txin)
            script_pub_keys.append(self._program._addr_obj.to_script_pub_key())
            amounts.append(sats)

        for ext_txid, ext_vout, ext_sats, spk_hex, _sign_key, _tweak in self._external_inputs:
            txin = TxInput(ext_txid, ext_vout)
            txin.sequence = struct.pack('<I', 0xfffffffd)
            txins.append(txin)
            script_pub_keys.append(BUScript.from_raw(spk_hex))
            amounts.append(ext_sats)
        
        # Create outputs
        txouts = []
        for addr_str, sats in self._outputs:
            addr_obj = self._address_from_string(addr_str)
            txouts.append(TxOutput(sats, addr_obj.to_script_pub_key()))
        
        tx = BUTransaction(txins, txouts, has_segwit=True)
        
        if not self._signatures:
            from ..errors import BuildError
            raise BuildError("Key-path spending requires .sign(internal_key)")
        
        key = self._signatures[0]
        scripts_for_tweak = (
            self._program._merkle_root
            if getattr(self._program, '_use_tapmath', False)
            else self._program._tree
        )
        
        # Sign each program input
        for i in range(len(self._utxos)):
            sig = key._internal.sign_taproot_input(
                tx, i,
                script_pub_keys,
                amounts,
                script_path=False,
                tapleaf_scripts=scripts_for_tweak
            )
            tx.witnesses.append(TxWitnessInput([sig]))

        # Sign or leave empty witness for external inputs
        ext_offset = len(self._utxos)
        for j, (_txid, _vout, _sats, _spk, sign_key, tweak) in enumerate(self._external_inputs):
            idx = ext_offset + j
            if sign_key is not None:
                sig = sign_key._internal.sign_taproot_input(
                    tx, idx,
                    script_pub_keys,
                    amounts,
                    script_path=False,
                    tapleaf_scripts=tweak,
                )
                tx.witnesses.append(TxWitnessInput([sig]))
            else:
                tx.witnesses.append(TxWitnessInput([]))
        
        total_sats = sum(sats for _, _, sats in self._utxos)
        total_sats += sum(s for _, _, s, _, _, _ in self._external_inputs)
        return Transaction(tx, self._program, None, total_sats)
    
    def _build_script_path(self) -> Transaction:
        """Build script-path spending transaction."""
        from ..errors import BuildError
        from ..script.script import RawScript
        from bitcoinutils.script import Script as BUScript
        from bitcoinutils.transactions import Transaction as BUTransaction
        from bitcoinutils.transactions import TxInput, TxOutput, TxWitnessInput, Sequence
        from bitcoinutils.constants import TYPE_RELATIVE_TIMELOCK
        import struct

        leaf_list = (
            self._leaves if self._leaves else [self._leaf] * len(self._utxos)
        )
        if len(leaf_list) != len(self._utxos):
            raise BuildError(
                "spend_per_input: number of leaves must match number of UTXOs"
            )
        leaf = leaf_list[0]
        script_type = leaf.script_type

        # Sighash arrays must cover ALL inputs (program + external).
        script_pub_keys = [self._program._addr_obj.to_script_pub_key()] * len(self._utxos)
        amounts = [sats for _, _, sats in self._utxos]
        for _ext_txid, _ext_vout, ext_sats, spk_hex, _sign_key, _tweak in self._external_inputs:
            script_pub_keys.append(BUScript.from_raw(spk_hex))
            amounts.append(ext_sats)
        
        # Create program inputs
        txins = []
        for txid, vout, sats in self._utxos:
            if self._sequence is not None:
                txin = TxInput(txid, vout)
                txin.sequence = struct.pack('<I', self._sequence)
            elif script_type == "CSV_TIMELOCK":
                seq = Sequence(TYPE_RELATIVE_TIMELOCK, leaf.params["sequence_value"])
                txin = TxInput(txid, vout, sequence=seq.for_input_sequence())
            else:
                txin = TxInput(txid, vout)
                txin.sequence = struct.pack('<I', 0xfffffffd)
            txins.append(txin)

        # Append external inputs
        for ext_txid, ext_vout, _ext_sats, _spk_hex, _sign_key, _tweak in self._external_inputs:
            txin = TxInput(ext_txid, ext_vout)
            txin.sequence = struct.pack('<I', 0xfffffffd)
            txins.append(txin)
        
        # Create outputs
        txouts = []
        for addr_str, sats in self._outputs:
            addr_obj = self._address_from_string(addr_str)
            txouts.append(TxOutput(sats, addr_obj.to_script_pub_key()))
        
        tx = BUTransaction(txins, txouts, has_segwit=True)
        
        # Build witness for each program input
        for input_idx in range(len(self._utxos)):
            leaf = leaf_list[input_idx]
            script = self._program._scripts[leaf.index]
            cb_hex = self._program.control_block(leaf.index)
            witness_elements = []
            
            if script_type == "HASHLOCK":
                if self._preimage is None:
                    from ..errors import BuildError
                    raise BuildError("HASHLOCK requires .unlock(preimage='...')")
                witness_elements.append(self._preimage.encode('utf-8').hex())
                
            elif script_type == "CHECKSIG":
                if not self._signatures:
                    raise BuildError("CHECKSIG requires .sign(key)")
                key = self._signatures[0]
                sig = key._internal.sign_taproot_input(
                    tx, input_idx,
                    script_pub_keys,
                    amounts,
                    script_path=True,
                    tapleaf_script=script,
                    tweak=False
                )
                witness_elements.append(sig)

            elif script_type == "BIP118_CHECKSIG":
                if self._custom_witness is not None:
                    if len(self._custom_witness) != 3:
                        raise BuildError(
                            "BIP118_CHECKSIG: reuse signature with "
                            ".unlock_with([sig_hex, script_hex, control_block_hex]) (3 items)"
                        )
                    witness_elements.extend(self._custom_witness)
                elif not self._signatures:
                    raise BuildError("BIP118_CHECKSIG requires .sign(key) with the APO leaf key")
                else:
                    key = self._signatures[0]
                    if key.xonly != leaf.params["pubkey"]:
                        raise BuildError(
                            "BIP118_CHECKSIG: .sign(key) x-only must match the leaf pubkey"
                        )
                    bu_leaf = (
                        BUScript.from_raw(script.to_hex())
                        if isinstance(script, RawScript)
                        else script
                    )
                    sig_hex = key.sign_taproot_script_bip118(
                        tx,
                        input_idx,
                        script_pub_keys,
                        amounts,
                        bu_leaf,
                    )
                    witness_elements.append(sig_hex)

            elif script_type == "INSCRIPTION":
                if not self._signatures:
                    raise BuildError("INSCRIPTION requires .sign(key)")
                key = self._signatures[0]
                sig = key._internal.sign_taproot_input(
                    tx, input_idx,
                    script_pub_keys,
                    amounts,
                    script_path=True,
                    tapleaf_script=script,
                    tweak=False
                )
                witness_elements.append(sig)
                
            elif script_type == "MULTISIG":
                if len(self._signatures) < leaf.params["threshold"]:
                    raise BuildError(f"MULTISIG requires at least {leaf.params['threshold']} signatures")
                pubkeys = leaf.params["pubkeys"]
                sigs_by_pubkey = {}
                for key in self._signatures:
                    sig = key._internal.sign_taproot_input(
                        tx, input_idx,
                        script_pub_keys,
                        amounts,
                        script_path=True,
                        tapleaf_script=script,
                        tweak=False
                    )
                    sigs_by_pubkey[key.xonly] = sig
                for pk in reversed(pubkeys):
                    if pk in sigs_by_pubkey:
                        witness_elements.append(sigs_by_pubkey[pk])
                        
            elif script_type == "CSV_TIMELOCK":
                if not self._signatures:
                    raise BuildError("CSV_TIMELOCK requires .sign(key)")
                key = self._signatures[0]
                sig = key._internal.sign_taproot_input(
                    tx, input_idx,
                    script_pub_keys,
                    amounts,
                    script_path=True,
                    tapleaf_script=script,
                    tweak=False
                )
                witness_elements.append(sig)
                
            elif script_type == "CUSTOM":
                if self._custom_witness is None:
                    raise BuildError("CUSTOM script requires .unlock_with([...])")
                witness_elements.extend(self._custom_witness)

            # BIP118 reuse: .unlock_with([sig, script, ctrl]) already supplies full stack.
            if not (script_type == "BIP118_CHECKSIG" and self._custom_witness is not None):
                witness_elements.append(script.to_hex())
                witness_elements.append(cb_hex)
            tx.witnesses.append(TxWitnessInput(witness_elements))

        # Sign or leave empty witness for external inputs
        ext_offset = len(self._utxos)
        for j, (_txid, _vout, _sats, _spk, sign_key, tweak) in enumerate(self._external_inputs):
            idx = ext_offset + j
            if sign_key is not None:
                sig = sign_key._internal.sign_taproot_input(
                    tx, idx,
                    script_pub_keys,
                    amounts,
                    script_path=False,
                    tapleaf_scripts=tweak,
                )
                tx.witnesses.append(TxWitnessInput([sig]))
            else:
                tx.witnesses.append(TxWitnessInput([]))
        
        total_sats = sum(sats for _, _, sats in self._utxos)
        total_sats += sum(s for _, _, s, _, _, _ in self._external_inputs)
        return Transaction(tx, self._program, leaf_list[0], total_sats)
    
    def _address_from_string(self, address: str):
        """Create address object from string."""
        from bitcoinutils.keys import P2pkhAddress, P2wpkhAddress, P2trAddress
        
        if address.startswith(('1', 'm', 'n')):
            return P2pkhAddress(address)
        elif address.startswith(('bc1q', 'tb1q', 'bcrt1q')):
            return P2wpkhAddress(address)
        elif address.startswith(('bc1p', 'tb1p', 'bcrt1p')):
            return P2trAddress(address)
        else:
            raise ValueError(f"Unsupported address format: {address}")
