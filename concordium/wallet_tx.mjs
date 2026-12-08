// Reads what a browser wallet did on Concordium testnet. Holds no keys and signs nothing.
// Usage: node wallet_tx.mjs verify <account> <message file> <signature JSON>
//        node wallet_tx.mjs read <transaction hash>
// verify checks a wallet signMessage signature over the UTF-8 text in the file against the account's keys on chain.
// read waits for the transfer to finalize and reports only fields read back from the chain.
import { readFileSync } from 'node:fs';
import { AccountAddress, TransactionHash, verifyMessageSignature } from '@concordium/web-sdk';
import { ConcordiumGRPCNodeClient, credentials } from '@concordium/web-sdk/nodejs';
import { readTransfer, waitForFinal } from './send_guard.mjs';

const TESTNET_GENESIS = '4221332d34e1694168c2a0c0b3fd0f273809612cb13d000d5c2e00e85f50f796';

const [cmd, ...rest] = process.argv.slice(2);
const usage = () => {
  console.error('usage: node wallet_tx.mjs verify <account> <message file> <signature JSON>');
  console.error('       node wallet_tx.mjs read <transaction hash>');
  process.exit(1);
};
if (!cmd) usage();

const client = new ConcordiumGRPCNodeClient('grpc.testnet.concordium.com', 20000, credentials.createSsl(), { timeout: 20000 });
const status = await client.getConsensusStatus();
if (status.genesisBlock.toString() !== TESTNET_GENESIS) throw new Error(`not testnet: ${status.genesisBlock}`);

if (cmd === 'verify') {
  const [account, messageFile, sigJson] = rest;
  if (!account || !messageFile || !sigJson) usage();
  const message = readFileSync(messageFile, 'utf8');
  const signature = JSON.parse(sigJson);
  const info = await client.getAccountInfo(AccountAddress.fromBase58(account));
  const ok = await verifyMessageSignature(message, signature, info);
  console.log(JSON.stringify({ ok }));
} else if (cmd === 'read') {
  const [hash] = rest;
  if (!/^[0-9a-f]{64}$/i.test(hash ?? '')) usage();
  const txHash = TransactionHash.fromHexString(hash.toLowerCase());
  const read = readTransfer(await waitForFinal(() => client.getBlockItemStatus(txHash), { attempts: 15 }));
  // The block's slot time, so an approval's expiry can be checked against when the transfer actually landed.
  let block_time = null;
  if (read.block_hash) {
    const { BlockHash } = await import('@concordium/web-sdk');
    block_time = (await client.getBlockInfo(BlockHash.fromHexString(read.block_hash))).blockSlotTime.toISOString();
  }
  console.log(JSON.stringify({ mode: 'wallet', tx_hash: hash.toLowerCase(), ...read, block_time }));
} else {
  usage();
}
