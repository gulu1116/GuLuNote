import json, os, subprocess, sys
from pathlib import Path
from uuid import uuid4
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
label, script = sys.argv[1:]
assert label.replace('-', '').isalnum()
url=make_url(os.environ['GULUNOTE_DB_URL'])
assert os.environ['GULUNOTE_MODE']=='test' and url.database.startswith('gulunote_test')
schema='gulunote_test_final_'+uuid4().hex[:12]
engine=create_engine(url)
with engine.begin() as c:
 c.exec_driver_sql(f'CREATE DATABASE `{schema}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin')
engine.dispose()
evidence=Path(os.environ['GULUNOTE_EVIDENCE_DIR'])/label
evidence.mkdir(exist_ok=True)
env={**os.environ,'GULUNOTE_DB_URL':url.set(database=schema).render_as_string(hide_password=False), 'GULUNOTE_DATA_ROOT':f'/review/final-acceptance/test/{schema}', 'GULUNOTE_EVIDENCE_DIR':str(evidence)}
record={'schema':schema,'data_root':env['GULUNOTE_DATA_ROOT'],'script':script}
(evidence/'environment.json').write_text(json.dumps(record,indent=2)+'\n')
subprocess.run([sys.executable,'scripts/migrate.py'],env=env,check=True)
subprocess.run([sys.executable,script],env=env,check=True)
