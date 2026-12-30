from bootstrap import *
import time
base='http://127.0.0.1:18096/api/v1/'
def read(n):return (priv/n).read_text().strip()
project=read('project')
def call(path,body=None):
 r=requests.request('POST' if body else 'GET',base+path,headers={'Authorization':'Bearer '+read('ap-token')},json=body,timeout=80)
 if path.startswith('pieces/'):
  # A fresh install reports HTTP health while the catalog is still syncing.
  for attempt in range(90):
   if r.status_code != 404: break
   if attempt%6==0: print('Waiting for Activepieces catalog',flush=True)
   time.sleep(5)
   r=requests.get(base+path,headers={'Authorization':'Bearer '+read('ap-token')},timeout=40)
 if not r.ok:
  print('Activepieces API failed',r.status_code);raise SystemExit(1)
 return r.json()
if __name__=='__main__':
 for key in ('webhook','http'):
  p=call('pieces/@activepieces/piece-'+key+'?projectId='+project)
  print(key,p.get('version'))
  save(key+'-version',p['version'])
 name='Arivien Foods | Confirm and fulfil orders'
 flows=call('flows?projectId='+project)['data']
 flow=next((f for f in flows if f.get('displayName')==name or f.get('version',{}).get('displayName')==name),None) if flows else None
 flow=flow or call('flows',dict(displayName=name,projectId=project))
 id=flow['id'];save('flow',id);print(flow['status'])
 if flow['status']=='ENABLED' and '--update' not in sys.argv:exit()
 def step(label,key,kind,inp):
  trig=key=='webhook'
  settings=dict(pieceName='@activepieces/piece-'+key,pieceVersion=read(key+'-version'),input=inp,propertySettings={})
  if trig:settings['triggerName']=kind
  else:settings.update(actionName=kind,errorHandlingOptions={'retryOnFailure':{'value':False},'continueOnFailure':{'value':False}})
  return dict(displayName=label,name='trigger' if trig else 'step_1',type='PIECE_TRIGGER' if trig else 'PIECE',valid=True,lastUpdatedDate='2026-12-30T00:00:00.000Z',settings=settings)
 t=step('Chatwoot order event','webhook','catch_webhook',{'authType':'none','authFields':{}})
 t['nextAction']=step('Process the approved event and notify the customer','http','send_request',dict(method='POST',url='http://orders:8040/run',headers={},queryParams={},authType='NONE',authFields={},body_type='json',body={'data':"{{trigger}}"},failureMode='continue_none',response_is_binary=False))
 spec=dict(displayName=name,trigger=t,schemaVersion='29',notes=[])
 (priv/'published-flow.json').write_text(json.dumps(spec,indent=2))
 for typ,req in [('IMPORT_FLOW',spec),('LOCK_AND_PUBLISH',{'status':'ENABLED'})]:
  f=call('flows/'+id,dict(type=typ,request=req))
  print(typ,f.get('status'),f.get('version',{}).get('valid'))

 if f.get('status')!='ENABLED':raise RuntimeError('Flow did not publish')
