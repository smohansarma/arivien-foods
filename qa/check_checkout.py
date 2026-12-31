"""Exercise setup on files Git would ship. Does not start or touch containers."""
from pathlib import Path
import subprocess as sp,tempfile,sys,os
os.chdir(Path(__file__).resolve().parents[1])
with tempfile.TemporaryDirectory() as tmp:
    sp.run(['git','checkout-index','-a','--prefix='+tmp+'/'],check=True)
    os.chdir(tmp)
    assert not Path('.local').exists()
    def run(*cmd):sp.run(cmd,check=True,stdout=sp.DEVNULL)
    for script in Path('.').rglob('*.sh'):
        run('bash','-n',str(script))
        assert os.access(script,os.X_OK)
    run(sys.executable,'configure.py')
    saved={p:p.read_bytes() for p in Path('.local').glob('*') if p.is_file()}
    run(sys.executable,'configure.py')
    assert saved and all(p.read_bytes()==v for p,v in saved.items())
    run(sys.executable,'qa/verify.py')
    run(sys.executable,'qa/generate_data.py')
    sp.run([sys.executable,'qa/offline.py'],check=True)
    print('Clean checkout, configuration stability, isolation and offline checks passed')
