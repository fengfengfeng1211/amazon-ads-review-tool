# -*- coding: utf-8 -*-
"""数据库初始化与健康信息。"""

from __future__ import annotations

import sqlite3
from typing import Any, Callable, Dict, Optional

from ..config import AppConfig, now_iso
from .connection import connect, integrity_check
from .migrations import apply_migrations, current_version
from .settings import seed_default_settings


def initialize_database(config: AppConfig, *, clock: Optional[Callable[[], str]] = None) -> Dict[str, Any]:
    """初始化/升级数据目录中的 SQLite 库并补齐默认设置。

    可重复调用（幂等）；迁移前对已有库自动做一致性备份（见 migrations）。
    """
    now = clock or now_iso
    config.ensure_dirs()
    conn = connect(config.db_path)
    try:
        migration_result = apply_migrations(
            conn,
            db_path=config.db_path,
            backup_dir=config.db_dir / "pre_migration",
            now_provider=now,
        )
        seeded = seed_default_settings(conn, now)
        version = current_version(conn)
        check = integrity_check(conn)
        if check != "ok":
            raise RuntimeError(f"数据库完整性检查失败: {check}")
        return {
            "db_path": str(config.db_path),
            "schema_version": version,
            "migrations": migration_result,
            "settings_seeded": seeded,
            "integrity": check,
        }
    finally:
        conn.close()


def db_health(config: AppConfig) -> Dict[str, Any]:
    """只读检查数据库是否已初始化（不创建文件、不迁移）。"""
    path = config.db_path
    if not path.exists():
        return {"db_initialized": False, "schema_version": None, "db_path": str(path)}
    try:
        conn = connect(path, read_only=True)
        try:
            version = current_version(conn)
            return {
                "db_initialized": version > 0,
                "schema_version": version if version > 0 else None,
                "db_path": str(path),
            }
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {
            "db_initialized": False,
            "schema_version": None,
            "db_path": str(path),
            "error": str(exc),
        }


__all__ = ["initialize_database", "db_health"]
