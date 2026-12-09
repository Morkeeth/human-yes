"""Human Yes local page: check any Concordium seller agent in a browser.

    python3 app.py            then open http://127.0.0.1:8402

The check page is read only, with no scripts. The /buy page connects the visitor's own
Concordium wallet on testnet: the server prepares and verifies each payment, and the
wallet signs it. The server holds no keys. Every registry string is escaped, and the
page never loads a seller's card URL itself.
"""
import collections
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
:root{--paper:#f4f1ea;--ink:#191714;--mute:#6b655c;--line:#d8d2c6;--pay:#1f5c3a;--hold:#8a5a00;--no:#9b1c1c;--q:#4a4a4a}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.5 ui-sans-serif,-apple-system,"Helvetica Neue",Arial,sans-serif}
main{max-width:760px;margin:0 auto;padding:28px 20px 64px}
.brand{font:600 13px/1 ui-monospace,Menlo,monospace;letter-spacing:.08em;text-transform:uppercase;color:var(--mute)}
h1{font:500 clamp(30px,6vw,46px)/1.08 Georgia,"Times New Roman",serif;margin:14px 0 12px;letter-spacing:-.01em}
.lede{font-size:18px;max-width:34em;margin:0 0 6px}.who{color:var(--mute);margin:0 0 26px}
form{display:grid;grid-template-columns:2fr 1fr;gap:12px;border-top:2px solid var(--ink);padding-top:18px}
label{display:block;font-size:13px;color:var(--mute);margin-bottom:4px}
input,select{width:100%;height:48px;font:16px ui-monospace,Menlo,monospace;padding:0 12px;border:1px solid var(--line);background:#fffdf8;color:var(--ink);border-radius:4px}
input:focus,select:focus{outline:2px solid var(--ink);outline-offset:1px}
.money{display:grid;grid-template-columns:1fr 1fr;gap:12px;grid-column:1/-1}
button{grid-column:1/-1;font:600 16px/1 ui-sans-serif,-apple-system,sans-serif;padding:15px;border:0;border-radius:4px;background:var(--ink);color:var(--paper);cursor:pointer;touch-action:manipulation}
button:active{transform:translateY(1px)}
.hint{grid-column:1/-1;font-size:13px;color:var(--mute);margin:-4px 0 0}
.hint a{color:var(--ink)}
.result{margin-top:30px;border:1px solid var(--line);background:#fffdf8;border-radius:6px;overflow:hidden}
.verdict{padding:18px 20px;border-left:8px solid var(--q)}
.verdict b{display:block;font:600 13px/1 ui-monospace,Menlo,monospace;letter-spacing:.1em;margin-bottom:8px}
.verdict p{margin:0;font-size:17px}
.v-PAY{border-color:var(--pay)}.v-PAY b{color:var(--pay)}
.v-HOLD{border-color:var(--hold)}.v-HOLD b{color:var(--hold)}
.v-REFUSE{border-color:var(--no)}.v-REFUSE b{color:var(--no)}
dl{margin:0;padding:14px 20px;border-top:1px solid var(--line);display:grid;grid-template-columns:7em 1fr;gap:4px 12px;font-size:14px}
dt{color:var(--mute)}dd{margin:0;font-family:ui-monospace,Menlo,monospace;overflow-wrap:anywhere}dd a{color:var(--ink)}
ol{list-style:none;margin:0;padding:0;border-top:1px solid var(--line)}
ol li{padding:12px 20px 12px 64px;border-top:1px solid var(--line);position:relative}ol li:first-child{border-top:0}
ol li::before{position:absolute;left:20px;top:12px;font:600 12px/1.6 ui-monospace,Menlo,monospace}
ol li.ok::before{content:"yes";color:var(--pay)}ol li.skip::before{content:"n/a";color:var(--mute)}ol li.skip strong{color:var(--mute)}ol li.no::before{content:"no";color:var(--no)}
ol li strong{display:block;font-weight:600}ol li span{color:var(--mute);font-size:14px;overflow-wrap:anywhere}
.next{padding:14px 20px;border-top:1px solid var(--line);font-size:14px;color:var(--mute)}.next a{color:var(--ink)}
section.board{margin-top:44px;border-top:2px solid var(--ink);padding-top:18px}
h2{font:500 24px/1.2 Georgia,serif;margin:0 0 6px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:16px 0}
.cell{border:1px solid var(--line);background:#fffdf8;border-radius:6px;padding:14px 16px}
.cell .n{font:500 34px/1 Georgia,serif}.cell .of{color:var(--mute);font-size:14px;margin-top:6px}
.why{font-size:14px;color:var(--mute);margin:8px 0 0;padding-left:18px}.why li{margin:2px 0}code{font:13px ui-monospace,Menlo,monospace}
footer{margin-top:40px;font-size:13px;color:var(--mute)}footer a{color:var(--mute)}
@media (max-width:560px){main{padding-top:20px}h1{margin:10px 0 8px}.lede{font-size:16px}.who{margin-bottom:18px}form{grid-template-columns:1fr;gap:10px;padding-top:14px}.grid{grid-template-columns:1fr}dl{grid-template-columns:1fr}dt{margin-top:6px}}
"""

EXAMPLES = [('1391', 'testnet', '0.25', 'a seller that passes'), ('1391', 'testnet', '1.5', 'over the cap'),
            ('1392', 'testnet', '0.25', 'a revoked seller'), ('0', 'testnet', '0.25', 'a card that does not serve')]

PLAIN = {
    'badge short form does not match the on-chain token address': 'The badge names a different agent than the chain does.',
    'The card has no badge and does not match the one registered on chain.': 'The card has no badge and changed after it was registered.',
    'no agent_uri set on chain': 'No card address is set on chain.',
    'card URL did not return HTTP 200': 'The card address does not load.',
    'card SHA-256 does not match the on-chain metadata_hash': 'The card changed after it was registered.',
}

CLASS = {ck.PAY: 'PAY', ck.HOLD: 'HOLD', ck.REFUSE: 'REFUSE', ck.UNKNOWN: 'Q'}


def snapshot():
    try:
        return json.loads(SNAPSHOT.read_text())
    except (OSError, ValueError):
        return None


def fmt(n):
    return '{:,}'.format(int(n))


def board_html(snap):
    if not snap:
        return ''
    cells, fails = [], collections.Counter()
    for net in ('mainnet', 'testnet'):
        s = snap.get(net)
        if not s:
            continue
        missing = s.get('sampled', s['known']) - s['known']
        cells.append('<div class="cell"><div class="n">%d%%</div><div class="of">of a random sample of %s active %s '
                     'agents have a card that matches the chain. Read it as an estimate for all %s.%s Only %s '
                     'accounts registered those %s.</div></div>' % (
                         round(100 * s['card_valid_share']), fmt(s['known']), escape(net), fmt(s['active']),
                         ' The registry did not answer for %s more.' % fmt(missing) if missing > 0 else '',
                         fmt(s['owners']), fmt(s['active'])))
        for reason, n in s.get('top_failures', []):
            fails[reason] += n
    reasons = ''.join('<li>%s</li>' % escape(PLAIN.get(r, r)) for r, _ in fails.most_common(3))
    return ('<section class="board"><h2>The registry today</h2>'
            '<p>Concordium\'s Agent Registry lists every seller an agent could pay. Registration alone does not '
            'mean the seller\'s card is real. Most common card failures:</p>'
            '<ul class="why">%s</ul><div class="grid">%s</div>'
            '<p class="who">%s From the public Agent Registry, %s. The repository includes the script that '
            'repeats this count.</p></section>' % (
                reasons, ''.join(cells), escape(snap.get('method', '')), escape(snap.get('scanned_at', ''))))


def result_html(rep):
    a = rep.agent
    rows = ''
    if a:
        rows = '<dl><dt>Seller</dt><dd>token %s · %s</dd><dt>Card</dt><dd>%s</dd>%s</dl>' % (
            escape(str(a.get('token_id_u64', a.get('token_id', '')))), escape(str(a.get('token_address', ''))),
            escape(str(a.get('agent_uri', ''))),
            '<dt>Payee</dt><dd><a href="%s">%s</a></dd>' % (
                escape(ck.EXPLORER.format(network=rep.network, account=rep.payee)), escape(rep.payee))
            if rep.payee else '')
    checks = ''.join('<li class="%s"><strong>%s</strong><span>%s</span></li>' % (
        'ok' if c.ok is True else 'no' if c.ok is False else 'skip', escape(c.name), escape(c.detail)) for c in rep.checks)
    nxt = ''
    if rep.verdict == ck.HOLD:
        nxt = ('<div class="next">Over the cap, Human Yes holds the payment until a separate approver signs this '
               'exact payee, amount, nonce and expiry. <a href="%s#check-the-over-budget-approval-yourself">See the '
               'signed approval on testnet</a>, or <a href="/buy">approve one from your own wallet</a>.</div>' % REPO)
    return ('<div class="result" id="result"><div class="verdict v-%s"><b>%s</b><p>%s</p></div>%s%s%s</div>' % (
        CLASS[rep.verdict], escape(rep.verdict), escape(rep.summary), rows,
        '<ol>%s</ol>' % checks if checks else '', nxt))


def page(q, rep=None):
    seller = q.get('seller', EXAMPLES[0][0])
    network = q.get('network', 'testnet')
    amount = q.get('amount', '0.25')
    cap = q.get('cap', '1')
    opts = ''.join('<option value="%s"%s>%s</option>' % (n, ' selected' if n == network else '', n)
                   for n in ck.NETWORKS)
    ex = ', '.join('<a href="/?%s#result">%s</a>' % (escape(urlencode({'seller': s, 'network': n, 'amount': am, 'cap': '1'})),
                                             escape(label)) for s, n, am, label in EXAMPLES)
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Human Yes · check a seller agent before you pay it</title><style>%s</style></head><body><main>'
            '<div class="brand">Human Yes</div>'
            '<h1>Check who your agent is paying.</h1>'
            '<p class="lede">Before your buying agent pays another agent on Concordium, check that a real, '
            'identity-verified person stands behind it. Get one answer: pay, hold for approval, or refuse.</p>'
            '<p class="who">For teams that let AI agents buy data, reports or API calls from other agents.</p>'
            '<form method="get" action="/#result">'
            '<div><label for="seller">Seller agent: token id or badge address</label>'
            '<input id="seller" name="seller" value="%s" placeholder="1391" autocomplete="off" autocapitalize="off" '
            'spellcheck="false" required></div>'
            '<div><label for="network">Network</label><select id="network" name="network">%s</select></div>'
            '<div class="money"><div><label for="amount">Payment, CCD</label><input id="amount" name="amount" '
            'value="%s" inputmode="decimal"></div><div><label for="cap">Your cap, CCD</label><input id="cap" '
            'name="cap" value="%s" inputmode="decimal"></div></div>'
            '<button type="submit">Check seller</button>'
            '<p class="hint">Try %s.</p></form>%s%s'
            '<footer>Read only: no wallet, no keys, nothing is sent. Data comes from Concordium\'s Agent Registry '
            'and public nodes at the moment you check. A pass means an accountable person stands behind the seller; '
            'it does not prove the seller is honest. <a href="/buy">Buy from your own testnet wallet</a> · '
            '<a href="%s">Code and command line</a>.</footer>'
            '</main></body></html>') % (CSS, escape(seller), opts, escape(amount), escape(cap), ex,
                                        result_html(rep) if rep else '', board_html(snapshot()), REPO)


BUY_CSS = """
.steps{margin:0 0 22px;padding-left:20px;color:var(--q)}.steps li{margin:4px 0;padding:0;border:0;display:list-item}
.row{grid-column:1/-1}.connect{margin-bottom:12px}
.accounts{font:13px ui-monospace,Menlo,monospace;color:var(--mute);word-break:break-all;margin:0 0 18px}
.status{margin:22px 0 0;padding:14px 16px;border-left:3px solid var(--line);background:#fffdf8}
.status.good{border-color:var(--pay)}.status.bad{border-color:var(--no)}
.approve{margin-top:22px;border:1px solid var(--line);background:#fffdf8;border-radius:6px;padding:16px}
.approve pre,.receipt pre{white-space:pre-wrap;word-break:break-all;font:13px/1.5 ui-monospace,Menlo,monospace;margin:10px 0 14px}
.receipt{margin-top:22px}.receipt a{color:var(--ink);font-weight:600}
.decision{font:600 13px/1 ui-monospace,Menlo,monospace;letter-spacing:.08em;color:var(--mute)}
#vault-box{margin:0 0 22px}#vault-box .money{margin:10px 0 12px}#vault-box button{width:100%}
"""


def buy_page():
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Human Yes · buy from your own wallet</title><style>%s%s</style>'
            '<script src="/vendor/concordium.web.min.js"></script>'
            '<script src="/vendor/concordiumHelpers.min.js"></script>'
            '<script src="/static/buy.js"></script></head><body><main>'
            '<div class="brand">Human Yes · testnet</div>'
            '<h1>Buy from an agent with your own wallet.</h1>'
            '<p class="lede">Your wallet pays a seller agent in test CCD. Human Yes checks the seller first. '
            'Above your cap, a second account you name must sign that exact payment before it can be sent.</p>'
            '<ol class="steps"><li>Concordium Wallet for Web on Testnet, with two funded accounts: a buyer and an approver.</li>'
            '<li>Connect both accounts to this page.</li>'
            '<li>Buy within your cap, then buy above it and approve.</li></ol>'
            '<button id="connect" class="connect" type="button">Connect wallet</button>'
            '<p id="accounts" class="accounts"></p>'
            '<div id="vault-box" class="approve"><div class="decision">OPTIONAL · CAP ENFORCED BY THE CHAIN</div>'
            '<p>Move test CCD into your own vault contract. Money leaves it only through a payment, and above the cap '
            'only after the approver sends its own approve transaction. Without a vault, this app enforces the cap.</p>'
            '<div class="money"><div><label for="deposit">Deposit, CCD</label><input id="deposit" value="5" inputmode="decimal"></div>'
            '<div><label for="vault">Vault contract index</label><input id="vault" placeholder="none: app enforces the cap" autocomplete="off"></div></div>'
            '<button id="create-vault" type="button">Create a vault from the buyer account</button></div>'
            '<form id="buy-form">'
            '<div class="row"><label for="seller">Seller agent on testnet: token id</label>'
            '<input id="seller" value="1391" autocomplete="off" required></div>'
            '<div class="money"><div><label for="amount">Payment, CCD</label><input id="amount" value="0.25" inputmode="decimal"></div>'
            '<div><label for="cap">Your cap, CCD</label><input id="cap" value="1" inputmode="decimal"></div></div>'
            '<div class="row"><label for="buyer">Buyer account (pays)</label><input id="buyer" autocomplete="off" required></div>'
            '<div class="row"><label for="approver">Approver account (signs above the cap)</label><input id="approver" autocomplete="off"></div>'
            '<button id="buy-submit" type="submit">Check seller and buy</button></form>'
            '<p id="status" class="status">You can check a seller now. Connect your wallet to buy.</p>'
            '<div id="approve-box" class="approve" hidden><div class="decision">HOLD FOR APPROVAL</div>'
            '<p>Approver <code id="approver-name"></code> approves this exact payment in the wallet:</p>'
            '<pre id="approval-text"></pre><button id="approve" type="button">Sign as approver, then send</button></div>'
            '<div id="receipt" class="receipt" hidden><div class="decision" id="decision"></div>'
            '<p><a id="receipt-link" target="_blank" rel="noopener noreferrer"></a></p>'
            '<details><summary>Receipt, also saved in receipts/</summary><pre id="receipt-json"></pre></details></div>'
            '<footer>Testnet only. This page holds no keys: your wallet signs, and the server reads the result back from the chain '
            'before it calls a purchase paid. Without a vault, this buyer application enforces the cap; with a vault, the chain does. '
            '<a href="/">Check a seller without a wallet</a> · <a href="%s">Code</a>.</footer>'
            '</main></body></html>') % (CSS, BUY_CSS, REPO)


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
    def send(self, code, body, ctype, csp=READ_ONLY_CSP):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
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
        if u.path == '/buy':
            return self.send(200, buy_page(), 'text/html; charset=utf-8', BUY_CSP)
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
