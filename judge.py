"""Verify the published Human Yes run and try its payment gates without keys."""
import copy
import json
import re
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import check as ck
import concordium_approval as ca
from concordium_trust import SellerCheck, dry_run_transfer, pay_seller, read_credentials


ROOT = Path(__file__).resolve().parent
RECEIPT = ROOT / 'proof' / 'live-run.json'
APPROVAL_RECEIPT = ROOT / 'proof' / 'approval-run.json'
FIXTURES = ROOT / 'tests_fixtures' / 'concordium'
NATIVE_FIXTURE = FIXTURES / 'native_no_badge_1300.json'
SPLIT_FIXTURE = FIXTURES / 'owner_payee_split_1300.json'


class RecordedRegistry:
    """Answers the three registry calls both checks make from one recorded fixture."""
    def __init__(self, fixture):
        self.fixture = fixture

    def call(self, tool, args):
        if tool not in ('agent_of', 'check_badge', 'verify_agent_card'):
            raise AssertionError('unexpected registry call: ' + tool)
        return copy.deepcopy(self.fixture[tool])


def native_seller_case(fixture=None, buyer=None, reads=None):
    """Runs one recorded seller through the page check and the payment guard, offline.

    By default the seller is active, its card has no badge but matches the chain, and its owner identity
    is 2 of 3. Identity reads are answered per account from fx['credentials']; an account with no recorded
    read stops the run. When reads is a dict, the accounts each path read are listed under 'page' and 'guard'.
    Returns the page report, the payment record and the dry-run calls the guard made."""
    fx = fixture or json.loads(NATIVE_FIXTURE.read_text())
    amount, cap = fx['amount_micro_ccd'], fx['cap_micro_ccd']

    reads = {} if reads is None else reads
    reads.setdefault('page', [])
    reads.setdefault('guard', [])

    def read(account, path=None):
        if path is not None:
            reads[path].append(account)
        if account not in fx['credentials']:
            raise AssertionError('no recorded identity read for ' + str(account))
        return copy.deepcopy(fx['credentials'][account])

    page = ck.check_seller(fx['seller'], 'testnet', amount, cap, registry=RecordedRegistry(fx),
                           identity=lambda account, network: read(account, 'page'))
    calls = []

    def recorded_dry_run(buyer, payee, micro, memo_hex):
        calls.append((buyer, payee, micro, memo_hex))
        rec = json.loads((FIXTURES / 'dryrun_ok.json').read_text())
        rec.update(sender=buyer, receiver=payee, amount_micro_ccd=str(micro), memo_hex=memo_hex)
        return rec

    guard = SellerCheck(registry=RecordedRegistry(fx), credentials=lambda account: read(account, 'guard'))
    buyer = buyer or json.loads(RECEIPT.read_text())['buyer']
    record = pay_seller('judge-native-no-badge', fx['seller'], amount, buyer, cap,
                        check=guard, runner=recorded_dry_run)
    return page, record, calls


def require(condition, message):
    if not condition:
        raise ValueError(message)


NODE_BUSY = re.compile(r'HTTP status code 5\d\d|UNAVAILABLE|DEADLINE_EXCEEDED|ECONNRESET|ETIMEDOUT', re.I)
RETRY_DELAYS = (3, 6, 12)


def retry_node(call, *args, sleep=time.sleep, **kwargs):
    """Retries only when the public node is busy. A refused or mismatched check fails at once."""
    for delay in (*RETRY_DELAYS, None):
        try:
            return call(*args, **kwargs)
        except subprocess.CalledProcessError as error:
            if delay is None or not NODE_BUSY.search(error.stderr or ''):
                raise
            print(f'Public testnet node is busy. Retrying in {delay} seconds.', file=sys.stderr, flush=True)
            sleep(delay)


def run_node(*args):
    return retry_node(subprocess.run, ['node', *map(str, args)], capture_output=True, text=True, timeout=90, check=True)


def chain_signature_check(approver, payment_hash_hex, signature):
    """Reads the approver's public keys from testnet. A node failure stops the walkthrough."""
    out = run_node(ROOT / 'concordium' / 'test_approver.mjs', 'verify', approver, payment_hash_hex, json.dumps(signature))
    return {'ok': json.loads(out.stdout).get('ok') is True}


def altered_signature(signature):
    """The real signature with one hex digit changed, so only the signature check can refuse it."""
    credential, keys = next(iter(signature.items()))
    index, value = next(iter(keys.items()))
    flipped = ('0' if value[0] != '0' else '1') + value[1:]
    return {credential: {index: flipped}}


def approval_judge_cases(receipt, chain_clock, signature_verifier=None):
    """Exercise verify_test_approval for one saved approval receipt. Returns (label, reason) pairs."""
    signature_verifier = signature_verifier or chain_signature_check
    payment = dict(receipt['payment'])
    base_approval = {
        'approver': receipt['test_approver'],
        'payment_hash': receipt['payment_hash'],
        'signature': receipt['signature'],
    }
    allowed = receipt['test_approver']
    lines = []

    def run_case(label, pay, approval, clock, store, permitted=allowed):
        out = ca.verify_test_approval(pay, approval, store, signature_verifier, clock, permitted)
        lines.append((label, out.get('reason')))
        return out

    with tempfile.TemporaryDirectory() as tmp:
        store = ca.ApprovalStore(str(Path(tmp) / 'first.db'))
        out = run_case('exact payment accepted', payment, base_approval, chain_clock, store)
        require(out['ok'] and out['reason'] == 'ok', f'exact payment accepted expected ok, got {out}')
        out = run_case('same approval again', payment, base_approval, chain_clock, store)
        require(out['reason'] == 'replay', f'same approval again expected replay, got {out}')
        store.close()

    pay_more = dict(payment, amount_micro_ccd=str(int(payment['amount_micro_ccd']) + 1))
    with tempfile.TemporaryDirectory() as tmp:
        store = ca.ApprovalStore(str(Path(tmp) / 'more.db'))
        out = run_case('amount plus 1', pay_more, base_approval, chain_clock, store)
        require(out['reason'] == 'wrong_payment', f'amount plus 1 expected wrong_payment, got {out}')
        store.close()

    pay_payee = dict(payment, payee=payment['buyer'])
    with tempfile.TemporaryDirectory() as tmp:
        store = ca.ApprovalStore(str(Path(tmp) / 'payee.db'))
        out = run_case('different payee', pay_payee, base_approval, chain_clock, store)
        require(out['reason'] == 'wrong_payment', f'different payee expected wrong_payment, got {out}')
        store.close()

    altered = dict(base_approval)
    altered['signature'] = altered_signature(receipt['signature'])
    with tempfile.TemporaryDirectory() as tmp:
        store = ca.ApprovalStore(str(Path(tmp) / 'sig.db'))
        out = run_case('altered signature', payment, altered, chain_clock, store)
        require(out['reason'] == 'signature_failed', f'altered signature expected signature_failed, got {out}')
        store.close()

    self_approve = dict(base_approval, approver=payment['buyer'])
    with tempfile.TemporaryDirectory() as tmp:
        store = ca.ApprovalStore(str(Path(tmp) / 'buyer.db'))
        out = run_case('buyer approving itself', payment, self_approve, chain_clock, store, payment['buyer'])
        require(out['reason'] == 'buyer_is_approver', f'buyer approving itself expected buyer_is_approver, got {out}')
        store.close()

    with tempfile.TemporaryDirectory() as tmp:
        store = ca.ApprovalStore(str(Path(tmp) / 'expired.db'))
        after_expiry = datetime.fromisoformat(payment['expires_at'].replace('Z', '+00:00')) + timedelta(seconds=1)
        out = run_case('expired', payment, base_approval, after_expiry, store)
        require(out['reason'] == 'expired', f'expired expected expired, got {out}')
        store.close()

    return lines


def main():
    receipt = json.loads(RECEIPT.read_text())
    active = receipt['seller']
    revoked = receipt['revocable_seller']
    checks = SellerCheck(credentials=lambda account: retry_node(read_credentials, account))
    buyer = receipt['buyer']
    cap = receipt['budget_micro_ccd']
    attempt = f'judge-{uuid4().hex}'

    print('Human Yes | Concordium testnet', flush=True)
    print('Fresh checks and dry runs. No signing keys or transfers.\n', flush=True)

    def dry_run(*args):
        return retry_node(dry_run_transfer, *args)

    def pay(name, seller, amount, runner=dry_run):
        return pay_seller(f'{attempt}-{name}', seller, amount, buyer, cap, check=checks, runner=runner)

    def unexpected_payment(*_):
        raise AssertionError('A blocked request reached the payment runner.')

    allowed = pay('under', active, 250_000)
    require(allowed['outcome'] == 'simulated', 'Active seller dry run failed: ' + '; '.join(allowed['reasons']))
    evidence = allowed['evidence']
    identity = evidence['exhibit']
    card = 'badge valid' if evidence['card'].get('badge_valid') is True else 'no badge, card matches the chain'
    print(f"{active}  Active · {card} · owner identity threshold "
          f"{identity['revocation_threshold']} of {len(identity['revokers'])}", flush=True)
    print('0.25 CCD under the 1 CCD cap      Testnet dry run passed', flush=True)

    waiting = pay('over', active, 1_500_000, unexpected_payment)
    require(waiting['outcome'] == 'needs_approval', 'The over-cap request did not stop for approval.')
    print('1.50 CCD over the 1 CCD cap       Stopped for approval', flush=True)

    blocked = pay('revoked', revoked, 250_000, unexpected_payment)
    registry_state = (blocked['evidence'] or {}).get('agent', {}).get('status')
    require(registry_state == 'Revoked' and blocked['outcome'] == 'refused',
            'Could not confirm a revoked seller refusal: ' + '; '.join(blocked['reasons']))
    print(f'{revoked}  Revoked · 0.25 CCD payment refused', flush=True)

    page, native, native_calls = native_seller_case(buyer=buyer)
    require(page.verdict == ck.PAY and native['outcome'] == 'simulated' and len(native_calls) == 1,
            'The page check and the payment guard disagree on a seller with no badge: page %s, guard %s (%s)'
            % (page.verdict, native['outcome'], '; '.join(native['reasons'])))
    print('\nRecorded fixture · seller 1300 with its badge removed, offline', flush=True)
    print('Active · no badge, card matches the chain · owner identity threshold 2 of 3', flush=True)
    print('0.25 CCD under the 1 CCD cap      Page check PAY · payment guard dry run passed', flush=True)

    page, split, split_calls = native_seller_case(json.loads(SPLIT_FIXTURE.read_text()), buyer=buyer)
    require(page.verdict == ck.REFUSE and split['outcome'] == 'refused' and not split_calls,
            'The page check and the payment guard disagree when the payee is not the owner: page %s, guard %s'
            % (page.verdict, split['outcome']))
    print('\nRecorded fixture · seller 1300 paying out to a second account, offline', flush=True)
    print('Owner identity 2 of 3 · payee identity 1 of 3', flush=True)
    print('0.25 CCD under the 1 CCD cap      Page check REFUSE · payment guard refused, no dry run', flush=True)

    print('\nEarlier run · finalized transactions read from the public testnet node', flush=True)
    result = run_node(ROOT / 'concordium' / 'verify_run.mjs', RECEIPT, evidence['agent']['agent_wallet'],
                      blocked['evidence']['agent']['agent_wallet'], blocked['evidence']['agent']['owner_account'])
    for label, url in json.loads(result.stdout):
        print(label)
        print(f'  {url}')

    closing = 'All checks passed. Earlier approval used a script-held test key.'
    if APPROVAL_RECEIPT.exists():
        print('\nApproval receipt · independent chain check', flush=True)
        verify_out = run_node(ROOT / 'concordium' / 'verify_approval.mjs', APPROVAL_RECEIPT)
        verified = json.loads(verify_out.stdout)
        print(f"  {verified['explorer']}")
        chain_clock = verified['block_time']
        if isinstance(chain_clock, str):
            chain_clock = datetime.fromisoformat(chain_clock.replace('Z', '+00:00'))
        approval_receipt = json.loads(APPROVAL_RECEIPT.read_text())
        bound = approval_receipt['payment']
        require(bound['seller'] == active and bound['buyer'] == buyer
                and bound['payee'] == evidence['agent']['agent_wallet']
                and approval_receipt['test_approver'] == receipt['test_approver'],
                'The approval receipt names different parties than the published run.')
        for label, reason in approval_judge_cases(approval_receipt, chain_clock):
            print(f'{label}: {reason}')
        closing = 'All checks passed. The approver is a script-held test key.'

    print(f'\n{closing}')


if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError as error:
        print(f'Verification stopped: {error.stderr.strip() or error}', file=sys.stderr)
        sys.exit(1)
    except (AssertionError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(f'Verification stopped: {error}', file=sys.stderr)
        sys.exit(1)
