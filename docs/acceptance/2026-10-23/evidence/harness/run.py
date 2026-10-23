from pathlib import Path
from datetime import datetime, timezone
import json, os, subprocess, sys, time
work=Path('/review/final-acceptance')
env={**os.environ,**json.loads((work/'environment.json').read_text())}
label, *command=sys.argv[1:]
assert command and '/' not in label
out=Path(env['GULUNOTE_EVIDENCE_DIR']);out.mkdir(parents=True,exist_ok=True)
started=time.monotonic()
with (out/(label+'.txt')).open('w') as log:
    result=subprocess.run(command,env=env,cwd='/app',stdout=log,stderr=subprocess.STDOUT)
entry={'time':datetime.now(timezone.utc).isoformat(),'label':label,'command':command,'exit_code':result.returncode,'seconds':round(time.monotonic()-started,2)}
with (out/'commands.jsonl').open('a') as f:f.write(json.dumps(entry,ensure_ascii=False)+'\n')
print(json.dumps(entry,ensure_ascii=False),flush=True)
print((out/(label+'.txt')).read_text()[-5000:],flush=True)
raise SystemExit(result.returncode)
