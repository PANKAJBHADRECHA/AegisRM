import argparse
import time

from .audio import Audio
from .conversation import Conversation
from .engine import Engine, Fault
from .jobs import Jobs
from .providers import FakeProvider, offline_enabled


def run_once(service):
    jobs = Jobs(service, FakeProvider())
    jobs.recover()
    completed = []
    for row in service.db.execute("SELECT id FROM rm_jobs WHERE status='QUEUED' ORDER BY created,id").fetchall():
        try:
            result = jobs.run(row["id"])
            completed.append({"job_id": result["id"], "status": result["status"]})
        except Fault as error:
            if error.code != "JOB_BUSY":
                raise
    Audio(service, jobs).harvest()
    return completed


def main():
    parser = argparse.ArgumentParser(description="Offline synthetic worker; never calls paid providers")
    parser.add_argument("--database", default="work/rm.sqlite3")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    offline_enabled()
    engine = Engine(args.database)
    try:
        service = Conversation(engine)
        while True:
            run_once(service)
            if args.once:
                break
            time.sleep(1)
    finally:
        engine.close()


if __name__ == "__main__":
    main()
