"""Check any Concordium seller agent before your agent pays it.

    python3 check.py <seller> [--network testnet|mainnet] [--amount CCD] [--cap CCD]

<seller> is a token id (1700), a badge token address (JyP9Wyvf6eH86fGqyhfK4)
or ccd:<network>:<token id>. The answer is one of:

    PAY                 every seller check passed and the amount is within your cap
    HOLD FOR APPROVAL   every seller check passed, but the amount is over your cap
    REFUSE              a seller check failed
    CANNOT VERIFY       the registry or the node did not answer; do not pay

Exit codes: 0 PAY, 2 HOLD FOR APPROVAL, 1 REFUSE, 3 CANNOT VERIFY, so a buying
agent can gate a payment on this command. Read only: no keys, nothing is sent.
"""
import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import subprocess
import time
import urllib.error
import urllib.request

MCP_URL = os.environ.get('CCD_REGISTRY_MCP', 'https://agent-registry-mcp.concordium.com/mcp')
HELPER = Path(__file__).parent / 'concordium' / 'credential.mjs'
NETWORKS = ('testnet', 'mainnet')
GRPC_HOSTS = {'testnet': 'grpc.testnet.concordium.com', 'mainnet': 'grpc.mainnet.concordium.software'}
EXPLORER = 'https://ccdexplorer.io/{network}/account/{account}'
MICRO = Decimal(1_000_000)
MIN_REVOKERS = 2
NO_BADGE = 'no Concordium badge'

PAY, HOLD, REFUSE, UNKNOWN = 'PAY', 'HOLD FOR APPROVAL', 'REFUSE', 'CANNOT VERIFY'
EXIT = {PAY: 0, REFUSE: 1, HOLD: 2, UNKNOWN: 3}

_CCD_REF = re.compile(r'ccd:(testnet|mainnet):(\d{1,19})')
_TOKEN_ID = re.compile(r'\d{1,19}')
_TOKEN_ADDRESS = re.compile(r'[1-9A-HJ-NP-Za-km-z]{12,40}')


class Unreachable(Exception):
    """The registry or the node did not answer. The caller must not pay."""


class Registry:
    """JSON-RPC client for Concordium's hosted Agent Registry MCP, with retries."""
    def __init__(self, url=MCP_URL, tries=3, sleep=time.sleep):
        self.url, self.tries, self.sleep = url, tries, sleep

    def call(self, tool, args):
        body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                           'params': {'name': tool, 'arguments': args}}).encode()
        last = ''
        for attempt in range(self.tries):
            try:
                req = urllib.request.Request(self.url, data=body, headers={
                    'content-type': 'application/json', 'accept': 'application/json, text/event-stream'})
                with urllib.request.urlopen(req, timeout=30) as r:
                    result = json.loads(r.read())['result']
                text = result['content'][0]['text']
                if not result.get('isError'):
                    return json.loads(text)
                if 'RPC' not in text and 'rpc' not in text:
                    # A tool error is not an answer: the seller cannot be judged, so this is an outage.
                    raise Unreachable('The Concordium Agent Registry returned an error (%s).' % text[:120])
                last = text[:120]
            except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
                last = type(exc).__name__
            if attempt + 1 < self.tries:
                self.sleep(2 * (attempt + 1))
        raise Unreachable('The Concordium Agent Registry is busy or down (%s). Try again in a minute.' % last)


def read_identity(account, network):
    """Reads an account's identity credential from a public Concordium node."""
    env = {**os.environ, 'CCD_GRPC_HOST': GRPC_HOSTS[network]}
    for attempt in (1, 2, 3):
        try:
            out = subprocess.run(['node', str(HELPER), account], capture_output=True, text=True,
                                 timeout=60, check=True, env=env)
            return json.loads(out.stdout)
        except FileNotFoundError:
            raise Unreachable('Node.js is needed to read identity credentials. Install Node 20+ and run '
                              '(cd concordium && npm ci).')
        except (subprocess.SubprocessError, ValueError) as exc:
            if 'Cannot find package' in (getattr(exc, 'stderr', '') or ''):
                raise Unreachable('Run (cd concordium && npm ci) first.')
            if attempt == 3:
                raise Unreachable('The public %s node did not answer the identity read. Try again.' % network)
            time.sleep(2 * attempt)


def parse_seller(text, network):
    """Returns (network, lookup tool, lookup args) or raises ValueError in plain words."""
    text = (text or '').strip()
    m = _CCD_REF.fullmatch(text)
    if m:
        if m.group(1) != network:
            network = m.group(1)
        return network, 'agent_of', {'token_id': int(m.group(2))}
    if _TOKEN_ID.fullmatch(text):
        return network, 'agent_of', {'token_id': int(text)}
    if _TOKEN_ADDRESS.fullmatch(text):
        return network, 'agent_by_token_address', {'token_address': text}
    raise ValueError('Give a token id (1700), a badge token address (JyP9Wyvf6eH86fGqyhfK4) '
                     'or ccd:testnet:1700.')


def parse_ccd(text, name):
    try:
        value = Decimal(str(text))
    except InvalidOperation:
        raise ValueError('%s must be a number of CCD, like 0.25.' % name)
    if not value.is_finite() or value < 0 or value * MICRO != int(value * MICRO):
        raise ValueError('%s must be zero or more CCD, at most 6 decimals.' % name)
    return int(value * MICRO)


@dataclass
class Check:
    name: str
    ok: object  # True, False, or None when not run
    detail: str


@dataclass
class Report:
    network: str
    seller_input: str
    verdict: str = UNKNOWN
    summary: str = ''
    checks: list = field(default_factory=list)
    agent: dict = field(default_factory=dict)
    payee: str = ''
    amount_micro: int = 0
    cap_micro: int = 0
    checked_at: str = ''

    def to_json(self):
        return {'verdict': self.verdict, 'summary': self.summary, 'network': self.network,
                'seller': self.seller_input, 'token_id': self.agent.get('token_id_u64', self.agent.get('token_id')),
                'token_address': self.agent.get('token_address'), 'owner_account': self.agent.get('owner_account'),
                'payee': self.payee or None, 'agent_uri': self.agent.get('agent_uri'),
                'amount_micro_ccd': self.amount_micro, 'cap_micro_ccd': self.cap_micro,
                'checks': [{'check': c.name, 'ok': c.ok, 'detail': c.detail} for c in self.checks],
                'checked_at': self.checked_at}


def status_check(agent):
    """The one registration rule, shared by the page and the payment guard: the agent must be Active."""
    status, reason = agent.get('status'), agent.get('revocation_reason')
    if status == 'Active':
        return Check('Registered and active', True, 'Active in the Agent Registry.')
    if status == 'Revoked':
        return Check('Registered and active', False,
                     'The owner revoked this agent%s.' % (': ' + reason if reason else ''))
    return Check('Registered and active', False, 'Status is %s.' % status)


class MalformedRecord(TypeError, ValueError):
    """A seller record field is present but unreadable. Both the page (TypeError) and the payment
    guard (ValueError) treat it as CANNOT VERIFY, never as an absent field."""


def payee_of(agent):
    """The account a payment goes to: the agent wallet, or the owner when the agent names no wallet.
    Only a record with no agent_wallet key pays the owner. A wallet that is present but not a
    non-empty account string (null included) is unreadable, not absent, so nothing is paid."""
    if 'agent_wallet' not in agent:
        return agent.get('owner_account')
    wallet = agent['agent_wallet']
    if not isinstance(wallet, str) or not wallet.strip():
        raise MalformedRecord('agent wallet')
    return wallet


def identity_rule(cred, account):
    """The one identity rule for one account, shared by the page and the payment guard.
    Passes when an identity provider stands behind the account and revealing the person needs at
    least two anonymity revokers. Concordium documents a minimum of two of three privacy guardians.
    Returns (ok, detail)."""
    first = (cred.get('credentials') or [{}])[0]
    revokers = first.get('revokers') or {}
    threshold = first.get('revocation_threshold')
    if first.get('ip_identity') is None:
        return False, 'No identity provider stands behind %s.' % account
    if type(threshold) is not int or threshold < MIN_REVOKERS or len(revokers) < threshold:
        return False, ('Identity provider %s, but revealing the person needs %s of %d anonymity revokers, '
                       'below the documented minimum of %d.' % (first.get('ip_identity'), threshold, len(revokers),
                                                                MIN_REVOKERS))
    return True, ('Identity provider %s verified a real person. %d of %d anonymity revokers together can '
                  'reveal them under a court order.' % (first.get('ip_identity'), threshold, len(revokers)))


def identity_checks(agent, read):
    """The one identity decision, shared by the page and the payment guard, so they cannot drift.
    Checks the owner, and the payee too when payments go to a different account.
    read(account) returns that account's identity credential. Returns [(Check, account, credential)]."""
    owner, payee = agent.get('owner_account'), payee_of(agent)
    out = []
    cred = read(owner)
    ok, detail = identity_rule(cred, owner)
    out.append((Check('Owner is a verified person', ok, detail), owner, cred))
    if payee != owner:
        cred = read(payee)
        ok, detail = identity_rule(cred, payee)
        out.append((Check('Payee is a verified person', ok, 'Payments go to %s, not the owner. %s' % (payee, detail)),
                    payee, cred))
    else:
        out.append((Check('Payee is a verified person', ok, 'Payments go to the owner account checked above.'),
                     payee, cred))
    return out


def card_rule(badge, read_anchor):
    """The one card rule, shared by the page and the payment guard. The served card must be the one
    registered on chain. A badge, when present, must be valid. Concordium says agents built on
    Concordium do not need a badge, so a card with no badge passes when its bytes still match the
    on-chain anchor. read_anchor() is called only for a card with no badge.
    Returns (ok, detail, anchor_match)."""
    issues = [i.get('message', '') for i in badge.get('issues') or [] if i.get('severity') == 'error']
    if badge.get('badge_valid') is True:
        return True, ('The card it serves is the one registered on chain, with the same owner and '
                      'contracts, and a valid Concordium badge.'), None
    if issues and all(NO_BADGE in i for i in issues):
        match = (read_anchor() or {}).get('match')
        if match is True:
            return True, ('The card it serves is the one registered on chain. It has no badge, which '
                          'Concordium says agents built on Concordium do not need.'), True
        return False, 'The card has no badge and does not match the one registered on chain.', match
    return False, 'Card check failed: ' + (issues[0] if issues else 'no details.'), None


def card_check(registry, network, agent):
    """Reads the badge and, for a card with no badge, the on-chain anchor, then applies card_rule."""
    badge = registry.call('check_badge', {'network': network, 'id': agent['token_address']})
    # A real answer says whether the badge is valid or lists its issues; anything else cannot be judged.
    if not isinstance(badge, dict) or ('badge_valid' not in badge and not isinstance(badge.get('issues'), list)):
        raise TypeError('badge answer')
    ok, detail, _ = card_rule(badge, lambda: registry.call('verify_agent_card', {
        'network': network, 'token_id': agent.get('token_id_u64', agent.get('token_id'))}))
    return Check('Agent card matches the chain', ok, detail)


def check_seller(seller, network='testnet', amount_micro=0, cap_micro=1_000_000, registry=None, identity=None,
                 now=None):
    """Runs every seller check and returns a Report with one verdict. Fails closed."""
    registry = registry or Registry()
    identity = identity or read_identity
    rep = Report(network=network, seller_input=str(seller), amount_micro=amount_micro, cap_micro=cap_micro,
                 checked_at=(now or datetime.now(timezone.utc)).isoformat(timespec='seconds'))
    if network not in NETWORKS:
        rep.verdict, rep.summary = REFUSE, 'Network must be testnet or mainnet.'
        return rep
    try:
        network, tool, args = parse_seller(seller, network)
    except ValueError as exc:
        rep.verdict, rep.summary = REFUSE, str(exc)
        return rep
    rep.network = network
    try:
        agent = registry.call(tool, {'network': network, **args})
        # The registry answers null for an unknown seller. Anything else that is not a record is an outage.
        if agent is not None and (not isinstance(agent, dict) or not agent):
            raise TypeError('agent record')
        if agent is None:
            rep.checks.append(Check('Registered in the Agent Registry', False,
                                    'No agent with this id is registered on %s.' % network))
            return _decide(rep)
        if not isinstance(agent.get('status'), str) or not agent['status'].strip():
            raise TypeError('agent status')
        rep.agent = agent
        rep.checks.append(status_check(agent))
        rep.checks.append(card_check(registry, network, agent))
        rep.payee = payee_of(agent)
        if any(c.ok is not True for c in rep.checks):
            skipped = 'Not checked: an earlier check already failed.'
            rep.checks += [Check('Owner is a verified person', None, skipped),
                           Check('Payee is a verified person', None, skipped)]
            return _decide(rep)
        rep.checks += [c for c, _, _ in identity_checks(agent, lambda account: identity(account, network))]
    except Unreachable as exc:
        rep.verdict, rep.summary = UNKNOWN, str(exc) + ' Do not pay until a check succeeds.'
        return rep
    except (KeyError, TypeError, AttributeError) as exc:
        rep.verdict, rep.summary = UNKNOWN, 'The registry answer was not in the expected shape (%s). ' \
            'Do not pay.' % type(exc).__name__
        return rep
    return _decide(rep)


def _decide(rep):
    failed = [c for c in rep.checks if c.ok is not True]
    if failed or not rep.checks:
        rep.verdict = REFUSE
        rep.summary = 'Do not pay. ' + (failed[0].detail if failed else 'No checks ran.')
    elif rep.amount_micro > rep.cap_micro:
        rep.verdict = HOLD
        rep.summary = ('The seller checks passed, but %s CCD is over your %s CCD cap. Ask your approver to sign '
                       'this exact payment.' % (ccd(rep.amount_micro), ccd(rep.cap_micro)))
    else:
        rep.verdict = PAY
        within = (' and %s CCD is within your %s CCD cap' % (ccd(rep.amount_micro), ccd(rep.cap_micro))
                  if rep.amount_micro else '')
        rep.summary = ('Every check passed%s. If this deal goes wrong, a real, identifiable person is '
                       'accountable. This does not prove the seller is honest.' % within)
    return rep


def ccd(micro):
    s = format(Decimal(int(micro)) / MICRO, 'f')
    return s.rstrip('0').rstrip('.') if '.' in s else s


def render_text(rep):
    lines = ['Human Yes | seller check on Concordium %s' % rep.network, '']
    a = rep.agent
    if a:
        lines.append('Seller   token %s  %s' % (a.get('token_id_u64', a.get('token_id')), a.get('token_address', '')))
        lines.append('Card     %s' % a.get('agent_uri', ''))
        if rep.payee:
            lines.append('Payee    %s' % rep.payee)
        lines.append('')
    for c in rep.checks:
        mark = 'pass' if c.ok is True else 'FAIL' if c.ok is False else '  ? '
        lines.append('[%s] %s' % (mark, c.name))
        lines.append('       %s' % c.detail)
    lines += ['', '%s' % rep.verdict, rep.summary]
    if rep.payee:
        lines.append(EXPLORER.format(network=rep.network, account=rep.payee))
    return '\n'.join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description='Check a Concordium seller agent before your agent pays it.')
    p.add_argument('seller', help='token id, badge token address, or ccd:<network>:<token id>')
    p.add_argument('--network', default='testnet', choices=NETWORKS)
    p.add_argument('--amount', default='0', help='payment in CCD, for example 0.25')
    p.add_argument('--cap', default='1', help='your per-purchase cap in CCD; above it the answer is HOLD')
    p.add_argument('--json', action='store_true', help='print the report as JSON')
    a = p.parse_args(argv)
    try:
        amount, cap = parse_ccd(a.amount, 'Amount'), parse_ccd(a.cap, 'Cap')
    except ValueError as exc:
        p.error(str(exc))
    rep = check_seller(a.seller, a.network, amount, cap)
    print(json.dumps(rep.to_json(), indent=2) if a.json else render_text(rep))
    return EXIT[rep.verdict]


if __name__ == '__main__':
    raise SystemExit(main())
