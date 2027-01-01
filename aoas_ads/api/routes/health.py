# -*- coding: utf-8 -*-
"""系统健康检查（Panshi）。"""

from __future__ import annotations

from ...db.bootstrap import db_health


def register(router):
    @router.get("/api/v1/health", auth=False)
    def health(ctx, req):
        info = db_health(ctx.config)
        initialized = bool(info.get("db_initialized"))
        return {
            "status": "ok" if initialized else "error",
            "app_version": ctx.config.app_version,
            "schema_version": info.get("schema_version"),
            "mode": ctx.mode,
            "db_initialized": initialized,
        }
