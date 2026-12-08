// Human Yes: buy from your own Concordium wallet on testnet.
// The server decides and verifies. This script only asks the wallet to sign what the server prepared.
(() => {
  const TESTNET = '4221332d34e1694168c2a0c0b3fd0f273809612cb13d000d5c2e00e85f50f796';
  const sdk = window.concordiumSDK;
  const $ = (id) => document.getElementById(id);
  let wallet = null;
  let req = null;
  let vaultConfig = null;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const micro = (ccd) => {
    const m = String(ccd).trim().match(/^(\d+)(?:\.(\d{1,6}))?$/);
    if (!m) throw new Error('Amounts are CCD with at most 6 decimals, like 0.25.');
    return (BigInt(m[1]) * 1000000n + BigInt((m[2] || '').padEnd(6, '0'))).toString();
  };
  const vaultMode = () => $('vault').value.trim() !== '';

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

  async function sendVault(account, entry, params) {
    return wallet.sendTransaction(account, sdk.AccountTransactionType.Update, {
      amount: sdk.CcdAmount.zero(),
      address: sdk.ContractAddress.create(BigInt(req.vault)),
      receiveName: sdk.ReceiveName.fromString(vaultConfig.contract + '.' + entry),
      maxContractExecutionEnergy: sdk.Energy.create(4000),
    }, params, { type: 'module', value: vaultConfig.schema });
  }

  async function createVault() {
    if (!wallet) { say('Connect your wallet first.', 'bad'); return; }
    try {
      vaultConfig = vaultConfig || await (await fetch('/api/vault/config')).json();
      say('Confirm the vault creation in your wallet, from the buyer account.');
      const tx = await wallet.sendTransaction($('buyer').value, sdk.AccountTransactionType.InitContract, {
        amount: sdk.CcdAmount.fromMicroCcd(BigInt(micro($('deposit').value))),
        moduleRef: sdk.ModuleReference.fromHexString(vaultConfig.module_ref),
        initName: sdk.ContractName.fromString(vaultConfig.contract),
        maxContractExecutionEnergy: sdk.Energy.create(4000),
      }, { approver: $('approver').value.trim(), cap: micro($('cap').value) }, { type: 'module', value: vaultConfig.schema });
      say('Creating the vault on chain.');
      await waitTx(tx, 'The vault creation');
      const v = await post('/api/vault/created', { tx_hash: tx });
      $('vault').value = v.vault;
      say('Vault ' + v.vault + ' holds ' + Number(v.balance_micro_ccd) / 1e6 + ' CCD. The chain now enforces a cap of '
        + Number(v.cap_micro_ccd) / 1e6 + ' CCD per payment, with ' + v.approver + ' as approver.', 'good');
    } catch (err) {
      say(err.message || String(err), 'bad');
    }
  }

  async function payVault() {
    say('Confirm the vault payment in your wallet, from the buyer account.');
    const tx = await sendVault(req.buyer, 'pay', req.params);
    say('Sent. Waiting for the chain to finalize it.');
    await finish(await post('/api/vault/confirm', { request_id: req.request_id, tx_hash: tx }));
  }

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
    await finish(await post('/api/buy/confirm', { request_id: req.request_id, tx_hash: tx }));
  }

  async function finish(receipt) {
    show('approve-box', false);
    if (receipt.paid) {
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

  async function buy(ev) {
    ev.preventDefault();
    show('receipt', false);
    show('approve-box', false);
    say('Checking the seller on chain.');
    try {
      req = vaultMode()
        ? await post('/api/vault/prepare', { seller: $('seller').value, amount: $('amount').value, buyer: $('buyer').value, vault: $('vault').value })
        : await post('/api/buy/prepare', {
          seller: $('seller').value, amount: $('amount').value, cap: $('cap').value,
          buyer: $('buyer').value, approver: $('approver').value,
        });
      if (req.mode === 'vault') vaultConfig = vaultConfig || await (await fetch('/api/vault/config')).json();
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
        if (!wallet) { say('PAY. Connect your wallet to send this payment.', 'bad'); return; }
        await (req.mode === 'vault' ? payVault() : send());
        return;
      }
      $('approval-text').textContent = req.approval_text;
      $('approver-name').textContent = req.approver;
      show('approve-box', true);
      $('approve').textContent = req.mode === 'vault' ? 'Approve on chain as approver, then pay' : 'Sign as approver, then send';
      say(req.mode === 'vault' ? 'Over the vault cap. The approver must approve this exact payment on chain.'
        : 'Over your cap. The approver must sign this exact payment.');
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
      if (req.mode === 'vault') {
        if (!req.approved_tx) {
          say('Confirm the approve transaction in your wallet, from the approver account.');
          const tx = await sendVault(req.approver, 'approve', req.params);
          await waitTx(tx, 'The approval');
          req.approved_tx = tx;
          $('approve').textContent = 'Pay the approved amount from the vault';
        }
        await payVault();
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
    $('create-vault').addEventListener('click', createVault);
  });
})();
