"""Offline tests for check.py: verdicts, inputs, payee identity, fail-closed and escaping."""
import json
import re
import unittest
from html import unescape
from unittest.mock import Mock

import check as ck

OWNER = '4feUwnLc2VwcUi3ra7itkiEA6jQ9BPmCcLBZ5UF1mERii7LFBD'
WALLET = '3dt3UMPzRASZndjmKpSWgCP2HhmoxZrgs8FDPtZjNHZzj13hhB'


def agent(**kw):
    a = {'token_id': '1391', 'token_id_u64': 1391, 'token_address': 'JyP9VyutM5xqvktMPE7Zf',
         'owner_account': OWNER, 'agent_wallet': OWNER, 'status': 'Active',
         'agent_uri': 'https://example.org/card.json'}
    a.update(kw)
    return a


class FakeRegistry:
    def __init__(self, agent_record, badge_valid=True, issues=None, fail=None, anchor_match=None):
        self.agent, self.badge_valid, self.issues, self.fail = agent_record, badge_valid, issues or [], fail
        self.anchor_match = anchor_match
        self.calls = []

    def call(self, tool, args):
        self.calls.append((tool, args))
        if self.fail == tool:
            raise ck.Unreachable('The Concordium Agent Registry is busy or down (test). Try again in a minute.')
        if tool in ('agent_of', 'agent_by_token_address'):
            return self.agent
        if tool == 'check_badge':
            return {'badge_valid': self.badge_valid, 'issues': self.issues}
        if tool == 'verify_agent_card':
            if self.anchor_match is None:
                raise AssertionError('anchor checked when the badge was not simply missing')
            return {'match': self.anchor_match}
        raise AssertionError(tool)


def person(ip=0, threshold=2, revokers=3):
    def read(account, network):
        return {'credentials': [{'type': 'normal', 'ip_identity': ip, 'revocation_threshold': threshold,
                                 'revokers': {str(i): 'x' for i in range(1, revokers + 1)}}]}
    return read


class Verdicts(unittest.TestCase):
    def run_check(self, seller='1391', amount=250_000, cap=1_000_000, registry=None, identity=None, network='testnet'):
        return ck.check_seller(seller, network, amount, cap, registry or FakeRegistry(agent()),
                               identity or person())

    def test_pay_within_cap(self):
        rep = self.run_check()
        self.assertEqual(rep.verdict, ck.PAY)
        self.assertEqual(ck.EXIT[rep.verdict], 0)
        self.assertIn('does not prove the seller is honest', rep.summary)

    def test_no_amount_does_not_claim_an_amount(self):
        rep = self.run_check(amount=0)
        self.assertEqual(rep.verdict, ck.PAY)
        self.assertNotIn('0 CCD', rep.summary)

    def test_cap_is_inclusive(self):
        self.assertEqual(self.run_check(amount=1_000_000).verdict, ck.PAY)

    def test_over_cap_holds(self):
        rep = self.run_check(amount=1_000_001)
        self.assertEqual(rep.verdict, ck.HOLD)
        self.assertEqual(ck.EXIT[rep.verdict], 2)

    def test_revoked_refuses_even_under_cap(self):
        rep = self.run_check(registry=FakeRegistry(agent(status='Revoked', revocation_reason='retired')))
        self.assertEqual(rep.verdict, ck.REFUSE)
        self.assertIn('retired', rep.summary)

    def test_failed_seller_skips_identity_reads(self):
        def never(account, network):
            raise AssertionError('identity read after a failed check')
        rep = self.run_check(registry=FakeRegistry(agent(status='Revoked')), identity=never)
        self.assertEqual(rep.verdict, ck.REFUSE)
        self.assertEqual([c.ok for c in rep.checks], [False, True, None, None])

    def test_revoked_refuses_over_cap_not_hold(self):
        rep = self.run_check(amount=5_000_000, registry=FakeRegistry(agent(status='Revoked')))
        self.assertEqual(rep.verdict, ck.REFUSE)

    def test_unregistered_refuses(self):
        self.assertEqual(self.run_check(registry=FakeRegistry(None)).verdict, ck.REFUSE)

    def test_bad_badge_refuses(self):
        reg = FakeRegistry(agent(), badge_valid=False,
                           issues=[{'severity': 'error', 'message': 'card URL did not return HTTP 200'}])
        rep = self.run_check(registry=reg)
        self.assertEqual(rep.verdict, ck.REFUSE)
        self.assertIn('HTTP 200', rep.summary)

    def test_threshold_below_two_refuses(self):
        # Concordium documents a minimum of two of three privacy guardians.
        self.assertEqual(self.run_check(identity=person(threshold=1, revokers=3)).verdict, ck.REFUSE)

    def test_threshold_revokers_cannot_meet_refuses(self):
        self.assertEqual(self.run_check(identity=person(threshold=3, revokers=2)).verdict, ck.REFUSE)

    def test_native_agent_without_badge_passes_when_card_matches_anchor(self):
        no_badge = [{'severity': 'error', 'message': 'card carries no Concordium badge, neither the A2A extension'}]
        rep = self.run_check(registry=FakeRegistry(agent(), badge_valid=False, issues=no_badge, anchor_match=True))
        self.assertEqual(rep.verdict, ck.PAY)
        self.assertIn('do not need', rep.checks[1].detail)

    def test_no_badge_and_changed_card_refuses(self):
        no_badge = [{'severity': 'error', 'message': 'card carries no Concordium badge'}]
        rep = self.run_check(registry=FakeRegistry(agent(), badge_valid=False, issues=no_badge, anchor_match=False))
        self.assertEqual(rep.verdict, ck.REFUSE)

    def test_wrong_badge_refuses_without_anchor_fallback(self):
        wrong = [{'severity': 'error', 'message': 'badge short form does not match the on-chain token address'}]
        rep = self.run_check(registry=FakeRegistry(agent(), badge_valid=False, issues=wrong))
        self.assertEqual(rep.verdict, ck.REFUSE)

    def test_owner_without_identity_provider_refuses(self):
        rep = self.run_check(identity=person(ip=None))
        self.assertEqual(rep.verdict, ck.REFUSE)

    def test_separate_payee_wallet_is_checked(self):
        seen = []

        def read(account, network):
            seen.append(account)
            return person(threshold=1 if account == WALLET else 2)(account, network)
        rep = self.run_check(registry=FakeRegistry(agent(agent_wallet=WALLET)), identity=read)
        self.assertEqual(seen, [OWNER, WALLET])
        self.assertEqual(rep.payee, WALLET)
        self.assertEqual(rep.verdict, ck.REFUSE)
        self.assertIn(WALLET, rep.summary)

    def test_registry_down_cannot_verify(self):
        rep = self.run_check(registry=FakeRegistry(agent(), fail='check_badge'))
        self.assertEqual(rep.verdict, ck.UNKNOWN)
        self.assertEqual(ck.EXIT[rep.verdict], 3)
        self.assertIn('Do not pay', rep.summary)

    def test_empty_registry_answer_is_unreachable_not_a_crash(self):
        import io
        from unittest import mock

        class Body(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        with mock.patch.object(ck.urllib.request, 'urlopen', lambda *a, **k: Body(b'{"result": {"content": []}}')):
            with self.assertRaises(ck.Unreachable):
                ck.Registry(tries=1, sleep=lambda s: None).call('get_agent', {})

    def test_registry_tool_error_or_bad_record_cannot_verify_and_null_refuses(self):
        class Reg:
            def __init__(self, answer):
                self.answer = answer

            def call(self, tool, args):
                return self.answer
        for answer in ({}, [], 'x'):
            rep = self.run_check(registry=Reg(answer))
            self.assertEqual(rep.verdict, ck.UNKNOWN, answer)
        rep = self.run_check(registry=Reg(None))
        self.assertEqual(rep.verdict, ck.REFUSE)

    def test_a_tool_error_from_any_registry_call_is_an_outage(self):
        import io
        from unittest import mock

        class Body(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        err = b'{"result": {"isError": true, "content": [{"type": "text", "text": "timeout"}]}}'
        with mock.patch.object(ck.urllib.request, 'urlopen', lambda *a, **k: Body(err)):
            for tool in ('agent_of', 'check_badge', 'verify_agent_card'):
                with self.assertRaises(ck.Unreachable, msg=tool):
                    ck.Registry(tries=1, sleep=lambda s: None).call(tool, {})

    def test_badge_outage_cannot_verify(self):
        class Reg(FakeRegistry):
            def call(self, tool, args):
                if tool == 'check_badge':
                    raise ck.Unreachable('down')
                return super().call(tool, args)
        rep = self.run_check(registry=Reg(agent()))
        self.assertEqual(rep.verdict, ck.UNKNOWN)

    def test_unreadable_badge_or_missing_status_cannot_verify(self):
        class Reg(FakeRegistry):
            def __init__(self, a, badge):
                super().__init__(a)
                self.badge = badge

            def call(self, tool, args):
                if tool == 'check_badge':
                    return self.badge
                return super().call(tool, args)
        for badge in (None, {}, [], {'agent_uri': 'x'}):
            self.assertEqual(self.run_check(registry=Reg(agent(), badge)).verdict, ck.UNKNOWN, badge)
        no_status = agent()
        no_status.pop('status')
        self.assertEqual(self.run_check(registry=FakeRegistry(no_status)).verdict, ck.UNKNOWN)
        for bad in (None, {}, '', 3):
            self.assertEqual(self.run_check(registry=FakeRegistry(agent(status=bad))).verdict, ck.UNKNOWN, bad)

    def test_node_down_cannot_verify(self):
        def down(account, network):
            raise ck.Unreachable('The public testnet node did not answer the identity read. Try again.')
        self.assertEqual(self.run_check(identity=down).verdict, ck.UNKNOWN)

    def test_malformed_answer_cannot_verify(self):
        self.assertEqual(self.run_check(registry=FakeRegistry({'status': 'Active'})).verdict, ck.UNKNOWN)


class Inputs(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(ck.parse_seller('1700', 'testnet'), ('testnet', 'agent_of', {'token_id': 1700}))
        self.assertEqual(ck.parse_seller('ccd:mainnet:5', 'testnet'), ('mainnet', 'agent_of', {'token_id': 5}))
        self.assertEqual(ck.parse_seller(' JyP9Wyvf6eH86fGqyhfK4 ', 'testnet'),
                         ('testnet', 'agent_by_token_address', {'token_address': 'JyP9Wyvf6eH86fGqyhfK4'}))

    def test_rejects_junk(self):
        for bad in ('', 'ccd:devnet:1', '<script>', '0OIl0OIl0OIl0OIl', '1' * 41):
            with self.assertRaises(ValueError):
                ck.parse_seller(bad, 'testnet')

    def test_network_follows_ccd_ref(self):
        reg = FakeRegistry(agent())
        rep = ck.check_seller('ccd:mainnet:1391', 'testnet', 0, 1, reg, person())
        self.assertEqual(rep.network, 'mainnet')
        self.assertTrue(all(args['network'] == 'mainnet' for _, args in reg.calls))

    def test_unknown_network_refuses_without_calls(self):
        reg = FakeRegistry(agent())
        self.assertEqual(ck.check_seller('1', 'devnet', 0, 1, reg, person()).verdict, ck.REFUSE)
        self.assertEqual(reg.calls, [])

    def test_ccd_amounts(self):
        self.assertEqual(ck.parse_ccd('0.25', 'Amount'), 250_000)
        self.assertEqual(ck.parse_ccd('1', 'Cap'), 1_000_000)
        self.assertEqual(ck.ccd(1_500_000), '1.5')
        self.assertEqual(ck.ccd(2_000_000), '2')
        for bad in ('-1', 'abc', '0.0000001', 'NaN'):
            with self.assertRaises(ValueError):
                ck.parse_ccd(bad, 'Amount')


class RegistryRetry(unittest.TestCase):
    def test_busy_registry_raises_unreachable_after_retries(self):
        reg = ck.Registry(url='http://127.0.0.1:9/mcp', tries=2, sleep=lambda s: None)
        with self.assertRaises(ck.Unreachable) as e:
            reg.call('agent_of', {'network': 'testnet', 'token_id': 1})
        self.assertIn('Try again', str(e.exception))


class Output(unittest.TestCase):
    def test_json_report_round_trips(self):
        rep = ck.check_seller('1391', 'testnet', 0, 1, FakeRegistry(agent()), person())
        data = json.loads(json.dumps(rep.to_json()))
        self.assertEqual(data['verdict'], ck.PAY)
        self.assertEqual(len(data['checks']), 4)



class Page(unittest.TestCase):
    def test_registry_strings_are_escaped(self):
        import app
        payload = '"><img src=x onerror="fetch(1)">'
        rep = ck.check_seller('1391', 'testnet', 0, 1, FakeRegistry(agent(agent_uri=payload)), person())
        html = app.page({'seller': '"><script>alert(1)</script>'}, rep)
        self.assertNotIn('<img', html)
        self.assertNotIn('<script', html)
        self.assertIn('&lt;img', html)

    def test_page_says_what_and_who_and_has_no_script(self):
        import app
        html = app.page({})
        self.assertIn('Check who your agent is paying.', html)
        self.assertIn('For teams that let AI agents buy', html)
        self.assertNotIn('<script', html)

    def test_check_form_prefills_the_example_and_preserves_input(self):
        import app
        self.assertIn('id="seller" name="seller" value="1391"', app.page({}))
        self.assertIn('id="seller" name="seller" value="1392"', app.page({"seller": "1392"}))

    def test_hold_links_to_the_approval_proof(self):
        import app
        rep = ck.check_seller('1391', 'testnet', 2_000_000, 1_000_000, FakeRegistry(agent()), person())
        self.assertIn('signed approval on testnet', app.result_html(rep))

    def test_bad_amount_refuses_without_lookup(self):
        import app
        rep = app.run({'seller': '1391', 'amount': 'lots'})
        self.assertEqual(rep.verdict, ck.REFUSE)

    def test_first_screen_offers_requests_as_buttons(self):
        import app
        html = app.page({})
        self.assertEqual(html.count('<a class="option'), 4)
        self.assertIn('href="/?seller=1391&amp;network=testnet&amp;amount=1.5&amp;cap=1"', html)
        self.assertIn('<details class="more"><summary>Check another seller</summary>', html)

    def test_each_verdict_has_one_recommended_next_step(self):
        import app
        hold = ck.check_seller('1391', 'testnet', 1_500_000, 1_000_000, FakeRegistry(agent()), person())
        q = {'seller': '1391', 'network': 'testnet', 'amount': '1.5', 'cap': '1'}
        html = app.page(q, hold)
        self.assertEqual(html.count('class="option rec"'), 1)
        self.assertIn('href="/approve?seller=1391&amp;network=testnet&amp;amount=1.5&amp;cap=1"', html)
        ok = ck.check_seller('1391', 'testnet', 250_000, 1_000_000, FakeRegistry(agent()), person())
        self.assertIn('href="/proof#paid"', app.page({**q, 'amount': '0.25'}, ok))

    def test_approve_screen_names_the_payment_and_has_no_script(self):
        import app
        hold = ck.check_seller('1391', 'testnet', 1_500_000, 1_000_000, FakeRegistry(agent()), person())
        q = {'seller': '1391', 'network': 'testnet', 'amount': '1.5', 'cap': '1'}
        html = app.approve_page(q, hold)
        self.assertIn('Approve 1.5 CCD to seller 1391?', html)
        self.assertIn(hold.payee, html)
        self.assertIn('href="/proof#approval"', html)
        self.assertIn('answer=no', html)
        self.assertNotIn('<script', html)
        self.assertIn('Refused', app.approve_page({**q, 'answer': 'no'}, hold))
        ok = ck.check_seller('1391', 'testnet', 250_000, 1_000_000, FakeRegistry(agent()), person())
        self.assertIn('No approval needed.', app.approve_page({**q, 'amount': '0.25'}, ok))

    def test_proof_screen_reads_the_saved_receipts(self):
        import app
        run = json.loads(app.PROOF_RUN.read_text())
        appr = json.loads(app.PROOF_APPROVAL.read_text())
        html = app.proof_page()
        for step in run['steps'].values():
            if step.get('explorer'):
                self.assertIn(step['explorer'], html)
        self.assertIn(appr['explorer'], html)
        self.assertIn(appr['payment']['approval_nonce'], html)
        self.assertIn('TEST APPROVER: script-held key, not a real person', html)
        self.assertIn('22 Nov 2026', html)
        for anchor in ('id="paid"', 'id="approved"', 'id="refused"', 'id="approval"'):
            self.assertIn(anchor, html)
        self.assertNotIn('<script', html)

    def test_query_values_are_escaped_on_new_screens(self):
        import app
        bad = '"><script>alert(1)</script>'
        hold = ck.check_seller('1391', 'testnet', 1_500_000, 1_000_000, FakeRegistry(agent()), person())
        q = {'seller': bad, 'network': 'testnet', 'amount': bad, 'cap': bad}
        for html in (app.approve_page(q, hold), app.approve_page({**q, 'answer': 'no'}, hold), app.page(q, hold)):
            self.assertNotIn('<script', html)
            self.assertIn('&lt;script&gt;', html)

    def test_wallet_handoff_preserves_the_approval_request(self):
        import app
        record = agent(token_id='1401', token_id_u64=1401)
        seller = record['token_address']
        q = {'seller': seller, 'network': 'testnet', 'amount': '1.5', 'cap': '0.75'}
        hold = ck.check_seller(seller, 'testnet', 1_500_000, 750_000, FakeRegistry(record), person())
        approval = app.approve_page(q, hold)
        self.assertIn('Approve 1.5 CCD to seller %s?' % seller, approval)
        wallet_link = re.search(r'href="([^"]+)"><span>Yes, sign it with my own wallet', approval)
        self.assertIsNotNone(wallet_link)
        self.assertIn('href="%s">Buy with your own testnet wallet' % wallet_link[1], approval)
        handler = Mock(path=unescape(wallet_link[1]))
        handler.local_host.return_value = True
        handler.headers = {}
        app.Handler.do_GET(handler)
        code, wallet, *_ = handler.send.call_args.args
        self.assertEqual(code, 200)
        for field, value in (('seller', '1401'), ('amount', '1.5'), ('cap', '0.75')):
            self.assertIn('<input id="%s" value="%s" readonly' % (field, value), wallet)
        self.assertIn('<input id="amount" value="0.25" inputmode=', app.buy_page())

    def test_approval_label_and_wallet_follow_the_resolved_network(self):
        import app
        for selected, resolved in (('testnet', 'mainnet'), ('mainnet', 'testnet')):
            with self.subTest(selected=selected, resolved=resolved):
                seller = 'ccd:%s:843' % resolved
                q = {'seller': seller, 'network': selected, 'amount': '1.5', 'cap': '1'}
                hold = ck.check_seller(seller, selected, 1_500_000, 1_000_000, FakeRegistry(agent()), person())
                result = app.page(q, hold)
                self.assertIn('<span class="net">%s</span>' % resolved.capitalize(), result)
                self.assertIn('network=%s&amp;amount=1.5' % resolved, result)
                approval = app.approve_page(q, hold)
                self.assertIn('<span class="net">%s</span>' % resolved.capitalize(), approval)
                self.assertIn('%s on %s' % (seller, resolved), approval)
                self.assertEqual('Yes, sign it with my own wallet' in approval, resolved == 'testnet')
                self.assertEqual('href="/buy' in approval, resolved == 'testnet')


if __name__ == '__main__':
    unittest.main()


class MalformedFieldsTest(unittest.TestCase):
    """Codex review 13, 8 Dec: a malformed wallet or a blank status must read as CANNOT VERIFY."""
    def run_with(self, **kw):
        return ck.check_seller('1391', 'testnet', 250_000, 1_000_000, FakeRegistry(agent(**kw)))

    def test_malformed_wallet_cannot_verify(self):
        for bad in ({}, [], '', '   ', 5, None):
            self.assertEqual(self.run_with(agent_wallet=bad).verdict, ck.UNKNOWN, repr(bad))

    def test_blank_status_cannot_verify(self):
        for bad in (' ', '\t'):
            self.assertEqual(self.run_with(status=bad).verdict, ck.UNKNOWN, repr(bad))

    def test_absent_wallet_pays_owner(self):
        a = agent(); a.pop('agent_wallet', None)
        self.assertEqual(ck.payee_of(a), a['owner_account'])
