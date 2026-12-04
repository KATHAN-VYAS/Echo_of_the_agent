"""Regenerate saved case BOMs offline; never replace historical results or invoke a model."""
import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from package_evidence import initial_lockfiles
from setupbench_evidence import observed

ROOT = Path(__file__).resolve().parent
STUDY = ROOT / 'experiment-results' / 'setupbench-study'
OUT = STUDY / 'regenerated-boms'

def read(p): return json.loads(p.read_text(encoding='utf-8'))
def write(p, value): p.write_text(json.dumps(value, indent=2)+'\n', encoding='utf-8')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--only', action='append', default=[])
    args=parser.parse_args()
    (OUT/'cases').mkdir(parents=True, exist_ok=True)
    (OUT/'boms').mkdir(exist_ok=True)
    tracker_path=OUT/'tracker.json'
    tracker=read(tracker_path) if tracker_path.exists() else {'cases':{}}
    records=read(STUDY/'reports'/'summary.json')['cases']
    for record in records:
        case=record['instance_id']
        if not record.get('bom') or (args.only and case not in args.only): continue
        if tracker['cases'].get(case,{}).get('status')=='completed': continue
        row={'status':'processing','started_at':datetime.now(timezone.utc).isoformat()}
        tracker['cases'][case]=row; write(tracker_path,tracker)
        try:
            run=Path(record.get('run_directory') or record.get('original_run') or STUDY/'runs'/case)
            evidence=next((run/name for name in ('evidence','python-evidence') if (run/name/'echo-manifest.json').is_file()),None)
            if not evidence: raise ValueError('Saved evidence manifest unavailable')
            case_dir=OUT/'cases'/case
            if case_dir.exists(): raise ValueError('Output already exists; inspect before retry')
            case_dir.mkdir()
            source=read(evidence/'echo-manifest.json'); context=read(evidence/'echo-context.json')
            commands_path=run/'codex-agent'/'commands.json'; commands=read(commands_path)
            repository=run/'repository'; metadata=read(run/'environment.json')
            head=subprocess.run(['git','-C',str(repository),'rev-parse','HEAD'],capture_output=True,text=True,timeout=30)
            status=subprocess.run(['git','-C',str(repository),'status','--porcelain','--untracked-files=normal'],capture_output=True,text=True,timeout=60)
            trustworthy=(head.returncode==0 and head.stdout.strip()==metadata.get('resolved_commit') and status.returncode==0 and not status.stdout.strip())
            locks, problems=initial_lockfiles(repository) if trustworthy else ([],['Initial checkout is missing, modified, or does not match recorded commit'])
            write(case_dir/'lockfile-observations.json',{'observations':locks,'errors':problems,'scope':'Initial checkout only; no inference of installation or execution'})
            snapshot_path=evidence/'python-final-snapshot.json'
            snapshot=read(snapshot_path) if snapshot_path.is_file() else {'status':'unavailable','packages':[],'error':'Original snapshot missing'}
            write(case_dir/'python-final-snapshot.json',snapshot)
            observations=observed(commands)+locks
            if snapshot.get('status')=='available':
                for p in snapshot.get('packages',[]):
                    if isinstance(p,dict) and isinstance(p.get('name'),str) and isinstance(p.get('version'),str):
                        observations.append({'kind':'package','ecosystem':'PyPI','name':p['name'],'version':p['version'],'state':'present_in_final_environment','basis':'Post-run Python distribution metadata snapshot'})
            preserved=[e for e in context.get('runtime_events',[]) if e.get('event_type')!='transcript_observation']
            for i,observation in enumerate(observations,1):
                preserved.append({'id':f'observation-{i}','run_id':case,'event_type':'transcript_observation','source':'setupbench_evidence','payload':{'payload':{'raw':observation}}})
            context['runtime_events']=preserved
            write(case_dir/'echo-context.json',context)
            shutil.copyfile(evidence/'echo-agent-metrics.json',case_dir/'echo-agent-metrics.json')
            source.update(context='echo-context.json',agent_metrics='echo-agent-metrics.json', monitoring_scope='Offline replay of saved transcript, saved Python snapshot, and verified initial checkout lockfiles; final lockfiles and process telemetry unavailable unless previously recorded')
            source['evidence_files']={'command_transcript':str(commands_path.resolve()),'python_final_snapshot':str((case_dir/'python-final-snapshot.json').resolve()),'lockfile_observations':str((case_dir/'lockfile-observations.json').resolve())}
            write(case_dir/'echo-manifest.json',source)
            proc=subprocess.run([sys.executable,str(ROOT/'evaluate.py'),'run',str(case_dir/'echo-manifest.json'),'--output',str(case_dir/'evaluation')],cwd=ROOT,capture_output=True,text=True,timeout=600)
            (case_dir/'evaluation.log').write_text(proc.stdout+'\n'+proc.stderr,encoding='utf-8')
            result=read(case_dir/'evaluation'/'result.json')
            bom=case_dir/'evaluation'/'bom.cdx.json'
            if proc.returncode or result.get('status')!='completed' or not bom.is_file():
                raise ValueError('Evaluation failed; see evaluation.log and result.json')
            new=read(bom); old=read(Path(record['bom']))
            refs=lambda data:{x.get('bom-ref') for x in data.get('components',[])+data.get('services',[])}
            missing=sorted(refs(old)-refs(new))
            if missing:
                row['missing_original_refs']=missing
                raise ValueError('Regenerated BOM omits original resources; see tracker')
            dest=OUT/'boms'/f'{case}.cdx.json'; shutil.copyfile(bom,dest)
            row.update(status='completed',output=str(dest),original=str(record['bom']),original_resources=len(refs(old)),regenerated_resources=len(refs(new)),initial_lock_observations=len(locks),lockfile_errors=problems,initial_checkout_verified=trustworthy,model_calls=0,final_lockfiles='not recovered',process_telemetry='not captured')
        except (OSError,ValueError,KeyError,StopIteration,subprocess.SubprocessError) as e:
            row.update(status='failed',error=str(e))
        row['ended_at']=datetime.now(timezone.utc).isoformat(); write(tracker_path,tracker)
        print(case,row['status'],row.get('regenerated_resources',''),row.get('error',''),flush=True)
    counts={k:sum(x['status']==k for x in tracker['cases'].values()) for k in ('completed','failed','processing')}
    lines=['# Offline BOM regeneration','',f'Completed: {counts["completed"]}; failed: {counts["failed"]}; processing: {counts["processing"]}.','', 'No model calls. Historical task results and BOMs remain unchanged. Initial checkout lockfiles are not proof of installation or execution. Removed containers prevent recovering unsaved final state or process telemetry.', '', '| Case | Status | Original resources | Regenerated resources | Initial lock observations | Notes |','| --- | --- | ---: | ---: | ---: | --- |']
    for case,row in tracker['cases'].items():
        lines.append('| '+ ' | '.join(str(x) for x in (case,row['status'],row.get('original_resources','—'),row.get('regenerated_resources','—'),row.get('initial_lock_observations','—'),row.get('error','; '.join(row.get('lockfile_errors',[])) or 'Final lockfiles and process telemetry unavailable'))) +' |')
    (OUT/'tracker.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    return 1 if counts['failed'] else 0

if __name__=='__main__': sys.exit(main())
