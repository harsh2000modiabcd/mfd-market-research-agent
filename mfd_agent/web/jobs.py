"""Background job runner: one pipeline job at a time, with its log lines captured for the dashboard."""
from __future__ import annotations

import logging
import threading
import traceback
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

IST = timezone(timedelta(hours=5, minutes=30))
CAPTURED_LOGGERS = ("mfd_agent", "google_genai._api_client")


def now_ist() -> str:
    return datetime.now(IST).isoformat(timespec="seconds")


@dataclass
class Job:
    kind: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    status: str = "running"  # running | succeeded | failed
    started_at: str = field(default_factory=now_ist)
    finished_at: str | None = None
    logs: list[dict[str, str]] = field(default_factory=list)
    error: str | None = None
    result: dict[str, Any] | None = None

    def log(self, message: str, level: str = "INFO") -> None:
        self.logs.append({"t": datetime.now(IST).strftime("%H:%M:%S"), "level": level, "msg": message})

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "status": self.status, "started_at": self.started_at,
                "finished_at": self.finished_at, "logs": self.logs[-400:], "error": self.error, "result": self.result}


class _JobLogHandler(logging.Handler):
    def __init__(self, job: Job) -> None:
        super().__init__(level=logging.INFO)
        self.job = job

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        if record.name.startswith("google_genai"):
            if "Retrying" not in msg:
                return
            msg = "Model busy or rate-limited, retrying with backoff…"
        self.job.log(msg[:500], record.levelname)


class JobRunner:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.current: Job | None = None
        self.history: deque[Job] = deque(maxlen=20)

    def busy(self) -> bool:
        return self.current is not None and self.current.status == "running"

    def start(self, kind: str, fn: Callable[[Job], dict[str, Any] | None]) -> Job:
        with self._lock:
            if self.busy():
                raise RuntimeError(f"A '{self.current.kind}' job is already running")
            job = Job(kind=kind)
            self.current = job
            self.history.appendleft(job)
        threading.Thread(target=self._run, args=(job, fn), daemon=True, name=f"job-{kind}").start()
        return job

    def _run(self, job: Job, fn: Callable[[Job], dict[str, Any] | None]) -> None:
        handler = _JobLogHandler(job)
        loggers = [logging.getLogger(n) for n in CAPTURED_LOGGERS]
        for lg in loggers:
            lg.addHandler(handler)
        try:
            job.result = fn(job) or {}
            job.status = "succeeded"
            job.log("Done.")
        except Exception as e:  # surface every failure to the dashboard
            job.status = "failed"
            job.error = str(e)
            job.log(f"Failed: {e}", "ERROR")
            logging.getLogger("mfd_agent.web").error("job %s failed\n%s", job.kind, traceback.format_exc())
        finally:
            job.finished_at = now_ist()
            for lg in loggers:
                lg.removeHandler(handler)


runner = JobRunner()
