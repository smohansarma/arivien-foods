"""Check installation isolation using the actual resolved Compose model."""
import json,subprocess,os
from pathlib import Path
root=Path(__file__).resolve().parents[1]
os.chdir(root)
def model(*args):
    return json.loads(subprocess.check_output(['docker','compose','-p','arivien-foods','-f','compose.yaml',*args,'config','--format','json']))
base=model()
assert len(model('--profile','mail')['services'])==22
assert len(model('--profile','edge')['services'])==21
assert len(model('--profile','monitoring')['services'])==20
assert len(model('--profile','monitoring','--profile','edge')['services'])==22
all_services=model('--profile','mail','--profile','monitoring','--profile','edge')
assert len(base['services'])==19
assert len(all_services['services'])==25
ports=set()
for v in all_services['volumes'].values():
    assert not v.get('external') and v['name'].startswith('arivien-foods_')
for s in all_services['services'].values():
    assert s['restart']=='no' and s['mem_limit'] and s['cpus']
    for port in s.get('ports',[]):
        assert port['host_ip']=='127.0.0.1'
        ports.add(int(port['published']))
    for v in s.get('volumes',[]):
        if v['type']=='bind':assert Path(v['source']).resolve().is_relative_to(root)
assert ports=={13000,13001,13002,13003,13004,18040,18096,18025,18026,18027,13005,18080,19000}
assert all(Path(v['file']).resolve().is_relative_to(root/'.local') for v in all_services['secrets'].values())
for f in Path('.local').rglob('*'):
    if f.is_file() and f.suffix!='.log' and 'env' not in f.parts:assert f.stat().st_mode & 0o077==0,f
print('Isolated ports, mounts, resource limits, mail profiles and local credentials checked')

# Validate the analytics bootstrap without contacting any running services.
services=base['services']
assert services['metabase']['image']=='metabase/metabase:v0.64.15'
assert services['bi-db']['image']=='postgres:16'
for name in ('bi-db','analytics-sync'):
    assert not services[name].get('ports')
    assert 'bi' in services[name]['networks']
assert Path(services['analytics-sync']['build']['context']).resolve()==root/'analytics'
for src,dst in [('analytics-export-token','runtime/analytics-export-token'),
                ('analytics-export-token','analytics-secrets/analytics_export_token'),
                ('metabase-embedding-key','runtime/metabase-embedding-key'),
                ('analytics-etl-password','analytics-secrets/analytics_etl_password')]:
    secret=(root/'.local'/src).read_bytes()
    assert secret and secret==(root/'.local'/dst).read_bytes()

# Optional services must stay private and be absent from the default stack.
optional={'kuma','edge-proxy','edge-control'}
assert optional.isdisjoint(services)
for name in optional:
    s=all_services['services'][name]
    assert not s.get('privileged') and s.get('network_mode') != 'host'
    assert all(v['target']!='/var/run/docker.sock' for v in s.get('volumes',[]))
    assert int(s['mem_limit']) <= 320*1024**2
registry=json.loads(Path('optional/registry.json').read_text())
assert registry['services'][0]['blue']==['orders:8040']
assert registry['services'][0]['retry']==0
assert not set(all_services['services']['edge-proxy']['environment']) & {'DEMO_PASSWORD'}
