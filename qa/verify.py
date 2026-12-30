"""Check installation isolation using the actual resolved Compose model."""
import json,subprocess,os
from pathlib import Path
root=Path(__file__).resolve().parents[1]
os.chdir(root)
def model(*args):
    return json.loads(subprocess.check_output(['docker','compose','-p','arivien-foods','-f','compose.yaml',*args,'config','--format','json']))
base=model()
all_services=model('--profile','mail')
assert len(base['services'])==16
assert len(all_services['services'])==19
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
assert ports=={13000,13001,13002,13003,18040,18096,18025,18026,18027}
assert all(Path(v['file']).resolve().is_relative_to(root/'.local') for v in all_services['secrets'].values())
for f in Path('.local').rglob('*'):
    if f.is_file() and f.suffix!='.log' and 'env' not in f.parts:assert f.stat().st_mode & 0o077==0,f
print('Isolated ports, mounts, resource limits, mail profiles and local credentials checked')
