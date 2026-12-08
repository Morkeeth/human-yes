// Human Yes: buy from your own Concordium wallet on testnet.
// The server decides and verifies. This script only asks the wallet to sign what the server prepared.
// One action runs at a time, each action keeps its own request, and every wallet prompt is preceded by a testnet check.
(() => {
  const TESTNET = '4221332d34e1694168c2a0c0b3fd0f273809612cb13d000d5c2e00e85f50f796';
  const sdk = window.concordiumSDK;
  const $ = (id) => document.getElementById(id);
  const BUTTONS = ['connect', 'create-vault', 'approve', 'buy-submit'];
  let wallet = null;
  let req = null;
  let busy = false;
  let vaultConfig = null;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const micro = (ccd) => {
    const m = String(ccd).trim().match(/^(\d+)(?:\.(\d{1,6}))?$/);
    if (!m) throw new Error('Amounts are CCD with at most 6 decimals, like 0.25.');
    return (BigInt(m[1]) * 1000000n + BigInt((m[2] || '').padEnd(6, '0'))).toString();
  };
  const vaultMode = () => $('vault').value.trim() !== '';
  const hexBytes = (hex) => new Uint8Array(hex.match(/../g).map((h) => parseInt(h, 16)));

  const say = (text, kind = '') => {
    const el = $('status');
    el.textContent = text;
    el.className = 'status ' + kind;
  };
  const show = (id, on) => { $(id).hidden = !on; };

  // Runs one action at a time with every button disabled, so a second click cannot start a second payment.
  const guarded = (fn) => async (ev) => {
    if (ev) ev.preventDefault();
    if (busy) return;
    busy = true;
    BUTTONS.forEach((id) => { $(id).disabled = true; });
    try {
      await fn();
    } catch (err) {
      say(err.message || String(err), 'bad');
    } finally {
      busy = false;
      BUTTONS.forEach((id) => { $(id).disabled = false; });
    }
  };

  async function post(path, body) {
    const r = await fetch(path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
    const out = await r.json();
    if (!r.ok) throw new Error(out.error || 'Request failed');
    return out;
  }

  async function config() {
    vaultConfig = vaultConfig || await (await fetch('/api/vault/config')).json();
    return vaultConfig;
  }

  // Checked right before every wallet prompt: a wallet switched to another network must not sign.
  async function onTestnet() {
    if (!wallet) throw new Error('Connect your wallet first.');
    const chain = String(await wallet.getSelectedChain() || '').toLowerCase();
    if (chain !== TESTNET && chain !== 'ccd:' + TESTNET.slice(0, 32)) {
      throw new Error('Your wallet is not on Testnet. Switch it to Testnet, then start again.');
    }
  }

  async function waitTx(tx, what) {
    for (let i = 0; i < 20; i += 1) {
      const r = await post('/api/vault/tx', { tx_hash: tx });
      if (r.finalized) {
        if (r.reject) throw new Error(what + ' was rejected by the chain: ' + JSON.stringify(r.reject));
        return r;
      }
      await sleep(2000);
    }
    throw new Error(what + ' did not finalize in time.');
  }

  async function connect() {
    try {
      wallet = await window.concordiumHelpers.detectConcordiumProvider(2000);
    } catch {
      wallet = null;
      throw new Error('No Concordium wallet found. Install Concordium Wallet for Web, then reload this page.');
    }
    const accounts = await wallet.requestAccounts();
    await onTestnet();
    if (typeof wallet.on === 'function') {
      wallet.on('chainChanged', () => {
        req = null;
        show('approve-box', false);
        say('The wallet changed network. Prepared payments were cleared. Switch back to Testnet and start again.', 'bad');
      });
    }
    $('buyer').value = accounts[0] || '';
    if (accounts[1] && !$('approver').value) $('approver').value = accounts[1];
    $('accounts').textContent = accounts.length ? 'Connected: ' + accounts.join(', ') : 'The wallet connected no account.';
    say('Wallet connected. Pick a seller and an amount.');
  }

  async function finish(r, receipt) {
    show('approve-box', false);
    if (receipt.paid) {
      r.done = true;
      say(receipt.cap_enforced_by === 'chain' ? 'Paid from your vault and settled on testnet. The chain enforced the cap.'
        : 'Paid and settled on testnet.', 'good');
    } else {
      say('Not settled: ' + receipt.problems.join(' '), 'bad');
    }
    $('receipt-link').href = receipt.explorer;
    $('receipt-link').textContent = 'Open the transaction on CCDExplorer';
    $('receipt-json').textContent = JSON.stringify(receipt, null, 2);
    show('receipt', true);
  }

  // Sends at most once per request. A retry only re-checks the transaction already sent.
  async function sendOnce(r, confirmPath, sendFn) {
    if (r.done) throw new Error('This request is already paid. Start a new one.');
    if (!r.sent_tx) {
      // A wallet call that failed may still have broadcast, so a request gets one send attempt only.
      if (r.send_attempted) throw new Error('The wallet may already have sent this payment. Check its activity, then start a new request.');
      await onTestnet();
      if (r.expires_at && Date.now() > Date.parse(r.expires_at)) {
        throw new Error('The approval expired. Start again with a new request.');
      }
      say('Confirm the payment in your wallet, from the buyer account.');
      r.send_attempted = true;
      r.sent_tx = await sendFn();
    }
    say('Sent. Waiting for the chain to finalize it. This usually takes about ten seconds; the page gives up after thirty.');
    await finish(r, await post(confirmPath, { request_id: r.request_id, tx_hash: r.sent_tx }));
  }

  const sendTransfer = (r) => sendOnce(r, '/api/buy/confirm', () => wallet.sendTransaction(
    r.buyer, sdk.AccountTransactionType.TransferWithMemo, {
      amount: sdk.CcdAmount.fromMicroCcd(BigInt(r.amount_micro_ccd)),
      toAddress: sdk.AccountAddress.fromBase58(r.payee),
      memo: new sdk.DataBlob(hexBytes(r.memo_hex).buffer),
    }));

  async function vaultCall(r, account, entry) {
    const c = await config();
    await onTestnet();
    return wallet.sendTransaction(account, sdk.AccountTransactionType.Update, {
      amount: sdk.CcdAmount.zero(),
      address: sdk.ContractAddress.create(BigInt(r.vault)),
      receiveName: sdk.ReceiveName.fromString(c.contract + '.' + entry),
      maxContractExecutionEnergy: sdk.Energy.create(4000),
    }, r.params, { type: 'module', value: c.schema });
  }

  const payVault = (r) => sendOnce(r, '/api/vault/confirm', () => vaultCall(r, r.buyer, 'pay'));

  async function createVault() {
    const c = await config();
    await onTestnet();
    say('Confirm the vault creation in your wallet, from the buyer account.');
    const tx = await wallet.sendTransaction($('buyer').value, sdk.AccountTransactionType.InitContract, {
      amount: sdk.CcdAmount.fromMicroCcd(BigInt(micro($('deposit').value))),
      moduleRef: sdk.ModuleReference.fromHexString(c.module_ref),
      initName: sdk.ContractName.fromString(c.contract),
      maxContractExecutionEnergy: sdk.Energy.create(4000),
    }, { approver: $('approver').value.trim(), cap: micro($('cap').value) }, { type: 'module', value: c.schema });
    say('Creating the vault on chain.');
    await waitTx(tx, 'The vault creation');
    const v = await post('/api/vault/created', { tx_hash: tx });
    $('vault').value = v.vault;
    say('Vault ' + v.vault + ' holds ' + Number(v.balance_micro_ccd) / 1e6 + ' CCD. The chain now enforces a cap of '
      + Number(v.cap_micro_ccd) / 1e6 + ' CCD per payment, with ' + v.approver + ' as approver.', 'good');
  }

  async function buy() {
    show('receipt', false);
    show('approve-box', false);
    req = null;
    say('Checking the seller on chain.');
    const r = vaultMode()
      ? await post('/api/vault/prepare', { seller: $('seller').value, amount: $('amount').value, buyer: $('buyer').value, vault: $('vault').value })
      : await post('/api/buy/prepare', {
        seller: $('seller').value, amount: $('amount').value, cap: $('cap').value,
        buyer: $('buyer').value, approver: $('approver').value,
      });
    req = r;
    $('decision').textContent = r.decision;
    if (r.decision === 'REFUSE') {
      say('Refused: ' + r.reasons.join(' '), 'bad');
      return;
    }
    if (r.decision === 'CANNOT VERIFY') {
      say('Cannot verify the seller right now, so do not pay. Try again in a minute. ' + r.reasons.join(' '), 'bad');
      return;
    }
    if (r.decision === 'PAY') {
      if (!wallet) {
        say('PAY. Connect your wallet to send this payment.', 'bad');
        return;
      }
      await (r.mode === 'vault' ? payVault(r) : sendTransfer(r));
      return;
    }
    $('approval-text').textContent = r.approval_text;
    $('approver-name').textContent = r.approver;
    $('approve').textContent = r.mode === 'vault' ? 'Approve on chain as approver, then pay' : 'Sign as approver, then send';
    show('approve-box', true);
    say(r.mode === 'vault' ? 'Over the vault cap. The approver must approve this exact payment on chain.'
      : 'Over your cap. The approver must sign this exact payment.');
  }

  async function approve() {
    const r = req;
    if (!r || r.decision !== 'HOLD FOR APPROVAL') throw new Error('Nothing is waiting for approval.');
    if (r.mode === 'vault') {
      if (!r.approved_tx) {
        say('Confirm the approve transaction in your wallet, from the approver account.');
        const tx = await vaultCall(r, r.approver, 'approve');
        await waitTx(tx, 'The approval');
        r.approved_tx = tx;
        $('approve').textContent = 'Pay the approved amount from the vault';
      }
      await payVault(r);
      return;
    }
    if (!r.memo_hex) {
      await onTestnet();
      say('Sign the approval in your wallet with the approver account.');
      const signature = await wallet.signMessage(r.approver, r.approval_text);
      const out = await post('/api/buy/approve', { request_id: r.request_id, approver: r.approver, signature });
      if (out.decision === 'CANNOT VERIFY') {
        say('Cannot verify the seller now, so nothing was paid: ' + out.reasons.join(' '), 'bad');
        return;
      }
      if (out.decision === 'REFUSE') {
        say('Approval refused: ' + out.reasons.join(' '), 'bad');
        return;
      }
      Object.assign(r, out);
      $('approve').textContent = 'Send the approved payment';
    }
    await sendTransfer(r);
  }

  document.addEventListener('DOMContentLoaded', () => {
    $('connect').addEventListener('click', guarded(connect));
    $('buy-form').addEventListener('submit', guarded(buy));
    $('approve').addEventListener('click', guarded(approve));
    $('create-vault').addEventListener('click', guarded(createVault));
  });
})();
