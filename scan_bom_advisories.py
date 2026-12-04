"""Match evidence-based CycloneDX package versions against the deps.dev API."""
import concurrent.futures
import csv
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STUDY = ROOT / 'experiment-results' / 'setupbench-study'
OUT = STUDY / 'reports' / 'advisories'
SYSTEMS = {'pypi': 'PYPI', 'npm': 'NPM', 'cargo': 'CARGO', 'maven': 'MAVEN', 'golang': 'GO', 'gem': 'RUBYGEMS'}

def request(path):
    try:
        with urllib.request.urlopen('https://api.deps.dev/v3/' + path, timeout=30) as response:
            return {'status': 'ok', 'data': json.load(response)}
    except urllib.error.HTTPError as e:
        return {'status': 'not_found' if e.code == 404 else 'error', 'error': 'HTTP ' + str(e.code)}
    except (OSError, ValueError) as e:
        return {'status': 'error', 'error': str(e)}

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    packages = {}
    unassessed = Counter()
    boms = sorted(p for p in (STUDY / 'boms').glob('*.cdx.json') if not p.name.endswith('.model.cdx.json'))
    for bom in boms:
        case = bom.name[:-len('.cdx.json')]
        for component in json.loads(bom.read_text(encoding='utf-8')).get('components', []):
            if component.get('type') != 'library':
                continue
            purl = component.get('purl', '')
            match = re.match(r'^pkg:([^/]+)/(.+?)@([^?#]+)', purl)
            system = SYSTEMS.get(match.group(1).lower()) if match else None
            version = component.get('version')
            if not system or not version:
                props = {x.get('name'): x.get('value') for x in component.get('properties', [])}
                unassessed[props.get('echo:identity:ecosystem', 'missing/unsupported purl or version')] += 1
                continue
            name = urllib.parse.unquote(match.group(2))
            version_purl = urllib.parse.unquote(match.group(3))
            if version != version_purl:
                unassessed['version disagrees with purl'] += 1
                continue
            key = (system, name, version)
            item = packages.setdefault(key, {'system': system, 'name': name, 'version': version, 'cases': [], 'observations': []})
            item['cases'].append(case)
            item['observations'].append({'case': case, 'bom_ref': component.get('bom-ref'), 'properties': component.get('properties', [])})
    def check(item):
        q = lambda v: urllib.parse.quote(v, safe='')
        return request('systems/' + q(item['system']) + '/packages/' + q(item['name']) + '/versions/' + q(item['version']))
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        for item, result in zip(packages.values(), pool.map(check, packages.values())):
            item['lookup'] = result
    ids = sorted({a['id'] for p in packages.values() if p['lookup']['status'] == 'ok' for a in p['lookup']['data'].get('advisoryKeys', [])})
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda i: request('advisories/' + urllib.parse.quote(i, safe='')), ids))
    advisories = dict(zip(ids, results))
    payload = {'scanned_at_utc': datetime.now(timezone.utc).isoformat(), 'source': 'https://docs.deps.dev/api/v3/', 'boms': len(boms), 'unassessed_component_occurrences': dict(unassessed), 'packages': list(packages.values()), 'advisories': advisories}
    (OUT / 'results.json').write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')
    rows = []
    for item in packages.values():
        lookup = item['lookup']
        keys = lookup.get('data', {}).get('advisoryKeys', [])
        for advisory in keys:
            aid = advisory['id']; detail = advisories[aid].get('data', {})
            rows.append({'ecosystem': item['system'], 'package': item['name'], 'version': item['version'], 'advisory': aid, 'title': detail.get('title', ''), 'url': detail.get('url', ''), 'cvss3': detail.get('cvss3Score', ''), 'cases': '; '.join(sorted(set(item['cases'])))})
    with (OUT / 'matches.csv').open('w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=['ecosystem','package','version','advisory','title','url','cvss3','cases']); writer.writeheader(); writer.writerows(rows)
    counts = Counter(p['lookup']['status'] for p in packages.values())
    affected = sum(bool(p['lookup'].get('data', {}).get('advisoryKeys')) for p in packages.values())
    lines = ['# AI-BOM advisory scan', '', f"Scanned {len(boms)} evidence-based BOMs at {payload['scanned_at_utc']} using the deps.dev API.", f"Unique supported package versions: {len(packages)}; successful lookups: {counts['ok']}; not found: {counts['not_found']}; errors: {counts['error']}; versions with advisories: {affected}; package-version/advisory matches: {len(rows)}.", '', 'Unassessed library component occurrences: ' + json.dumps(dict(unassessed)) + '.', '', 'An advisory match indicates a known vulnerability, not proof of maliciousness, exploitability, execution, or compromise. BOM observations have differing lifecycle states. A missing advisory does not prove safety. Debian and components lacking supported exact identities were not assessed. Model BOMs were excluded to avoid duplicate or unverified results. Findings reflect the query date; advisories may postdate the runs.', '', '| Ecosystem | Package | Version | Advisory | Cases |', '| --- | --- | --- | --- | --- |']
    for row in rows:
        lines.append('| ' + ' | '.join(str(row[k]).replace('|', '\\|') for k in ('ecosystem','package','version','advisory','cases')) + ' |')
    (OUT / 'summary.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(f'BOMs={len(boms)} unique={len(packages)} lookups={dict(counts)} affected={affected} matches={len(rows)} unassessed={dict(unassessed)}', flush=True)
    return 1 if counts['error'] else 0

if __name__ == '__main__':
    sys.exit(main())
