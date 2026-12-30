from pathlib import Path
import json,requests
file=Path(__file__).with_name('baseline_snapshot.json')
if not file.exists():
    def get(path):
        res=requests.get('http://127.0.0.1:18040/'+path,timeout=60)
        res.raise_for_status()
        return res.json()
    stock=get('stock')
    orders=get('board')['orders']
    if len(stock)!=25 or any(o['id'].startswith('FOOD-CA5') for o in orders):
        raise SystemExit('Use a clean QA installation or restore its baseline file.')
    file.write_text(json.dumps(dict(initial_stock=stock,existing_orders=orders)))
