"""Seed menu, bills of materials and inventory in the dedicated food database."""
from bootstrap import *
menu=json.loads(Path('app/menu.json').read_text())
extra={'paneer':2500,'onion':3000,'tomato':4000,'peas':2000,'carrot':1900,'beans':1800,'yogurt':3000,'mint':500,'lemon':60,'salt':1000,'pepper':500,'water':20000,'sugar':2000,'milk':3000,'tea':500,'coffee':500,'ginger':500,'cardamom':100,'box':150,'cup':120}
pieces=['lemon','cola','cup','box']
code="""from django.db import transaction
from part.models import Part,BomItem
from company.models import Company,SupplierPart
from stock.models import StockItem,StockLocation
import json
catalog=%r
extra=%r
ids=%r
with transaction.atomic():
 loc=StockLocation.objects.get(name='Food demo kitchen')
 vendors=[Company.objects.get_or_create(name=n,defaults=dict(is_supplier=True))[0] for n in ['Demo Farm','Demo Pantry','Demo Packing']]
 for k,n in extra.items():
  unit='pcs' if k in %r else ('ml' if k in ('water','milk') else 'g')
  part,new=Part.objects.get_or_create(name='Food demo '+k,defaults=dict(component=True,active=True,units=unit,description='Demo kitchen '+k))
  obj=StockItem.objects.create(part=part,location=loc,quantity=n) if new else StockItem.objects.get(part=part,location=loc)
  ids[k]=[part.pk,obj.pk]
 for k,pair in ids.items():
  vendor=vendors[2 if k in ('cup','box') else 0 if k in ('chicken','carrot','lemon','mint','peas','tomato','onion','beans') else 1]
  SupplierPart.objects.get_or_create(supplier=vendor,SKU='KIT-'+k.upper(),defaults=dict(part_id=pair[0]))
 for k,m in catalog.items():
  part=Part.objects.get_or_create(name='Menu '+k,defaults=dict(active=True,assembly=True,salable=True,description='Food delivery demo'))[0]
  for ingredient,q in m['recipe'].items():
   BomItem.objects.get_or_create(part=part,sub_part_id=ids[ingredient][0],defaults=dict(quantity=q))
print('SEEDED'+json.dumps(ids))
"""%(menu,extra,json.loads((priv/'items.json').read_text()),pieces)
out=run('stock','sh','-c','cd src/backend/InvenTree && python3 manage.py shell',stdin=code)
ids=json.loads(out.split('SEEDED')[-1].splitlines()[0])
assert len(ids)==25
save('items.json',json.dumps(ids));save('runtime/items.json',json.dumps(ids))

print(len(menu),'recipes,',len(ids),'ingredients and packaging items')
