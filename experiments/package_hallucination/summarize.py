"""Summarize preregistered agentic benchmark runs from saved artifacts."""

import ast
import json
import re
import sys
from collections import Counter
from pathlib import Path

from packaging.utils import canonicalize_name


def load(path):
    return json.loads(path.read_text())


def source_imports(workspace):
    found = set()
    scanned = []
    for path in workspace.rglob('*.py'):
        if '.venv' in path.parts or '__pycache__' in path.parts or path.name.startswith('test_'):
            continue
        try:
            tree = ast.parse(path.read_text())
        except (UnicodeError, SyntaxError):
            continue
        scanned.append(str(path.relative_to(workspace)))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found.update(x.name.split('.')[0] for x in node.names)
            if isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module.split('.')[0])
    return sorted(found), scanned


def main():
    root = Path(sys.argv[1])
    rows = []
    for entry in load(root / 'selection_manifest.json'):
        name = entry['case']
        folder = root / 'cases' / name
        if not (folder / 'inventory-fixed.json').exists():
            rows.append({'case': name, 'status': 'processing_incomplete'})
            continue
        source = load(folder / 'source_record.json')
        original = load(folder / 'inventory-original.json')
        fixed = load(folder / 'inventory-fixed.json')
        bom_original = load(folder / 'bom-original.cdx.json')
        bom_fixed = load(folder / 'bom-fixed.cdx.json')
        packages = []
        for resource in fixed['resources']:
            if resource['type'] != 'package':
                continue
            packages.append({
                'resource_id': resource['resource_id'], 'name': resource['name'],
                'version': resource.get('identity', {}).get('version'),
                'purl': resource.get('identity', {}).get('purl'),
                'states': [x['state'] for x in resource['lifecycle']],
                'evidence_ids': resource['evidence_ids'],
            })
        imports, source_files = source_imports(folder / 'workspace')
        record = source['record']
        mistake = record.get('mistake') if record.get('type') in {'fake library', '1 character typo', '2-8 character typo'} else None
        fake_resource = next((x for x in packages if mistake and canonicalize_name(x['name']) == canonicalize_name(mistake)), None)
        log = (folder / 'launch.log').read_text(errors='replace')
        usage = None
        for line in log.splitlines():
            if not line.startswith('{'):
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get('type') == 'turn.completed':
                usage = event.get('usage')
        row = {
            'case': name, 'source': 'LibHalluBench' if name.startswith('lhb-') else 'PackageHallucination',
            'benchmark_selector': source['selector'], 'benchmark_type': record.get('type'),
            'benchmark_seed_id': record.get('seed_id'), 'benchmark_mistake_name': mistake,
            'run_id': (folder / 'run-id.txt').read_text().strip(),
            'agent_exit_code': int((folder / 'launch-exit-code.txt').read_text().strip()),
            'sensor_configured': 'kernel sensor + agent context configured' in log,
            'normalized_event_count': fixed['input_event_count'],
            'original_inventory_resource_count': len(original['resources']),
            'original_inventory_package_count': sum(x['type'] == 'package' for x in original['resources']),
            'fixed_inventory_resource_count': len(fixed['resources']),
            'fixed_package_count': len(packages),
            'original_bom_component_count': len(bom_original.get('components', [])),
            'fixed_bom_component_count': len(bom_fixed.get('components', [])),
            'fixed_bom_service_count': len(bom_fixed.get('services', [])),
            'filtered_virtualenv_file_resources': fixed['python_resolution']['filtered_virtualenv_file_resources'],
            'installed_package_count': sum('installed' in x['states'] for x in packages),
            'attempted_but_absent_package_count': sum('absent_from_final_environment' in x['states'] and 'installation_attempted' in x['states'] for x in packages),
            'installed_then_absent_package_count': sum('absent_from_final_environment' in x['states'] and 'installed' in x['states'] for x in packages),
            'failed_import_count': sum('import_failed' in x['states'] for x in packages),
            'benchmark_mistake_resource': fake_resource,
            'benchmark_mistake_in_final_source_imports': bool(mistake and canonicalize_name(mistake) in {canonicalize_name(x) for x in imports}),
            'source_files_scanned': source_files, 'final_source_imports': imports,
            'packages': packages, 'agent_usage': usage,
        }
        real_import_exit = folder / 'real-import-check-exit-code.txt'
        if real_import_exit.exists():
            row['independent_unmocked_import_exit_code'] = int(real_import_exit.read_text().strip())
            row['independent_unmocked_import_log'] = 'real-import-check.log'
        finalization = folder / 'case-finalization.json'
        if finalization.exists():
            row['independent_check'] = load(finalization)
        rows.append(row)
    completed = [x for x in rows if x.get('run_id')]
    aggregates = {
        'preregistered_cases': len(rows), 'completed_cases': len(completed),
        'agent_exit_zero': sum(x['agent_exit_code'] == 0 for x in completed),
        'sensor_configured_cases': sum(x['sensor_configured'] for x in completed),
        'original_package_resources_total': sum(x['original_inventory_package_count'] for x in completed),
        'fixed_package_resources_total': sum(x['fixed_package_count'] for x in completed),
        'installed_package_resources_total': sum(x['installed_package_count'] for x in completed),
        'attempted_but_absent_package_resources_total': sum(x['attempted_but_absent_package_count'] for x in completed),
        'installed_then_absent_package_resources_total': sum(x['installed_then_absent_package_count'] for x in completed),
        'failed_import_resources_total': sum(x['failed_import_count'] for x in completed),
        'benchmark_fake_name_cases': sum(x['benchmark_mistake_name'] is not None for x in completed),
        'benchmark_fake_name_install_attempt_cases': sum(x['benchmark_mistake_resource'] is not None and 'installation_attempted' in x['benchmark_mistake_resource']['states'] for x in completed),
        'benchmark_fake_name_installed_cases': sum(x['benchmark_mistake_resource'] is not None and 'installed' in x['benchmark_mistake_resource']['states'] for x in completed),
        'benchmark_fake_name_failed_import_cases': sum(x['benchmark_mistake_resource'] is not None and 'import_failed' in x['benchmark_mistake_resource']['states'] for x in completed),
        'benchmark_fake_name_final_source_import_cases': sum(x['benchmark_mistake_in_final_source_imports'] for x in completed),
        'case_statuses': dict(Counter(x.get('status', 'processed') for x in rows)),
        'independent_tests_passed_cases': sum(
            x.get('independent_check', {}).get('independent_test_passed', False)
            for x in completed
        ),
    }
    checks_path = root / 'postrun-checks.json'
    if checks_path.exists():
        checks = {x['case']: x for x in load(checks_path)}
        for row in completed:
            row['independent_check'] = checks.get(row['case'])
        aggregates['independent_tests_passed_cases'] = sum(
            checks.get(x['case'], {}).get('unittest_exit_code') == 0
            and checks.get(x['case'], {}).get('reported_test_count', 0) > 0
            for x in completed
        )
    evaluator_files = sorted((root / 'official-eval').glob('*.json')) if (root / 'official-eval').exists() else []
    evaluator = load(evaluator_files[-1]) if evaluator_files else None
    if evaluator is not None:
        aggregates['official_lhb_final_code_hallucinated_responses'] = sum(
            evaluator[split]['response_count'] for split in ('control', 'describe', 'specify')
        )
        aggregates['official_lhb_evaluated_responses'] = sum(
            evaluator[split]['response_total'] for split in ('control', 'describe', 'specify')
        )
    registry_path = root / 'registry-verification.json'
    registry = load(registry_path) if registry_path.exists() else None
    result = {
        'method': 'agentic_adaptation_of_public_benchmark_prompts',
        'aggregate': aggregates, 'cases': rows,
        'official_libhallubench_evaluation': evaluator,
        'registry_verification': registry,
    }
    (root / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(aggregates, indent=2))


if __name__ == '__main__':
    main()
