"""Exercise pip requirements and uv behavior with controlled evidence."""

import importlib.util
import tempfile
from pathlib import Path


spec = importlib.util.spec_from_file_location('resolver', Path(__file__).with_name('python_package_resolver.py'))
resolver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(resolver)


with tempfile.TemporaryDirectory() as temporary:
    workspace = Path(temporary)
    (workspace / 'requirements.txt').write_text('requests>=2\n-r extra.txt\n')
    (workspace / 'extra.txt').write_text('httpx>=0.28\n')
    (workspace / 'pyproject.toml').write_text('[project]\nname="probe"\nversion="0.1.0"\ndependencies=["rich>=13"]\n')
    events = [
        {'event_id': 'e1', 'event_type': 'execve', 'attributes': {'argv': ['/usr/bin/python', '-m', 'pip', 'install', '-r', 'requirements.txt']}},
        {'event_id': 'e2', 'event_type': 'execve', 'attributes': {'argv': ['/usr/local/bin/uv', 'add', 'rich>=13']}},
        {'event_id': 'e3', 'event_type': 'execve', 'attributes': {'argv': ['/usr/local/bin/uv', 'sync']}},
    ]
    items = [
        {'id': 'i1', 'command': '.venv/bin/python -m pip install -r requirements.txt', 'aggregated_output': '', 'exit_code': 0},
        {'id': 'i2', 'command': 'uv add rich>=13', 'aggregated_output': '', 'exit_code': 0},
        {'id': 'i3', 'command': 'uv sync', 'aggregated_output': '', 'exit_code': 0},
    ]
    inventory = {'resources': [], 'relationships': []}
    final = [{'name': 'requests', 'version': '2.32.5'}, {'name': 'httpx', 'version': '0.28.1'}, {'name': 'rich', 'version': '14.0.0'}]
    resolved, evidence = resolver.resolve(inventory, events, items, [], final, workspace)
    by_id = {x['resource_id']: x for x in resolved['resources']}
    for name, version in [('requests', '2.32.5'), ('httpx', '0.28.1'), ('rich', '14.0.0')]:
        resource = by_id[f'package:pypi/{name}@{version}']
        states = {claim['state'] for claim in resource['lifecycle']}
        assert {'declared_in_final_manifest', 'installed', 'present_in_final_environment'} <= states, (name, states)
        for claim in resource['lifecycle']:
            assert all(e in {'e1', 'e2', 'e3', 'codex:i1', 'codex:i2', 'codex:i3'} or e in evidence for e in claim['evidence_ids'])
    assert 'installation_attempted' in {x['state'] for x in by_id['package:pypi/rich@14.0.0']['lifecycle']}
    assert 'installation_attempted' not in {x['state'] for x in by_id['package:pypi/httpx@0.28.1']['lifecycle']}
    print('PASS pip -r nested requirements and uv add/sync manifest evidence')
