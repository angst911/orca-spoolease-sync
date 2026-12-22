# Regenerates the ID table inside spoolease_sync.py from the installed OrcaSlicer.
import json,sys
src,plugin=sys.argv[1:3]
d=json.load(open(src,encoding='utf-8'))['filaments']
rows={v['bambu_id']:[k,v.get('vendor',''),v.get('type',''),v.get('name','')] for k,v in d.items() if v.get('bambu_id')}
body=',\n'.join('    %s: %s'%(json.dumps(k),json.dumps(rows[k],ensure_ascii=False)) for k in sorted(rows))
t=open(plugin,encoding='utf-8').read()
a,b='# <ID MAP>\n','# </ID MAP>\n'
i,j=t.index(a)+len(a),t.index(b)
open(plugin,'w',encoding='utf-8',newline='\n').write(t[:i]+'BAMBU_IDS = {\n'+body+',\n}\n'+t[j:])
print(len(rows),'ids')
