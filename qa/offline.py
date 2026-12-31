"""Exercise the real state machine with in-memory storage and simulated remote APIs."""
import os,sys,tempfile,json
from pathlib import Path
from collections import Counter
from run_qa import build_invalid_order_payload
base=Path(__file__).resolve().parent
sys.path.insert(0,str(base.parent/'app'))
with tempfile.TemporaryDirectory() as tmp:
    os.environ.update(ARIVIEN_KEYS=tmp,ARIVIEN_TWENTY=tmp+'/twenty',ARIVIEN_DB=':memory:')
    for name,value in [('chat.json','[1,1,"demo","dummy"]'),('items.json','{}'),('twenty','dummy')]:
        Path(tmp,name).write_text(value)
    import app
    # Same contact, different demo names. Whitespace and case must not split a profile.
    sample = dict(id='test', email='demo@example.test', phone='0000000001', address='Demo', name='Asha Demo')
    a, b, c = [app.export_order(dict(sample, name=n)) for n in ('Asha Demo',' ASHA  demo ','Bala Demo')]
    assert a['customer_key']==b['customer_key']!=c['customer_key']
    assert a['contact_key']==c['contact_key']
    assert not {'name','phone','address','email','token'} & a.keys()
    def api(url,body=None,method=None):
        if url==app.stock+'remove/':return {}
        if url.startswith(app.inv+'payments?'):return {'data':[]}
        if url==app.inv+'payments':return {'data':{'id':1}}
        if url==app.inv+'invoices/bulk':return {}
        if url.startswith(app.inv+'invoices/'):return {'data':{'balance':0}}
        raise AssertionError(url)
    app.api=api
    app.chat=lambda o:o.update(conversation=1)
    app.reply=lambda *args:None
    app.crm=lambda o:o.update(crm=o['state'])
    app.bill=lambda o:o.update(invoice='1',number='1',client='abc',amount=o['total'])
    def reject(fn,*args):
        try:fn(*args)
        except ValueError:return
        raise AssertionError('invalid input accepted')
    totals=Counter()
    for case in json.loads((base/'synthetic_customers.json').read_text())['customers']:
        app.db.execute('delete from orders')
        expected=case['expected']
        if case['invalid_order_type']:
            reject(app.create,build_invalid_order_payload(case))
            assert not app.allorders()
            totals['Rejected']+=1
            continue
        payload={k:case[k] for k in ('cart','phone','name','address')}
        payload['id']=case['order_id']
        o=app.create(payload)
        assert app.create(payload)['event']==o['event']
        assert o['total']==case['expected_total'] and o['needs']==case['expected_needs']
        app.items={k:(i,i) for i,k in enumerate(o['needs'])}
        app.balance=lambda:{k:18 if k=='cola' else 100000 for k in app.items}
        actions=['Confirm','Prepare','Ready','Dispatch','Collect cash','Deliver']
        if expected['final_state']=='Cancelled':actions=actions[:int(expected['invoice_created'])]+['Cancel']
        if expected['final_state']=='Unavailable':actions=['Confirm']
        for action in [None]+actions:
            if action:app.enqueue(o,action)
            event=o['event']
            app.run(event)
            assert app.run(event)=={'ignored':True}
            o=app.find_order(payload['id'])
        assert o['state']==expected['final_state'],case['order_id']
        for field,key in [('invoice','invoice_created'),('consumed','stock_consumed'),('payment','payment_recorded')]:
            assert bool(o.get(field))==expected[key]
        assert not o.get('held')
        totals[o['state']]+=1
    assert sum(totals.values())==500
    print('Offline state checks only:',totals)
