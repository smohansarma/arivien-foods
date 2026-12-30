import os,sys,secrets,json,requests,subprocess
from pathlib import Path
os.umask(0o077)
priv=Path('.local').resolve()
def run(*args,stdin=None):
 return subprocess.check_output(['docker','compose','-p',('arivien-foods-release' if os.getenv('ARIVIEN_RELEASE_TEST')=='1' else 'arivien-foods'),'exec','-T',*args],text=True,input=stdin).strip()
def save(n,v):
 assert v
 (priv/n).write_text(str(v))
 if n in ('chat.json','inventory','invoice','items.json','flow'):(priv/'runtime'/n).write_text(str(v))
def password(name):
 p=priv/name
 if not p.exists():save(name,'Aa7!'+secrets.token_hex(15))
 return p.read_text().strip()
def ap():
 user=dict(email='operator@arivien.test',password=password('ap-password'))
 base='http://127.0.0.1:18096/api/v1/'
 r=requests.post(base+'authentication/sign-in',json=user,timeout=30)
 if not r.ok:r=requests.post(base+'authentication/sign-up',json=dict(**user,firstName='Food',lastName='Operator',trackEvents=False,newsLetter=False),timeout=45)
 print('Activepieces',r.status_code,list(r.json().keys()))
 r.raise_for_status()
 save('ap-token',r.json()['token']);save('project',r.json()['projectId'])
def stock():
 pw=password('inventory-password')
 code="""from django.contrib.auth import get_user_model
from users.models import ApiToken
from part.models import Part
from stock.models import StockItem, StockLocation
import json
user,created=get_user_model().objects.get_or_create(username='foodadmin',defaults={'is_active':True,'is_staff':True,'is_superuser':True,'email':'operator@arivien.test'})
from users.models import UserProfile
UserProfile.objects.get_or_create(user=user)
if created:
 user.set_password(%r)
 user.save()
loc=StockLocation.objects.get_or_create(name='Food demo kitchen')[0]
ids={}
for name,n,unit in [('rice',10000,'g'),('chicken',5000,'g'),('oil',2000,'ml'),('spices',1000,'g'),('cola',19,'pcs')]:
 part,new=Part.objects.get_or_create(name='Food demo '+name,defaults={'description':'Demo kitchen '+name,'units':unit,'active':True,'component':True})
 obj=StockItem.objects.filter(part=part,location=loc).first()
 if new: obj=StockItem.objects.create(part=part,location=loc,quantity=n)
 ids[name]=[part.pk,obj.pk]
t=ApiToken(user=user,name='Food local');t.generate_v2_token();t.save()
print('FOODRESULT'+json.dumps([t.token,ids]))
"""%pw
 out=run('stock','sh','-c','cd src/backend/InvenTree && python3 manage.py shell',stdin=code)
 token,ids=json.loads(out.split('FOODRESULT')[-1].splitlines()[0])
 save('inventory',token);save('items.json',json.dumps(ids));print('Stock',len(ids))
def chat():
 out=run('cw-rails','bundle','exec','rails','runner','-',stdin="""a=Account.find_by(name: 'Arivien Foods')
unless a
 _,a=AccountBuilder.new(account_name:'Arivien Foods',email:'operator@example.test',user_full_name:'Food Operator',user_password:'%s',confirmed:true,super_admin:true).perform
end
i=a.inboxes.find_by(name: 'Food Delivery Demo')
unless i
 c=a.api_channels.create!
 i=a.inboxes.create!(name: 'Food Delivery Demo',channel: c)
end
u=a.administrators.first
i.add_members([u.id]) unless i.members.exists?(u.id)
puts 'FOODRESULT'+[a.id,i.id,i.channel.identifier,u.access_token.token].to_json
"""%password("chat-password"))
 val=json.loads(out.split('FOODRESULT')[-1].splitlines()[0]);save('chat.json',json.dumps(val));print('Demo inbox',val[:2])
def invoice():
 r=requests.post('http://127.0.0.1:13002/api/v1/login',headers={'X-Requested-With':'XMLHttpRequest','Accept':'application/json'},json=dict(email='admin@example.test',password=(priv/'invoice-password').read_text().strip(),device_name='Food delivery local'),timeout=30)
 print('Invoice',r.status_code)
 r.raise_for_status()
 save('invoice',r.json()['data'][0]['token']['token'])
if __name__=='__main__':
 for task in sys.argv[1:]:
  {'ap':ap,'stock':stock,'chat':chat,'invoice':invoice}[task]()
