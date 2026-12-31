"""Check enabled add-ons with GET requests and rejected empty orders only."""
import argparse
import requests

parser = argparse.ArgumentParser()
parser.add_argument('--edge', action='store_true')
parser.add_argument('--monitoring', action='store_true')
parser.add_argument('--port-offset', type=int, default=0, help='isolated QA port offset')
args = parser.parse_args()
if not (args.edge or args.monitoring):
    parser.error('choose --edge and/or --monitoring')

def url(port):
    return f'http://localhost:{port + args.port_offset}'

def get(port, path):
    r = requests.get(url(port) + path, headers={'Host':f'localhost:{port}'}, timeout=12)
    assert r.status_code == 200, (port, path, r.status_code)
    return r

flags = get(18040, '/addons').json()
if args.monitoring:
    assert flags['monitoring']
    assert 'Uptime Kuma' in get(13005, '/').text
    print('Kuma dashboard reachable')
if args.edge:
    assert flags['edge']
    assert 'Aarambh' in get(19000, '/admin').text
    assert requests.get(url(19000)+'/admin/api/services', timeout=5).status_code == 401
    for path in ['/', '/analytics', '/health', '/addons']:
        proxied = get(18080, path)
        assert proxied.headers.get('x-request-id') and proxied.content == get(18040, path).content
    assert 'orders' in get(18080, '/board').json()
    for host, header, expected in [('localhost:18080', True, 400), ('localhost:18080', False, 403),
                                    ('untrusted.invalid', True, 403)]:
        headers = {'Host':host}
        if header:
            headers['X-Kitchen'] = 'local'
        r = requests.post(url(18080)+'/order', json={}, headers=headers, timeout=8)
        assert r.status_code == expected, (host, header, r.status_code)
    print('Edge routing, protected admin API and rejected order checks passed')
