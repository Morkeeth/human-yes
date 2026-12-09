# Human Yes

**A buying agent checks who it’s paying before it spends. Over budget, it waits for approval of that exact payment.**

**Judges.** Start with the read-only proof below. To click through the live seller checks, launch the [local seller page](#check-any-seller-before-your-agent-pays-it) and try the prefilled seller, an over-budget payment, or a revoked seller. The wallet flow is optional.

## Run the proof

You need Python 3.11+, Node.js 20+, and internet access to GitHub, npm, and Concordium testnet. You need no wallet or keys, and the command sends no transactions.

```sh
git clone https://github.com/Morkeeth/human-yes.git
cd human-yes
(cd concordium && npm ci)
python3 judge.py
```

If the testnet or registry is unavailable, the command stops with an error. When the explorer is reachable, you can still open the [saved transactions](#earlier-signed-testnet-run) and the [approval receipt](#check-the-over-budget-approval-yourself).

The walkthrough checks payment controls against Concordium testnet. The recorded approval came from a **script-held test key** on a separate account on the same machine as the buyer key. For an approval signed in a real wallet, follow the [testnet wallet walkthrough](#buy-from-a-seller-with-your-own-wallet-testnet).

Built for the [Concordium Trusted Agents Hackathon](https://www.encodeclub.com/programmes/concordium-trusted-agents-hackathon). The prototype checks registered sellers and settles in native CCD on testnet. The [1:43 demo video](https://github.com/Morkeeth/human-yes/releases/download/concordium-demo-v1/human-yes-concordium-demo.mp4) was recorded before the approval check below was added.

## Buy from a seller with your own wallet (testnet)

You need Python 3.11+, Node.js 20+ and [Concordium Wallet for Web](https://chromewebstore.google.com/detail/concordium-wallet/mnnkpffndmickbiakofclnpoiajlegmg) set to **Testnet** with two accounts: a buyer and an approver. Give each account test CCD with the wallet's Request CCD button, one request per account ([Concordium docs](https://docs.concordium.com/en/mainnet/docs/plt/setup-guide/request-ccd.html)). For read-only checks, use the [seller page](#check-any-seller-before-your-agent-pays-it) or [run the proof](#run-the-proof).

```sh
git clone https://github.com/Morkeeth/human-yes.git
cd human-yes
(cd concordium && npm ci)
python3 app.py          # then open http://127.0.0.1:8402/buy (PORT=8500 python3 app.py for another port)
```

1. Connect the wallet and allow both accounts. The page fills in the buyer and the approver.
2. Buy 0.25 CCD from seller 1391 with a 1 CCD cap. Human Yes checks the seller on chain and your wallet asks you to send the exact transfer. The page reads the finalized transfer back from the chain and shows **Paid and settled**, with an explorer link.
3. Change the payment to 1.5 CCD. The page shows **HOLD FOR APPROVAL** and the approval text: amount, seller, payee account, buyer, request and expiry. Sign it with the approver account, then send from the buyer. The memo on chain commits to that signature.

4. Optional, to have the chain enforce the cap: press **Create a vault from the buyer account**. Your wallet creates your own instance of the [vault contract](contract/src/lib.rs) with a deposit, your cap and your approver. Buy again. Money now leaves only through the vault: up to the cap per payment, and above it only after the approver sends its own `approve` transaction for that exact payee, amount and reference. An unapproved payment above the cap is [rejected by the chain](https://ccdexplorer.io/testnet/transaction/0e59fb73828cf661196969c74b7c35ab4f4912611108816801cb8824710c114d). A 5 CCD deposit covers both purchases. On testnet a vault payment cost about 14 test CCD in fees ([tx](https://ccdexplorer.io/testnet/transaction/9751a2900dbf0dc00164384a5f758cb7ad6c82df0aec4552ffcb4dd6f2e118c2)). The wallet also needs room for the maximum fee before it sends; fund each account from the faucet before you start.

The page holds no keys. Your wallet signs, and nothing counts as paid until the chain's own record matches: the sender, payee, amount and memo of the transfer, or, with a vault, the vault's logged payment, its one-time reference and the transfer it made. Each purchase saves a receipt in `receipts/`. A different approver account, a changed amount or payee, an expired approval or a reused approval is refused: the server will not count it as paid. Right before the wallet prompt, the page stops if the approval has expired. A prompt left open can still send late; that transfer is not counted as paid. The buyer's wallet can always send its own CCD outside the page, and the server cannot tell where a matching transfer came from. With a vault, the chain enforces the cap on the CCD held in the vault. In vault mode the contract checks the approver, payee, amount and one-time reference; a vault approval has no expiry. Other testnet sellers work in the seller field when they pass the check.

## Check any seller before your agent pays it

For teams that let AI agents buy data, reports or API calls from other agents on Concordium. You need Python 3.11+ and Node.js 20+. No wallet, no keys, nothing is sent.

```sh
git clone https://github.com/Morkeeth/human-yes.git
cd human-yes
(cd concordium && npm ci)
python3 app.py          # then open http://127.0.0.1:8402
```

Or from the command line, with any seller in Concordium's Agent Registry:

```sh
python3 check.py 1391 --amount 0.25 --cap 1          # PAY
python3 check.py 1391 --amount 1.5 --cap 1           # HOLD FOR APPROVAL
python3 check.py 1392                                # REFUSE: the owner revoked it
python3 check.py <token id or badge address> --network mainnet
```

Each check answers four questions from live chain data:

1. Is the seller registered and active in the Agent Registry?
2. Is the profile card it serves the same one that was registered on chain? With a Concordium badge, the badge must also be valid. Concordium says agents built on Concordium do not need a badge.
3. Did an identity provider verify the owner, and the payee account when payments go elsewhere, each with at least two of the anonymity revokers (Concordium's privacy guardians) needed to reveal the person under a court order, as Concordium's documented minimum requires?
4. Is the account that actually receives the payment (the agent wallet) identity-verified too?

The report gives one of four verdicts on its own line. `PAY` (exit 0): every check passed and the amount is within your cap. `HOLD FOR APPROVAL` (exit 2): the checks passed, the amount is over your cap. `REFUSE` (exit 1): a check failed. `CANNOT VERIFY` (exit 3): the registry or node did not answer, returned an error, or sent a seller record the check cannot read, so do not pay. A buying agent can pay only when the exit code is 0, or call `GET /api/check?seller=1391&amount=0.25&cap=1` on the local page for JSON.

A pass means a real, identifiable person is accountable for the seller. It does not prove the seller is honest.

## What the command checks

The walkthrough looks up the current state of both sellers and runs the buyer’s gate. It dry-runs a 0.25 CCD transfer to the active seller, stops a 1.50 CCD request at the 1 CCD cap, and refuses a 0.25 CCD purchase from the revoked seller. Offline, it runs one recorded case with no badge, a card that matches the chain and a 2 of 3 owner identity through both the page check and the payment guard, and stops if they disagree. A second recorded case pays out to an account other than its owner: the owner meets 2 of 3, the payee falls below it, and both checks must refuse. It then reads the four earlier finalized transactions from the public testnet node and prints their explorer links. A missing or mismatched chain result stops verification with an error.

### Check the over-budget approval yourself

The same command rechecks one [1.50 CCD payment above the 1 CCD cap](https://ccdexplorer.io/testnet/transaction/75faf0373a6c87a2465fed8e6f7cc60289c84cb2155a6c3bc631d752388b3a25) from its [public receipt](proof/approval-run.json). It confirms that:

- the approver's signature matches that account's public keys on testnet;
- the signature covers this buyer, seller, payee, amount, nonce and expiry;
- the finalized transfer's memo commits to that signature, so the signature existed before the payment landed;
- the payment landed before the approval expired.

It then runs the real approval gate on that signature, with nothing sent. The exact payment passes. A replay, one extra micro CCD, a different payee, an altered signature, the buyer approving itself and an expired approval are each refused.

For this recorded payment, the buyer's application enforced the cap: the chain would not have stopped a key holder from sending a transfer without approval. The check proves that this payment carried a valid approval from the separate test account. For a cap the chain enforces, use the vault on `/buy`.

### Earlier signed testnet run

| What happened | Public evidence |
| --- | --- |
| The buyer paid active seller 1391 under its cap | [0.25 CCD transfer](https://ccdexplorer.io/testnet/transaction/6df1b7e6a77d971e38f3e93256ba20c8ebc07e3935d4d3fd97c81f65afe70a01) |
| The buyer paid 1.50 CCD after the test approver signed that exact payment | [1.50 CCD transfer](https://ccdexplorer.io/testnet/transaction/2fc95dd728d4ef99e39469f99ce3ad1e2cc409fd0306e2ded05e4e0c575ec147) |
| Seller 1392 was paid while active | [0.25 CCD transfer](https://ccdexplorer.io/testnet/transaction/53ddc067d80015f5753cadd473feb567699a6ee6af506a5fc491799f9d3116a8) |
| Seller 1392's owner then revoked its registration | [Agent Registry call](https://ccdexplorer.io/testnet/transaction/e7cd2467cba411ef137dcfbfff6ab3bd32a42d2dfa95a3f653d2f037ff4de896) |

The [application receipt](proof/live-run.json) also records the initial approval hold, refusal of a replay and a higher amount, and refusal of the payment after revocation. That earlier run did not save its approval signature, so its approval can only be read from the receipt. The payment in the section above is the one a judge can verify.

## How it works

A procurement agent buying a vendor report has two decisions to make. Is this seller eligible to get paid? Has the buyer authorized the amount?

1. The buyer looks up the seller through the Concordium Agent Registry MCP. It requires an active registration, a card that matches the one registered on chain, and an identity credential with at least two required revokers on the owner account and on the payee account that receives the money. A card with a Verified by Concordium badge needs a valid badge. A card with no badge passes only when it matches the chain. The payment guard and `check.py` call the same functions for the status, card and identity decisions and for the payee account.
2. The buyer can pay in native CCD below or at its cap. Above the cap, it holds the request for a separate signer. The approval covers the buyer, payee, seller, amount, token, network, request ID, one-time nonce and expiry. A change to the amount invalidates the approval.
3. The transfer memo references the request, seller and hash of the evidence used to make the decision. An approved over-cap payment also commits to the approval signature. The application reports a payment as paid once the node confirms the finalized sender, payee, amount and memo.
4. A later purchase checks the registry again. If the seller has been revoked, the buyer refuses the payment.

## Prototype scope and path to mainnet

The recorded proof used a buyer, a test approver and sellers that are separate testnet accounts created from one test identity, with the approver key and the buyer key on the same machine. The `/buy` page replaces the test key: the approver signs in their own Concordium wallet, and the server verifies that signature against the approver's keys on chain. If one person holds both accounts in one wallet, the separation is between accounts, not people. Mainnet needs the approver on a separate device with independent custody.

The first pilot would give a procurement platform a small set of opted-in report sellers. It would start with a per-purchase cap, a designated approver for exceptions and a record of each payment and refusal. After validating reconciliation and approval latency in that pilot, the team would evaluate settlement in a regulated stablecoin PLT. The prototype settles in CCD.

The evidence can include encrypted identity shares. The application cannot decrypt them. It makes no claim about legal admissibility.

## Develop

`concordium_trust.py` reads and checks seller state. `concordium_approval.py` verifies and consumes payment-bound approvals. `concordium/send.mjs` signs testnet transfers and reads back finalized fields.

```sh
python3 -m venv .venv
.venv/bin/pip install pytest
.venv/bin/python -m pytest -q test_concordium_trust.py test_concordium_approval.py
(cd concordium && node --test test_send_guard.mjs test_registry_steps.mjs)
```

`demo.py` is the operator-only signed testnet flow. It requires funded test accounts and a fresh registered seller, then permanently revokes that testnet seller. For a read-only walkthrough, use `judge.py`.

The budget and approval concept comes from the earlier [ApproveAccept](https://github.com/Morkeeth/approveaccept) project. The registry, badge, identity and native settlement integration is the Concordium entry. [MIT license](LICENSE).
