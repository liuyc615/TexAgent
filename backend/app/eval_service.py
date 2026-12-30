"""Standalone database queue consumer or schedule dispatcher for Compose."""
import argparse
import logging
import signal
from pathlib import Path
from threading import Event

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.services.eval_jobs import process_one
from app.services.eval_schedule import tick

log = logging.getLogger(__name__)
HEARTBEAT = Path("/tmp/texagent-eval-ready")


def serve(role: str, stop: Event) -> None:
    action = tick if role == "scheduler" else process_one
    interval = 15 if role == "scheduler" else 1
    HEARTBEAT.unlink(missing_ok=True)
    while not stop.is_set():
        try:
            busy = action()
            HEARTBEAT.touch()
        except Exception as exc:
            log.warning("evaluation %s unavailable: %s", role, type(exc).__name__)
            stop.wait(5)
            continue
        if not busy:
            stop.wait(interval)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=("worker", "scheduler"))
    role = parser.parse_args().role
    configure_logging(get_settings().log_level)
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log.info("starting evaluation %s", role)
    serve(role, stop)


if __name__ == "__main__":
    main()
