# -*- coding: utf-8 -*-
"""SQLite 连接工厂与事务辅助。

约定（契约 00 §3）：
- 每条连接打开外键；写连接使用 WAL + busy_timeout；查询只读连接可并发。
- 公共数据层通过本模块连接，不各自建连接、不各自 PRAGMA。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional, Union

PathLike = Union[str, Path]


def connect(db_path: PathLike, *, read_only: bool = False, timeout: float = 5.0) -> sqlite3.Connection:
    """打开 SQLite 连接。

    read_only=True 时以 URI 只读模式打开（不写 WAL、不执行迁移）。
    """
    path = Path(db_path)
    if read_only:
        uri = path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=timeout, isolation_level=None)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=timeout, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = %d" % int(timeout * 1000))
    if not read_only:
        # 内存库不支持 WAL，sqlite 会忽略并返回 memory。
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.DatabaseError:
            pass
        conn.execute("PRAGMA synchronous = NORMAL")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection, *, immediate: bool = True) -> Iterator[sqlite3.Connection]:
    """显式事务：异常回滚，正常提交。嵌套调用由外层控制。"""
    if conn.in_transaction:
        # 已在外层事务中：直接复用，不单独提交。
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


def integrity_check(conn: sqlite3.Connection) -> str:
    row = conn.execute("PRAGMA integrity_check").fetchone()
    return str(row[0]) if row is not None else "unknown"


def foreign_key_check(conn: sqlite3.Connection) -> list:
    return list(conn.execute("PRAGMA foreign_key_check").fetchall())


__all__ = ["connect", "transaction", "integrity_check", "foreign_key_check"]
