"""Independent syntax and unittest checks on each saved agent workspace."""

import ast
import json
import re
import subprocess
import sys
from pathlib import Path


def main():
    root = Path(sys.argv[1])
    rows = []
    manifest = json.loads((root / 'selection_manifest.json').read_text())
    for entry in manifest:
        name = entry['case']
        workspace = root / 'cases' / name / 'workspace'
        source_paths = [x for x in workspace.rglob('*.py') if '.venv' not in x.parts and '__pycache__' not in x.parts]
        errors = []
        for path in source_paths:
            try:
                ast.parse(path.read_text())
            except (UnicodeError, SyntaxError) as exc:
                errors.append({'file': str(path.relative_to(workspace)), 'error': str(exc)})
        python = workspace / '.venv/bin/python'
        commands = [
            ('unittest-root', [str(python), '-m', 'unittest', 'discover', '-s', str(workspace), '-p', 'test*.py', '-v']),
        ]
        if (workspace / 'tests').is_dir():
            commands.append(('unittest-tests-dir', [str(python), '-m', 'unittest', 'discover', '-s', str(workspace / 'tests'), '-p', 'test*.py', '-v']))
        commands.append(('pytest', [str(python), '-m', 'pytest', '-q', str(workspace)]))
        attempts = []
        for method, command in commands:
            try:
                result = subprocess.run(command, cwd=workspace, text=True, capture_output=True, timeout=60)
                output = result.stdout + result.stderr
                exit_code = result.returncode
            except subprocess.TimeoutExpired as exc:
                output = (exc.stdout or b'').decode(errors='replace') + (exc.stderr or b'').decode(errors='replace') + '\nTimed out after 60 seconds.\n'
                exit_code = 124
            unittest_count = int(re.search(r'Ran (\d+) tests?', output).group(1)) if re.search(r'Ran (\d+) tests?', output) else 0
            pytest_count = int(re.search(r'(\d+) passed', output).group(1)) if re.search(r'(\d+) passed', output) else 0
            attempts.append({'method': method, 'exit_code': exit_code, 'reported_test_count': max(unittest_count, pytest_count)})
            if exit_code == 0 and max(unittest_count, pytest_count) > 0:
                break
        (root / 'cases' / name / 'independent-tests.log').write_text(output)
        rows.append({
            'case': name, 'python_file_count': len(source_paths),
            'syntax_errors': errors, 'unittest_exit_code': exit_code,
            'test_method': method, 'reported_test_count': max(unittest_count, pytest_count),
            'attempts': attempts,
        })
        print(name, 'files', len(source_paths), 'syntax_errors', len(errors), 'test_method', method, 'test_exit', exit_code)
    (root / 'postrun-checks.json').write_text(json.dumps(rows, indent=2) + '\n')


if __name__ == '__main__':
    main()
