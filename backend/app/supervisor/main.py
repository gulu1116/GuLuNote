"""Local process owner. Stop never deletes user data."""
import fcntl
import os
import signal
import subprocess
import sys
import time
from app.core.config import Config

def main():
    cfg=Config.load(); cfg.prepare()
    lock=open(cfg.root/'runtime/instance.lock','a')
    try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError: raise SystemExit('此数据目录已有运行实例')
    (cfg.root/'runtime/supervisor.pid').write_text(str(os.getpid()))
    children=[]
    def stop(*args):
        for p in children: p.terminate()
        for p in children:
            try: p.wait(timeout=10)
            except subprocess.TimeoutExpired: p.kill(); p.wait()
        (cfg.root/'runtime/supervisor.pid').unlink(missing_ok=True)
        raise SystemExit(0)
    signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
    children.append(subprocess.Popen([sys.executable,'-m','uvicorn','app.main:admin','--factory','--host','127.0.0.1','--port',os.getenv('GULUNOTE_PORT','8000')]))
    children.append(subprocess.Popen([sys.executable,'-m','app.worker.main']))
    print('GuLuNote API: http://127.0.0.1:'+os.getenv('GULUNOTE_PORT','8000'),flush=True)
    while all(p.poll() is None for p in children): time.sleep(.5)
    stop()
if __name__=='__main__': main()
