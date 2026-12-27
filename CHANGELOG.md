# Changelog

All notable changes to btcaaron.

## 0.4.1 — unreleased

- **Output scripts read from a PSBT are kept byte for byte.** They used to be parsed and written again, which changed scripts with non-minimal pushes, truncated pushes or operations that bitcoin-utils does not know. btcaaron then signed a transaction that differed from the one in the PSBT. Standard address types and minimally encoded OP_RETURN outputs were not affected. Versions 0.3.0 and 0.4.0 have the error; earlier ones were not checked. `Script.from_hex` had the same problem.

## 0.4.0 — 2026-12-26

Read before upgrading:

- **Addresses change for some trees.** Trees of 3, 5, 6, 7 … standard leaves get a new address. Rebuild the old one with `TapTree(..., shape="balanced")` to spend existing outputs.
- **PSBTv2 files saved by 0.3.0 or earlier** read back with the previous txid reversed. Create them again.

Changes:

- **Fixed signatures over scripts of 253 bytes or more.** `compute_sigmsg_preimage`, the BIP 118 message and PSBT signing wrote script lengths as one byte. For 253–255 bytes the signature was invalid; from 256 bytes signing raised an error. Taproot signing now uses `btcaaron.sigmsg` instead of the bitcoin-utils 0.7.3 digest, which has the same bug. `SpendBuilder` transactions pay to addresses only and were not affected. The test spends such transactions in regtest blocks checked by Bitcoin Core.
- **BIP 360 Pay-to-Merkle-Root (P2MR)**, the draft output type without a key path: `btcaaron.tree.p2mr` builds the Merkle root, address and control block; `btcaaron.p2mr_spend` has the signature message, a signer for tests and a validator for one input that runs a small subset of tapscript. Checked against the three BIP 360 vector files. P2MR is not active on any public network that btcaaron supports.
- `compute_sigmsg_preimage(..., annex=)` commits to an annex.
- **One tree shape.** Trees used to be built two ways: with any `RawScript` leaf, neighbours were paired bottom-up; otherwise the list was split in half recursively. For 3, 5, 6, 7 … leaves the same scripts gave different addresses. Every tree now uses the bottom-up shape ("pairwise"), which is what the on-chain Inquisition examples (e.g. the Braidpool RCA tree) use, so `RawScript` trees keep their addresses. **Trees of 3, 5, 6, 7 … standard leaves get new addresses**; `TapTree(..., shape="balanced")` rebuilds the 0.2.2–0.3.0 address to spend existing outputs. Trees of 1, 2, 4, 8 … leaves are unchanged.
- Root, control blocks and address are computed by `tapmath` for every tree; bitcoin-utils is only used for signing.
- Control blocks of tapscript v2 (`0xc2`) leaves now carry the leaf version; they said `0xc0`.
- `TaprootProgram.merkle_root_bytes()` (and so `PSBT_IN_TAP_MERKLE_ROOT`) now hashes the tree the address actually commits to. For 3, 5, 6, 7 … leaves without a `RawScript` leaf it used to pair leaves bottom-up while the address used the recursive half split, so the PSBT root did not match the output key. Addresses and control blocks are unchanged.
- `TaprootProgram.merkle_root` returns the root for every program with leaves (was `None` unless a `RawScript` leaf was present).
- `visualize()` draws any leaf count from the real tree shape (was fixed art for 1, 2 and 4 leaves).
- `btcaaron_doctor` is now included in the distribution, so the `btcaaron-doctor` entry point works (#12). It also checks `bip32` and `base58`.
- README lists all four runtime dependencies (#11).
- PSBT parsing and serialization rewritten against BIP 174 / 370 / 371, with all 99 parser test vectors from those BIPs (`tests/vectors/psbt_vectors.json`, `tools/gen_psbt_vectors.py`). Fixes found on the way:
  - v0 PSBTs were written with a single output map whatever the output count, so Bitcoin Core rejected any btcaaron PSBT with two or more outputs.
  - `PSBT_IN_TAP_LEAF_SCRIPT` was written as `<leaf version><length><script>`; BIP 371 is `<script><leaf version>`. Script-path PSBTs from btcaaron were unreadable to other software.
  - Fields btcaaron does not use (BIP 32 paths, non-witness UTXO, output maps, unknown types) were dropped; they are now kept and written back.
  - PSBTv2 `PSBT_IN_PREVIOUS_TXID` was in display byte order instead of standard order, and `PSBT_GLOBAL_VERSION` was missing. **v2 PSBTs saved by older versions read back with the txid reversed.**
  - Invalid PSBTs (duplicate keys, wrong key or value sizes, v0/v2 field mixes, missing required fields, truncated data) are rejected instead of half-parsed.
  - Key-path signing of a PSBT not built by btcaaron now tweaks with `PSBT_IN_TAP_MERKLE_ROOT`; `sign_with` signs a leaf only when the key is in it (`keypath=` to force), and finalizing works with any of several `PSBT_IN_TAP_LEAF_SCRIPT` entries.
- Value checks for PSBT_IN/OUT_BIP32_DERIVATION, PSBT_IN/OUT_TAP_BIP32_DERIVATION, PSBT_OUT_TAP_TREE (must be one complete tree) and every fixed-size field. Differential testing against Bitcoin Core and four other parsers found 18 malformed PSBTs that only btcaaron accepted and 35 that crashed it with `struct.error`; all are regression tests now (`tests/test_psbt_differential.py`), and btcaaron agrees with Core on every case Core can read.
- `sign_with(..., sighash=)` supports every Taproot sighash type (DEFAULT, ALL, NONE, SINGLE, each with ANYONECANPAY). Without an argument it follows `PSBT_IN_SIGHASH_TYPE`, and refuses a conflicting one; a non-DEFAULT signature records the type in the PSBT so finalizers accept it. `finalize()` rejects signatures whose type differs from `PSBT_IN_SIGHASH_TYPE`.
- Signing checks the commitment first: the internal key and merkle root (key path) or the leaf script and control block (script path) must produce the output key being spent, parity included, or `sign_with` raises instead of signing.
- `decode_psbt()` parses either PSBT version.
- Regtest PSBT interop with Bitcoin Core in both directions: Core wallet PSBTs survive btcaaron unchanged, Core signs btcaaron script-path PSBTs, btcaaron signs Core-created PSBTs (with and without a script tree). Core 31 does not read PSBTv2, so v2 is covered by the BIP 370 vectors only.
- Chain-aware routing. `TaprootProgram.chain` keeps the network the tree was built for (`testnet3`, `testnet4`, `testnet5`, `signet`, `regtest`, `mainnet`); `network` still returns the bitcoin-utils address rules. Broadcast and UTXO lookup pick endpoints by chain: before, signet, testnet4 and testnet5 programs were sent to the testnet3 APIs.
- mempool.space testnet4 and signet, blockstream.info signet endpoints.
- `Testnet5Provider`: UTXO and transaction lookup through the testnet5.com explorer API. That API is read-only, so testnet5 transactions are broadcast through a node.
- `Transaction.broadcast(rpc=...)` sends through a node RPC callable on any chain (mainnet still needs `allow_mainnet=True`).
- `tools/network_matrix.py`: runs the spend paths, PSBT and (on Inquisition) CAT/CTV/INTERNALKEY on regtest, signet, Inquisition signet, testnet3, testnet4 and testnet5, one transaction per feature, and writes `docs/NETWORK_MATRIX.md`.
- `tests/regtest/`: end-to-end tests against a throwaway `bitcoind -regtest` (own datadir, free ports, removed afterwards). Covers all five spend paths, every leaf of 3- and 5-leaf trees on both build paths, and PSBTs read, signed and finalized by Bitcoin Core. Skipped when `bitcoind` is not installed; `BTCAARON_BITCOIND` selects a binary.

## 0.3.0 — 2026-11-01

- BIP 446 `OP_TEMPLATEHASH` template hash (`btcaaron.templatehash`), cross-checked against Bitcoin Inquisition v29.4; TEMPLATEHASH + CSFS + IK eltoo example.
- BIP 341 signature-message preimage module (`compute_sigmsg_preimage`, `compute_sigmsg_digest`).
- External (non-program) inputs in `SpendBuilder`.
- Tapscript v2 leaf version constant (`LEAF_VERSION_TAPSCRIPT_V2`).
- BIP 118 ANYPREVOUT signature message (`bip118_sighash`, `Key.sign_taproot_script_bip118`, `TapTree.bip118_checksig`) and per-input script-path signing.
- Inquisition templates for `OP_INTERNALKEY` (`inq_internalkey_*`).
- Reproduction packages in `examples/`: eltoo (CSFS ladder + CTV), Braidpool, Taproot engineering paper, CSFS+CAT covenant parity.
- Reference-vector tests: BIP 341 wallet test vectors, and BIP 118 / BIP 446 vectors generated with Bitcoin Inquisition v29.4's test framework (`tools/gen_inquisition_vectors.py`).
- `examples/verify_onchain.py`: key-free check that every transaction cited by the examples is confirmed and hashes to its TXID.
- API reference (`docs/API.md`), CONTRIBUTING guide, CI, MIT `LICENSE` file.

## 0.2.3 — 2026-03-22

- Bitcoin Inquisition script templates: `OP_CAT`, `OP_CHECKSIGFROMSTACK`, `OP_CHECKTEMPLATEVERIFY` (`inq_*`), and node RPC helpers.
- `INQUISITION.md`; README and PyPI metadata refresh; `__version__` consistency test.

## 0.2.2 — 2026-03-10

- Mainnet-readiness guardrails and the `btcaaron-doctor` environment check.
- Regtest bech32/bech32m address prefixes in `SpendBuilder`.
- PSBT v0 with multi-UTXO support; PSBT `tap_merkle_root` (BIP 371); `PsbtV2` (BIP 370).
- `quick_transfer` Taproot auto-UTXO selection, `fund_program`, dust-limit checks, clearer broadcast errors.
- `TapTree` supports arbitrary leaf counts; duplicate leaf labels rejected (contributed by @beihaili).

## 0.2.1 — 2026-02-12

- Packaging release following 0.2.0.

## 0.2.0 — 2026-02-12

- Taproot-native API: `Key`, declarative `TapTree` (`hashlock`, `multisig`, `timelock`, `checksig`, `custom`), `TaprootProgram`, `SpendBuilder`.
- `RawScript` and `tapmath` for arbitrary tapscript including Inquisition opcodes.
- All five spend paths (hashlock, multisig, checksig, CSV timelock, key path) verified against confirmed testnet transactions; TXID reproduction tests.

## 0.1.1 — 2025-08-09

- Initial release: Legacy / SegWit / Taproot addresses from WIF, UTXO lookup, build/sign/broadcast standard transactions (`WIFKey`, `quick_transfer`).
