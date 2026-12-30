"""Install synthetic examples once, resuming only at verified order states."""
import time
from pathlib import Path
import requests
base='http://127.0.0.1:18040'
def post(path, **data):
    r=requests.post(base+path,headers={'X-Kitchen':'local'},json=data,timeout=95)
    r.raise_for_status()
def lookup(ref):
    orders=requests.get(base+'/board',timeout=60).json()['orders']
    return next((o for o in orders if o['id']==ref),None)
def settle(ref):
    for _ in range(180):
        order=lookup(ref)
        if order and order.get('error'):
            raise RuntimeError(f'{ref}: {order["error"]}. Review before retrying.')
        if order and not order.get('busy'):return order
        time.sleep(1)
    raise RuntimeError(f'{ref}: check Activepieces run history for a pending action')
def sample(i,name,cart,target):
    ref=f'FOOD-000000A10{i}'
    if not lookup(ref):
        post('/order',id=ref,name=name,phone=f'000000010{i}',address='Demo kitchen counter',cart=cart)
    order=settle(ref)
    actions={'Review':'Cancel' if target=='Cancelled' else 'Confirm','Confirmed':'Prepare',
             'Preparing':'Ready','Ready':'Dispatch','Dispatched':'Collect cash','Paid':'Deliver'}
    for _ in range(6):
        if order['state']==target:break
        action=actions[order['state']]
        post('/action',id=ref,action=action)
        order=settle(ref)
    if order['state']!=target or order.get('crm')!=target:
        raise RuntimeError(f'Check order and CRM state for {ref}')
    if target=='Delivered':
        assert order['payment'] and order['consumed'] and order['amount']==550
        if not order.get('rating'):post('/feedback',id=ref,score=5)
    else:assert not order.get('invoice') and not order.get('held')
    print(ref,target)
if __name__=='__main__':
    marker=Path('.local/examples-ready')
    if not marker.exists():
        sample(1,'Rahul Demo',{'Chicken biryani':2,'Coke':1},'Delivered')
        sample(2,'Priya Demo',{'Coke':25},'Unavailable')
        sample(3,'Arun Demo',{'Masala chai':1},'Cancelled')
        marker.touch()
