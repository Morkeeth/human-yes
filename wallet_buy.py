"""A fresh purchase from the judge's own Concordium wallet, on testnet.

The page never decides. This module runs the same seller check and payment guard as the
command line, hands the wallet an exact transfer to sign, and then reads the finalized
transfer back from the chain before it calls the purchase paid.

  prepare: check the seller. Within the cap, dry-run the transfer from the buyer's account
           and return its memo. Over the cap, return the approval text for the approver.
  approve: verify the approver's wallet signature over that text, consume it once, and
           return the memo that commits to the signature.
  confirm: read the transaction the buyer's wallet sent and compare sender, payee, amount
           and memo with the prepared request. Write a receipt.

Holds no keys. Requests live in memory; a restart forgets unfinished requests.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import check as ck
import concordium_approval as ca
import concordium_trust as ct

ROOT = Path(__file__).parent
RECEIPTS = ROOT / 'receipts'
EXPLORER = 'https://ccdexplorer.io/testnet/transaction/'
ACCOUNT = re.compile(r'^[1-9A-HJ-NP-Za-km-z]{50}$')
TX = re.compile(r'^[0-9a-f]{64}$')
APPROVAL_MINUTES = 10
VAULT_HELPER = ROOT / 'concordium' / 'vault.mjs'
VAULT_MODULE_REF = 'addfe9174914f2a41a22c171e525e7cc6992816dc5908ab1149afeb62bccf42b'
VAULT_SCHEMA = (ROOT / 'contract' / 'concordium-out' / 'schema.b64').read_text().strip()


def vault_node(*args):
    import subprocess
    out = subprocess.run(['node', str(VAULT_HELPER), *args], capture_output=True, text=True, timeout=120, check=True)
    return json.loads(out.stdout)


class BuyError(ValueError):
    pass


def _refusal(reasons):
    # An outage is not a verdict on the seller: say so, as check.py does with exit code 3.
    return 'CANNOT VERIFY' if any(r.startswith('Could not verify') for r in reasons) else 'REFUSE'


def _seller_id(raw):
    raw = (raw or '').strip()
    if raw.isdigit():
        return f'ccd:testnet:{raw}'
    if ct.SELLER.fullmatch(raw):
        return raw
    raise BuyError('Seller must be a testnet token id, like 1391. Wallet purchases run on testnet only.')


REASONS = {
    'missing_signature': 'The wallet returned no signature.',
    'wrong_approver': 'The signature is not from the approver named for this payment.',
    'buyer_is_approver': 'The buyer cannot approve its own payment.',
    'wrong_payment': 'The signature covers a different payment.',
    'signature_failed': "The signature does not match the approver's keys on chain.",
    'expired': 'The approval expired. Start again.',
    'replay': 'This approval was already used. Start again with a new request.',
}


same_account = ca.same_account
signature_shape_ok = ca.signature_shape_ok
_base58check_ok = ca.base58check_ok


def _account(raw, what):
    raw = (raw or '').strip()
    if not ACCOUNT.match(raw) or not _base58check_ok(raw):
        raise BuyError(f'{what} must be a Concordium account address. Check that it was copied whole.')
    return raw


class Buyer:
    def __init__(self, receipts=RECEIPTS, check=None, dry_run=None, verifier=None, reader=None, clock=None,
                 vault=None):
        self.receipts = Path(receipts)
        self.check = check or ct.SellerCheck()
        self.dry_run = dry_run or ct.dry_run_transfer
        self.verifier = verifier or ct.wallet_signature_ok
        self.reader = reader or ct.read_wallet_transfer
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.vault = vault or vault_node
        self.requests = {}
        self.claims = {}
        self.lock = threading.Lock()
        # One connection shared by the server's request threads; approve_lock serializes its use.
        self.store = ca.ApprovalStore(str(self.receipts / 'approvals.db'), check_same_thread=False)
        self.approve_lock = threading.Lock()

    def _get(self, request_id):
        with self.lock:
            req = self.requests.get(request_id)
        if not req:
            raise BuyError('Unknown request. Start again from the form.')
        return req

    def prepare(self, seller, amount, cap, buyer, approver=''):
        seller = _seller_id(seller)
        try:
            amount_micro = ck.parse_ccd(str(amount), 'Amount')
            cap_micro = ck.parse_ccd(str(cap), 'Cap')
        except ValueError as exc:
            raise BuyError(str(exc)) from exc
        if amount_micro <= 0:
            raise BuyError('Amount must be more than zero.')
        buyer = _account(buyer, 'Buyer')
        request_id = 'hy-' + secrets.token_hex(6)
        base = {'request_id': request_id, 'seller': seller, 'buyer': buyer, 'network': 'testnet',
                'amount_micro_ccd': str(amount_micro), 'cap_micro_ccd': str(cap_micro)}
        if amount_micro <= cap_micro:
            rec = ct.pay_seller(request_id, seller, amount_micro, buyer, cap_micro, check=self.check, runner=self.dry_run)
            if rec['outcome'] != 'simulated':
                return {**base, 'decision': _refusal(rec['reasons']), 'reasons': rec['reasons']}
            req = {**base, 'decision': 'PAY', 'payee': rec['payment']['payee_expected'],
                   'memo_hex': rec['payment']['memo_expected_hex'], 'guard': rec, 'approval': None}
        else:
            approver = _account(approver, 'Approver')
            if same_account(approver, buyer):
                raise BuyError('The approver must be a different account from the buyer, not an alias of it.')
            v = self.check.check(seller)
            if not v.ok:
                return {**base, 'decision': _refusal(v.reasons), 'reasons': v.reasons}
            payment = ca.build_phone_payment(
                buyer=buyer, payee=ct.payee_of(v.agent), seller=seller, amount_micro_ccd=amount_micro,
                reason='over cap purchase', request_id=request_id,
                expires_at=(self.clock() + timedelta(minutes=APPROVAL_MINUTES)).replace(microsecond=0).isoformat())
            req = {**base, 'decision': 'HOLD FOR APPROVAL', 'payee': payment['payee'], 'approver': approver,
                   'payment': payment, 'payment_hash': ca.payment_hash(payment),
                   'approval_text': ca.approval_text(payment), 'memo_hex': None, 'approval': None}
        with self.lock:
            self.requests[request_id] = req
        return self.public(req)

    def approve(self, request_id, approver, signature):
        req = self._get(request_id)
        if req['decision'] != 'HOLD FOR APPROVAL':
            raise BuyError('This request does not need approval.')
        if req['memo_hex']:
            return self.public(req)  # already approved; the buyer can retry the send
        if not signature_shape_ok(signature):
            raise BuyError('The wallet returned no valid signature.')
        approval = {'method': 'wallet_approver', 'store': self.store, 'allowed_approver': req['approver'],
                    'signature_verifier': self.verifier,
                    'payment': {'approval_nonce': req['payment']['approval_nonce'],
                                'expires_at': req['payment']['expires_at']},
                    'presentation': {'approver': approver, 'signature': signature,
                                     'payment_hash': req['payment_hash']}}
        with self.approve_lock:
            if req['memo_hex']:
                return self.public(req)
            rec = ct.pay_seller(request_id, req['seller'], int(req['amount_micro_ccd']), req['buyer'],
                                int(req['cap_micro_ccd']), check=self.check, runner=self.dry_run,
                                approval=approval, clock=self.clock())
            return self._approved(req, rec, approver, signature)

    def _approved(self, req, rec, approver, signature):
        if rec['outcome'] != 'simulated':
            reasons = [REASONS.get(r, r) for r in rec['reasons']]
            req['last_refusal'] = reasons
            return {**self.public(req), 'decision': _refusal(rec['reasons']), 'reasons': reasons}
        if rec['payment']['payee_expected'] != req['payee']:
            raise BuyError('The seller changed its payee after the approval text was shown. Start again.')
        req.update(memo_hex=rec['payment']['memo_expected_hex'], guard=rec,
                   approval={'approver': approver, 'signature': signature, 'payment_hash': req['payment_hash'],
                             'commitment': ca.approval_commitment(req['payment_hash'], signature),
                             'label': ca.WALLET_APPROVER_LABEL})
        return self.public(req)

    def confirm(self, request_id, tx_hash):
        # One confirmation per request at a time, so two transfers cannot both be counted for one approval.
        with self._claim(request_id):
            return self._confirm(request_id, tx_hash)

    def _claim(self, request_id):
        with self.lock:
            return self.claims.setdefault(request_id, threading.Lock())

    def _confirm(self, request_id, tx_hash):
        req = self._get(request_id)
        if not req['memo_hex']:
            raise BuyError('Nothing to confirm yet: the payment is not ready to send.')
        tx_hash = (tx_hash or '').strip().lower()
        if not TX.match(tx_hash):
            raise BuyError('Transaction hash must be 64 hex characters.')
        if req.get('receipt'):
            if req['receipt']['tx'] == tx_hash:
                return req['receipt']
            raise BuyError('This request is already paid by another transaction.')
        res = self.reader(tx_hash)
        problems = []
        if not res.get('finalized'):
            problems.append('The transfer is not finalized yet.')
        if res.get('reject'):
            problems.append('Chain rejected the transfer: ' + str(res['reject'])[:200])
        for field_, want in (('sender', req['buyer']), ('receiver', req['payee']),
                             ('amount_micro_ccd', req['amount_micro_ccd']), ('memo_hex', req['memo_hex'])):
            if res.get('finalized') and not res.get('reject') and res.get(field_) != want:
                problems.append(f'Chain reports a different {field_} than this request.')
        if req.get('payment') and res.get('finalized') and not res.get('reject'):
            bt = res.get('block_time')
            if not bt:
                problems.append('Could not read the block time to check the approval expiry.')
            elif ca._parse_time(bt) > ca._parse_time(req['payment']['expires_at']):
                problems.append('The transfer landed after the approval expired.')
        paid = not problems
        receipt = {
            'format': 'humanyes.wallet.purchase/1', 'network': 'testnet', 'paid': paid,
            'request_id': request_id, 'seller': req['seller'], 'buyer': req['buyer'], 'payee': req['payee'],
            'amount_micro_ccd': req['amount_micro_ccd'], 'cap_micro_ccd': req['cap_micro_ccd'],
            'decision': req['decision'], 'memo_hex': req['memo_hex'], 'tx': tx_hash,
            'explorer': EXPLORER + tx_hash, 'chain': res, 'problems': problems,
            'evidence_seal': (req['guard'].get('evidence') or {}).get('seal_sha256'),
            'confirmed_at': self.clock().isoformat(),
        }
        if req['approval']:
            receipt['approval'] = {**req['approval'], 'approval_text': req['approval_text'],
                                   'payment': {k: req['payment'][k] for k in ca.HASH_FIELDS}}
        if paid:
            self.receipts.mkdir(parents=True, exist_ok=True)
            path = self.receipts / f'{request_id}.json'
            path.write_text(json.dumps(receipt, indent=2) + '\n')
            receipt['saved_to'] = str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
            req['receipt'] = receipt
        return receipt

    # Vault mode: the cap lives in the human_yes_cap contract, so the chain enforces it.

    def vault_info(self, index):
        index = str(index or '').strip()
        if not index.isdigit():
            raise BuyError('Vault must be a contract index.')
        index = str(int(index))
        v = self.vault('view', index)
        if not v.get('ok') or v.get('module_ref') != VAULT_MODULE_REF or v.get('name') != 'init_human_yes_cap':
            raise BuyError('That contract is not a Human Yes vault.')
        return v

    def vault_created(self, tx_hash):
        tx_hash = (tx_hash or '').strip().lower()
        if not TX.match(tx_hash):
            raise BuyError('Transaction hash must be 64 hex characters.')
        r = self.vault('read', tx_hash)
        if not r.get('finalized'):
            raise BuyError('The vault transaction is not finalized yet. Try again in a few seconds.')
        if r.get('type') != 'initContract' or r.get('module_ref') != VAULT_MODULE_REF:
            raise BuyError('That transaction did not create a Human Yes vault: ' + str(r.get('reject') or r.get('type')))
        v = self.vault_info(r['contract_index'])
        if v['owner'] != r['sender']:
            raise BuyError('The vault owner does not match the account that created it.')
        return {'vault': r['contract_index'], 'owner': v['owner'], 'approver': v['approver'],
                'cap_micro_ccd': v['cap_micro_ccd'], 'balance_micro_ccd': v['balance_micro_ccd'], 'tx': tx_hash}

    def vault_tx(self, tx_hash):
        """Whether a vault transaction finalized, and whether the chain rejected it."""
        tx_hash = (tx_hash or '').strip().lower()
        if not TX.match(tx_hash):
            raise BuyError('Transaction hash must be 64 hex characters.')
        r = self.vault('read', tx_hash)
        return {'finalized': bool(r.get('finalized')), 'reject': r.get('reject'), 'sender': r.get('sender')}

    def prepare_vault(self, seller, amount, buyer, vault_index):
        seller = _seller_id(seller)
        try:
            amount_micro = ck.parse_ccd(str(amount), 'Amount')
        except ValueError as exc:
            raise BuyError(str(exc)) from exc
        if amount_micro <= 0:
            raise BuyError('Amount must be more than zero.')
        buyer = _account(buyer, 'Buyer')
        v = self.vault_info(vault_index)
        if not same_account(v['owner'], buyer):
            raise BuyError('This vault belongs to another account. Pay from the account that created it.')
        cap_micro = int(v['cap_micro_ccd'])
        request_id = 'hy-' + secrets.token_hex(6)
        base = {'request_id': request_id, 'seller': seller, 'buyer': buyer, 'network': 'testnet', 'mode': 'vault',
                'vault': str(int(v['index'])), 'amount_micro_ccd': str(amount_micro), 'cap_micro_ccd': str(cap_micro)}
        verdict = self.check.check(seller)
        ev = ct.evidence_file(request_id, seller, amount_micro, 'agent payment', verdict, request_state='checked')
        if not verdict.ok:
            return {**base, 'decision': _refusal(verdict.reasons), 'reasons': verdict.reasons}
        payee = ct.payee_of(verdict.agent)
        req = {**base, 'payee': payee, 'guard': {'evidence': ev}, 'approval': None, 'memo_hex': None}
        if amount_micro <= cap_micro:
            req.update(decision='PAY', reference=ev['seal_sha256'])
        else:
            payment = ca.build_phone_payment(
                buyer=buyer, payee=payee, seller=seller, amount_micro_ccd=amount_micro, reason='over cap vault purchase',
                request_id=request_id,
                expires_at=(self.clock() + timedelta(minutes=APPROVAL_MINUTES)).replace(microsecond=0).isoformat())
            ph = ca.payment_hash(payment)
            # The vault contract does not check expiry, so its approval text does not show one.
            text = '\n'.join(line for line in ca.approval_text(payment).split('\n') if not line.startswith('Expires:'))
            req.update(decision='HOLD FOR APPROVAL', approver=v['approver'], payment=payment, payment_hash=ph,
                       reference=ph, approval_text=text + '\nApprove by sending the vault approve transaction.')
        req['params'] = {'to': payee, 'amount': str(amount_micro), 'reference': req['reference']}
        with self.lock:
            self.requests[request_id] = req
        return self.public(req)

    def confirm_vault(self, request_id, tx_hash):
        with self._claim(request_id):
            return self._confirm_vault(request_id, tx_hash)

    def _confirm_vault(self, request_id, tx_hash):
        req = self._get(request_id)
        if req.get('mode') != 'vault' or req['decision'] not in ('PAY', 'HOLD FOR APPROVAL'):
            raise BuyError('This request is not a vault payment.')
        tx_hash = (tx_hash or '').strip().lower()
        if not TX.match(tx_hash):
            raise BuyError('Transaction hash must be 64 hex characters.')
        if req.get('receipt'):
            if req['receipt']['tx'] == tx_hash:
                return req['receipt']
            raise BuyError('This request is already paid by another transaction.')
        r = self.vault('read', tx_hash)
        over = int(req['amount_micro_ccd']) > int(req['cap_micro_ccd'])
        want = {'to': req['payee'], 'amount_micro_ccd': req['amount_micro_ccd'], 'reference': req['reference']}
        problems = []
        if not r.get('finalized'):
            problems.append('The transaction is not finalized yet.')
        elif r.get('reject'):
            problems.append('Chain rejected the vault payment: ' + json.dumps(r['reject'])[:200])
        else:
            events = r.get('events') or []
            paid = [x for e in events if e.get('tag') == 'Updated' and e.get('contract_index') == req['vault']
                    and e.get('receive_name') == 'human_yes_cap.pay' for x in e.get('events', [])
                    if x.get('kind') == 'Paid']
            moved = [e for e in events if e.get('tag') == 'Transferred' and e.get('from_index') == req['vault']
                     and e.get('to') == req['payee'] and e.get('amount_micro_ccd') == req['amount_micro_ccd']]
            if not same_account(r.get('sender') or '', req['buyer']):
                problems.append('The vault payment was sent by another account.')
            if not any({k: x.get(k) for k in want} == want and x.get('over_cap') == over for x in paid):
                problems.append('The vault did not log this exact payment.')
            if not moved:
                problems.append('The vault did not transfer this amount to the payee.')
        receipt = {
            'format': 'humanyes.vault.purchase/1', 'network': 'testnet', 'paid': not problems,
            'request_id': request_id, 'vault': req['vault'], 'vault_module_ref': VAULT_MODULE_REF,
            'seller': req['seller'], 'buyer': req['buyer'], 'payee': req['payee'],
            'amount_micro_ccd': req['amount_micro_ccd'], 'cap_micro_ccd': req['cap_micro_ccd'],
            'decision': req['decision'], 'reference': req['reference'], 'cap_enforced_by': 'chain',
            'tx': tx_hash, 'explorer': EXPLORER + tx_hash, 'chain': r, 'problems': problems,
            'evidence_seal': req['guard']['evidence']['seal_sha256'], 'confirmed_at': self.clock().isoformat(),
        }
        if over:
            receipt['approval'] = {'approver': req['approver'], 'approval_text': req['approval_text'],
                                   'payment': {k: req['payment'][k] for k in ca.HASH_FIELDS},
                                   'how': 'The approver sent the vault approve transaction for this reference.'}
        if not problems:
            self.receipts.mkdir(parents=True, exist_ok=True)
            path = self.receipts / f'{request_id}.json'
            path.write_text(json.dumps(receipt, indent=2) + '\n')
            receipt['saved_to'] = str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
            req['receipt'] = receipt
        return receipt

    @staticmethod
    def public(req):
        keys = ('request_id', 'decision', 'seller', 'buyer', 'payee', 'amount_micro_ccd', 'cap_micro_ccd',
                'memo_hex', 'approver', 'approval_text', 'payment_hash', 'mode', 'vault', 'params')
        if req.get('payment') and req.get('mode') != 'vault':
            out_expires = req['payment']['expires_at']
        else:
            out_expires = None
        out = {k: req[k] for k in keys if req.get(k) is not None}
        if out_expires:
            out['expires_at'] = out_expires
        out['reasons'] = req.get('reasons', [])
        if req.get('approval'):
            out['approved_by'] = req['approval']['approver']
        return out
