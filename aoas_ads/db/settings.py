# -*- coding: utf-8 -*-
"""设置键值读写（settings 表 + DEFAULT_SETTINGS 兜底）。

供导入/查询/规则/备份/前端统一读写，不在各处硬编码业务默认值。
"""

from __future__ import annotations

import copy
import json
import sqlite3
from typing import Any, Callable, Dict, Optional

from ..config import DEFAULT_SETTINGS, now_iso

_MISSING = object()


def seed_default_settings(conn: sqlite3.Connection, now_provider: Optional[Callable[[], str]] = None) -> int:
    """把缺失的默认设置写入 settings 表（不覆盖已有键），返回新增数量。"""
    now = (now_provider or now_iso)()
    inserted = 0
    for key, value in DEFAULT_SETTINGS.items():
        payload = json.dumps(value, ensure_ascii=False)
        cur = conn.execute(
            "INSERT OR IGNORE INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            (key, payload, now),
        )
        if cur.rowcount > 0:
            inserted += 1
    return inserted


def get_setting(conn: sqlite3.Connection, key: str, default: Any = _MISSING) -> Any:
    """读取设置；表中无记录时回退 DEFAULT_SETTINGS；均无则用调用方默认值或抛 KeyError。"""
    row = conn.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
    if row is not None:
        return json.loads(row["value_json"] if isinstance(row, sqlite3.Row) else row[0])
    if key in DEFAULT_SETTINGS:
        return copy.deepcopy(DEFAULT_SETTINGS[key])
    if default is not _MISSING:
        return default
    raise KeyError(f"未知设置项: {key}")


def set_setting(
    conn: sqlite3.Connection,
    key: str,
    value: Any,
    now_provider: Optional[Callable[[], str]] = None,
) -> Any:
    """写入/更新设置项，返回写入值。"""
    payload = json.dumps(value, ensure_ascii=False)
    now = (now_provider or now_iso)()
    conn.execute(
        "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
        (key, payload, now),
    )
    return value


def all_settings(conn: sqlite3.Connection) -> Dict[str, Any]:
    """返回默认设置与已存储设置合并后的完整字典。"""
    merged: Dict[str, Any] = copy.deepcopy(DEFAULT_SETTINGS)
    for row in conn.execute("SELECT key, value_json FROM settings"):
        merged[row["key"]] = json.loads(row["value_json"])
    return merged


def stored_settings(conn: sqlite3.Connection) -> Dict[str, Any]:
    """仅返回 settings 表中实际存储的键值。"""
    return {row["key"]: json.loads(row["value_json"]) for row in conn.execute("SELECT key, value_json FROM settings")}


__all__ = [
    "seed_default_settings",
    "get_setting",
    "set_setting",
    "all_settings",
    "stored_settings",
]
