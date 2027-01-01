# -*- coding: utf-8 -*-
"""路由处理函数依赖上下文。

后续子代理新增 ``aoas_ads/api/routes/<name>.py``，实现::

    def register(router):
        @router.get("/api/v1/example")
        def handler(ctx: AppContext, req: Request, id: str):
            with ctx.open_db() as conn: ...
            return {"ok": True}

``app.py`` 会按路由模块清单自动 include 存在的模块（无需改 app.py）。
ctx 提供：config / clock / mode / token / jobs（JobManager） / services（模块共享 dict） /
app（LocalApplication：request_shutdown 等）。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

from ..config import AppConfig
from ..db.connection import connect


@dataclass
class AppContext:
    config: AppConfig
    clock: Callable[[], str]
    token: str
    mode: str
    app: Any = None
    jobs: Any = None
    services: Dict[str, Any] = field(default_factory=dict)

    def open_db(self, *, read_only: bool = False) -> sqlite3.Connection:
        """打开一条数据层连接（已开启外键；调用方负责 close）。"""
        return connect(self.config.db_path, read_only=read_only)


__all__ = ["AppContext"]
