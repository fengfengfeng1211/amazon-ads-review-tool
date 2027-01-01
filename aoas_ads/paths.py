# -*- coding: utf-8 -*-
"""数据目录与受管子目录路径解析。

约定（契约 00 §1、04 §7）：
- 运行数据目录由环境变量 ``AOAS_DATA_DIR`` 指定；未指定时默认
  ``%LOCALAPPDATA%\\AOAS Ads``（非 Windows 回退到用户目录下 ``.aoas-ads``）。
- 子目录固定为 db / sources / exports / backups / logs / tmp。
- 禁止把仓库根目录的 data/、input/、output/ 等当作 V4 数据目录。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

DATA_DIR_ENV = "AOAS_DATA_DIR"
APP_DIR_NAME = "AOAS Ads"
FALLBACK_DIR_NAME = ".aoas-ads"
SUBDIRS = ("db", "sources", "exports", "backups", "logs", "tmp")
DB_FILENAME = "aoas_v4.sqlite3"


def default_data_dir() -> Path:
    """返回未显式指定时的默认数据目录（不创建）。"""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data and local_app_data.strip():
        return Path(local_app_data) / APP_DIR_NAME
    return Path.home() / FALLBACK_DIR_NAME


def resolve_data_dir(data_dir: Optional[object] = None) -> Path:
    """解析数据目录：显式参数 > AOAS_DATA_DIR > 平台默认目录。"""
    if data_dir is not None and str(data_dir).strip():
        return Path(data_dir).expanduser().resolve()
    env_value = os.environ.get(DATA_DIR_ENV, "").strip()
    if env_value:
        return Path(env_value).expanduser().resolve()
    return default_data_dir().resolve()


def ensure_layout(data_dir: Path) -> Path:
    """确保数据目录及受管子目录存在，返回数据目录。"""
    root = Path(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    for name in SUBDIRS:
        (root / name).mkdir(parents=True, exist_ok=True)
    return root


def db_path(data_dir: Path) -> Path:
    return Path(data_dir) / "db" / DB_FILENAME


def sources_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "sources"


def exports_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "exports"


def backups_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "backups"


def logs_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "logs"


def tmp_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "tmp"


def instance_file(data_dir: Path) -> Path:
    return Path(data_dir) / "tmp" / "instance.json"
