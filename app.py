"""Human Yes local page: check any Concordium seller agent in a browser.

    python3 app.py            then open http://127.0.0.1:8402

The check page is read only, with no scripts. The /buy page connects the visitor's own
Concordium wallet on testnet: the server prepares and verifies each payment, and the
wallet signs it. The server holds no keys. Every registry string is escaped, and the
page never loads a seller's card URL itself.
"""
import collections
from datetime import datetime, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import check as ck
import wallet_buy as wb

ROOT = Path(__file__).parent
SNAPSHOT = ROOT / 'data' / 'registry-snapshot.json'
PORT = int(os.environ.get('PORT', '8402'))
REPO = 'https://github.com/Morkeeth/human-yes'
VENDOR = {
    '/vendor/concordium.web.min.js': ROOT / 'concordium' / 'node_modules' / '@concordium' / 'web-sdk' / 'lib' / 'min' / 'concordium.web.min.js',
    '/vendor/concordiumHelpers.min.js': ROOT / 'concordium' / 'node_modules' / '@concordium' / 'browser-wallet-api-helpers' / 'lib' / 'concordiumHelpers.min.js',
    '/static/buy.js': ROOT / 'static' / 'buy.js',
}
READ_ONLY_CSP = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"
# The wallet extension injects its own script, so extension origins are allowed. The SDK compiles
# WebAssembly, hence wasm-unsafe-eval. No inline script or JavaScript eval runs.
BUY_CSP = ("default-src 'none'; script-src 'self' 'wasm-unsafe-eval' chrome-extension: moz-extension:; connect-src 'self'; "
           "style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")

CSS = """
:root{--ground:#fff;--ink:#000;--soft:#575757;--line:#dcdcdc;--wash:#f5f5f5;--blue:#0047ff;--red:#c0182c;
--meta:13px;--body:16px;--title:20px;--number:40px;--s1:4px;--s2:8px;--s3:16px;--s4:24px;--s5:32px;--s6:48px;
--ease-out:cubic-bezier(.23,1,.32,1);--mono:ui-monospace,"SF Mono",Menlo,monospace;--sans:-apple-system,BlinkMacSystemFont,"Helvetica Neue",sans-serif}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--ground);color:var(--ink);font:400 var(--body)/1.5 var(--sans);font-feature-settings:"tnum"}
a{color:var(--blue)}
.page{max-width:560px;margin:0 auto;padding:max(var(--s4),env(safe-area-inset-top)) max(var(--s4),env(safe-area-inset-right)) var(--s6) max(var(--s4),env(safe-area-inset-left))}
.top{display:flex;justify-content:space-between;align-items:baseline;gap:var(--s3)}
.mark{font-weight:500;color:var(--ink);text-decoration:none}.net{font-size:var(--meta);color:var(--soft)}
.steps{list-style:none;margin:var(--s3) 0 0;padding:0;display:grid;grid-template-columns:repeat(4,1fr);gap:var(--s1)}
.steps li{position:relative;padding-top:var(--s2);font-size:var(--meta);color:var(--soft);border-top:2px solid var(--line)}
.steps li.done{border-color:var(--ink)}
.steps li.now{color:var(--ink);font-weight:500;border-color:transparent}
.steps li.now::before{content:"";position:absolute;left:0;right:0;top:-2px;height:2px;
background:repeating-linear-gradient(90deg,var(--ink) 0 2px,transparent 2px 4px)}
h1{font-size:var(--number);line-height:1.05;font-weight:500;letter-spacing:-.02em;margin:var(--s5) 0 var(--s2);text-wrap:balance}
.text{color:var(--soft);margin:0 0 var(--s2);max-width:60ch}
.req{font-size:var(--meta);color:var(--soft);margin:var(--s5) 0 0}
.v{font-size:var(--number);line-height:1.05;font-weight:500;letter-spacing:-.02em;margin:var(--s2) 0;text-wrap:balance}
.v-PAY{color:var(--blue)}.v-REFUSE{color:var(--red)}.v-Q{color:var(--soft)}
.question{font-size:var(--title);line-height:1.3;font-weight:500;letter-spacing:-.01em;margin:var(--s5) 0 var(--s2);text-wrap:balance}
.options{list-style:none;margin:0;padding:0;border-top:1px solid var(--line)}
.option{display:flex;align-items:center;justify-content:space-between;gap:var(--s3);min-height:56px;padding:12px 0;
border-bottom:1px solid var(--line);color:var(--ink);text-decoration:none;transition:background 120ms var(--ease-out);touch-action:manipulation;-webkit-user-select:none;user-select:none}
.option:active{background:var(--wash);transition:none}
.primary:active{background:#0039cc}
@media (hover:hover) and (pointer:fine){.option:hover{background:var(--wash)}}
.option:focus-visible,.primary:focus-visible,summary:focus-visible,.seg input:focus-visible+span{outline:2px solid var(--blue);outline-offset:2px}
.option .sub{display:block;font-size:var(--meta);color:var(--soft);letter-spacing:.01em}
.option .end{flex:none;font-size:var(--meta);color:var(--soft)}
.option.rec .end{color:var(--blue)}
.note{font-size:var(--meta);color:var(--soft);margin:var(--s2) 0 0}
details.more{border-bottom:1px solid var(--line)}
details.more:first-of-type{margin-top:var(--s5);border-top:1px solid var(--line)}
summary{display:flex;justify-content:space-between;align-items:center;min-height:56px;cursor:pointer;list-style:none}
summary::-webkit-details-marker{display:none}
summary::after{content:"+";color:var(--soft);font-size:var(--title)}
details[open]>summary::after{content:"\\2212"}
.body{padding:0 0 var(--s4)}
.kicker{font-size:var(--meta);color:var(--soft);margin:var(--s3) 0 var(--s1)}
dl{margin:0;display:grid;grid-template-columns:7em 1fr;gap:var(--s2) var(--s3);font-size:var(--meta)}
dt{color:var(--soft)}dd{margin:0;font-family:var(--mono);overflow-wrap:anywhere}
.checks,.runs{list-style:none;margin:var(--s3) 0 0;padding:0}
.checks li,.runs li{display:grid;grid-template-columns:4.5em 1fr;gap:var(--s3);padding:12px 0;border-top:1px solid var(--line)}
.checks b,.runs b{font-size:var(--meta);font-weight:500}
.checks span,.runs span{display:block;font-size:var(--meta);color:var(--soft);overflow-wrap:anywhere}
.yes{color:var(--blue)}.no{color:var(--red)}.na{color:var(--soft)}
.runs li:target{background:var(--wash)}
form{display:grid;gap:var(--s3)}
label{display:block;font-size:var(--meta);color:var(--soft);margin-bottom:var(--s1)}
input[type=text],input:not([type]){width:100%;height:48px;font:var(--body) var(--mono);padding:0 12px;border:1px solid var(--line);border-radius:8px;background:var(--ground);color:var(--ink)}
input:focus{outline:2px solid var(--blue);outline-offset:0;border-color:transparent}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:var(--s3)}
.seg{display:flex;background:var(--wash);border-radius:8px;padding:var(--s1);border:0;margin:0}
.seg legend{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
.seg label{flex:1;margin:0;font-size:var(--body);color:var(--soft)}
.seg input{position:absolute;opacity:0;pointer-events:none}
.seg span{display:flex;align-items:center;justify-content:center;min-height:40px;border-radius:6px;cursor:pointer}
.seg input:checked+span{background:var(--ground);color:var(--ink);font-weight:500}
.primary{width:100%;min-height:56px;border:0;border-radius:8px;background:var(--blue);color:#fff;font:500 var(--body)/1 var(--sans);cursor:pointer;touch-action:manipulation}
.kv{margin-top:var(--s4)}
.lbl{display:block;font-family:var(--sans);color:var(--soft)}
.big{font-size:var(--number);line-height:1;font-weight:500;letter-spacing:-.02em}
.stat{padding:var(--s3) 0;border-top:1px solid var(--line)}.stat p{margin:var(--s1) 0 0;font-size:var(--meta);color:var(--soft)}
code{font:var(--meta) var(--mono);overflow-wrap:anywhere}
footer{margin-top:var(--s6);font-size:var(--meta);color:var(--soft)}
@media (min-width:900px){.page{padding-top:var(--s6)}}
@media (prefers-reduced-motion:reduce){.option{transition:none}}
"""

EXAMPLES = [('1391', 'testnet', '0.25', 'Under your 1 CCD cap'), ('1391', 'testnet', '1.5', 'Over your 1 CCD cap'),
            ('1392', 'testnet', '0.25', 'A seller its owner revoked'), ('0', 'testnet', '0.25', 'A card that does not load')]
STEPS = ('Ask', 'Check', 'Human yes', 'Proof')

PLAIN = {
    'badge short form does not match the on-chain token address': 'The badge names a different agent than the chain does.',
    'The card has no badge and does not match the one registered on chain.': 'The card has no badge and changed after it was registered.',
    'no agent_uri set on chain': 'No card address is set on chain.',
    'card URL did not return HTTP 200': 'The card address does not load.',
    'card SHA-256 does not match the on-chain metadata_hash': 'The card changed after it was registered.',
}

CLASS = {ck.PAY: 'PAY', ck.HOLD: 'HOLD', ck.REFUSE: 'REFUSE', ck.UNKNOWN: 'Q'}
WORD = {ck.PAY: 'Pay', ck.HOLD: 'Hold for approval', ck.REFUSE: 'Refuse', ck.UNKNOWN: 'Cannot verify'}
PROOF_RUN = ROOT / 'proof' / 'live-run.json'
PROOF_APPROVAL = ROOT / 'proof' / 'approval-run.json'
RUN_STEPS = [
    ('1_under_budget', 'paid', 'Under the cap', 'The seller passed and the amount was within the cap.'),
    ('2_over_budget_no_approval', 'held', 'Over the cap, no approval', 'Held. Nothing was sent.'),
    ('3_test_approver_says_yes', 'approved', 'Over the cap, approver said yes', 'Paid after the approver signed.'),
    ('4_same_approval_again', 'replay', 'The same approval again', 'Refused. An approval works once.'),
    ('5_same_approval_higher_amount', 'changed', 'The same approval, a higher amount', 'Refused. The approval names one amount.'),
    ('6_seller_active_gets_paid', 'active', 'Seller 1392 while active', 'Paid.'),
    ('7_owner_revokes_seller_on_chain', 'revoke', 'The owner revoked seller 1392 on chain', 'Revoked in the Agent Registry.'),
    ('8_same_seller_after_revoke', 'refused', 'Seller 1392 after the revoke', 'Refused. Nothing was sent.'),
]
OUTCOME = {'paid': ('Paid', 'yes'), 'needs_approval': ('Held', 'na'), 'refused': ('Refused', 'no'), 'revoked': ('Revoked', 'no')}


def snapshot():
    try:
        return json.loads(SNAPSHOT.read_text())
    except (OSError, ValueError):
        return None


def load(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def fmt(n):
    return '{:,}'.format(int(n))


def ccd(micro):
    try:
        return ('%.6f' % (int(micro) / 1_000_000)).rstrip('0').rstrip('.')
    except (TypeError, ValueError):
        return '?'


def when(stamp):
    try:
        d = datetime.fromisoformat(str(stamp)).astimezone(timezone.utc)
        return '%d %s' % (d.day, d.strftime('%b %Y, %H:%M UTC'))
    except ValueError:
        return str(stamp)


def run_day(run_id):
    # Run ids end in the Unix time the run started, as in proof/live-run.json.
    try:
        d = datetime.fromtimestamp(int(str(run_id).rsplit('-', 1)[1]), timezone.utc)
        return '%d %s' % (d.day, d.strftime('%b %Y'))
    except (IndexError, ValueError, OverflowError, OSError):
        return 'date not recorded'


def link(href, text):
    return '<a href="%s">%s</a>' % (escape(href), escape(text))


def ext(href, text):
    return '<a href="%s" rel="noopener noreferrer">%s</a>' % (escape(href), escape(text))


def option(href, title, sub='', end='', rec=False):
    return ('<li><a class="option%s" href="%s"><span>%s%s</span><span class="end">%s</span></a></li>' % (
        ' rec' if rec else '', escape(href), escape(title),
        '<span class="sub">%s</span>' % escape(sub) if sub else '',
        escape('Recommended' if rec else end) if (rec or end) else '<span aria-hidden="true">&rsaquo;</span>'))


def options(rows):
    return '<ul class="options">%s</ul>' % ''.join(rows)


def more(summary, body, open_=False):
    return '<details class="more"%s><summary>%s</summary><div class="body">%s</div></details>' % (
        ' open' if open_ else '', escape(summary), body)


def shell(title, step, body, net='Testnet', wallet_path='/buy'):
    steps = ''.join('<li class="%s"%s>%s</li>' % ('done' if i < step else 'now' if i == step else '',
                                                  ' aria-current="step"' if i == step else '', escape(s))
                    for i, s in enumerate(STEPS))
    wallet_link = link(wallet_path, 'Buy with your own testnet wallet') + ' · ' if net == 'Testnet' else ''
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            '<meta name="theme-color" content="#ffffff"><title>%s</title><style>%s</style></head><body>'
            '<main class="page"><div class="top"><a class="mark" href="/">Human Yes</a><span class="net">%s</span></div>'
            '<ol class="steps" aria-label="Steps">%s</ol>%s'
            '<footer>Read only. No wallet, no keys, nothing is sent from this page. A pass means an accountable '
            'person stands behind the seller. It does not prove the seller is honest. %s%s</footer>'
            '</main></body></html>') % (escape(title), CSS, escape(net), steps, body,
                                        wallet_link, ext(REPO, 'Code'))


def ask_q(seller, network, amount, cap):
    return urlencode({'seller': seller, 'network': network, 'amount': amount, 'cap': cap})


def board_html(snap):
    if not snap:
        return ''
    cells, fails = [], collections.Counter()
    for net in ('mainnet', 'testnet'):
        s = snap.get(net)
        if not s:
            continue
        missing = s.get('sampled', s['known']) - s['known']
        cells.append('<div class="stat"><div class="big">%d%%</div><p>of a random sample of %s active %s '
                     'agents have a card that matches the chain. Read it as an estimate for all %s.%s Only %s '
                     'accounts registered those %s.</p></div>' % (
                         round(100 * s['card_valid_share']), fmt(s['known']), escape(net), fmt(s['active']),
                         ' The registry did not answer for %s more.' % fmt(missing) if missing > 0 else '',
                         fmt(s['owners']), fmt(s['active'])))
        for reason, n in s.get('top_failures', []):
            fails[reason] += n
    reasons = ''.join('<li>%s</li>' % escape(PLAIN.get(r, r)) for r, _ in fails.most_common(3))
    return more('Why check: the registry today',
                '<p class="text">Registration alone does not mean the seller\'s card is real. Most common card '
                'failures:</p><ul class="text">%s</ul>%s<p class="note">%s From the public Agent Registry, %s. The '
                'repository includes the script that repeats this count.</p>' % (
                    reasons, ''.join(cells), escape(snap.get('method', '')), escape(snap.get('scanned_at', ''))))


def checks_html(rep):
    a = rep.agent
    rows = ''
    if a:
        rows = '<dl><dt>Seller</dt><dd>token %s · %s</dd><dt>Card</dt><dd>%s</dd>%s</dl>' % (
            escape(str(a.get('token_id_u64', a.get('token_id', '')))), escape(str(a.get('token_address', ''))),
            escape(str(a.get('agent_uri', ''))),
            '<dt>Payee</dt><dd>%s</dd>' % ext(ck.EXPLORER.format(network=rep.network, account=rep.payee), rep.payee)
            if rep.payee else '')
    word = {True: ('Yes', 'yes'), False: ('No', 'no'), None: ('n/a', 'na')}
    checks = ''.join('<li><b class="%s">%s</b><div>%s<span>%s</span></div></li>' % (
        word[c.ok][1], word[c.ok][0], escape(c.name), escape(c.detail)) for c in rep.checks)
    return rows + ('<ul class="checks">%s</ul>' % checks if checks else '')


def result_html(rep, q=None):
    q = q or {}
    seller, network = q.get('seller', rep.seller_input), rep.network
    amount, cap = q.get('amount', '0'), q.get('cap', '1')
    again = '/?' + ask_q(seller, network, amount, cap)
    other = option('/', 'Try another request')
    if rep.verdict == ck.PAY:
        nxt, rows = 'Your agent can pay.', [option('/proof#paid', 'See a payment like this on testnet',
                                                   'Recorded run, read from the chain', rec=True), other]
    elif rep.verdict == ck.HOLD:
        nxt, rows = 'This needs a human yes.', [
            option('/approve?' + ask_q(seller, network, amount, cap), 'Ask the approver',
                   'A second account signs this exact payment', rec=True),
            option('/proof#approval', 'See the signed approval on testnet', 'Recorded run'), other]
    elif rep.verdict == ck.REFUSE:
        nxt, rows = 'Nothing will be sent.', [option('/proof#refused', 'See a refusal on testnet', 'Recorded run'),
                                              option('/', 'Try another request', rec=True)]
    else:
        nxt, rows = 'Nothing will be sent.', [option(again, 'Check again', rec=True), other]
    return ('<section id="result"><p class="v v-%s">%s</p><p class="text">%s</p>'
            '<h2 class="question">%s</h2>%s%s</section>') % (
        CLASS[rep.verdict], escape(WORD.get(rep.verdict, rep.verdict)), escape(rep.summary), escape(nxt),
        options(rows), more('What was checked', checks_html(rep)) if (rep.agent or rep.checks) else '')


def request_line(seller, network, amount, cap):
    return '<p class="req">%s CCD to seller %s · %s · your cap %s CCD</p>' % (
        escape(amount), escape(seller), escape(network), escape(cap))


def page(q, rep=None):
    seller = q.get('seller', EXAMPLES[0][0])
    network = q.get('network', 'testnet')
    amount = q.get('amount', '0.25')
    cap = q.get('cap', '1')
    if rep:
        body = request_line(seller, rep.network, amount, cap) + result_html(rep, q)
        return shell('Human Yes · %s' % WORD.get(rep.verdict, rep.verdict), 1, body, rep.network.capitalize())
    rows = [option('/?' + ask_q(s, n, am, '1'), '%s CCD to seller %s' % (am, s), label)
            for s, n, am, label in EXAMPLES]
    seg = ''.join('<label><input type="radio" name="network" value="%s"%s><span>%s</span></label>' % (
        n, ' checked' if n == network else '', n.capitalize()) for n in ck.NETWORKS)
    form = ('<form method="get" action="/">'
            '<div><label for="seller">Seller agent: token id or badge address</label>'
            '<input id="seller" name="seller" value="%s" placeholder="1391" autocomplete="off" autocapitalize="off" '
            'spellcheck="false" required></div>'
            '<fieldset class="seg"><legend>Network</legend>%s</fieldset>'
            '<div class="pair"><div><label for="amount">Payment, CCD</label><input id="amount" name="amount" '
            'value="%s" inputmode="decimal"></div><div><label for="cap">Your cap, CCD</label><input id="cap" '
            'name="cap" value="%s" inputmode="decimal"></div></div>'
            '<button class="primary" type="submit">Check seller</button></form>') % (
        escape(seller), seg, escape(amount), escape(cap))
    body = ('<h1>Check who your agent is paying.</h1>'
            '<p class="text">Your agent wants to pay another agent on Concordium. Human Yes checks a real, '
            'identity-verified person stands behind it, then answers: pay, hold for a human yes, or refuse.</p>'
            '<p class="note">For teams that let AI agents buy data, reports or API calls from other agents.</p>'
            '<h2 class="question">Pick a request</h2>%s%s%s') % (
        options(rows), more('Check another seller', form), board_html(snapshot()))
    return shell('Human Yes · check a seller agent before you pay it', 0, body)


def matches_recorded(rep, seller, network, amount, cap):
    """True when this request is the payment approved in proof/approval-run.json: same seller, payee, amount, cap."""
    appr = load(PROOF_APPROVAL) or {}
    pay = appr.get('payment', {})
    try:
        micro, cap_micro = ck.parse_ccd(amount, 'Amount'), ck.parse_ccd(cap, 'Cap')
    except ValueError:
        return False
    return (network == pay.get('network') and 'ccd:%s:%s' % (network, seller) == pay.get('seller')
            and rep.payee == pay.get('payee') and str(micro) == str(pay.get('amount_micro_ccd'))
            and cap_micro == appr.get('budget_micro_ccd'))


def approve_page(q, rep):
    seller, network = q.get('seller', ''), rep.network
    amount, cap = q.get('amount', ''), q.get('cap', '1')
    request_query = ask_q(seller, network, amount, cap)
    if rep.verdict != ck.HOLD:
        body = ('<h1>No approval needed.</h1><p class="text">The check now says %s. Approval is only for a '
                'request over your cap from a seller that passed.</p>%s') % (
            escape(WORD.get(rep.verdict, rep.verdict).lower()),
            options([option('/?' + request_query, 'See the check', rec=True)]))
        return shell('Human Yes · approval', 2, body, network.capitalize())
    if q.get('answer') == 'no':
        body = ('<p class="v v-REFUSE">Refused</p><p class="text">Nothing was sent. Without a signed approval, '
                'the payment guard holds %s CCD to seller %s. The recorded run shows the same hold.</p>'
                '<h2 class="question">What next?</h2>%s') % (
            escape(amount), escape(seller), options([option('/', 'Try another request', rec=True),
                                                     option('/proof#held', 'See the hold on testnet')]))
        return shell('Human Yes · refused', 2, body, network.capitalize())
    recorded = matches_recorded(rep, seller, network, amount, cap)
    agent = rep.agent or {}
    token_id = agent.get('token_id_u64', agent.get('token_id', seller))
    wallet_path = '/buy?' + ask_q(token_id, network, amount, cap)
    kv = ('<dl><dt>Payee</dt><dd>%s</dd><dt>Amount</dt><dd>%s CCD</dd><dt>Your cap</dt><dd>%s CCD</dd>'
          '<dt>Seller</dt><dd>%s on %s</dd></dl>') % (
        escape(rep.payee or ''), escape(amount), escape(cap), escape(seller), escape(network))
    body = ('<h1>Approve %s CCD to seller %s?</h1>'
            '<p class="text">The seller passed every check. The amount is over your cap, so a second account must '
            'sign this exact payee, amount, nonce and expiry. A changed amount, another payee or a reused approval '
            'is refused.</p><div class="kv">%s</div>'
            '<h2 class="question">Your answer</h2>%s') % (
        escape(amount), escape(seller), kv, options([
            option('/proof#approval', 'Yes, see this same payment approved' if recorded else 'See a signed approval',
                   'Recorded on testnet, no wallet needed', rec=True),
            *([option(wallet_path, 'Yes, sign it with my own wallet', 'Concordium Wallet for Web, testnet')]
              if network == 'testnet' else []),
            option('/approve?' + request_query + '&answer=no', 'No, refuse it')]))
    return shell('Human Yes · approve', 2, body, network.capitalize(), wallet_path)


def proof_page():
    run, appr = load(PROOF_RUN), load(PROOF_APPROVAL)
    if not run:
        return shell('Human Yes · proof', 3, '<h1>No recorded run.</h1><p class="text">proof/live-run.json is '
                     'missing. Run <code>python3 judge.py</code> from the repository.</p>')
    steps = run.get('steps', {})
    rows = []
    for key, anchor, title, plain in RUN_STEPS:
        s = steps.get(key)
        if not s:
            continue
        word, cls = OUTCOME.get(s.get('outcome'), (str(s.get('outcome', '?')).capitalize(), 'na'))
        tx = ' ' + ext(s['explorer'], 'Open the transaction') if s.get('explorer') else ''
        rows.append('<li id="%s"><b class="%s">%s</b><div>%s<span>%s%s</span></div></li>' % (
            anchor, cls, escape(word), escape(title), escape(plain), tx))
    sign = ''
    if appr:
        p = appr.get('payment', {})
        sign = ('<h2 class="question" id="approval">An approval bound to one exact payment</h2>'
                '<p class="text">A separate testnet run, %s. The approver signed this payee, amount, nonce and '
                'expiry. <code>python3 judge.py</code> checks the signature and that the transfer matches it.</p><dl><dt>Payee</dt><dd>%s</dd><dt>Amount</dt><dd>%s CCD</dd><dt>Cap</dt>'
                '<dd>%s CCD</dd><dt>Nonce</dt><dd>%s</dd><dt>Expired</dt><dd>%s</dd><dt>Approver</dt><dd>%s<span class="lbl">%s</span></dd>'
                '<dt>On chain</dt><dd>%s</dd></dl>') % (
            escape(run_day(appr.get('run', ''))), escape(p.get('payee', '')), ccd(p.get('amount_micro_ccd')),
            ccd(appr.get('budget_micro_ccd')), escape(p.get('approval_nonce', '')), escape(when(p.get('expires_at', ''))),
            escape(appr.get('test_approver', '')), escape(appr.get('approver_label', '')),
            ext(appr['explorer'], 'Open the transaction') if appr.get('explorer') else 'not recorded')
    body = ('<h1>The same flow, run on testnet.</h1>'
            '<p class="text">A buyer agent with a %s CCD cap paid seller 1391, was held over the cap, and paid '
            'after a yes. Then the owner revoked seller 1392 and the next payment was refused. Recorded %s.</p>'
            '<p class="note">%s</p><ul class="runs">%s</ul>%s'
            '<h2 class="question">Check it yourself</h2><p class="text">Run <code>python3 judge.py</code>. It reads '
            'these transactions back from testnet and verifies the approval signature.</p>%s') % (
        ccd(run.get('budget_micro_ccd')), escape(when(run.get('at', ''))), escape(run.get('approver_label', '')),
        ''.join(rows), sign, options([option('/', 'Start again', rec=True),
                                      option('/buy', 'Buy with your own testnet wallet')]))
    return shell('Human Yes · proof', 3, body)


BUY_CSS = """
.steps-buy{margin:0;padding-left:20px;color:var(--soft)}.steps-buy li{margin:var(--s1) 0}
.accounts{font:var(--meta) var(--mono);color:var(--soft);word-break:break-all;margin:var(--s2) 0 0}
.status{margin:var(--s4) 0 0;color:var(--soft)}
.status.good{color:var(--blue)}.status.bad{color:var(--red)}
.approve{margin-top:var(--s4);border-top:1px solid var(--line);padding-top:var(--s3)}
.approve pre,.receipt pre{white-space:pre-wrap;word-break:break-all;font:var(--meta)/1.5 var(--mono);margin:var(--s2) 0 var(--s3)}
.receipt{margin-top:var(--s4)}
.decision{font-size:var(--meta);font-weight:500;color:var(--soft)}
#buy-form{margin-top:var(--s5)}#vault-box .pair{margin:var(--s3) 0}
button:not(.primary){width:100%;min-height:56px;border:1px solid var(--line);border-radius:8px;background:var(--ground);color:var(--ink);font:500 var(--body)/1 var(--sans);cursor:pointer}
"""


def buy_page(q=None):
    q = q or {}
    defaults = {'seller': '1391', 'amount': '0.25', 'cap': '1'}
    handoff = all(q.get(field) for field in defaults)
    values = q if handoff else defaults
    inputs = tuple('value="%s"%s' % (escape(values[field]), ' readonly' if handoff else '') for field in defaults)
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            '<title>Human Yes · buy from your own wallet</title><style>%s%s</style>'
            '<script src="/vendor/concordium.web.min.js"></script>'
            '<script src="/vendor/concordiumHelpers.min.js"></script>'
            '<script src="/static/buy.js"></script></head><body><main class="page">'
            '<div class="top"><a class="mark" href="/">Human Yes</a><span class="net">Testnet wallet</span></div>'
            '<h1>Buy with your own wallet.</h1>'
            '<p class="text">Your wallet pays a seller agent in test CCD. Human Yes checks the seller first. '
            'Above your cap, a second account you name must sign that exact payment before it can be sent.</p>'
            '<ol class="steps-buy"><li>Concordium Wallet for Web on Testnet, with two funded accounts: a buyer and an approver.</li>'
            '<li>Connect both accounts to this page.</li>'
            '<li>Buy within your cap, then buy above it and approve.</li></ol>'
            '<p style="margin-top:24px"><button id="connect" class="primary" type="button">Connect wallet</button></p>'
            '<p id="accounts" class="accounts"></p>'
            '<form id="buy-form">'
            '<div><label for="seller">Seller agent on testnet: token id</label>'
            '<input id="seller" %s autocomplete="off" required></div>'
            '<div class="pair"><div><label for="amount">Payment, CCD</label><input id="amount" %s inputmode="decimal"></div>'
            '<div><label for="cap">Your cap, CCD</label><input id="cap" %s inputmode="decimal"></div></div>'
            '<div><label for="buyer">Buyer account (pays)</label><input id="buyer" autocomplete="off" required></div>'
            '<div><label for="approver">Approver account (signs above the cap)</label><input id="approver" autocomplete="off"></div>'
            '<button id="buy-submit" class="primary" type="submit">Check seller and buy</button></form>'
            '<p id="status" class="status">You can check a seller now. Connect your wallet to buy.</p>'
            '<div id="approve-box" class="approve" hidden><div class="decision">HOLD FOR APPROVAL</div>'
            '<p>Approver <code id="approver-name"></code> approves this exact payment in the wallet:</p>'
            '<pre id="approval-text"></pre><button id="approve" class="primary" type="button">Sign as approver, then send</button></div>'
            '<div id="receipt" class="receipt" hidden><div class="decision" id="decision"></div>'
            '<p><a id="receipt-link" target="_blank" rel="noopener noreferrer"></a></p>'
            '<details><summary>Receipt, also saved in receipts/</summary><pre id="receipt-json"></pre></details></div>'
            '<details class="more" id="vault-box"><summary>Optional: let the chain enforce the cap</summary><div class="body">'
            '<p class="text">Move test CCD into your own vault contract. Money leaves it only through a payment, and above the cap '
            'only after the approver sends its own approve transaction. Without a vault, this app enforces the cap.</p>'
            '<div class="pair"><div><label for="deposit">Deposit, CCD</label><input id="deposit" value="5" inputmode="decimal"></div>'
            '<div><label for="vault">Vault contract index</label><input id="vault" placeholder="none" autocomplete="off"></div></div>'
            '<button id="create-vault" type="button">Create a vault from the buyer account</button></div></details>'
            '<footer>Testnet only. This page holds no keys: your wallet signs, and the server reads the result back from the chain '
            'before it calls a purchase paid. Without a vault, this buyer application enforces the cap; with a vault, the chain does. '
            '<a href="/">Check a seller without a wallet</a> · <a href="%s">Code</a>.</footer>'
            '</main></body></html>') % (CSS, BUY_CSS, *inputs, REPO)


BUYER = None


def buyer():
    global BUYER
    if BUYER is None:
        BUYER = wb.Buyer()
    return BUYER


def run(q):
    network = q.get('network', 'testnet')
    try:
        amount, cap = ck.parse_ccd(q.get('amount', '0') or '0', 'Amount'), ck.parse_ccd(q.get('cap', '1') or '1', 'Cap')
    except ValueError as exc:
        rep = ck.Report(network=network, seller_input=q.get('seller', ''), verdict=ck.REFUSE, summary=str(exc))
        return rep
    return ck.check_seller(q.get('seller', ''), network, amount, cap)


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype, csp=READ_ONLY_CSP, extra=None):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header('content-type', ctype)
        self.send_header('content-length', str(len(data)))
        self.send_header('content-security-policy', csp)
        self.send_header('x-content-type-options', 'nosniff')
        self.send_header('x-frame-options', 'DENY')
        self.send_header('referrer-policy', 'no-referrer')
        self.end_headers()
        self.wfile.write(data)

    def local_host(self):
        # Only this machine's names: a rebinding DNS name cannot reach the purchase API.
        return self.headers.get('host') in ('127.0.0.1:%d' % PORT, 'localhost:%d' % PORT)

    def do_GET(self):
        if not self.local_host():
            return self.send(421, 'Open this page at http://127.0.0.1:%d' % PORT, 'text/plain; charset=utf-8')
        u = urlparse(self.path)
        q = {k: v[0][:200] for k, v in parse_qs(u.query).items()}
        # Another site may not make this machine run seller checks.
        if self.headers.get('sec-fetch-site') in ('cross-site', 'same-site') and (u.path.startswith('/api/') or q.get('seller')):
            return self.send(403, json.dumps({'error': 'cross-site request refused'}), 'application/json')
        if u.path == '/api/check':
            if not q.get('seller'):
                return self.send(400, json.dumps({'error': 'seller is required'}), 'application/json')
            return self.send(200, json.dumps(run(q).to_json(), indent=2), 'application/json')
        if u.path == '/api/vault/config':
            return self.send(200, json.dumps({'module_ref': wb.VAULT_MODULE_REF, 'schema': wb.VAULT_SCHEMA,
                                               'contract': 'human_yes_cap'}), 'application/json')
        if u.path == '/proof':
            return self.send(200, proof_page(), 'text/html; charset=utf-8')
        if u.path == '/approve':
            if not q.get('seller'):
                return self.send(302, '', 'text/plain', extra={'location': '/'})
            return self.send(200, approve_page(q, run(q)), 'text/html; charset=utf-8')
        if u.path == '/buy':
            return self.send(200, buy_page(q), 'text/html; charset=utf-8', BUY_CSP)
        if u.path in VENDOR:
            path = VENDOR[u.path]
            if not path.exists():
                return self.send(404, 'Run (cd concordium && npm ci) first.', 'text/plain; charset=utf-8')
            return self.send(200, path.read_bytes(), 'text/javascript; charset=utf-8')
        if u.path != '/':
            return self.send(404, 'Not found', 'text/plain; charset=utf-8')
        rep = run(q) if q.get('seller') else None
        self.send(200, page(q, rep), 'text/html; charset=utf-8')

    def do_POST(self):
        u = urlparse(self.path)
        steps = {'/api/buy/prepare': 'prepare', '/api/buy/approve': 'approve', '/api/buy/confirm': 'confirm',
                 '/api/vault/created': 'vault_created', '/api/vault/info': 'vault_info',
                 '/api/vault/prepare': 'vault_prepare', '/api/vault/confirm': 'vault_confirm',
                 '/api/vault/tx': 'vault_tx'}
        if u.path not in steps:
            return self.send(404, json.dumps({'error': 'not found'}), 'application/json')
        if not self.local_host() or self.headers.get('origin') not in ('http://127.0.0.1:%d' % PORT, 'http://localhost:%d' % PORT):
            return self.send(403, json.dumps({'error': 'cross-site request refused'}), 'application/json')
        if (self.headers.get('content-type') or '').split(';')[0].strip() != 'application/json':
            return self.send(415, json.dumps({'error': 'send JSON'}), 'application/json')
        try:
            try:
                n = int(self.headers.get('content-length') or 0)
            except ValueError:
                n = -1
            if not 0 < n <= 20000:
                raise wb.BuyError('Send a JSON body under 20 kB.')
            self.connection.settimeout(10)
            body = json.loads(self.rfile.read(n))
            if not isinstance(body, dict):
                raise wb.BuyError('Expected a JSON object.')
            for k, v in body.items():
                if k != 'signature' and v is not None and not isinstance(v, str):
                    raise wb.BuyError(f'{k} must be text.')
            b = buyer()
            if steps[u.path] == 'prepare':
                out = b.prepare(body.get('seller'), body.get('amount'), body.get('cap'), body.get('buyer'),
                                body.get('approver') or '')
            elif steps[u.path] == 'approve':
                out = b.approve(body.get('request_id'), body.get('approver'), body.get('signature'))
            elif steps[u.path] == 'confirm':
                out = b.confirm(body.get('request_id'), body.get('tx_hash'))
            elif steps[u.path] == 'vault_created':
                out = b.vault_created(body.get('tx_hash'))
            elif steps[u.path] == 'vault_tx':
                out = b.vault_tx(body.get('tx_hash'))
            elif steps[u.path] == 'vault_info':
                out = b.vault_info(body.get('vault'))
            elif steps[u.path] == 'vault_prepare':
                out = b.prepare_vault(body.get('seller'), body.get('amount'), body.get('buyer'), body.get('vault'))
            else:
                out = b.confirm_vault(body.get('request_id'), body.get('tx_hash'))
        except wb.BuyError as exc:
            return self.send(400, json.dumps({'error': str(exc)}), 'application/json')
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError, AttributeError, KeyError) as exc:
            return self.send(400, json.dumps({'error': 'Bad request: ' + type(exc).__name__}), 'application/json')
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            return self.send(502, json.dumps({'error': 'Chain or registry did not answer: ' + type(exc).__name__}),
                             'application/json')
        return self.send(200, json.dumps(out, indent=2), 'application/json')

    def log_message(self, fmt_, *args):
        pass


def main():
    srv = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    print('Human Yes: open http://127.0.0.1:%d to check a seller, or http://127.0.0.1:%d/buy to buy from your own '
          'testnet wallet' % (PORT, PORT), flush=True)
    srv.serve_forever()


if __name__ == '__main__':
    main()
