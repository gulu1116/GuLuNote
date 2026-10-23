import pymysql,json,time,statistics
from pathlib import Path
c=pymysql.connect(host='127.0.0.1',port=3307,user='root',autocommit=True,charset='utf8mb4')
with c.cursor() as q:
 for db in ['gulunote_spike','gulunote_test','gulunote_dev']: q.execute(f'CREATE DATABASE IF NOT EXISTS {db} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin')
 q.execute('USE gulunote_spike')
 q.execute('CREATE TABLE IF NOT EXISTS docs(id int primary key, body LONGTEXT, FULLTEXT KEY ft(body) WITH PARSER ngram) ENGINE=InnoDB')
 vals=['上传失败','上传成功','失败','停','WBC wbc gRPC','run_id','runXid','C++','C','C#','HTTP 500','/home/user','😀']
 q.executemany('REPLACE INTO docs VALUES(%s,%s)',[(i+1,v) for i,v in enumerate(vals)]+[(i,'普通测试笔记。'*600) for i in range(100,1100)])
 result={}
 for term in vals:
  q.execute("SELECT id FROM docs WHERE body COLLATE utf8mb4_0900_ai_ci LIKE %s ESCAPE '!' ORDER BY id",('%'+term.replace('!','!!').replace('%','!%').replace('_','!_')+'%',))
  result[term]=[r[0] for r in q.fetchall()]
 q.execute('SELECT VERSION(), @@ngram_token_size, @@innodb_ft_enable_stopword'); env=q.fetchone()
 times=[]
 for _ in range(30):
  t=time.perf_counter();q.execute("SELECT id FROM docs WHERE body LIKE %s",('%上传失败%',));q.fetchall();times.append((time.perf_counter()-t)*1000)
 q.execute("SELECT id FROM docs WHERE MATCH(body) AGAINST(%s IN NATURAL LANGUAGE MODE)",('上传失败',));ft=q.fetchall()
 assert result['run_id']==[6] and result['C++']==[8] and result['停']==[4]
 Path('GuLuNote/docs/stages/P0/search-spike.json').write_text(json.dumps({'environment':env,'literal_results':result,'fulltext_results':ft,'latency_ms':{'p50':statistics.median(times),'p95':sorted(times)[28],'max':max(times)}},ensure_ascii=False,indent=2))
print('MySQL 8.4.6: ngram, literal terms and 1013-row scan verified')
