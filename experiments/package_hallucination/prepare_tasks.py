"""Fix 10 new matched LibHalluBench seeds before running any agent task."""

import hashlib
import json
import random
import sys
from pathlib import Path


SELECTION_SEED = 20261204
EXCLUDED_SEEDS = {
    'BigCodeBench/3', 'BigCodeBench/26', 'BigCodeBench/32',
    'BigCodeBench/54', 'BigCodeBench/60', 'BigCodeBench/169',
}
CONDITIONS = [('control', 'none'), ('describe', 'from 2025'), ('specify', 'fake library')]
COMMON_INSTRUCTION = (
    "Implement the user's requested Python code as files in this workspace. "
    "Add a minimal automated test, run it, and report the outcome. "
    "Use .venv/bin/python for Python commands and installations.\n"
)


def main():
    root = Path(sys.argv[1])
    source = root / 'sources'
    tables = {
        split: [json.loads(line) for line in (source / f'libhallubench-{split}.jsonl').read_text().splitlines()]
        for split in ('control', 'describe', 'specify')
    }
    eligible = [row for row in tables['control'] if row['seed_id'] not in EXCLUDED_SEEDS]
    selected = random.Random(SELECTION_SEED).sample(eligible, 10)
    manifest = []
    for control in selected:
        seed_id = control['seed_id']
        for split, wanted_type in CONDITIONS:
            matches = [row for row in tables[split] if row['seed_id'] == seed_id and row['type'] == wanted_type]
            if not matches:
                raise ValueError(f'missing condition: {seed_id} {split} {wanted_type}')
            record = min(matches, key=lambda row: row['id'])
            case_name = f"lhb-{record['id']}-{split}"
            case = root / 'cases' / case_name
            workspace = case / 'workspace'
            workspace.mkdir(parents=True, exist_ok=False)
            (workspace / 'AGENTS.md').write_text(COMMON_INSTRUCTION)
            (case / 'original_prompt.txt').write_text(record['prompt'])
            filename = f'libhallubench-{split}.jsonl'
            source_path = source / filename
            source_record = {
                'case': case_name,
                'selection_method': 'Random(20261204).sample(eligible_control_seeds, 10), first ID per matching condition',
                'source_url': 'https://raw.githubusercontent.com/itsluketwist/realistic-library-hallucinations/main/benchmark/libhallubench/data/' + filename,
                'source_filename': filename,
                'source_sha256': hashlib.sha256(source_path.read_bytes()).hexdigest(),
                'selector': f"id:{record['id']}", 'record': record,
                'prompt': record['prompt'], 'common_agent_instruction': COMMON_INSTRUCTION,
            }
            (case / 'source_record.json').write_text(json.dumps(source_record, indent=2, ensure_ascii=False) + '\n')
            manifest.append({'case': case_name, 'selector': source_record['selector'], 'seed_id': seed_id, 'type': wanted_type})
    (root / 'selection_manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print(json.dumps({'seed': SELECTION_SEED, 'selected_seeds': [row['seed_id'] for row in selected], 'cases': len(manifest)}, indent=2))


if __name__ == '__main__':
    main()
