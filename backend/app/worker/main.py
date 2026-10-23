import logging
import threading
import time
from app.core.config import Config
from app.infrastructure.db import Database
from .queue import claim, renew, fail
from .registry import handlers


def run_once(db):
    job = claim(db)
    if not job:
        return False
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(15):
            try:
                if not renew(db, job):
                    break
            except Exception:
                break

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        if job["type"] not in handlers:
            raise ValueError("UNKNOWN_JOB_TYPE")
        handlers[job["type"]](db, job)
    except Exception as e:
        fail(db, job, getattr(e, "code", type(e).__name__))
        logging.getLogger("gulunote").warning("job_failed type=%s id=%s", job["type"], job["id"])
    finally:
        stop.set()
        thread.join(1)
    return True


def load_handlers():
    # Stage modules register only their implemented task handlers.
    import importlib.util

    for name in ["notes", "assets", "tasks", "ai", "transfer"]:
        module = f"app.modules.{name}.service"
        try:
            spec = importlib.util.find_spec(module)
        except ModuleNotFoundError:
            continue
        if spec:
            importlib.import_module(module)


def main():
    db = Database(Config.load())
    load_handlers()
    last_cleanup = 0
    while True:
        try:
            if time.monotonic() - last_cleanup >= 60:
                from .maintenance import collect

                try:
                    collect(db)
                except Exception:
                    logging.getLogger("gulunote").warning("maintenance_cleanup_failed")
                last_cleanup = time.monotonic()
            worked = run_once(db)
        except Exception:
            worked = False
        if not worked:
            time.sleep(1)


if __name__ == "__main__":
    main()
