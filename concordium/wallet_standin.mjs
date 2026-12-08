// Operator-only live test of the /buy API. It stands in for a browser wallet: it signs the
// approval text and sends the transfer exactly as the page asks the wallet to, using the
// operator's two testnet accounts. Sends real testnet transfers. Not used by the product.
// Usage: node wallet_standin.mjs <base url> <seller id> <amount CCD> <cap CCD>
import { readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import {
  AccountAddress, AccountTransactionType, CcdAmount, ConcordiumHdWallet, ContractAddress, ContractName, DataBlob,
  Energy, EntrypointName, ModuleReference, Parameter, ReceiveName, Transaction, buildBasicAccountSigner,
  serializeInitContractParameters, serializeUpdateContractParameters, signMessage,
} from '@concordium/web-sdk';
import { dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { ConcordiumGRPCNodeClient, credentials } from '@concordium/web-sdk/nodejs';

//        node wallet_standin.mjs accounts | sign <account> <text file> | send <account> <payee> <micro CCD> <memo hex>
// The last three are the wallet calls a headless page test hands over.
const DIR = process.env.CCD_HF_KEY_DIR || join(homedir(), '.concordium-hf-testnet');
const accounts = JSON.parse(readFileSync(join(DIR, 'accounts.json'), 'utf8')).accounts;
const wallet = ConcordiumHdWallet.fromHex(readFileSync(join(DIR, 'seed.hex'), 'utf8').trim(), 'Testnet');
const signer = (cred) => buildBasicAccountSigner(wallet.getAccountSigningKey(0, 0, cred).toString('hex'));
const buyer = accounts['0'].address;
const approver = accounts['1'].address;
const credOf = (account) => {
  const cred = Object.keys(accounts).find((k) => accounts[k].address === account);
  if (cred === undefined) throw new Error('not an operator test account');
  return Number(cred);
};
const client = new ConcordiumGRPCNodeClient('grpc.testnet.concordium.com', 20000, credentials.createSsl(), { timeout: 20000 });

async function sendTransfer(from, payee, micro, memoHex) {
  const sender = AccountAddress.fromBase58(from);
  const { nonce } = await client.getNextAccountNonce(sender);
  const memo = Buffer.from(memoHex, 'hex');
  const tx = Transaction.transfer(
    { amount: CcdAmount.fromMicroCcd(BigInt(micro)), toAddress: AccountAddress.fromBase58(payee) },
    new DataBlob(memo.buffer.slice(memo.byteOffset, memo.byteOffset + memo.length)),
  ).addMetadata({ sender, nonce }).build();
  return (await client.sendTransaction(await Transaction.signAndFinalize(tx, signer(credOf(from))))).toString();
}

const HERE = dirname(fileURLToPath(import.meta.url));
const SCHEMA = Buffer.from(readFileSync(join(HERE, '..', 'contract', 'concordium-out', 'schema.b64'), 'utf8').trim(), 'base64');
const NAME = ContractName.fromString('human_yes_cap');

async function submit(from, tx) {
  return (await client.sendTransaction(await Transaction.signAndFinalize(tx, signer(credOf(from))))).toString();
}

const mode = process.argv[2];
//        node wallet_standin.mjs params <init|entry> <json> | init <account> <module ref> <param hex> <deposit micro>
//        node wallet_standin.mjs update <account> <index> <entry> <param hex>
if (mode === 'params') {
  const [entry, json] = process.argv.slice(3);
  const value = JSON.parse(json);
  const p = entry === 'init' ? serializeInitContractParameters(NAME, value, SCHEMA)
    : serializeUpdateContractParameters(NAME, EntrypointName.fromString(entry), value, SCHEMA);
  console.log(JSON.stringify({ hex: Parameter.toHexString(p) }));
  process.exit(0);
}
if (mode === 'init') {
  const [from, ref, paramHex, deposit] = process.argv.slice(3);
  const sender = AccountAddress.fromBase58(from);
  const { nonce } = await client.getNextAccountNonce(sender);
  const tx = Transaction.initContract({ amount: CcdAmount.fromMicroCcd(BigInt(deposit)), moduleRef: ModuleReference.fromHexString(ref),
    initName: NAME, param: Parameter.fromHexString(paramHex) }, Energy.create(4000)).addMetadata({ sender, nonce }).build();
  console.log(JSON.stringify({ tx: await submit(from, tx) }));
  process.exit(0);
}
if (mode === 'update') {
  const [from, index, entry, paramHex] = process.argv.slice(3);
  const sender = AccountAddress.fromBase58(from);
  const { nonce } = await client.getNextAccountNonce(sender);
  const tx = Transaction.updateContract({ amount: CcdAmount.zero(), address: ContractAddress.create(BigInt(index)),
    receiveName: ReceiveName.create(NAME, EntrypointName.fromString(entry)), message: Parameter.fromHexString(paramHex) },
  Energy.create(4000)).addMetadata({ sender, nonce }).build();
  console.log(JSON.stringify({ tx: await submit(from, tx) }));
  process.exit(0);
}
if (mode === 'accounts') {
  console.log(JSON.stringify([buyer, approver]));
  process.exit(0);
}
if (mode === 'sign') {
  const [account, file] = process.argv.slice(3);
  console.log(JSON.stringify(await signMessage(AccountAddress.fromBase58(account), readFileSync(file, 'utf8'), signer(credOf(account)))));
  process.exit(0);
}
if (mode === 'send') {
  const [from, payee, micro, memoHex] = process.argv.slice(3);
  console.log(JSON.stringify({ tx: await sendTransfer(from, payee, micro, memoHex) }));
  process.exit(0);
}
const [base, seller, amount, cap] = process.argv.slice(2);
if (!base || !seller || !amount || !cap) {
  console.error('usage: node wallet_standin.mjs <base url> <seller id> <amount CCD> <cap CCD>');
  process.exit(1);
}
const t0 = Date.now();
const log = (step, extra = {}) => console.log(JSON.stringify({ at_s: ((Date.now() - t0) / 1000).toFixed(2), step, ...extra }));

async function post(path, body) {
  const r = await fetch(base + path, { method: 'POST', headers: { 'content-type': 'application/json', origin: base }, body: JSON.stringify(body) });
  const out = await r.json();
  if (!r.ok) throw new Error(`${path}: ${out.error}`);
  return out;
}

let req = await post('/api/buy/prepare', { seller, amount, cap, buyer, approver });
log('prepared', { decision: req.decision, request_id: req.request_id, reasons: req.reasons });
if (req.decision === 'REFUSE') process.exit(2);
if (req.decision === 'HOLD FOR APPROVAL') {
  const signature = await signMessage(AccountAddress.fromBase58(approver), req.approval_text, signer(1));
  const out = await post('/api/buy/approve', { request_id: req.request_id, approver, signature });
  log('approved', { decision: out.decision, reasons: out.reasons });
  if (out.decision === 'REFUSE') process.exit(2);
  req = { ...req, ...out };
}
const hash = await sendTransfer(buyer, req.payee, req.amount_micro_ccd, req.memo_hex);
log('sent', { tx: hash, type: AccountTransactionType[AccountTransactionType.TransferWithMemo] });
const receipt = await post('/api/buy/confirm', { request_id: req.request_id, tx_hash: hash });
log('confirmed', { paid: receipt.paid, problems: receipt.problems, explorer: receipt.explorer, saved_to: receipt.saved_to });
process.exit(receipt.paid ? 0 : 1);
