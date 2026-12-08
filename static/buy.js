// Human Yes: buy from your own Concordium wallet on testnet.
// The server decides and verifies. This script only asks the wallet to sign what the server prepared.
(() => {
  const TESTNET = '4221332d34e1694168c2a0c0b3fd0f273809612cb13d000d5c2e00e85f50f796';
  const sdk = window.concordiumSDK;
  const $ = (id) => document.getElementById(id);
  let wallet = null;
  let req = null;

  const say = (text, kind = '') => {
    const el = $('status');
    el.textContent = text;
    el.className = 'status ' + kind;
  };
  const show = (id, on) => { $(id).hidden = !on; };

  async function post(path, body) {
    const r = await fetch(path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
    const out = await r.json();
    if (!r.ok) throw new Error(out.error || 'Request failed');
    return out;
  }

  const hexBytes = (hex) => new Uint8Array(hex.match(/../g).map((h) => parseInt(h, 16)));

  async function connect() {
    try {
      wallet = await window.concordiumHelpers.detectConcordiumProvider(2000);
    } catch {
      say('No Concordium wallet found. Install Concordium Wallet for Web, then reload this page.', 'bad');
      return;
    }
    const accounts = await wallet.requestAccounts();
    const chain = await wallet.getSelectedChain();
    if (chain && !String(chain).toLowerCase().includes(TESTNET.slice(0, 32))) {
      say('Your wallet is not on testnet. Switch the wallet network to Testnet and connect again.', 'bad');
      return;
    }
    $('buyer').value = accounts[0] || '';
    if (accounts[1] && !$('approver').value) $('approver').value = accounts[1];
    $('accounts').textContent = accounts.length
      ? 'Connected: ' + accounts.join(', ')
      : 'The wallet connected no account.';
    say('Wallet connected. Pick a seller and an amount.');
  }

  async function send() {
    if (!wallet) {
      say(req.decision + '. Connect your wallet to send this payment.', 'bad');
      return;
    }
    say('Confirm the transfer in your wallet.');
    const payload = {
      amount: sdk.CcdAmount.fromMicroCcd(BigInt(req.amount_micro_ccd)),
      toAddress: sdk.AccountAddress.fromBase58(req.payee),
      memo: new sdk.DataBlob(hexBytes(req.memo_hex).buffer),
    };
    const tx = await wallet.sendTransaction(req.buyer, sdk.AccountTransactionType.TransferWithMemo, payload);
    say('Sent. Waiting for the chain to finalize it. This usually takes about ten seconds; the page gives up after thirty.');
    const receipt = await post('/api/buy/confirm', { request_id: req.request_id, tx_hash: tx });
    show('approve-box', false);
    if (receipt.paid) {
      say('Paid and settled on testnet.', 'good');
    } else {
      say('Not settled: ' + receipt.problems.join(' '), 'bad');
    }
    $('receipt-link').href = receipt.explorer;
    $('receipt-link').textContent = 'Open the transaction on CCDExplorer';
    $('receipt-json').textContent = JSON.stringify(receipt, null, 2);
    show('receipt', true);
  }

  async function buy(ev) {
    ev.preventDefault();
    show('receipt', false);
    show('approve-box', false);
    say('Checking the seller on chain.');
    try {
      req = await post('/api/buy/prepare', {
        seller: $('seller').value, amount: $('amount').value, cap: $('cap').value,
        buyer: $('buyer').value, approver: $('approver').value,
      });
      $('decision').textContent = req.decision;
      if (req.decision === 'REFUSE') {
        say('Refused: ' + req.reasons.join(' '), 'bad');
        return;
      }
      if (req.decision === 'CANNOT VERIFY') {
        say('Cannot verify the seller right now, so do not pay. Try again in a minute. ' + req.reasons.join(' '), 'bad');
        return;
      }
      if (req.decision === 'PAY') {
        await send();
        return;
      }
      $('approval-text').textContent = req.approval_text;
      $('approver-name').textContent = req.approver;
      show('approve-box', true);
      say('Over your cap. The approver must sign this exact payment.');
    } catch (err) {
      say(err.message || String(err), 'bad');
    }
  }

  async function approve() {
    try {
      if (!wallet) {
        say('Connect your wallet first. The approver signs in the wallet.', 'bad');
        return;
      }
      if (!req.memo_hex) {
        say('Sign the approval in your wallet with the approver account.');
        const signature = await wallet.signMessage(req.approver, req.approval_text);
        const out = await post('/api/buy/approve', { request_id: req.request_id, approver: req.approver, signature });
        if (out.decision === 'REFUSE') {
          say('Approval refused: ' + out.reasons.join(' '), 'bad');
          return;
        }
        req = { ...req, ...out };
        $('approve').textContent = 'Send the approved payment';
      }
      await send();
    } catch (err) {
      say(err.message || String(err), 'bad');
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    $('connect').addEventListener('click', () => connect().catch((e) => say(e.message || String(e), 'bad')));
    $('buy-form').addEventListener('submit', buy);
    $('approve').addEventListener('click', approve);
  });
})();
