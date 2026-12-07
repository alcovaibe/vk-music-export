"""Record public run/job/artifact identities before bundling a future release."""
import json
import os
from pathlib import Path
import subprocess
from ci_run_provenance import collection, latest_jobs

repo=os.environ['GITHUB_REPOSITORY'];run=os.environ['GITHUB_RUN_ID'];sha=os.environ['GITHUB_SHA']
def api(path):return json.loads(subprocess.check_output(['gh','api',path],text=True))
metadata=api(f'repos/{repo}/actions/runs/{run}')
if metadata['head_sha']!=sha or metadata['repository']['full_name']!=repo:raise ValueError('CI source changed')
source_run=os.environ.get('CANDIDATE_RUN',run)
if not source_run.isdecimal():raise ValueError('Invalid original CI run identity')
source=api(f'repos/{repo}/actions/runs/{source_run}')
if (source['repository']['full_name']!=repo or source['head_branch']!='main'
        or source['path']!='.github/workflows/android.yml' or source['event'] not in ('push','workflow_dispatch')):
    raise ValueError('Original build did not use trusted Android workflow on main')
info=json.loads(Path('release-output/build-info.json').read_text())
if source['head_sha']!=info['commit'] or str(info.get('buildRun',source_run))!=source_run:
    raise ValueError('Original build run has another subject')
jobs=latest_jobs(api,repo,source_run)
artifacts=collection(api,f'repos/{repo}/actions/runs/{source_run}/artifacts','artifacts')
result={'schema':1,'repository':repo,'verification_run':run,'verification_commit':sha,'source_run':source_run,'source_commit':source['head_sha'],'url':metadata['html_url'],
    'jobs':[{'id':j['id'],'name':j['name'],'conclusion':j['conclusion'],'attempt':j['run_attempt']} for j in jobs],
    'artifacts':[{'id':a['id'],'name':a['name'],'digest':a.get('digest'),'size':a['size_in_bytes']} for a in artifacts]}
path=Path('release-evidence-input/ci-origin.json');path.parent.mkdir(parents=True,exist_ok=True)
path.write_text(json.dumps(result,indent=2)+'\n')
