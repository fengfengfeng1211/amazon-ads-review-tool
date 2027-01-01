# -*- coding: utf-8 -*-
"""单任务队列与 job 表持久化。"""

from __future__ import annotations

import json
import queue
import sqlite3
import threading
import uuid
from typing import Any, Callable, Dict, Optional

from ..config import AppConfig, now_iso
from ..db.bootstrap import initialize_database
from ..db.connection import connect

_UNSET = object()
_SENTINEL = object()


class JobCancelled(Exception):
    """任务内部主动响应取消时抛出。"""


class JobContext:
    """传给任务函数的上下文：进度/阶段更新与取消检查。"""

    def __init__(self, manager: "JobManager", job_id: str, cancel_event: threading.Event):
        self._manager = manager
        self.job_id = job_id
        self._cancel_event = cancel_event

    @property
    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def check_cancelled(self) -> None:
        if self._cancel_event.is_set():
            raise JobCancelled()

    def set_stage(self, stage: str) -> None:
        self._manager.update(self.job_id, stage=stage)

    def set_progress(self, processed: Optional[int], total: Any = _UNSET) -> None:
        fields: Dict[str, Any] = {"processed": processed}
        if total is not _UNSET:
            fields["total"] = total
        self._manager.update(self.job_id, **fields)

    def set_result(self, result_id: str) -> None:
        self._manager.update(self.job_id, result_id=result_id)


class JobManager:
    """持久化到 job 表的单队列任务管理器（非 HTTP 依赖）。"""

    def __init__(self, config: AppConfig, *, clock: Optional[Callable[[], str]] = None):
        self.config = config
        self.clock = clock or now_iso
        if not config.db_path.exists():
            initialize_database(config, clock=self.clock)
        self._queue: "queue.Queue[Any]" = queue.Queue()
        self._lock = threading.RLock()
        self._worker: Optional[threading.Thread] = None
        self._closing = False
        self._cancel_events: Dict[str, threading.Event] = {}

    # ---- DB helpers ----
    def _connect(self) -> sqlite3.Connection:
        return connect(self.config.db_path)

    def _now(self) -> str:
        return self.clock()

    def _serialize(self, row: sqlite3.Row) -> Dict[str, Any]:
        error = None
        if row["error_json"]:
            try:
                error = json.loads(row["error_json"])
            except (ValueError, TypeError):
                error = {"code": "JOB_FAILED", "message": str(row["error_json"]), "hint": ""}
        return {
            "job_id": row["id"],
            "kind": row["kind"],
            "state": row["state"],
            "stage": row["stage"],
            "processed": row["processed"],
            "total": row["total"],
            "cancellable": bool(row["cancellable"]),
            "result_id": row["result_id"],
            "error": error,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def create(
        self,
        kind: str,
        *,
        payload: Optional[Dict[str, Any]] = None,
        total: Optional[int] = None,
        cancellable: bool = True,
    ) -> str:
        job_id = "J-" + uuid.uuid4().hex[:16]
        now = self._now()
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO job (id, kind, state, stage, processed, total, cancellable, result_id, error_json, "
                "payload_json, created_at, updated_at) VALUES (?, ?, 'queued', '', NULL, ?, ?, NULL, NULL, ?, ?, ?)",
                (
                    job_id,
                    kind,
                    total,
                    1 if cancellable else 0,
                    json.dumps(payload or {}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        finally:
            conn.close()
        return job_id

    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
            return self._serialize(row) if row is not None else None
        finally:
            conn.close()

    def get_payload(self, job_id: str) -> Dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT payload_json FROM job WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return {}
            try:
                return json.loads(row["payload_json"]) or {}
            except (ValueError, TypeError):
                return {}
        finally:
            conn.close()

    def update(self, job_id: str, **fields: Any) -> bool:
        allowed = {"state", "stage", "processed", "total", "cancellable", "result_id", "error_json", "payload_json"}
        sets = []
        values = []
        for key, value in fields.items():
            if key not in allowed:
                raise ValueError(f"不允许更新 job 字段: {key}")
            if key in ("cancellable",) and value is not None:
                value = 1 if value else 0
            if key == "state" and value is not None:
                if value not in ("queued", "running", "ready", "failed", "cancelled"):
                    raise ValueError(f"非法 job 状态: {value}")
            sets.append(f"{key} = ?")
            values.append(value)
        sets.append("updated_at = ?")
        values.append(self._now())
        values.append(job_id)
        conn = self._connect()
        try:
            cur = conn.execute(f"UPDATE job SET {', '.join(sets)} WHERE id = ?", values)
            return cur.rowcount > 0
        finally:
            conn.close()

    # ---- worker ----
    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._closing = False
            self._worker = threading.Thread(target=self._worker_loop, name="aoas-job-worker", daemon=True)
            self._worker.start()

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is _SENTINEL:
                return
            job_id, fn = item
            self._run_job(job_id, fn)

    def _run_job(self, job_id: str, fn: Callable[[JobContext], Optional[str]]) -> None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT state FROM job WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return
            if row["state"] == "cancelled":
                return  # 排队期间已取消
            conn.execute(
                "UPDATE job SET state = 'running', stage = 'starting', updated_at = ? WHERE id = ?",
                (self._now(), job_id),
            )
        finally:
            conn.close()

        cancel_event = self._cancel_events.setdefault(job_id, threading.Event())
        ctx = JobContext(self, job_id, cancel_event)
        try:
            result_id = fn(ctx)
        except JobCancelled:
            self._finish(job_id, state="cancelled", stage="cancelled")
        except BaseException as exc:  # noqa: BLE001 - 任务隔离，失败转入 job.error
            code = getattr(exc, "code", None) or "JOB_FAILED"
            message = getattr(exc, "message", None) or f"任务执行失败：{exc}"
            hint = getattr(exc, "hint", None) or "请重试；若仍失败请查看日志。"
            payload = {
                "code": str(code),
                "message": str(message),
                "hint": str(hint),
                "trace_id": uuid.uuid4().hex[:12],
            }
            self._finish(job_id, state="failed", error_json=json.dumps(payload, ensure_ascii=False))
        else:
            if cancel_event.is_set():
                self._finish(job_id, state="cancelled", stage="cancelled", result_id=result_id)
            else:
                self._finish(job_id, state="ready", stage="done", result_id=result_id)
        finally:
            self._cancel_events.pop(job_id, None)

    def _finish(
        self,
        job_id: str,
        *,
        state: str,
        stage: Optional[str] = None,
        result_id: Optional[str] = None,
        error_json: Optional[str] = None,
    ) -> None:
        fields: Dict[str, Any] = {"state": state}
        if stage is not None:
            fields["stage"] = stage
        if result_id is not None:
            fields["result_id"] = result_id
        if error_json is not None:
            fields["error_json"] = error_json
        self.update(job_id, **fields)

    def submit(
        self,
        kind: str,
        fn: Callable[[JobContext], Optional[str]],
        *,
        payload: Optional[Dict[str, Any]] = None,
        total: Optional[int] = None,
        cancellable: bool = True,
    ) -> str:
        """创建并排队任务；fn(ctx) 返回 result_id。"""
        job_id = self.create(kind, payload=payload, total=total, cancellable=cancellable)
        self._cancel_events[job_id] = threading.Event()
        self._ensure_worker()
        self._queue.put((job_id, fn))
        return job_id

    def cancel(self, job_id: str) -> Optional[Dict[str, Any]]:
        """取消 queued 任务立即生效；取消 running 且可取消任务仅置取消标记，等任务检查后结束。"""
        job = self.get(job_id)
        if job is None:
            return None
        if job["state"] == "queued":
            self.update(job_id, state="cancelled", stage="cancelled")
            event = self._cancel_events.get(job_id)
            if event is not None:
                event.set()
            return self.get(job_id)
        if job["state"] == "running" and job["cancellable"]:
            event = self._cancel_events.get(job_id)
            if event is not None:
                event.set()
            return self.get(job_id)
        return job

    def shutdown(self, wait: bool = True, timeout: float = 5.0) -> None:
        """停止接收新任务：取消排队任务、通知运行中可取消任务，等待 worker 结束。

        退出超时仍未完成的非可取消任务（如提交事务阶段）标记为 failed/JOB_INTERRUPTED，
        避免重启后留下永久 running 状态。
        """
        with self._lock:
            self._closing = True

        try:
            conn = self._connect()
            try:
                active_rows = list(
                    conn.execute("SELECT id, state, cancellable FROM job WHERE state IN ('queued', 'running')")
                )
            finally:
                conn.close()
        except sqlite3.Error:
            active_rows = []

        for row in active_rows:
            if row["state"] == "queued":
                self.update(row["id"], state="cancelled", stage="cancelled")
                event = self._cancel_events.get(row["id"])
                if event is not None:
                    event.set()
            elif row["state"] == "running" and row["cancellable"]:
                event = self._cancel_events.get(row["id"])
                if event is not None:
                    event.set()
                else:
                    self.update(row["id"], state="cancelled", stage="cancelled")

        with self._lock:
            worker = self._worker
            if worker is not None and worker.is_alive():
                self._queue.put(_SENTINEL)
        if wait and worker is not None and worker.is_alive():
            worker.join(timeout=timeout)
            if worker.is_alive():
                try:
                    conn = self._connect()
                    try:
                        remaining = list(conn.execute("SELECT id FROM job WHERE state = 'running'"))
                    finally:
                        conn.close()
                    for row in remaining:
                        payload = {
                            "code": "JOB_INTERRUPTED",
                            "message": "本地服务退出时任务尚未完成，请重试。",
                            "hint": "重新打开工作台后重新执行该任务。",
                            "trace_id": uuid.uuid4().hex[:12],
                        }
                        self.update(row["id"], state="failed", error_json=json.dumps(payload, ensure_ascii=False))
                except sqlite3.Error:
                    pass

    close = shutdown


__all__ = ["JobManager", "JobContext", "JobCancelled"]
