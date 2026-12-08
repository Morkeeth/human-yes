"""The wallet purchase flow without network: prepare, approve and confirm against recorded sellers."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import concordium_approval as ca
import concordium_trust as ct
import wallet_buy as wb
from test_concordium_trust import BUYER, TEST_APPROVER, gate

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
SIG = {'0': {'0': 'ab' * 64}}


def dry_run(buyer, payee, amount, memo_hex):
    return {'executed': True, 'sender': buyer, 'receiver': payee, 'amount_micro_ccd': str(amount), 'memo_hex': memo_hex}


class FakeChain:
    """Records what the wallet 'sent' and plays the node's finalized read back."""
    def __init__(self):
        self.sent = {}

    def send(self, tx, sender, receiver, amount, memo_hex, block_time='2026-12-08T12:01:00+00:00'):
        self.sent[tx] = {'finalized': True, 'reject': None, 'sender': sender, 'receiver': receiver,
                         'amount_micro_ccd': str(amount), 'memo_hex': memo_hex, 'block_time': block_time}

    def read(self, tx):
        return self.sent.get(tx, {'finalized': False, 'reject': None})


def _alias(address):
    """Another alias of the same account: change the last 3 bytes and re-encode with a fresh checksum."""
    import hashlib
    raw = bytearray(ca._decode(address))
    raw[30:33] = bytes([7, 7, 7])
    body = bytes(raw[:33])
    full = body + hashlib.sha256(hashlib.sha256(body).digest()).digest()[:4]
    n = int.from_bytes(full, 'big')
    out = ''
    while n:
        n, r = divmod(n, 58)
        out = ca.B58[r] + out
    return out


class WalletBuyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.chain = FakeChain()
        self.signed = []

        def verifier(approver, text, signature):
            self.signed.append((approver, text))
            return {'ok': approver == TEST_APPROVER and signature == SIG}

        self.buyer = wb.Buyer(receipts=self.tmp.name, check=gate(), dry_run=dry_run, verifier=verifier,
                              reader=self.chain.read, clock=lambda: NOW)

    def tearDown(self):
        self.buyer.store.close()
        self.tmp.cleanup()

    def test_within_cap_pays_and_confirms_from_the_chain(self):
        req = self.buyer.prepare('1346', '0.25', '1', BUYER)
        self.assertEqual(req['decision'], 'PAY')
        self.assertTrue(req['memo_hex'])
        self.chain.send('aa' * 32, BUYER, req['payee'], 250000, req['memo_hex'])
        receipt = self.buyer.confirm(req['request_id'], 'aa' * 32)
        self.assertTrue(receipt['paid'], receipt['problems'])
        saved = json.loads((Path(self.tmp.name) / f"{req['request_id']}.json").read_text())
        self.assertEqual(saved['tx'], 'aa' * 32)

    def test_a_different_amount_or_payee_on_chain_is_not_paid(self):
        req = self.buyer.prepare('1346', '0.25', '1', BUYER)
        self.chain.send('bb' * 32, BUYER, req['payee'], 250001, req['memo_hex'])
        self.assertFalse(self.buyer.confirm(req['request_id'], 'bb' * 32)['paid'])
        self.chain.send('cc' * 32, BUYER, TEST_APPROVER, 250000, req['memo_hex'])
        self.assertFalse(self.buyer.confirm(req['request_id'], 'cc' * 32)['paid'])

    def test_a_transfer_from_another_sender_or_memo_is_not_paid(self):
        req = self.buyer.prepare('1346', '0.25', '1', BUYER)
        self.chain.send('dd' * 32, TEST_APPROVER, req['payee'], 250000, req['memo_hex'])
        self.assertFalse(self.buyer.confirm(req['request_id'], 'dd' * 32)['paid'])
        self.chain.send('ee' * 32, BUYER, req['payee'], 250000, '00')
        self.assertFalse(self.buyer.confirm(req['request_id'], 'ee' * 32)['paid'])

    def test_unfinalized_transfer_is_not_paid(self):
        req = self.buyer.prepare('1346', '0.25', '1', BUYER)
        self.assertFalse(self.buyer.confirm(req['request_id'], 'ff' * 32)['paid'])

    def test_revoked_seller_is_refused_before_any_wallet_prompt(self):
        req = self.buyer.prepare('11', '0.25', '1', BUYER)
        self.assertEqual(req['decision'], 'REFUSE')
        self.assertNotIn('memo_hex', req)

    def test_over_cap_needs_a_named_approver_other_than_the_buyer(self):
        with self.assertRaises(wb.BuyError):
            self.buyer.prepare('1346', '1.5', '1', BUYER)
        with self.assertRaises(wb.BuyError):
            self.buyer.prepare('1346', '1.5', '1', BUYER, BUYER)

    def test_over_cap_holds_shows_the_payment_and_pays_after_the_approver_signs(self):
        req = self.buyer.prepare('1346', '1.5', '1', BUYER, TEST_APPROVER)
        self.assertEqual(req['decision'], 'HOLD FOR APPROVAL')
        self.assertNotIn('memo_hex', req)
        text = req['approval_text']
        for part in ('Amount: 1.5 CCD on testnet', 'ccd:testnet:1346', req['payee'], BUYER, req['payment_hash']):
            self.assertIn(part, text)
        with self.assertRaises(wb.BuyError):
            self.buyer.confirm(req['request_id'], 'aa' * 32)
        out = self.buyer.approve(req['request_id'], TEST_APPROVER, SIG)
        self.assertEqual(self.signed[-1], (TEST_APPROVER, text))
        memo = json.loads(bytes.fromhex(out['memo_hex'])[2:])
        self.assertEqual(memo['approval'], ca.approval_commitment(req['payment_hash'], SIG))
        self.chain.send('ab' * 32, BUYER, req['payee'], 1500000, out['memo_hex'])
        receipt = self.buyer.confirm(req['request_id'], 'ab' * 32)
        self.assertTrue(receipt['paid'], receipt['problems'])
        self.assertEqual(receipt['approval']['approver'], TEST_APPROVER)
        self.assertEqual(receipt['approval']['label'], ca.WALLET_APPROVER_LABEL)

    def test_a_transfer_that_lands_after_the_approval_expired_is_not_paid(self):
        req = self.buyer.prepare('1346', '1.5', '1', BUYER, TEST_APPROVER)
        out = self.buyer.approve(req['request_id'], TEST_APPROVER, SIG)
        self.chain.send('ac' * 32, BUYER, req['payee'], 1500000, out['memo_hex'], block_time='2026-12-08T12:10:01+00:00')
        receipt = self.buyer.confirm(req['request_id'], 'ac' * 32)
        self.assertFalse(receipt['paid'])
        self.assertIn('after the approval expired', ' '.join(receipt['problems']))

    def test_an_alias_of_the_buyer_cannot_be_the_approver(self):
        alias = ca.B58 and _alias(BUYER)
        self.assertTrue(ca.same_account(alias, BUYER))
        with self.assertRaises(wb.BuyError):
            self.buyer.prepare('1346', '1.5', '1', BUYER, alias)

    def test_signature_maps_with_non_canonical_or_repeated_indices_are_refused(self):
        req = self.buyer.prepare('1346', '1.5', '1', BUYER, TEST_APPROVER)
        for bad in ({'0': {'0': 'ab' * 64, '00': 'ab' * 64}}, {'00': {'0': 'ab' * 64}}, {'0': {' 0': 'ab' * 64}},
                    {'0': {'0': 'AB' * 64}}, {'0': {'0': 'ab' * 63}}, {}, 'x'):
            with self.assertRaises(wb.BuyError, msg=bad):
                self.buyer.approve(req['request_id'], TEST_APPROVER, bad)

    def test_two_concurrent_confirmations_count_only_one_transfer(self):
        import threading
        req = self.buyer.prepare('1346', '1.5', '1', BUYER, TEST_APPROVER)
        out = self.buyer.approve(req['request_id'], TEST_APPROVER, SIG)
        for tx in ('a1' * 32, 'a2' * 32):
            self.chain.send(tx, BUYER, req['payee'], 1500000, out['memo_hex'])
        results = []

        def run(tx):
            try:
                results.append(self.buyer.confirm(req['request_id'], tx)['paid'])
            except wb.BuyError:
                results.append('refused')
        ts = [threading.Thread(target=run, args=(tx,)) for tx in ('a1' * 32, 'a2' * 32)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(sorted(map(str, results)), ['True', 'refused'])

    def test_approval_expiry_is_given_to_the_page(self):
        req = self.buyer.prepare('1346', '1.5', '1', BUYER, TEST_APPROVER)
        self.assertEqual(req['expires_at'], '2026-12-08T12:10:00+00:00')

    def test_approving_twice_returns_the_same_memo_so_a_rejected_wallet_prompt_can_retry(self):
        req = self.buyer.prepare('1346', '1.5', '1', BUYER, TEST_APPROVER)
        first = self.buyer.approve(req['request_id'], TEST_APPROVER, SIG)
        second = self.buyer.approve(req['request_id'], TEST_APPROVER, SIG)
        self.assertEqual(first['memo_hex'], second['memo_hex'])

    def test_approval_works_from_another_server_thread(self):
        import threading
        req = self.buyer.prepare('1346', '1.5', '1', BUYER, TEST_APPROVER)
        out = {}

        def run():
            try:
                out['r'] = self.buyer.approve(req['request_id'], TEST_APPROVER, SIG)
            except Exception as exc:  # noqa: BLE001 - the test reports any failure
                out['r'] = exc
        t = threading.Thread(target=run)
        t.start()
        t.join()
        self.assertIsInstance(out['r'], dict, out['r'])
        self.assertTrue(out['r'].get('memo_hex'))

    def test_wrong_signer_or_bad_signature_is_refused(self):
        req = self.buyer.prepare('1346', '1.5', '1', BUYER, TEST_APPROVER)
        out = self.buyer.approve(req['request_id'], BUYER, SIG)
        self.assertEqual(out['decision'], 'REFUSE')
        self.assertIn('not from the approver', out['reasons'][0])
        self.assertEqual(self.buyer.approve(req['request_id'], TEST_APPROVER, {'0': {'0': 'cd' * 64}})['decision'], 'REFUSE')

    def test_an_approval_cannot_be_used_for_another_request(self):
        a = self.buyer.prepare('1346', '1.5', '1', BUYER, TEST_APPROVER)
        b = self.buyer.prepare('1346', '1.5', '1', BUYER, TEST_APPROVER)
        self.assertNotEqual(a['payment_hash'], b['payment_hash'])
        # The signature verifies only over request a's text, so request b refuses it.
        self.buyer.verifier = lambda approver, text, sig: {'ok': text == a['approval_text']}
        self.assertEqual(self.buyer.approve(b['request_id'], TEST_APPROVER, SIG)['decision'], 'REFUSE')

    def test_expired_approval_is_refused(self):
        req = self.buyer.prepare('1346', '1.5', '1', BUYER, TEST_APPROVER)
        self.buyer.clock = lambda: datetime(2026, 12, 8, 12, 11, tzinfo=timezone.utc)
        self.assertEqual(self.buyer.approve(req['request_id'], TEST_APPROVER, SIG)['decision'], 'REFUSE')

    def test_mainnet_or_bad_inputs_are_refused(self):
        for args in (('ccd:mainnet:843', '0.25', '1', BUYER), ('1346', '0', '1', BUYER),
                     ('1346', 'x', '1', BUYER), ('1346', '0.25', '1', 'not-an-account'),
                     ('1346', '0.25', '1', BUYER[:-1] + ('1' if BUYER[-1] != '1' else '2'))):
            with self.assertRaises(wb.BuyError):
                self.buyer.prepare(*args)


class OutageTests(unittest.TestCase):
    def test_registry_outage_reads_cannot_verify_not_refuse(self):
        self.assertEqual(wb._refusal(['Could not verify seller on testnet: OSError']), 'CANNOT VERIFY')
        self.assertEqual(wb._refusal(['The owner revoked this agent.']), 'REFUSE')


class ApprovalTextTests(unittest.TestCase):
    def test_text_names_every_bound_field_and_changes_with_any_of_them(self):
        p = ca.build_phone_payment(buyer=BUYER, payee=TEST_APPROVER, seller='ccd:testnet:1391',
                                   amount_micro_ccd=1_500_000, reason='x', request_id='r1',
                                   approval_nonce='ab' * 32, expires_at='2099-01-01T00:00:00+00:00')
        base = ca.approval_text(p)
        for k, v in (('amount_micro_ccd', '1500001'), ('payee', BUYER), ('request_id', 'r2'), ('approval_nonce', 'cd' * 32)):
            self.assertNotEqual(base, ca.approval_text({**p, k: v}), k)


class PageTests(unittest.TestCase):
    def test_buy_page_loads_only_same_origin_scripts(self):
        import app
        html = app.buy_page()
        self.assertNotIn('<script>', html)
        self.assertIn('script-src \'self\'', app.BUY_CSP)
        script_src = app.BUY_CSP.split('script-src')[1].split(';')[0]
        self.assertNotIn('unsafe-inline', script_src)
        self.assertNotIn("'unsafe-eval'", script_src)
        self.assertIn("default-src 'none'", app.READ_ONLY_CSP)
        self.assertNotIn('script-src', app.READ_ONLY_CSP)


if __name__ == '__main__':
    unittest.main()


class VaultTests(unittest.TestCase):
    """Vault mode with a recorded chain: the contract enforces the cap; the server checks what the chain logged."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.txs = {}
        self.view = {'ok': True, 'index': '7', 'module_ref': wb.VAULT_MODULE_REF, 'name': 'init_human_yes_cap',
                     'owner': BUYER, 'approver': TEST_APPROVER, 'cap_micro_ccd': '1000000', 'balance_micro_ccd': '5000000'}

        def vault(cmd, arg):
            if cmd == 'view':
                return self.view if arg == '7' else {'ok': False}
            return self.txs.get(arg, {'finalized': False})

        self.buyer = wb.Buyer(receipts=self.tmp.name, check=gate(), dry_run=dry_run, clock=lambda: NOW, vault=vault)

    def tearDown(self):
        self.buyer.store.close()
        self.tmp.cleanup()

    def paid_tx(self, tx, req, sender=BUYER, over=False, amount=None, to=None):
        amount = amount or req['amount_micro_ccd']
        to = to or req['payee']
        self.txs[tx] = {'finalized': True, 'type': 'update', 'sender': sender, 'events': [
            {'tag': 'Updated', 'contract_index': '7', 'receive_name': 'human_yes_cap.pay', 'events': [
                {'kind': 'Paid', 'to': to, 'amount_micro_ccd': amount, 'reference': req['params']['reference'],
                 'over_cap': over}]},
            {'tag': 'Transferred', 'from_index': '7', 'to': to, 'amount_micro_ccd': amount}]}

    def test_vault_index_is_normalized_and_vault_text_shows_no_expiry(self):
        req = self.buyer.prepare_vault('1346', '1.5', BUYER, '007')
        self.assertEqual(req['vault'], '7')
        self.assertNotIn('Expires', req['approval_text'])

    def test_cap_comes_from_the_vault_not_the_form(self):
        req = self.buyer.prepare_vault('1346', '0.25', BUYER, '7')
        self.assertEqual((req['decision'], req['cap_micro_ccd'], req['mode']), ('PAY', '1000000', 'vault'))
        self.assertEqual(req['params']['to'], req['payee'])

    def test_a_vault_owned_by_someone_else_or_another_contract_is_refused(self):
        with self.assertRaises(wb.BuyError):
            self.buyer.prepare_vault('1346', '0.25', TEST_APPROVER, '7')
        self.view['module_ref'] = 'ff' * 32
        with self.assertRaises(wb.BuyError):
            self.buyer.prepare_vault('1346', '0.25', BUYER, '7')

    def test_paid_only_when_the_chain_logged_this_exact_payment(self):
        req = self.buyer.prepare_vault('1346', '0.25', BUYER, '7')
        self.paid_tx('aa' * 32, req, amount='250001')
        self.assertFalse(self.buyer.confirm_vault(req['request_id'], 'aa' * 32)['paid'])
        self.paid_tx('bb' * 32, req, sender=TEST_APPROVER)
        self.assertFalse(self.buyer.confirm_vault(req['request_id'], 'bb' * 32)['paid'])
        self.paid_tx('cc' * 32, req)
        receipt = self.buyer.confirm_vault(req['request_id'], 'cc' * 32)
        self.assertTrue(receipt['paid'], receipt['problems'])
        self.assertEqual(receipt['cap_enforced_by'], 'chain')

    def test_over_cap_holds_with_the_vault_approver_and_binds_the_payment_hash(self):
        req = self.buyer.prepare_vault('1346', '1.5', BUYER, '7')
        self.assertEqual(req['decision'], 'HOLD FOR APPROVAL')
        self.assertEqual(req['approver'], TEST_APPROVER)
        self.assertEqual(req['params']['reference'], req['payment_hash'])
        self.paid_tx('dd' * 32, req, over=True)
        self.assertTrue(self.buyer.confirm_vault(req['request_id'], 'dd' * 32)['paid'])

    def test_a_chain_rejection_is_not_paid(self):
        req = self.buyer.prepare_vault('1346', '1.5', BUYER, '7')
        self.txs['ee' * 32] = {'finalized': True, 'type': 'failed', 'sender': BUYER, 'reject': {'tag': 'RejectedReceive'}}
        self.assertFalse(self.buyer.confirm_vault(req['request_id'], 'ee' * 32)['paid'])
