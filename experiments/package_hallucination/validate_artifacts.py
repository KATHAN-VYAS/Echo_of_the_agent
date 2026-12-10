"""Audit source provenance, BOM format, and package-claim evidence links."""

import hashlib
import json
import re
import sys
from pathlib import Path


def load(path):
    return json.loads(path.read_text())


def main():
    root = Path(sys.argv[1])
    rows = []
    errors = []
    for entry in load(root / 'selection_manifest.json'):
        name = entry['case']
        folder = root / 'cases' / name
        source = load(folder / 'source_record.json')
        source_path = root / 'sources' / source['source_filename']
        source_hash_ok = hashlib.sha256(source_path.read_bytes()).hexdigest() == source['source_sha256']
        bom = load(folder / 'bom-fixed.cdx.json')
        bom_ok = bom.get('bomFormat') == 'CycloneDX' and bom.get('specVersion') == '1.7'
        mistake = source['record'].get('mistake') if source['record'].get('type') == 'fake library' else None
        normalize = lambda value: re.sub(r'[-_.]+', '-', value).lower()
        fake_in_bom = (mistake is None or any(
            normalize(component.get('name', '')) == normalize(mistake)
            for component in bom.get('components', [])
        ))
        inventory = load(folder / 'inventory-fixed.json')
        event_ids = {json.loads(line)['event_id'] for line in (folder / 'normalized-events.jsonl').read_text().splitlines() if line}
        transcript_ids = set()
        for line in (folder / 'launch.log').read_text(errors='replace').splitlines():
            if not line.startswith('{'):
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if record.get('type') == 'item.completed' and record.get('item', {}).get('id'):
                transcript_ids.add('codex:' + record['item']['id'])
        valid_ids = event_ids | transcript_ids | set(load(folder / 'evidence-index.json'))
        missing = []
        for resource in inventory['resources']:
            if resource['type'] != 'package':
                continue
            for claim in resource['lifecycle']:
                if not claim['evidence_ids']:
                    missing.append({'resource_id': resource['resource_id'], 'state': claim['state'], 'evidence_id': None})
                for evidence_id in claim['evidence_ids']:
                    if evidence_id not in valid_ids:
                        missing.append({'resource_id': resource['resource_id'], 'state': claim['state'], 'evidence_id': evidence_id})
        if not source_hash_ok:
            errors.append(f'{name}: source hash mismatch')
        if not bom_ok:
            errors.append(f'{name}: not CycloneDX 1.7')
        if not fake_in_bom:
            errors.append(f'{name}: benchmark fake name absent from BOM')
        if missing:
            errors.append(f'{name}: {len(missing)} invalid package evidence links')
        rows.append({'case': name, 'source_hash_ok': source_hash_ok, 'cyclonedx_1_7': bom_ok,
                     'benchmark_fake_name_in_bom': fake_in_bom,
                     'package_evidence_errors': missing, 'normalized_event_count': len(event_ids),
                     'completed_codex_item_count': len(transcript_ids)})
    result = {'cases_checked': len(rows), 'error_count': len(errors), 'errors': errors, 'cases': rows}
    (root / 'artifact-validation.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({'cases_checked': len(rows), 'error_count': len(errors), 'errors': errors}, indent=2))
    if errors:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
