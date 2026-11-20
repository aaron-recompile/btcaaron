"""
btcaaron.tree.program - TaprootProgram

TaprootProgram represents a frozen Taproot script tree.
"""

from typing import List, Dict, Any, Union, Optional, TYPE_CHECKING, Sequence

from ..key import Key
from .leaf import LeafDescriptor

if TYPE_CHECKING:
    from ..spend.builder import SpendBuilder


class TaprootProgram:
    """
    Frozen Taproot Script Tree (Immutable)
    
    Created by TapTree.build(). Provides address, Merkle info,
    and spending entry points.
    """
    
    def __init__(self, internal_key: Key, leaves: List[dict], network: str,
                 chain: Optional[str] = None):
        self._internal_key = internal_key
        self._network = network
        self._chain = chain or network
        self._raw_leaves = leaves
        
        self._leaf_descriptors: Dict[str, LeafDescriptor] = {}
        self._leaf_by_index: Dict[int, LeafDescriptor] = {}
        self._scripts = []
        self._address: Optional[str] = None
        self._merkle_root: Optional[str] = None
        
        self._compile()
    
    def _compile(self):
        """Compile leaves into scripts and compute Taproot address."""
        from bitcoinutils.script import Script as BUScript
        from bitcoinutils.transactions import Sequence
        from bitcoinutils.constants import TYPE_RELATIVE_TIMELOCK

        from ..script.script import RawScript

        scripts = []

        for leaf_data in self._raw_leaves:
            script_type = leaf_data["script_type"]
            params = leaf_data["params"]
            label = leaf_data["label"]
            index = leaf_data["index"]

            if script_type == "HASHLOCK":
                script = BUScript([
                    'OP_SHA256',
                    params["preimage_hash"],
                    'OP_EQUALVERIFY',
                    'OP_TRUE'
                ])

            elif script_type == "CHECKSIG":
                script = BUScript([
                    params["pubkey"],
                    'OP_CHECKSIG'
                ])

            elif script_type == "INSCRIPTION":
                script = BUScript([
                    params["pubkey"],
                    "OP_CHECKSIG",
                    "OP_0",
                    "OP_IF",
                    params["protocol_hex"],
                    "OP_1",
                    params["content_type_hex"],
                    "OP_0",
                    params["body_hex"],
                    "OP_ENDIF",
                ])

            elif script_type == "MULTISIG":
                ops = ["OP_0"]
                for pk in params["pubkeys"]:
                    ops.append(pk)
                    ops.append("OP_CHECKSIGADD")
                ops.append(f"OP_{params['threshold']}")
                ops.append("OP_EQUAL")
                script = BUScript(ops)

            elif script_type == "CSV_TIMELOCK":
                blocks = params.get("blocks") or params.get("sequence_value")
                seq = Sequence(TYPE_RELATIVE_TIMELOCK, blocks)
                script = BUScript([
                    seq.for_script(),
                    "OP_CHECKSEQUENCEVERIFY",
                    "OP_DROP",
                    params["pubkey"],
                    "OP_CHECKSIG"
                ])

            elif script_type == "BIP118_CHECKSIG":
                from ..script.templates import inq_apo_checksig_script

                script = inq_apo_checksig_script(params["pubkey"])

            elif script_type == "CUSTOM":
                script = params["script"]
                if isinstance(script, RawScript):
                    script = script  # keep as RawScript
                else:
                    script = script._internal  # our Script -> bitcoinutils

            else:
                raise ValueError(f"Unknown script type: {script_type}")

            scripts.append(script)

            script_hex = script.to_hex()
            script_asm = script.to_asm() if isinstance(script, RawScript) else str(script)

            descriptor = LeafDescriptor(
                label=label,
                index=index,
                script_type=script_type,
                script_hex=script_hex,
                script_asm=script_asm,
                params=params,
                tapleaf_hash="",
            )

            self._leaf_descriptors[label] = descriptor
            self._leaf_by_index[index] = descriptor

        self._scripts = scripts

        # Check if any RawScript (has_raw) -> use tapmath path
        has_raw = any(isinstance(s, RawScript) for s in scripts)

        if has_raw:
            # Tapmath path: no bitcoinutils tree, use tagged hashes
            from . import tapmath

            def _script_to_bytes(s):
                if isinstance(s, RawScript):
                    return s.to_bytes()
                return bytes.fromhex(s.to_hex())

            script_bytes_list = [_script_to_bytes(s) for s in scripts]
            # Per-leaf BIP-341 leaf_version. Defaults to 0xc0 for back-compat;
            # leaves explicitly built with leaf_version=0xc2 use TAPSCRIPT_V2
            # (GSR / BIP-440/441 v2 dialect).
            leaf_versions = [leaf.get("leaf_version", tapmath.LEAF_VERSION)
                             for leaf in self._raw_leaves]
            leaf_hashes = [tapmath.tapleaf_hash(b, lv)
                           for b, lv in zip(script_bytes_list, leaf_versions)]
            merkle_root = tapmath.compute_merkle_root(leaf_hashes)

            self._use_tapmath = True
            self._leaf_hashes = leaf_hashes
            self._leaf_versions = leaf_versions
            self._merkle_root = merkle_root
            self._tree = None

            addr = self._internal_key._internal_pub.get_taproot_address(merkle_root)
            self._address = addr.to_string()
            self._addr_obj = addr
        else:
            # Original bitcoinutils path
            self._use_tapmath = False
            self._leaf_hashes = None
            self._merkle_root = None

            if len(scripts) == 0:
                tree = None
            else:
                tree = self._build_balanced_tree(scripts)

            self._tree = tree

            if tree is None:
                addr = self._internal_key._internal_pub.get_taproot_address()
            else:
                addr = self._internal_key._internal_pub.get_taproot_address(tree)

            self._address = addr.to_string()
            self._addr_obj = addr
    
    @staticmethod
    def _build_balanced_tree(scripts):
        """Build a balanced nested list for bitcoin-utils from a flat script list."""
        if len(scripts) == 1:
            return scripts[0]
        if len(scripts) == 2:
            return [scripts[0], scripts[1]]
        mid = len(scripts) // 2
        left = TaprootProgram._build_balanced_tree(scripts[:mid])
        right = TaprootProgram._build_balanced_tree(scripts[mid:])
        return [left, right]

    @property
    def address(self) -> str:
        """Bech32m P2TR address of this program for its network."""
        return self._address

    @property
    def network(self) -> str:
        """Normalized network label: mainnet | testnet | regtest."""
        return self._network

    @property
    def chain(self) -> str:
        """Chain the program was built for: mainnet | testnet3 | testnet4 | testnet5 | signet | regtest."""
        return self._chain
    
    @property
    def internal_key(self) -> str:
        """x-only internal key (hex) before the Taproot tweak."""
        return self._internal_key.xonly
    
    @property
    def merkle_root(self) -> Optional[str]:
        """Script-tree Merkle root (hex), or None for a key-path-only program."""
        if self.num_leaves == 0:
            return None
        return self.merkle_root_bytes().hex()

    def _tree_shape(self):
        """
        Leaf indices nested the way the address commits to them.

        The two build paths pair leaves differently when the count is not a
        power of two: the bitcoin-utils path splits the list in half
        recursively, the tapmath path (any RawScript leaf) pairs neighbours
        bottom-up. Both are valid BIP 341 trees; this returns the one actually
        used, so the root, control blocks and drawing all agree.
        """
        idx = list(range(self.num_leaves))
        if not idx:
            return None
        if not getattr(self, '_use_tapmath', False):
            return self._build_balanced_tree(idx)
        level = idx
        while len(level) > 1:
            level = [[level[i], level[i + 1]] if i + 1 < len(level) else level[i]
                     for i in range(0, len(level), 2)]
        return level[0]

    def merkle_root_bytes(self) -> bytes:
        """
        Return 32-byte merkle root for PSBT (BIP 371).
        Key-path with no tree: 32 zero bytes.
        Script-path or key-path with tree: computed root.
        """
        if getattr(self, '_use_tapmath', False):
            return self._merkle_root
        if self._tree is None:
            return bytes(32)
        from . import tapmath

        def _script_to_bytes(s):
            if hasattr(s, 'to_bytes'):
                return s.to_bytes()
            return bytes.fromhex(s.to_hex())

        leaf_hashes = [tapmath.tapleaf_hash(_script_to_bytes(s)) for s in self._scripts]

        def _hash(node):
            if isinstance(node, int):
                return leaf_hashes[node]
            return tapmath.tapbranch_hash(_hash(node[0]), _hash(node[1]))

        return _hash(self._tree_shape())

    @property
    def leaves(self) -> List[str]:
        """Leaf labels in tree order."""
        sorted_leaves = sorted(self._leaf_descriptors.values(), key=lambda x: x.index)
        return [leaf.label for leaf in sorted_leaves]
    
    @property
    def num_leaves(self) -> int:
        """Number of script leaves (0 for a key-path-only program)."""
        return len(self._leaf_descriptors)
    
    def leaf(self, label_or_index: Union[str, int]) -> LeafDescriptor:
        """Return the LeafDescriptor for a leaf label or index (KeyError if absent)."""
        if isinstance(label_or_index, int):
            if label_or_index not in self._leaf_by_index:
                raise KeyError(f"No leaf at index {label_or_index}")
            return self._leaf_by_index[label_or_index]
        else:
            if label_or_index not in self._leaf_descriptors:
                raise KeyError(f"No leaf with label '{label_or_index}'")
            return self._leaf_descriptors[label_or_index]
    
    def control_block(self, label_or_index: Union[str, int]) -> str:
        """Control block (hex) proving the given leaf's membership in the tree (BIP 341)."""
        leaf = self.leaf(label_or_index)
        if getattr(self, '_use_tapmath', False):
            from . import tapmath
            internal_key_bytes = bytes.fromhex(self._internal_key.xonly)
            cb_bytes = tapmath.compute_control_block(
                internal_key_bytes,
                self._leaf_hashes,
                leaf.index,
                is_odd=self._addr_obj.is_odd(),
            )
            return cb_bytes.hex()
        else:
            from bitcoinutils.utils import ControlBlock
            cb = ControlBlock(
                self._internal_key._internal_pub,
                self._tree,
                leaf.index,
                is_odd=self._addr_obj.is_odd()
            )
            return cb.to_hex()
    
    def spend(self, label_or_index: Union[str, int]) -> "SpendBuilder":
        """Start a script-path spend of the given leaf; returns a SpendBuilder."""
        from ..spend.builder import SpendBuilder
        leaf = self.leaf(label_or_index)
        return SpendBuilder(program=self, leaf=leaf, is_keypath=False)

    def spend_per_input(self, labels: Sequence[Union[str, int]]) -> "SpendBuilder":
        """Script-path spend with a different leaf per input (e.g. BIP119 n_in per index)."""
        from ..spend.builder import SpendBuilder
        leaves = [self.leaf(l) for l in labels]
        return SpendBuilder(program=self, leaf=None, leaves=leaves, is_keypath=False)
    
    def keypath(self) -> "SpendBuilder":
        """Start a key-path spend; returns a SpendBuilder."""
        from ..spend.builder import SpendBuilder
        return SpendBuilder(program=self, leaf=None, is_keypath=True)
    
    def visualize(self) -> str:
        """ASCII drawing of the script tree with leaf labels."""
        if self.num_leaves == 0:
            return "TaprootProgram (key-path only, no scripts)"
        labels = self.leaves

        def _lines(node, prefix):
            out = []
            for i, child in enumerate(node):
                last = i == len(node) - 1
                head = prefix + ("└── " if last else "├── ")
                if isinstance(child, int):
                    out.append(f"{head}[{labels[child]}]")
                else:
                    out.append(f"{head}Branch")
                    out.extend(_lines(child, prefix + ("    " if last else "│   ")))
            return out

        shape = self._tree_shape()
        if isinstance(shape, int):
            return f"Merkle Root (= leaf hash)\n└── [{labels[shape]}]"
        return "\n".join(["Merkle Root"] + _lines(shape, ""))
    
    def explain(self):
        """Structured explanation of the program (keys, leaves, scripts, address derivation)."""
        from ..explain.program import ProgramExplanation
        return ProgramExplanation(self)
    
    def __repr__(self) -> str:
        return f"TaprootProgram(address={self.address}, leaves={self.leaves})"