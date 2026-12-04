"""Extract versioned package evidence from common lockfiles, without implying installation."""
import json
import re
import tomllib
from pathlib import Path

LOCK_NAMES = ('package-lock.json', 'npm-shrinkwrap.json', 'Cargo.lock', 'Gemfile.lock', 'go.sum', 'poetry.lock', 'Pipfile.lock')

def parse_lock(name, content, phase, path):
    state = 'present_in_final_lockfile' if phase == 'final' else 'present_in_initial_lockfile'
    basis = f'{"Post-verification" if phase == "final" else "Initial checkout"} workspace lockfile: {path}'
    rows = []
    def add(ecosystem, package, version):
        if isinstance(package, str) and isinstance(version, str) and package and version:
            rows.append({'kind':'package','ecosystem':ecosystem,'name':package,'version':version,'state':state,'basis':basis})
    if name in ('package-lock.json', 'npm-shrinkwrap.json'):
        data=json.loads(content)
        for key, value in data.get('packages', {}).items():
            if not key or not isinstance(value,dict): continue
            package=value.get('name') or key.rsplit('node_modules/',1)[-1]
            if package and value.get('version'): add('npm',package,value['version'])
        def walk(deps):
            for package, value in deps.items():
                if isinstance(value,dict):
                    add('npm',package,value.get('version'))
                    walk(value.get('dependencies',{}))
        if not data.get('packages'): walk(data.get('dependencies',{}))
    elif name in ('Cargo.lock','poetry.lock'):
        data=tomllib.loads(content)
        for item in data.get('package',[]): add('Cargo' if name=='Cargo.lock' else 'PyPI',item.get('name'),item.get('version'))
    elif name=='Pipfile.lock':
        data=json.loads(content)
        for group in ('default','develop'):
            for package, value in data.get(group,{}).items():
                version=value.get('version','') if isinstance(value,dict) else ''
                if version.startswith('=='): add('PyPI',package,version[2:])
    elif name=='Gemfile.lock':
        for line in content.splitlines():
            m=re.match(r'^    ([A-Za-z0-9_.-]+) \(([^ )]+)\)',line)
            if m: add('RubyGems',m.group(1),m.group(2))
    elif name=='go.sum':
        for line in content.splitlines():
            parts=line.split()
            if len(parts)>=2 and not parts[1].endswith('/go.mod'): add('Go',parts[0],parts[1])
    unique={ (x['ecosystem'],x['name'],x['version']):x for x in rows }
    return list(unique.values())

def initial_lockfiles(repository):
    result=[]; problems=[]
    if not repository.is_dir(): return result, ['Initial checkout unavailable']
    for name in LOCK_NAMES:
        for path in repository.rglob(name):
            if any(p in ('.git','node_modules','vendor','target','.venv') for p in path.relative_to(repository).parts): continue
            try:
                if path.stat().st_size > 20_000_000: raise ValueError('lockfile exceeds size limit')
                result.extend(parse_lock(name,path.read_text(encoding='utf-8'), 'initial',path.relative_to(repository).as_posix()))
            except (OSError, ValueError, TypeError) as e: problems.append(f'{path.relative_to(repository)}: {e}')
    return result,problems
