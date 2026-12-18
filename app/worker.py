"""Background task runner: global + per-user concurrency limits, resume after restart."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Callable

from . import db, pipeline

log = logging.getLogger("worker")
PER_USER_RUNNING = 1


class Worker:
    def __init__(self, ctx_factory: Callable[[], pipeline.Context], max_concurrent: int = 2,
                 poll_interval: float = 1.0):
        self.ctx_factory = ctx_factory
        self.max_concurrent = max_concurrent
        self.poll_interval = poll_interval
        self._pool = ThreadPoolExecutor(max_workers=max_concurrent, thread_name_prefix="task")
        self._running: set[int] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def recover(self) -> int:
        """Tasks interrupted by a crash/restart are queued again (checkpoints are kept)."""
        with db.tx() as c:
            n = c.execute("UPDATE tasks SET status='queued', message='服務重啟，自動續跑' "
                          "WHERE status='running'").rowcount
        return n

    def start(self) -> None:
        self.recover()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="dispatcher")
        self._thread.start()

    def stop(self, wait: bool = True) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._pool.shutdown(wait=wait, cancel_futures=True)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.dispatch_once()
            except Exception:  # pragma: no cover
                log.exception("dispatch failed")
            self._stop.wait(self.poll_interval)

    def dispatch_once(self) -> list[int]:
        started = []
        with self._lock:
            free = self.max_concurrent - len(self._running)
            if free <= 0:
                return started
            conn = db.connect()
            queued = conn.execute("SELECT id, user_id FROM tasks WHERE status='queued' ORDER BY id").fetchall()
            busy_users = {r["user_id"] for r in conn.execute(
                f"SELECT user_id FROM tasks WHERE id IN ({','.join(map(str, self._running)) or '0'})")}
            for q in queued:
                if free <= 0:
                    break
                if q["user_id"] in busy_users and PER_USER_RUNNING <= 1:
                    continue
                self._running.add(q["id"])
                busy_users.add(q["user_id"])
                with db.tx() as c:
                    c.execute("UPDATE tasks SET status='running' WHERE id=?", (q["id"],))
                self._pool.submit(self._run, q["id"])
                started.append(q["id"])
                free -= 1
        return started

    def _run(self, task_id: int) -> None:
        try:
            ctx = self.ctx_factory()
            pipeline.run_task(task_id, ctx)
        except Exception as e:  # unexpected bug: fail visibly, keep reservations for resume
            log.exception("task %s failed", task_id)
            with db.tx() as c:
                c.execute("UPDATE tasks SET status='failed', message=?, finished_at=? WHERE id=?",
                          (f"系統錯誤：{e}", datetime.now().isoformat(timespec="seconds"), task_id))
        finally:
            with self._lock:
                self._running.discard(task_id)

    def wait_idle(self, timeout: float = 60) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            self.dispatch_once()
            with self._lock:
                running = bool(self._running)
            queued = db.connect().execute("SELECT COUNT(*) FROM tasks WHERE status='queued'").fetchone()[0]
            if not running and not queued:
                return True
            time.sleep(0.05)
        return False
