"""Write an evidence-based Markdown summary and fail closed on incomplete runs."""
import csv,json
from pathlib import Path
from collections import Counter
here=Path(__file__).resolve().parent
def read(name):return json.loads((here/name).read_text())
rows=list(csv.DictReader((here/'test_results.csv').open()))
passed=Counter(x['scenario'] for x in rows if x['status']=='PASS')
expected=read('synthetic_customers.json')['meta']['scenario_counts']
checks=read('integration_validation.json')
load=read('concurrency_results.json')['results']
bad=sum(x['errors'] for x in load)
stock=checks['inventree']
ok=(len(rows)==len({x['customer_id'] for x in rows})==500 and passed==expected
    and not checks['issues_count'] and not stock['ledger_mismatches']
    and not stock['negative_stock_items'] and stock['total_items']==25
    and checks['sqlite']['qa_orders_present']==485 and checks['activepieces']['runs_inspected']>0
    and len(load)==20 and not bad)
out=['# Arivien Foods integration test',checks['generated_at'],'','| Scenario | Passed | Expected |','|---|---:|---:|']
out.extend(f'| {name} | {passed[name]} | {count} |' for name,count in expected.items())
out+=['',f"Reconciliation issues: {checks['issues_count']}",f"Stock mismatches: {stock['ledger_mismatches']}",
      f"Benchmark request errors: {bad}",'The benchmark covers reads and invalid submissions, not concurrent purchases.',
      '', 'Result: '+('PASS' if ok else 'CHECK REQUIRED')]
(here/'REPORT.md').write_text('\n'.join(out)+'\n')
print('\n'.join(out))
if not ok:raise SystemExit(1)
