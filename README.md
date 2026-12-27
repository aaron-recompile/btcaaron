# btcaaron<img src="images/mark.png" width="52" alt="btcaaron mark" style="margin-left:4px;vertical-align:middle" />

A pragmatic Bitcoin toolkit for Taproot engineering — Legacy, SegWit, and Taproot flows, PSBT, and optional **Signet** / **Bitcoin Inquisition** opcode templates (OP_CAT, OP_CHECKSIGFROMSTACK, OP_CHECKTEMPLATEVERIFY, OP_INTERNALKEY, BIP118 ANYPREVOUT (APO)).

Designed for reproducible testnet and signet experiments, educational workflows, and script-path development.

If you find btcaaron useful, a GitHub star is appreciated.


👉 Looking for Bitcoin Inquisition experimental opcode templates (OP_CAT / OP_CHECKSIGFROMSTACK / OP_CHECKTEMPLATEVERIFY / OP_INTERNALKEY / BIP118 ANYPREVOUT (APO))? See **[INQUISITION.md](INQUISITION.md)**.

## Current Status

**v0.4.0** — Taproot tree building, script-path and key-path spending, signature-message access, BIP 118 / BIP 446 hashing, Bitcoin Inquisition script templates and PSBT v0/v2 are implemented and tested, including against BIP 341 and Bitcoin Inquisition reference vectors.  
The covenant opcodes it targets are draft proposals that are active only on Bitcoin Inquisition signet, so the API tracks those drafts and may change between minor versions.

## Features

### Available Now (v0.1.x)

Production-tested on testnet with real transactions:

- Generate Legacy / SegWit / Taproot addresses from WIF
- UTXO scanning and balance lookup via public APIs
- Build and sign standard transactions
- Broadcast to Blockstream / Mempool endpoints
- Developer helpers (`WIFKey`, `quick_transfer`)

### Available Now (v0.2.x–0.4.0)

Testnet-verified with real transactions (780 automated tests, including BIP 341 and Bitcoin Inquisition reference vectors; CI runs them on Python 3.10–3.12):

- Declarative Taproot tree builder (`.hashlock()`, `.multisig()`, `.timelock()`, `.checksig()`)
- Script-path and key-path spend constructors
- Automatic witness construction and signature ordering
- All 5 spend paths verified: hashlock, multisig, checksig, CSV timelock, keypath
- Real transaction TXID reproduction tests
- PSBT v0/v2 checked against the BIP 174/370/371 vectors, and v0 against Bitcoin Core on regtest
- BIP 360 P2MR (draft) construction and signature message, checked against the BIP vectors (`btcaaron.tree.p2mr`, `btcaaron.p2mr_spend`)

### Next

- PSBT interoperability with hardware signers (Bitcoin Core is covered by `tests/regtest`)
- Tracking revisions of the draft covenant BIPs as Bitcoin Inquisition updates them

## Positioning (Quick Comparison)

> High-level developer-experience comparison only (not a full feature matrix).

| Library | Typical Use Case | Script-Path UX |
|---|---|---|
| `python-bitcoin-utils` | Low-level transaction/script construction and protocol experiments | Manual (build tree/witness/control-block flow yourself) |
| `btcaaron` | Fast Taproot prototyping, teaching workflows, and reproducible test scaffolds | Declarative (e.g., `.hashlock()`, `.multisig()`, `.timelock()`) |
| `BitcoinLib` | Wallet-oriented workflows, account management, and persistence layers | Mostly automated for common wallet flows |
| `embit` | Descriptor/PSBT flows and hardware-wallet-oriented integrations | Descriptor-oriented, standard-policy paths |

_Optional note_: `btcaaron` is designed as a pragmatic Taproot engineering layer on top of low-level primitives, prioritizing readability and reproducible testing workflows.

## Documentation

- API reference: [docs/API.md](docs/API.md)
- Tested networks, with txids: [docs/NETWORK_MATRIX.md](docs/NETWORK_MATRIX.md)
- Architecture: [DESIGN.md](DESIGN.md)
- Bitcoin Inquisition templates: [INQUISITION.md](INQUISITION.md)
- Changes: [CHANGELOG.md](CHANGELOG.md) · Contributing and support: [CONTRIBUTING.md](CONTRIBUTING.md)

## Requirements

- Python `>=3.10,<3.13`
- Dependencies:
  - `requests>=2.25.0,<3.0.0`
  - `bitcoin-utils>=0.7.3,<0.8.0`
  - `bip32>=4.0.0`
  - `base58>=2.1.1`

  (`setup.py` is the authoritative list.)

## Installation

```bash
python -m pip install btcaaron
```

Or from source:

```bash
git clone https://github.com/aaron-recompile/btcaaron.git
cd btcaaron
python -m pip install -e .
```

### IDE environment tip (important)

Most IDE terminals run `python`/`python3` from the currently selected interpreter.
Install and run with the same interpreter to avoid mismatched environments:

```bash
python -m pip install -e .
btcaaron-doctor
```

## Quick Start (v0.4.0)

*Taproot-native API — core features available now.*

```python
from btcaaron import Key, TapTree

alice = Key.from_wif("cRxebG...")
bob = Key.from_wif("cSNdLF...")

program = (TapTree(internal_key=alice)
    .hashlock("secret", label="hash")
    .multisig(2, [alice, bob], label="2of2")
    .timelock(blocks=144, then=bob, label="csv")
    .checksig(bob, label="backup")
).build()

print(program.address)  # tb1p...

# Fund commit address without leaving IDE (auto UTXO selection)
from btcaaron import fund_program
# txid = fund_program(wif, program, 10_000)

tx = (program.spend("hash")
    .from_utxo("abc123...", 0, sats=1200)
    .to("tb1p...", 666)
    .unlock(preimage="secret")
    .build())

tx.broadcast()
```

## Legacy Quick Start (v0.1.x)

For backward compatibility with the v0.1.x API:

```python
from btcaaron import WIFKey, quick_transfer

wif = "your_testnet_wif"

key = WIFKey(wif)
print("Taproot:", key.get_taproot().address)

balance = key.get_taproot().get_balance()
print("Balance:", balance, "sats")

if balance > 1000:
    txid = quick_transfer(wif, "taproot", "tb1q...", amount=500, fee=300)
    print("Broadcasted:", txid)
```

## Descriptor Wallet Quick Start (tprv/xpriv)

For descriptor-style HD wallet flows (RGB-friendly), derive directly from `tprv`:

```python
from btcaaron import taproot_balance_from_tprv, quick_transfer_tprv, taproot_descriptor_from_tprv

tprv = "tprv8ZgxMBicQKs..."
print(taproot_descriptor_from_tprv(tprv, branch=0))  # tr(tprv.../86h/1h/0h/0/*)

balance = taproot_balance_from_tprv(tprv, branch=0, index=0)
print("Balance:", balance, "sats")

txid = quick_transfer_tprv(
    tprv,
    "tb1p...",
    amount=10_000,
    fee=800,
    branch=0,
    index=0,
    debug=True,
)
print("Broadcasted:", txid)
```

Full specification in [DESIGN.md](./DESIGN.md).

## Testing

Run the test suite:

```bash
python -m pytest tests/
```

Run specific test suites:

```bash
# v0.2+ comprehensive tests (pytest)
python -m pytest tests/test_btcaaron_v02.py -v

# v0.1.x example-based tests
python tests/test_btcaaron_v01.py
```

## Environment Doctor

Use doctor before reporting install/runtime issues:

```bash
btcaaron-doctor
```

If doctor fails, re-install with the same interpreter:

```bash
python -m pip install -e .
btcaaron-doctor
```

## Project Structure

```
btcaaron/
├── btcaaron/         # Core library
├── tests/            # Test suite
├── DESIGN.md         # Architecture & roadmap
├── README.md
├── setup.py
└── LICENSE
```

## Development

See [DESIGN.md](./DESIGN.md) for architecture details and development roadmap.

## Notes

- **Default safety posture**: testnet/regtest-first for everyday development and experiments.
- **Mainnet (experimental)**: available behind explicit guardrails in `Transaction.broadcast(...)`.
- **Mainnet guardrails**:
  - default call blocks mainnet broadcast unless `allow_mainnet=True`
  - `dry_run=True` is available for no-side-effect routing checks
  - recommended smoke script: `python3 examples/core_test/scenarios/mainnet_readiness_smoke.py`
- **v0.4.0 Status**: the features above are implemented and tested on testnet, regtest and Bitcoin Inquisition signet; mainnet use remains experimental and guarded.

## Acknowledgments

btcaaron received early-stage support from an [OpenSats](https://opensats.org) grant.

## Author

**Aaron Zhang**  
Reproducible Taproot experiments · Script engineering · Educational tooling  
https://x.com/aaron_recompile

## License

MIT License
