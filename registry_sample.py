"""Re-derive the "registry today" numbers on the local page.

    python3 registry_sample.py --n 400 > data/registry-snapshot.json

Lists every agent in Concordium's Agent Registry on each network, draws a fixed-seed
random sample of active agents, and runs the registry's own card check on each one.
Two workers with a pause, so it does not load the shared public service. Card checks
the registry could not answer are counted as unknown, not as failures.
"""
import argparse
import collections
import concurrent.futures as cf
from datetime import datetime, timezone
import json
import random
import time

import check as ck


def list_active(reg, network):
    agents, offset = [], 0
    while True:
        page = reg.call('list_agents', {'network': network, 'limit': 500, 'offset': offset})
        agents += page['agents']
        offset += 500
        if offset >= page['total']:
            return [a for a in agents if a['status'] == 'Active'], len(agents)
        time.sleep(0.5)


def card_result(reg, network, token_id):
    time.sleep(0.4)
    try:
        agent = reg.call('agent_of', {'network': network, 'token_id': token_id})
        badge = reg.call('check_badge', {'network': network, 'id': agent['token_address']})
    except (ck.Unreachable, KeyError, TypeError):
        return None, ''
    errors = [i.get('message', '') for i in badge.get('issues') or [] if i.get('severity') == 'error']
    if badge.get('badge_valid') is not True and errors and 'RPC' in errors[0]:
        return None, ''
    return badge.get('badge_valid') is True, (errors or [''])[0]


def sample(network, n, seed, reg):
    active, total = list_active(reg, network)
    rng = random.Random(seed)
    picked = rng.sample(active, min(n, len(active)))
    with cf.ThreadPoolExecutor(2) as ex:
        results = list(ex.map(lambda a: card_result(reg, network, a['token_id']), picked))
    known = [r for r in results if r[0] is not None]
    reasons = collections.Counter(r[1].split(' \u2014 ')[0][:80] for r in known if not r[0])
    owners = len({a['owner_account'] for a in active})
    passed = sum(1 for r in known if r[0])
    return {'agents': total, 'active': len(active), 'owners': owners, 'sampled': len(picked), 'known': len(known),
            'card_valid_in_sample': passed, 'card_valid_share': round(passed / max(1, len(known)), 3),
            'card_valid': round(len(active) * passed / max(1, len(known))),
            'top_failures': reasons.most_common(4)}


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    p.add_argument('--n', type=int, default=400)
    p.add_argument('--seed', type=int, default=20261207)
    a = p.parse_args()
    reg = ck.Registry()
    out = {'scanned_at': datetime.now(timezone.utc).strftime('%d %b %Y %H:%M UTC'), 'seed': a.seed,
           'method': 'Random sample of %d active agents per network; card check by the registry; '
                     'unknown answers excluded.' % a.n}
    for net in ('testnet', 'mainnet'):
        out[net] = sample(net, a.n, a.seed, reg)
    print(json.dumps(out, indent=2))


if __name__ == '__main__':
    main()
