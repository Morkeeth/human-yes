// The Human Yes cap vault on Concordium testnet.
// Usage: node vault.mjs view <contract index>
//        node vault.mjs read <transaction hash>
//        node vault.mjs deploy            (operator only: deploys the module from the test key folder)
// view and read hold no keys. read reports only what the chain recorded, with the vault's events decoded.
import { readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  AccountAddress, ContractAddress, ContractName, ConcordiumHdWallet, Energy, EntrypointName, ModuleReference,
  ReceiveName, Transaction, TransactionHash, buildBasicAccountSigner, deserializeReceiveReturnValue,
} from '@concordium/web-sdk';
import { ConcordiumGRPCNodeClient, credentials } from '@concordium/web-sdk/nodejs';
import { waitForFinal } from './send_guard.mjs';

const TESTNET_GENESIS = '4221332d34e1694168c2a0c0b3fd0f273809612cb13d000d5c2e00e85f50f796';
const HERE = dirname(fileURLToPath(import.meta.url));
const MODULE = readFileSync(join(HERE, '..', 'contract', 'concordium-out', 'module.wasm.v1'));
const SCHEMA = Buffer.from(readFileSync(join(HERE, '..', 'contract', 'concordium-out', 'schema.b64'), 'utf8').trim(), 'base64');
const NAME = 'human_yes_cap';

const client = new ConcordiumGRPCNodeClient('grpc.testnet.concordium.com', 20000, credentials.createSsl(), { timeout: 20000 });
const status = await client.getConsensusStatus();
if (status.genesisBlock.toString() !== TESTNET_GENESIS) throw new Error(`not testnet: ${status.genesisBlock}`);

const big = (_, v) => (typeof v === 'bigint' ? v.toString() : v);
const out = (obj) => { console.log(JSON.stringify(obj, big)); process.exit(0); };

// The module reference is the SHA-256 of the versioned module file, as the chain reports it on deploy.
async function moduleRef() {
  const { createHash } = await import('node:crypto');
  return createHash('sha256').update(MODULE).digest('hex');
}

// Event: tag 0 Paid(Payment, bool), tag 1 Approved(Payment). Payment: 32-byte account, u64 LE micro CCD, 32-byte reference.
function decodeEvent(hex) {
  const b = Buffer.from(hex, 'hex');
  const payment = (o) => ({
    to: AccountAddress.fromBuffer(b.subarray(o, o + 32)).address,
    amount_micro_ccd: b.readBigUInt64LE(o + 32).toString(),
    reference: b.subarray(o + 40, o + 72).toString('hex'),
  });
  if (b[0] === 0 && b.length === 74) return { kind: 'Paid', ...payment(1), over_cap: b[73] === 1 };
  if (b[0] === 1 && b.length === 73) return { kind: 'Approved', ...payment(1) };
  return { kind: 'unknown', hex };
}

const [cmd, arg] = process.argv.slice(2);

if (cmd === 'deploy') {
  const ref = await moduleRef();
  try {
    await client.getModuleSource(ModuleReference.fromHexString(ref));
    out({ module_ref: ref, deployed: 'already' });
  } catch { /* not deployed yet */ }
  const DIR = process.env.CCD_HF_KEY_DIR || join(homedir(), '.concordium-hf-testnet');
  const accounts = JSON.parse(readFileSync(join(DIR, 'accounts.json'), 'utf8')).accounts;
  const wallet = ConcordiumHdWallet.fromHex(readFileSync(join(DIR, 'seed.hex'), 'utf8').trim(), 'Testnet');
  const signer = buildBasicAccountSigner(wallet.getAccountSigningKey(0, 0, 0).toString('hex'));
  const sender = AccountAddress.fromBase58(accounts['0'].address);
  const { nonce } = await client.getNextAccountNonce(sender);
  const tx = Transaction.deployModule({ source: new Uint8Array(MODULE) }).addMetadata({ sender, nonce }).build();
  const hash = await client.sendTransaction(await Transaction.signAndFinalize(tx, signer));
  const final = await waitForFinal(() => client.getBlockItemStatus(hash));
  out({ module_ref: ref, tx: hash.toString(), status: final.status, summary: final.outcome?.summary?.transactionType });
}

if (cmd === 'view') {
  const address = ContractAddress.create(BigInt(arg));
  const info = await client.getInstanceInfo(address);
  const res = await client.invokeContract({ contract: address, method: ReceiveName.fromString(`${NAME}.view`) });
  if (res.tag !== 'success') out({ ok: false, reason: 'view failed' });
  const view = deserializeReceiveReturnValue(res.returnValue.buffer, SCHEMA, ContractName.fromString(NAME), EntrypointName.fromString('view'));
  out({
    ok: true, index: arg, module_ref: info.sourceModule.moduleRef, expected_module_ref: await moduleRef(),
    name: info.name.value, owner: view.owner, approver: view.approver,
    cap_micro_ccd: String(view.cap), balance_micro_ccd: String(view.balance),
  });
}

if (cmd === 'read') {
  const item = await waitForFinal(() => client.getBlockItemStatus(TransactionHash.fromHexString(arg)), { attempts: 15 });
  if (item?.status !== 'finalized') out({ finalized: false });
  const s = item.outcome.summary;
  const base = { finalized: true, tx: arg, block_hash: item.outcome.blockHash.toString(), type: s.transactionType, sender: s.sender?.address ?? null };
  if (s.transactionType === 'failed') out({ ...base, reject: s.rejectReason });
  if (s.transactionType === 'initContract') {
    const c = s.contractInitialized;
    out({ ...base, contract_index: c.address.index.toString(), module_ref: c.ref, init_name: c.initName.value,
      amount_micro_ccd: c.amount.microCcdAmount.toString(), events: c.events.map((e) => decodeEvent(e.toString())) });
  }
  if (s.transactionType === 'update') {
    const events = s.events.map((e) => {
      if (e.tag === 'Updated') {
        return { tag: 'Updated', contract_index: e.address.index.toString(), receive_name: e.receiveName.value,
          instigator: e.instigator.address?.address ?? null, amount_micro_ccd: e.amount.microCcdAmount.toString(),
          events: e.events.map((x) => decodeEvent(x.toString())) };
      }
      if (e.tag === 'Transferred') {
        return { tag: 'Transferred', from_index: e.from.index?.toString() ?? null, to: e.to.address,
          amount_micro_ccd: e.amount.microCcdAmount.toString() };
      }
      return { tag: e.tag };
    });
    out({ ...base, events });
  }
  out({ ...base, reject: `unexpected transaction type: ${s.transactionType}` });
}

console.error('usage: node vault.mjs view <index> | read <tx hash> | deploy');
process.exit(1);
