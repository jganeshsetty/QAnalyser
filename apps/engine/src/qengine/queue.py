"""Bounded Concurrency-1 asyncio job execution queue for memory-safe processing on a 12 GB VM."""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal

logger = logging.getLogger("qengine.queue")

QueueJobState = Literal["queued", "running", "completed", "failed"]

MAX_TRACKED_HISTORY = 200


@dataclass
class QueueTicket:
    job_id: str
    task_kind: Literal["profile", "execute"]
    state: QueueJobState
    position: int
    enqueued_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    error_type: str | None = None


@dataclass
class _QueuedWorkItem:
    ticket: QueueTicket
    fn: Callable[[], Any]
    on_queued_cb: Callable[[int], None] | None = None


def purge_job_spill_dirs(base_temp_dir: str | Path, job_id: str) -> int:
    """Best-effort cleanup of any leftover DuckDB spill directories for a specific job."""
    base = Path(base_temp_dir)
    if not base.exists():
        return 0
    safe_job = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in job_id)[:48]
    prefix = f"qjob_{safe_job}_"
    removed = 0
    try:
        for entry in list(base.iterdir()):
            if entry.is_dir() and entry.name.startswith(prefix):
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
    except OSError:
        logger.warning("Spill cleanup scan failed under %s", base)
    return removed


def purge_stale_spill_artifacts(
    base_temp_dir: str | Path,
    *,
    max_age_seconds: float | None = None,
) -> int:
    """Remove orphaned DuckDB temp dirs (`qjob_*`, `qout_*`, `qnorm_*`) and `*.tmp` files.

    When `max_age_seconds` is None (startup sweep with 0 active jobs), removes all matching artifacts.
    """
    base = Path(base_temp_dir)
    if not base.exists():
        return 0
    now = time.time()
    removed = 0
    try:
        for entry in list(base.iterdir()):
            name = entry.name
            is_spill_entry = (
                name.startswith(("qjob_", "qout_", "qnorm_"))
                or name.endswith(".tmp")
                or ".tmp." in name
            )
            if not is_spill_entry:
                continue
            if max_age_seconds is not None:
                try:
                    age = now - entry.stat().st_mtime
                except OSError:
                    continue
                if age < max_age_seconds:
                    continue
            try:
                if entry.is_dir():
                    shutil.rmtree(entry, ignore_errors=True)
                else:
                    entry.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
    except OSError:
        logger.warning("Stale spill sweep failed under %s", base)
    return removed


class EngineJobQueue:
    """FIFO asyncio worker queue enforcing MAX_CONCURRENT_JOBS (default 1).

    Prevents concurrent multi-GB jobs from exceeding the 1 GiB RAM ceiling on an
    AWS EC2 t4g.micro instance. Extra jobs wait safely in `queued` state
    while FastAPI stays responsive to health checks and new submissions.
    """

    def __init__(
        self,
        *,
        max_concurrent_jobs: int = 1,
        temp_dir: str | Path = "/tmp/spill",
    ) -> None:
        if max_concurrent_jobs < 1:
            raise ValueError("max_concurrent_jobs must be >= 1")
        self.max_concurrent_jobs = max_concurrent_jobs
        self.temp_dir = Path(temp_dir)
        self._queue: asyncio.Queue[_QueuedWorkItem | None] = asyncio.Queue()
        self._workers: list[asyncio.Task[None]] = []
        self._active_jobs = 0
        self._queued_jobs = 0
        self._started = False
        self._tickets: OrderedDict[str, QueueTicket] = OrderedDict()

    @property
    def active_jobs(self) -> int:
        return self._active_jobs

    @property
    def queued_jobs(self) -> int:
        return self._queued_jobs

    def get_ticket(self, job_id: str) -> QueueTicket | None:
        return self._tickets.get(job_id)

    def _record_ticket(self, ticket: QueueTicket) -> None:
        key = f"{ticket.job_id}:{ticket.task_kind}"
        # Keep lookup by plain job_id pointing to latest task for that job.
        self._tickets[ticket.job_id] = ticket
        self._tickets.move_to_end(ticket.job_id)
        del key
        while len(self._tickets) > MAX_TRACKED_HISTORY:
            self._tickets.popitem(last=False)

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._workers = [
            asyncio.create_task(self._worker_loop(idx), name=f"qengine-worker-{idx}")
            for idx in range(self.max_concurrent_jobs)
        ]

    async def stop(self) -> None:
        if not self._started:
            return
        for _ in self._workers:
            await self._queue.put(None)
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        self._started = False

    async def enqueue(
        self,
        *,
        job_id: str,
        task_kind: Literal["profile", "execute"],
        fn: Callable[[], Any],
        on_queued: Callable[[int], None] | None = None,
    ) -> QueueTicket:
        """Enqueue a job for bounded execution; returns immediately with ticket state."""
        if not self._started:
            await self.start()

        will_wait = self._active_jobs >= self.max_concurrent_jobs or self._queued_jobs > 0
        position = self._queued_jobs + 1 if will_wait else 0
        ticket = QueueTicket(
            job_id=job_id,
            task_kind=task_kind,
            state="queued",
            position=position,
        )
        self._queued_jobs += 1
        self._record_ticket(ticket)

        item = _QueuedWorkItem(ticket=ticket, fn=fn, on_queued_cb=on_queued)
        await self._queue.put(item)

        if will_wait and on_queued is not None:
            # Emit queued notification off the event loop so HTTP response returns immediately.
            asyncio.create_task(self._safe_notify_queued(on_queued, position))

        return ticket

    async def _safe_notify_queued(self, cb: Callable[[int], None], position: int) -> None:
        try:
            await asyncio.to_thread(cb, position)
        except Exception as exc:  # pragma: no cover - defensive logging only
            logger.warning("Failed sending queued callback: %s", type(exc).__name__)

    async def _worker_loop(self, worker_index: int) -> None:
        while True:
            item = await self._queue.get()
            if item is None:
                self._queue.task_done()
                return

            self._queued_jobs = max(0, self._queued_jobs - 1)
            self._active_jobs += 1
            item.ticket.state = "running"
            item.ticket.position = 0
            item.ticket.started_at = time.time()
            self._record_ticket(item.ticket)

            try:
                await asyncio.to_thread(item.fn)
                item.ticket.state = "completed"
            except Exception as exc:
                item.ticket.state = "failed"
                item.ticket.error_type = type(exc).__name__
                logger.warning(
                    "Worker %d job %s (%s) failed with %s",
                    worker_index,
                    item.ticket.job_id,
                    item.ticket.task_kind,
                    type(exc).__name__,
                )
            finally:
                item.ticket.finished_at = time.time()
                purge_job_spill_dirs(self.temp_dir, item.ticket.job_id)
                self._active_jobs = max(0, self._active_jobs - 1)
                self._queue.task_done()
