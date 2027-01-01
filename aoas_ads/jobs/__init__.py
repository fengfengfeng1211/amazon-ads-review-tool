# -*- coding: utf-8 -*-
"""最小后台任务队列（串行写任务）。

契约 03 §3 job 字段：job_id/kind/state/stage/processed/total/cancellable/result_id/error/created_at/updated_at。
首批只提供单 worker 串行执行与取消标记；导入/预览/确认等业务任务由 Caiwei 用 submit 包装。
"""

from .manager import JobCancelled, JobContext, JobManager

__all__ = ["JobManager", "JobContext", "JobCancelled"]
