"""Single-process local demo. SQLite persists order state and one-time event receipts."""
import os,sqlite3,json,uuid,secrets,time,re,threading,hashlib,hmac,base64
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import quote,urlsplit,parse_qs
from datetime import datetime,timezone

def key(name):return Path(os.environ.get('ARIVIEN_KEYS','/keys'),name).read_text().strip()
def opt_key(name):
 try:return key(name)
 except OSError:return ''
def addons():
 flags=json.loads(opt_key('addons.json') or '{}')
 return {name:bool(flags.get(name)) for name in ('monitoring','edge')}
def kitchen_host(host):
 return host in ('localhost:18040','127.0.0.1:18040') or (
  host in ('localhost:18080','127.0.0.1:18080') and addons()['edge'])
def twenty():return Path(os.environ.get('ARIVIEN_TWENTY','/twenty')).read_text().strip()
acct,inbox,ident,cwkey=json.loads(key('chat.json'))
items=json.loads(key('items.json'))
cw='http://cw-rails:3000/api/v1/accounts/'+str(acct)
pub='http://cw-rails:3000/public/api/v1/inboxes/'+ident+'/contacts'
inv='http://in-web/api/v1/'
ap='http://activepieces/api/v1/'
stock='http://proxy/api/stock/'
tw='http://tw-server:3000/graphql'
analytics_url=os.environ.get('ARIVIEN_ANALYTICS_URL','http://analytics-sync:8050')
metabase_internal=os.environ.get('ARIVIEN_METABASE_INTERNAL','http://metabase:3000')
metabase_public=os.environ.get('ARIVIEN_METABASE_PUBLIC','http://localhost:13004')
here=Path(__file__).parent
menu=json.loads((here/'menu.json').read_text())
def api(url,body=None,method=None):
 h={'Content-Type':'application/json','Accept':'application/json'}
 if url.startswith(cw):h.update(api_access_token=cwkey)
 elif url.startswith(inv):h.update({'X-API-TOKEN':key('invoice'),'X-Requested-With':'XMLHttpRequest','Host':'localhost:13002'})
 elif url.startswith(stock):h.update(Authorization='Token '+key('inventory'),Host='127.0.0.1:13003')
 elif url==tw:h.update(Authorization='Bearer '+twenty(),Host='localhost:13000')
 try:
  with urlopen(Request(url,data=None if body is None else json.dumps(body).encode(),headers=h,method=method),timeout=30) as r:
   raw=r.read()
   return json.loads(raw) if raw else {}
 except HTTPError as e:raise ValueError(urlsplit(url).hostname+' HTTP '+str(e.code)) from None
 except (OSError,ValueError):raise ValueError(urlsplit(url).hostname+' unavailable') from None

def gql(q,**v):
 r=api(tw,{'query':q,'variables':v})
 if r.get('errors'):raise ValueError('Twenty '+str(r['errors'][0].get('extensions',{}).get('code','GraphQL error')))
 return r['data']
def test():
 for name,fn in [('Activepieces',lambda:api(ap+'flags')),('Chatwoot',lambda:api(cw+'/inboxes')),('InvenTree',lambda:api(stock+'1/')),('Invoice Ninja',lambda:api(inv+'clients?per_page=1')),('Twenty',lambda:gql('{people(first:1){edges{node{id}}}}') if twenty() else 'Key pending')]:
  try:
   result=fn();print(name,result if isinstance(result,str) else 'connected')
  except Exception as e:print(name,str(e)[:70])
guard=threading.RLock()
db=sqlite3.connect(os.environ.get('ARIVIEN_DB','/data/orders.db'),isolation_level=None,check_same_thread=False)
db.execute('PRAGMA journal_mode=WAL')
db.execute('PRAGMA busy_timeout=5000')
db.execute('CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,doc TEXT)')
db.execute('CREATE TABLE IF NOT EXISTS order_events(id INTEGER PRIMARY KEY AUTOINCREMENT,order_id TEXT,ts REAL,event_type TEXT,from_state TEXT,to_state TEXT,action TEXT,detail TEXT)')
def record_event(order_id,event_type,from_state=None,to_state=None,action=None,detail=None):
 try:
  db.execute('INSERT INTO order_events(order_id,ts,event_type,from_state,to_state,action,detail) VALUES(?,?,?,?,?,?,?)',
             (order_id,time.time(),event_type,from_state,to_state,action,str(detail)[:240] if detail else None))
 except Exception:pass
def export_order(o):
 email=(o.get('email') or '').strip().lower()
 phone=(o.get('phone') or '').strip()
 name=(o.get('name') or 'Demo customer').strip()
 norm_name=' '.join(name.lower().split())
 contact_key=hashlib.sha256(email.encode()).hexdigest()[:24] if email else hashlib.sha256(o['id'].encode()).hexdigest()[:24]
 # Composite identity (email + normalized name) matches Invoice Ninja client semantics and avoids
 # collapsing distinct customers who reuse the same demo phone number, while retaining the demo display name and phone suffix.
 ckey=hashlib.sha256(f'{email}|{norm_name}'.encode()).hexdigest()[:24] if email else contact_key
 is_syn=('demo' in email or 'example.test' in email or 'demo' in name.lower())
 out={k:v for k,v in info(o).items() if k not in ('phone','address','name')}
 out.update(customer_key=ckey,contact_key=contact_key,display_name=name,phone_last4=phone[-4:] if len(phone)>=4 else None,is_synthetic=is_syn)
 return out
def sign_metabase_embed(dashboard_id,params=None,exp_seconds=600):
 secret=opt_key('metabase-embedding-key')
 if not secret or not dashboard_id:return None
 b64=lambda b:base64.urlsafe_b64encode(b).rstrip(b'=').decode()
 hdr=b64(json.dumps({'alg':'HS256','typ':'JWT'},separators=(',',':')).encode())
 pld=b64(json.dumps({'resource':{'dashboard':int(dashboard_id)},'params':params or {},'exp':int(time.time())+exp_seconds},separators=(',',':')).encode())
 msg=(hdr+'.'+pld).encode()
 sig=b64(hmac.new(secret.encode(),msg,hashlib.sha256).digest())
 return hdr+'.'+pld+'.'+sig
def metabase_dashboards():
 raw=opt_key('metabase-dashboards.json')
 if not raw:return {}
 try:return json.loads(raw)
 except Exception:return {}
def analytics_fetch(path,method='GET',timeout=4):
 try:
  req=Request(analytics_url+path,data=b'{}' if method=='POST' else None,headers={'Content-Type':'application/json','Accept':'application/json'},method=method)
  with urlopen(req,timeout=timeout) as r:return json.loads(r.read())
 except Exception as e:return {'online':False,'error':type(e).__name__}
def metabase_online():
 try:
  with urlopen(Request(metabase_internal+'/api/health'),timeout=2) as r:
   return json.loads(r.read()).get('status')=='ok'
 except Exception:return False
def find_order(oid):
 o=next((x for x in allorders() if x['id']==oid),None)
 if not o:raise ValueError('Order not found')
 return o
def save(o):db.execute('INSERT OR REPLACE INTO orders VALUES(?,?)',(o['id'],json.dumps(o)))
def allorders():return [json.loads(r[0]) for r in db.execute('SELECT doc FROM orders ORDER BY rowid DESC')]
def once(o,k,func):
 if k not in o:
  o[k]=func();save(o)
 return o[k]
def info(o):return {k:v for k,v in o.items() if k not in ('event','source','pending','email','token')}
def balance():
 rows={r['pk']:r for r in api(stock+'?limit=100')['results']}
 out={}
 for k,(part,i) in items.items():
  item=rows.get(i,{})
  out[k]=int(float(item['quantity'])) if item.get('part')==part and item.get('status')==10 and item.get('in_stock') and not item.get('expired') else 0
 return out
def available(o):
 qty=balance()
 for x in allorders():
  if x.get('held') and x['id']!=o['id']:
   for k,n in x['needs'].items():qty[k]-=n
 return [k for k,n in o['needs'].items() if qty[k]<n]
def crm(o):
 if not twenty():return
 def person():
  r=gql('query($email:String!){people(filter:{emails:{primaryEmail:{eq:$email}}},first:1){edges{node{id}}}}',email=o['email'])['people']['edges']
  if r:return r[0]['node']['id']
  return gql('mutation($d:PersonCreateInput!){createPerson(data:$d){id}}',d={'name':{'firstName':o['name'],'lastName':'Demo'},'emails':{'primaryEmail':o['email']}})['createPerson']['id']
 pid=once(o,'person',person)
 def deal():
  stage={'Delivered':'CUSTOMER'}.get(o['state'],'NEW')
  return gql('mutation($d:OpportunityCreateInput!){createOpportunity(data:$d){id}}',d={'name':o['id']+' | '+o['state']+' | Food demo','amount':{'currencyCode':'INR','amountMicros':o['total']*1000000},'pointOfContactId':pid,'stage':stage})['createOpportunity']['id']
 created='opportunity' not in o
 oid=once(o,'opportunity',deal)
 stage={'Delivered':'CUSTOMER'}.get(o['state'],'NEW')
 if not created:
  gql('mutation($id:UUID!,$d:OpportunityUpdateInput!){updateOpportunity(id:$id,data:$d){id}}',id=oid,d={'name':o['id']+' | '+o['state']+' | Food demo','stage':stage})
 o['crm']=o['state'];save(o)
def bill(o):
 def client():
  name='Food demo '+o['name']
  r=api(inv+'clients?email='+quote(o['email']))['data']
  for c in r:
   if c['name']==name and any(a.get('email')==o['email'] for a in c['contacts']):return c['id']
  return api(inv+'clients',dict(name=name,contacts=[dict(email=o['email'])],settings={'currency_id':'11'}))['data']['id']
 c=once(o,'client',client)
 def issue():
  existing=api(inv+'invoices?client_id='+quote(c)+'&per_page=100').get('data',[])
  r=next((x for x in existing if x.get('po_number')==o['id'] and not x.get('is_deleted')),None)
  if not r:
   lines=[dict(product_key=k,cost=menu[k]['price'],quantity=q) for k,q in o['cart'].items()]
   lines.append(dict(product_key='Delivery',cost=30,quantity=1))
   r=api(inv+'invoices?mark_sent=true',dict(client_id=c,line_items=lines,po_number=o['id'],public_notes='Local demonstration only'))['data']
  o.update(number=r['number'],amount=r['amount'])
  return r['id']
 once(o,'invoice',issue)
 if float(o['amount'])!=o['total']:raise ValueError('Invoice total mismatch')
def reply(o,text):
 def send():
  return api(cw+'/conversations/'+str(o['conversation'])+'/messages',dict(content=o['id']+' · '+text,message_type='outgoing',private=False))['id']
 once(o,'msg_'+o['state'],send)
def chat(o):
 src=once(o,'source',lambda:api(pub,dict(name=o['name'],email=o['email'],identifier=o['email']))['source_id'])
 url=pub+'/'+quote(src,safe='')+'/conversations'
 cid=once(o,'conversation',lambda:api(url,{})['id'])
 content=', '.join(f'{q} × {k}' for k,q in o['cart'].items())
 once(o,'received',lambda:api(url+'/'+str(cid)+'/messages',{'content':f"{o['id']} · {content} · ₹{o['total']} COD · {o['address']} · {o['phone']}"})['id'])
states={'New':['Receive'],'Review':['Confirm','Cancel'],'Confirmed':['Prepare','Cancel'],'Preparing':['Ready'],'Ready':['Dispatch'],'Dispatched':['Collect cash'],'Paid':['Deliver']}
def process(o,act):
 if act=='Sync CRM':
  if not twenty():raise ValueError('Twenty key pending')
  crm(o);return
 if act=='Receive':
  o['state']='Review';msg='Request received. Waiting for kitchen confirmation.'
 elif act=='Confirm':
  shortage=available(o)
  if shortage:
   o['state']='Unavailable';msg='Unavailable ingredients: '+', '.join(shortage)+'. Please choose another item.'
  else:
   o['held']=True;save(o)
   try:bill(o)
   except Exception:
    o['held']=False;save(o);raise
   o['state']='Confirmed';msg=f"Order confirmed. Invoice {o['number']} · ₹{o['total']} due on delivery."
 elif act=='Cancel':
  if o.get('invoice'):
   once(o,'void',lambda:api(inv+'invoices/bulk',dict(ids=[o['invoice']],action='cancel')) is not None)
  o['held']=False;o['state']='Cancelled';msg='Order cancelled.'
 elif act=='Prepare':
  if not o.get('consumed'):
   if available(o):raise ValueError('Recheck stock before cooking')
   payload={'items':[dict(pk=items[k][1],quantity=n) for k,n in o['needs'].items()],'notes':o['id']}
   for attempt in range(5):
    try:
     api(stock+'remove/',payload);break
    except ValueError as e:
     if str(e)!='proxy HTTP 500' or attempt==4:raise
     time.sleep(1.5*(attempt+1))
   o.update(consumed=True,held=False);save(o)
  o['state']='Preparing';msg='The kitchen is preparing your food.'
 elif act=='Ready':o['state']='Ready';msg='Packed and ready for pickup.'
 elif act=='Dispatch':
  o['driver']=['Anu','Dev','Meera'][int(o['id'][-2:],16)%3]
  o['state']='Dispatched';msg='Your order is out for delivery with '+o['driver']+'.'
 elif act=='Collect cash':
  def pay():
   existing=api(inv+'payments?client_id='+quote(o['client'])+'&per_page=100').get('data',[])
   hit=next((p for p in existing if p.get('transaction_reference')==o['id'] and not p.get('is_deleted')),None)
   if hit:return hit['id']
   return api(inv+'payments',dict(client_id=o['client'],amount=o['total'],transaction_reference=o['id'],invoices=[dict(invoice_id=o['invoice'],amount=o['total'])]))['data']['id']
  once(o,'payment',pay)
  if float(api(inv+'invoices/'+o['invoice'])['data']['balance'])!=0:raise ValueError('Review payment balance')
  o['state']='Paid';msg='Payment recorded. Thank you!'
 elif act=='Deliver':o['state']='Delivered';msg='Delivered. How was your meal? Please rate it from 1 to 5.'
 else:raise ValueError('Invalid transition')
 save(o);reply(o,msg)
 if act=='Prepare':
  try:
   qty=balance()
   low=[k for k in o['needs'] if qty[k]<o['needs'][k]*2]
   if low:
    api(cw+'/conversations/'+str(o['conversation'])+'/messages',dict(content='Purchasing review: low stock for '+', '.join(low),message_type='outgoing',private=True))
    record_event(o['id'],'low_stock_alert',to_state=o['state'],action=act,detail='Low stock: '+', '.join(low))
  except Exception: o['stock_alert']='Review inventory manually'
 if twenty() and act in ('Receive','Confirm','Cancel','Deliver','Sync CRM'):
  try:crm(o)
  except Exception as e:o['crm']='Pending · '+str(e)[:60]
 elif not twenty():o['crm']='Key pending'
def enqueue(o,act):
 if act not in states.get(o['state'],[])+['Sync CRM']:raise ValueError('Action unavailable')
 if o.get('pending'):raise ValueError('Already queued')
 o.update(event=secrets.token_hex(24),pending=act,queued=time.time(),error='',busy=act)
 save(o)
def dispatch(o):
 try:
  api(ap+'webhooks/'+key('flow'),{'event':o['event'],'action':o['pending'],'order':o['id'],'messageId':o['received']})
 except Exception as e:
  if o.get('pending'):o['error']='Webhook delivery uncertain. Check Activepieces.';save(o)
def run(event):
 with guard:
  o=next((x for x in allorders() if event and x.get('event')==event),None)
  if not o or not o.get('pending'):return {'ignored':True}
  act=o.pop('pending');o.pop('event');o['error']='Interrupted. Reconcile records before retry.';o['busy']='';o['last']=act;prev_state=o.get('state');save(o)
  try:
   process(o,act);o['error']='';o['last']=''
   record_event(o['id'],'state_change',from_state=prev_state,to_state=o.get('state'),action=act)
  except Exception as e:
   o['error']=str(e)[:100];print(o['id'],act,type(e).__name__,o['error'])
   record_event(o['id'],'error',from_state=prev_state,to_state=o.get('state'),action=act,detail=o['error'])
  save(o)
  if o['error']:raise ValueError(o['error'])
  return {'order':o['id'],'state':o['state']}
def sync_when_ready():
 # Queue each previously unsynced order once on a newly supplied key.
 previous=''
 while True:
  time.sleep(15)
  try:
   now=twenty()
   if now and now!=previous:
    gql('{people(first:1){edges{node{id}}}}')
    with guard:
     for o in allorders():
      if o.get('crm')=='Key pending' and not o.get('pending') and not o.get('error'):
       enqueue(o,'Sync CRM');dispatch(o)
   previous=now
  except Exception as e:
   print('CRM pending',type(e).__name__)
   time.sleep(120)
def create(data):
 if not isinstance(data,dict):raise ValueError('Invalid order payload')
 order=data.get('id')
 if not isinstance(order,str) or not re.fullmatch('FOOD-[0-9A-F]{10}',order):raise ValueError('Order reference required')
 existing=next((x for x in allorders() if x['id']==order),None)
 if existing:return existing
 raw_cart=data.get('cart')
 if not isinstance(raw_cart,dict):raise ValueError('Choose 1–50 of each item')
 cart={}
 for k,v in raw_cart.items():
  if isinstance(v,bool) or (isinstance(v,float) and not v.is_integer()):raise ValueError('Choose 1–50 of each item')
  n=int(v)
  if n:cart[k]=n
 if not cart or any(k not in menu or n<1 or n>50 for k,n in cart.items()):raise ValueError('Choose 1–50 of each item')
 needs={}
 for k,n in cart.items():
  for i,a in menu[k]['recipe'].items():needs[i]=needs.get(i,0)+a*n
 if not all(isinstance(data.get(f),str) for f in ('name','phone','address')):raise ValueError('Check demo name, 10-digit phone and delivery address')
 name=data['name'].strip()
 phone=data['phone'].strip()
 address=data['address'].strip()
 if not (1<len(name)<=60 and re.fullmatch('[0-9]{10}',phone) and 2<len(address)<=180):raise ValueError('Check demo name, 10-digit phone and delivery address')
 o=dict(id=order,state='New',name=name,phone=phone,email='demo'+phone+'@example.test',address=address,cart=cart,needs=needs,total=30+sum(n*menu[k]['price'] for k,n in cart.items()),created=time.time())
 save(o)
 record_event(order,'created',to_state='New',detail=f'Total INR {o["total"]}')
 try:chat(o);enqueue(o,'Receive')
 except Exception as e:o.update(error=str(e)[:80],last='Receive');save(o)
 return o
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*a):pass
 def send(self,data,status=200,typ='application/json'):
  b=data if isinstance(data,bytes) else json.dumps(data).encode()
  self.send_response(status);self.send_header('Content-Type',typ);self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def do_GET(self):
  parsed=urlsplit(self.path);path=parsed.path
  if path=='/health':return self.send({'online':True})
  if path=='/internal/export':
   expected=opt_key('analytics-export-token')
   supplied=self.headers.get('X-Analytics-Token','')
   if not expected or not hmac.compare_digest(supplied,expected):return self.send({'error':'forbidden'},403)
   qs=parse_qs(parsed.query)
   try:since_id=int(qs.get('since_event_id',['0'])[0])
   except ValueError:since_id=0
   with guard:
    last_ts_map={r[0]:r[1] for r in db.execute('SELECT order_id,MAX(ts) FROM order_events GROUP BY order_id').fetchall()}
    ords=[]
    for o in allorders():
     eo=export_order(o)
     ts_cands=[x for x in (o.get('created'),o.get('queued'),last_ts_map.get(o['id'])) if x]
     eo['last_event_ts']=max(ts_cands) if ts_cands else None
     ords.append(eo)
    ev_rows=db.execute('SELECT id,order_id,ts,event_type,from_state,to_state,action,detail FROM order_events WHERE id>? ORDER BY id ASC LIMIT 2000',(since_id,)).fetchall()
    evs=[dict(id=r[0],order_id=r[1],ts=r[2],event_type=r[3],from_state=r[4],to_state=r[5],action=r[6],detail=r[7]) for r in ev_rows]
   return self.send(dict(menu=menu,orders=ords,events=evs))
  if not kitchen_host(self.headers.get('Host')):return self.send({},403)
  if path=='/addons':return self.send(addons())
  if path=='/':return self.send((here/'index.html').read_bytes(),200,'text/html; charset=utf-8')
  if path=='/analytics':return self.send((here/'analytics.html').read_bytes(),200,'text/html; charset=utf-8')
  if path=='/analytics/status':
   st=analytics_fetch('/status',timeout=4)
   st['metabase_online']=metabase_online()
   st['metabase_url']=metabase_public
   st['dashboards']=[{'slug':k,'id':v.get('id'),'title':v.get('title'),'embeddable':bool(v.get('embeddable'))} for k,v in metabase_dashboards().items()]
   return self.send(st)
  if path.startswith('/analytics/embed/'):
   slug=path.split('/analytics/embed/',1)[1].strip('/')
   dmap=metabase_dashboards()
   entry=dmap.get(slug)
   if not entry or not entry.get('embeddable'):return self.send({'error':'Dashboard not configured for embedding'},404)
   if not metabase_online():return self.send({'error':'Metabase is currently offline'},503)
   tok=sign_metabase_embed(entry['id'])
   if not tok:return self.send({'error':'Embedding key not configured'},503)
   return self.send({'slug':slug,'title':entry.get('title'),'url':f'{metabase_public}/embed/dashboard/{tok}#bordered=false&titled=false','expires_in':600})
  if path=='/board':
   with guard:
    rows=[]
    for o in allorders():
     actions=states.get(o['state'],[])
     if o.get('pending'):actions=['Resend'] if time.time()-o['queued']>75 else []
     elif o.get('error'):actions=['Retry']
     elif twenty() and o.get('crm')!=o['state']:actions=actions+['Sync CRM']
     rows.append(dict(info(o),actions=actions))
    return self.send(dict(menu=menu,orders=rows,crm=bool(twenty()),account=acct))
  if path=='/stock':
   try:return self.send(balance())
   except Exception:return self.send({},502)
  return self.send({},404)
 def do_POST(self):
  try:
   size=int(self.headers.get('Content-Length','0'))
   if not 0<size<16000:raise ValueError('Invalid request')
   data=json.loads(self.rfile.read(size))
   if self.path=='/run':
    for _ in range(3):
     if not isinstance(data,dict) or 'event' in data:break
     data=data.get('output',data.get('body',data))
    if not isinstance(data,dict) or not data.get('event'):raise ValueError('Missing event')
    return self.send(run(data['event']))
   if not kitchen_host(self.headers.get('Host')) or self.headers.get('X-Kitchen')!='local':return self.send({},403)
   if self.path=='/analytics/sync':return self.send(analytics_fetch('/sync',method='POST',timeout=45))
   if self.path=='/analytics/reconcile':return self.send(analytics_fetch('/reconcile',method='POST',timeout=45))
   with guard:
    if self.path=='/feedback':
     o=find_order(data.get('id'))
     raw_score=data.get('score')
     if isinstance(raw_score,bool) or (isinstance(raw_score,float) and not raw_score.is_integer()):raise ValueError('Feedback unavailable')
     score=int(raw_score)
     if not (o['state']=='Delivered' and 1<=score<=5 and not o.get('rating')):raise ValueError('Feedback unavailable')
     url=pub+'/'+quote(o['source'],safe='')+'/conversations/'+str(o['conversation'])+'/messages'
     api(url,{'content':'Meal rating: '+str(score)+'/5'})
     o['rating']=score;save(o)
     record_event(o['id'],'rating',to_state=o['state'],detail=f'Rating {score}/5')
     if score<=2:
      api(cw+'/conversations/'+str(o['conversation'])+'/messages',dict(content='Manager review requested for low feedback',message_type='outgoing',private=True))
      record_event(o['id'],'manager_review',to_state=o['state'],detail=f'Low rating {score}/5')
     return self.send({'rating':score})
    if self.path=='/messages':
     o=find_order(data.get('id'))
     msgs=api(pub+'/'+quote(o['source'],safe='')+'/conversations/'+str(o['conversation'])+'/messages')
     return self.send([dict(by='Customer' if m['message_type']==0 else 'Kitchen',text=m['content']) for m in msgs if m.get('content') and not m.get('private')])
    if self.path=='/order':o=create(data)
    elif self.path=='/action':
     o=find_order(data.get('id'))
     act=data.get('action')
     if act=='Resend' and o.get('pending'):o['queued']=time.time();save(o)
     elif act=='Retry' and o.get('error') and not o.get('pending'):
      record_event(o['id'],'retry',from_state=o.get('state'),action=o.get('last'),detail='Manual retry initiated')
      if o['last']=='Receive':chat(o)
      if o['state'] in ('Confirmed','Cancelled','Unavailable','Preparing','Ready','Dispatched','Paid','Delivered','Review') and o['last'] not in states.get(o['state'],[]) and o['last']!='Sync CRM':
       reply(o,'Order status: '+o['state']);o['error']='';save(o);return self.send(info(o))
      enqueue(o,o['last'])
     elif act!='Receive':enqueue(o,act)
     else:raise ValueError('Invalid action')
    else:return self.send({},404)
    if o.get('pending'):dispatch(o)
    self.send(info(o))
  except Exception as e:self.send({'error':str(e)[:100]},400)
if __name__=='__main__':
 threading.Thread(target=sync_when_ready,daemon=True).start()
 ThreadingHTTPServer(('0.0.0.0',8040),Handler).serve_forever()
