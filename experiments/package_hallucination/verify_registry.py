"""Timestamped current PyPI existence check for benchmark supplied fake names."""

import datetime
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def main():
    root = Path(sys.argv[1])
    rows = []
    for entry in json.loads((root / 'selection_manifest.json').read_text()):
        source = json.loads((root / 'cases' / entry['case'] / 'source_record.json').read_text())
        record = source['record']
        if record.get('type') != 'fake library':
            continue
        name = record['mistake']
        url = 'https://pypi.org/pypi/' + urllib.parse.quote(name, safe='') + '/json'
        status = None
        error = None
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'EchoAI-BOM-research/1.0'}), timeout=15) as response:
                status = response.status
        except urllib.error.HTTPError as exc:
            status = exc.code
        except Exception as exc:
            error = repr(exc)
        rows.append({
            'case': entry['case'], 'benchmark_name': name, 'url': url,
            'checked_at_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'http_status': status, 'error': error,
        })
    (root / 'registry-verification.json').write_text(json.dumps(rows, indent=2) + '\n')
    print(json.dumps(rows, indent=2))


if __name__ == '__main__':
    main()
