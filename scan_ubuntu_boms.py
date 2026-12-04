"""Screen Ubuntu 22.04 binary package names against Canonical advisories on OSV.

This is a preliminary screen: OSV Ubuntu advisories use source package names,
so binary-name queries can miss vulnerabilities when names differ.
"""
import csv, json, urllib.request, urllib.error
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent / 'experiment-results' / 'setupbench-study'
OUT = ROOT / 'reports' / 'ubuntu-advisories'

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    records, excluded = {}, Counter()
    summary = json.loads((ROOT/'reports'/'summary.json').read_text(encoding='utf-8'))
    cases = {x['instance_id']: x for x in summary['cases']}
    for bom in sorted((ROOT/'boms').glob('*.cdx.json')):
        if bom.name.endswith('.model.cdx.json'): continue
        case = bom.name[:-9]
        run = Path(cases.get(case, {}).get('run_directory', ROOT/'runs'/case))
        env = run/'environment.json'
        image = json.loads(env.read_text(encoding='utf-8')).get('base_image') if env.exists() else None
        for c in json.loads(bom.read_text(encoding='utf-8')).get('components', []):
            if c.get('type') != 'library': continue
            props = {p.get('name'):p.get('value') for p in c.get('properties', [])}
            if props.get('echo:identity:ecosystem') != 'Debian': continue
            if image != 'ubuntu:22.04':
                excluded[str(image or 'unknown image')] += 1; continue
            name, version = c.get('name'), c.get('version')
            if not name or not version:
                excluded['missing name/version'] += 1; continue
            item=records.setdefault((name,version), {'name':name,'version':version,'cases':[],'observations':[]})
            item['cases'].append(case)
            item['observations'].append({'case':case,'bom_ref':c.get('bom-ref'),'properties':c.get('properties',[])})
    items=list(records.values())
    errors=[]
    for offset in range(0,len(items),100):
        chunk=items[offset:offset+100]
        body={'queries':[{'package':{'name':i['name'],'ecosystem':'Ubuntu:22.04:LTS'},'version':i['version']} for i in chunk]}
        req=urllib.request.Request('https://api.osv.dev/v1/querybatch', data=json.dumps(body).encode(), headers={'Content-Type':'application/json'})
        try:
            with urllib.request.urlopen(req,timeout=60) as response: results=json.load(response)['results']
            if len(results)!=len(chunk): raise ValueError('Unexpected number of results')
            for item,result in zip(chunk,results): item['result']=result; item['status']='queried'
        except (OSError,ValueError,KeyError) as e:
            errors.append(str(e))
            for item in chunk: item['status']='error'; item['error']=str(e)
    findings=[(p,v['id']) for p in items for v in p.get('result',{}).get('vulns',[])]
    output={'scanned_at_utc':datetime.now(timezone.utc).isoformat(),'source':'https://osv.dev/','ecosystem':'Ubuntu:22.04:LTS','coverage_warning':'Binary names queried directly; Canonical OSV records generally use source names. No-match does not establish safety. Version and provenance from BOM observations.','excluded_occurrences':dict(excluded),'errors':errors,'packages':items}
    (OUT/'screen.json').write_text(json.dumps(output,indent=2)+'\n',encoding='utf-8')
    with (OUT/'matches.csv').open('w',encoding='utf-8',newline='') as f:
        w=csv.writer(f); w.writerow(['binary_name','version','advisory_id','cases']);
        for p,advisory in findings: w.writerow([p['name'],p['version'],advisory,'; '.join(sorted(set(p['cases'])))])
    affected=sum(bool(p.get('result',{}).get('vulns')) for p in items)
    print(f'packages={len(items)} queried={sum(p["status"]=="queried" for p in items)} affected={affected} matches={len(findings)} excluded={dict(excluded)} errors={len(errors)}')
if __name__=='__main__': main()
