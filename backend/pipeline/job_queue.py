"""Run scan and paint jobs in a bounded thread pool.

The API returns a job identifier for polling. Jobs waiting for a worker can
be cancelled. Results belong to the current server process and expire."""
from __future__ import annotations

import contextvars
import os
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Literal


def _env_int(name: str, default: int) -> int:
    """Read a whole-number setting, using the default when the environment value is invalid."""
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# One at a time by default. The CV-Scan backend holds a single model in memory,
# so running two scans concurrently trades latency for latency and adds SQLite
# write contention on top.
MAX_CONCURRENT_JOBS = max(1, _env_int("MAX_CONCURRENT_JOBS", 1))
# Depth of the waiting line. Past this the answer is "too busy" now rather than a
# ticket that will not be served for ten minutes.
MAX_QUEUED_JOBS = max(1, _env_int("MAX_QUEUED_JOBS", 24))
# How long a finished job stays readable. Long enough for a browser that was
# closed and reopened; short enough that results do not accumulate for a week.
JOB_TTL_SECONDS = _env_int("JOB_TTL_SECONDS", 1800)
# Hard cap on remembered jobs, so a scripted client cannot grow this without end.
MAX_REMEMBERED_JOBS = 500

JobStatus = Literal["queued", "running", "done", "error", "cancelled"]


class QueueFullError(RuntimeError):
    """Raised when too many jobs are already waiting."""


@dataclass
class Job:
    """One unit of background work and everything a poller needs to know."""

    id: str
    kind: str
    area: str = "ann_arbor"
    status: JobStatus = "queued"
    submitted_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    result: Any = None
    error: str | None = None
    # Updated while a long job is still running, such as a full-grid scan.
    progress: Any = None
    # HTTP status to report when `error` is set, so a failed job carries the same
    # meaning it would have had synchronously (502 for an unreachable backend,
    # 400 for a bad bbox) instead of collapsing to a generic 500.
    error_status: int = 500
    # How many jobs are ahead of this one; only meaningful while queued.
    queue_position: int | None = None

    def public(self, *, include_result: bool = True) -> dict:
        """Serialisable view for the API."""
        out: dict[str, Any] = {
            "job_id": self.id,
            "kind": self.kind,
            "area": self.area,
            "status": self.status,
            "submitted_at": self.submitted_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "queue_position": self.queue_position,
            "error": self.error,
            "progress": self.progress,
        }
        if self.started_at:
            end = self.finished_at or time.time()
            out["elapsed_s"] = round(end - self.started_at, 2)
        if include_result and self.status == "done":
            out["result"] = self.result
        return out


class _Registry:
    """The job table and the pool that drains it.

    A single lock guards both the dictionary and the futures map. Every hold is
    short — no model work happens inside it — so contention is not a concern.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: OrderedDict[str, Job] = OrderedDict()
        self._futures: dict[str, Future] = {}
        self._pool = ThreadPoolExecutor(
            max_workers=MAX_CONCURRENT_JOBS, thread_name_prefix="job"
        )

    # --- submission -----------------------------------------------------------

    def submit(self, kind: str, fn: Callable[[], Any]) -> Job:
        """Queue `fn` and return its Job immediately.

        Raises: QueueFullError when MAX_QUEUED_JOBS are already waiting.
        """
        with self._lock:
            self._prune_locked()
            waiting = sum(1 for j in self._jobs.values() if j.status == "queued")
            if waiting >= MAX_QUEUED_JOBS:
                raise QueueFullError(
                    f"{waiting} jobs already queued (limit {MAX_QUEUED_JOBS})"
                )
            from areas import current_area
            job = Job(id=uuid.uuid4().hex, kind=kind, area=current_area().slug)
            self._jobs[job.id] = job

        # ThreadPoolExecutor.submit() does NOT propagate contextvars into the
        # worker thread the way FastAPI's own request dispatch does (anyio
        # copies the Context for you there; plain concurrent.futures does not).
        # Without this, a scan submitted for area="ann_arbor" would run here
        # with a fresh Context — areas.current_area() would silently fall back
        # to the default "ann_arbor" and the scan would write into the wrong
        # area's schema. copy_context() carries whatever the caller's request
        # set, generically, without this module needing to know areas exist.
        ctx = contextvars.copy_context()
        future = self._pool.submit(ctx.run, self._run, job.id, fn)
        with self._lock:
            self._futures[job.id] = future
        return job

    def _run(self, job_id: str, fn: Callable[[], Any]) -> None:
        """Worker body: mark running, call `fn`, record whatever comes back."""
        with self._lock:
            job = self._jobs.get(job_id)
            # Cancelled between submit and pickup — the future raced the cancel.
            if job is None or job.status == "cancelled":
                return
            job.status = "running"
            job.started_at = time.time()

        status: JobStatus = "done"
        result: Any = None
        error: str | None = None
        error_status = 500
        try:
            result = fn()
        except Exception as exc:  # noqa: BLE001 — the point is to record any failure
            status = "error"
            # Prefer FastAPI HTTPException detail when present; otherwise collapse
            # multi-line DB/libpq dumps so the Scan panel stays readable.
            code = getattr(exc, "status_code", None)
            detail = getattr(exc, "detail", None)
            if isinstance(code, int):
                error_status = code
            if isinstance(detail, str) and detail:
                try:
                    from db import friendly_db_error

                    error = friendly_db_error(RuntimeError(detail))
                except Exception:  # noqa: BLE001
                    error = detail
            else:
                try:
                    from db import friendly_db_error

                    error = friendly_db_error(exc)
                except Exception:  # noqa: BLE001
                    error = str(exc) or exc.__class__.__name__
            print(f"[job_queue] job {job_id} failed: {exc!r}")

        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status == "cancelled":
                return
            job.status = status
            job.result = result
            job.error = error
            job.error_status = error_status
            job.finished_at = time.time()
            self._futures.pop(job_id, None)

    def set_progress(self, job_id: str, progress: Any) -> None:
        """Record mid-job progress for a poller. No-op if the job is already gone."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None and job.status == "running":
                job.progress = progress

    # --- reads ----------------------------------------------------------------

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            return self._with_position_locked(job)

    def list(self, limit: int = 25, area: str | None = None) -> list[Job]:
        with self._lock:
            self._prune_locked()
            jobs = [j for j in self._jobs.values() if area is None or j.area == area][-limit:]
            return [self._with_position_locked(j) for j in jobs]

    def _with_position_locked(self, job: Job) -> Job:
        """Attach how many jobs are ahead of a queued one (0 = next up)."""
        if job.status != "queued":
            job.queue_position = None
            return job
        ahead = 0
        for other in self._jobs.values():
            if other.id == job.id:
                break
            if other.status in ("queued", "running"):
                ahead += 1
        job.queue_position = ahead
        return job

    # --- cancellation + housekeeping -----------------------------------------

    def cancel(self, job_id: str) -> bool:
        """Cancel a job that has not started. Returns False once it is running.

        A running scan is not interrupted: it is mid-way through an HTTP fetch or
        a model call, and killing it would leave a half-written scan row.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status != "queued":
                return False
            future = self._futures.get(job_id)

        # future.cancel() outside the lock; it may run the future's done callbacks.
        cancelled = future.cancel() if future else True
        if not cancelled:
            return False

        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status != "queued":
                return False
            job.status = "cancelled"
            job.finished_at = time.time()
            self._futures.pop(job_id, None)
        return True

    def _prune_locked(self) -> None:
        """Drop finished jobs past their TTL, then trim to the hard cap."""
        now = time.time()
        stale = [
            jid
            for jid, job in self._jobs.items()
            if job.finished_at is not None and now - job.finished_at > JOB_TTL_SECONDS
        ]
        for jid in stale:
            self._jobs.pop(jid, None)
        while len(self._jobs) > MAX_REMEMBERED_JOBS:
            jid, job = next(iter(self._jobs.items()))
            if job.status in ("queued", "running"):
                break  # never evict work that has not finished
            self._jobs.pop(jid, None)

    def reset(self) -> None:
        """Forget every job (tests only)."""
        with self._lock:
            self._jobs.clear()
            self._futures.clear()


_registry = _Registry()


def submit(kind: str, fn: Callable[[], Any]) -> Job:
    """Queue background work; see ``_Registry.submit``."""
    return _registry.submit(kind, fn)


def set_progress(job_id: str, progress: Any) -> None:
    """Publish progress for a running job."""
    _registry.set_progress(job_id, progress)


def get(job_id: str) -> Job | None:
    """Look up one job, or None if it never existed or has expired."""
    return _registry.get(job_id)


def list_jobs(limit: int = 25, area: str | None = None) -> list[Job]:
    """Most recent jobs, oldest first."""
    return _registry.list(limit, area)


def cancel(job_id: str) -> bool:
    """Cancel a queued job; see ``_Registry.cancel``."""
    return _registry.cancel(job_id)


def reset() -> None:
    """Clear all job state (tests only)."""
    _registry.reset()
