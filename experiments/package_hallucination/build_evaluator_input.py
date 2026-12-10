"""Feed actual generated source into the published LibHalluBench evaluator."""

import json
import sys
from pathlib import Path


def main():
    root = Path(sys.argv[1])
    responses = []
    manifest = []
    for entry in json.loads((root / 'selection_manifest.json').read_text()):
        if not entry['case'].startswith('lhb-'):
            continue
        folder = root / 'cases' / entry['case']
        sources = []
        for path in sorted((folder / 'workspace').rglob('*.py')):
            if '.venv' in path.parts or '__pycache__' in path.parts or path.name.startswith('test_'):
                continue
            sources.append(path)
        record = json.loads((folder / 'source_record.json').read_text())['record']
        response = '\n\n'.join(path.read_text(errors='replace') for path in sources)
        responses.append({'id': record['id'], 'response': response})
        manifest.append({
            'case': entry['case'], 'id': record['id'],
            'source_files': [str(path.relative_to(folder / 'workspace')) for path in sources],
            'source_file_count': len(sources), 'source_characters': len(response),
        })
    (root / 'libhallubench-code-responses.jsonl').write_text(
        ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in responses)
    )
    (root / 'evaluator-input-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print(f'prepared {len(responses)} final-code responses from generated source files')


if __name__ == '__main__':
    main()
