"""Independent planning scheduler: it never delays exports or completes physical work."""

import argparse, logging, os, threading
from pathlib import Path
from app.application.service import Service
from app.infrastructure.persistence.sqlite import Database
from app.modules.storage.automatic import tick

log = logging.getLogger(__name__)


class PlanningWorker:
    def __init__(self, db):
        self.service = Service(db)

    def run_once(self):
        tick(self.service)

    def run(self, stop, poll=30):
        while not stop.is_set():
            try:
                self.run_once()
            except Exception:
                log.error("automatic_planning_poll_failed")
            stop.wait(poll)


def main():
    parser = argparse.ArgumentParser(description="СкладOS · планирование по активным правилам")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    if not args.data.is_dir():
        parser.error("Укажите существующую папку данных")
    db = Database(
        os.environ.get("WAREHOUSE_DATABASE_URL")
        or args.data / ("demo.sqlite" if args.demo else "warehouse.sqlite")
    )
    try:
        PlanningWorker(db).run(threading.Event())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
