# -*- coding: utf-8 -*-
"""版本化 SQLite 迁移。

- 迁移文件位于 ``aoas_ads/db/migrations/NNNN_name.sql``，按版本号递增。
- 迁移记录表 ``schema_version(version, name, applied_at, checksum)``。
- 已有库升级前先用 SQLite 一致性备份 API 生成迁移前副本；
  每个迁移在事务内执行，失败回滚；迁移后校验 integrity_check 与 foreign_key_check。
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional

from ..config import now_iso
from .connection import connect, foreign_key_check, integrity_check

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_VERSION_RE = re.compile(r"^(\d{4})_([A-Za-z0-9_\-]+)\.sql$")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path
    sql: str
    checksum: str


def _sql_literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def load_migrations(migrations_dir: Optional[Path] = None) -> List[Migration]:
    directory = Path(migrations_dir) if migrations_dir is not None else MIGRATIONS_DIR
    if not directory.is_dir():
        return []
    found: Dict[int, Migration] = {}
    for path in sorted(directory.glob("*.sql")):
        match = _VERSION_RE.match(path.name)
        if not match:
            continue
        version = int(match.group(1))
        if version in found:
            raise RuntimeError(f"迁移版本重复: {version} ({path.name})")
        sql = path.read_text(encoding="utf-8")
        found[version] = Migration(
            version=version,
            name=match.group(2),
            path=path,
            sql=sql,
            checksum=hashlib.sha256(sql.encode("utf-8")).hexdigest(),
        )
    return [found[v] for v in sorted(found)]


def ensure_schema_version_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_version (
          version INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          applied_at TEXT NOT NULL,
          checksum TEXT NOT NULL DEFAULT ''
        )
        """
    )


def current_version(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_version").fetchone()
    except sqlite3.OperationalError:
        return 0
    return int(row["v"] if row is not None else 0)


def _pre_migration_backup(
    conn: sqlite3.Connection,
    db_path: Path,
    version: int,
    backup_dir: Path,
    now_provider: Callable[[], str],
) -> Path:
    """用 SQLite 一致性备份 API 生成迁移前副本（含 WAL 内容）。"""
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    target = backup_dir / f"{db_path.stem}.v{version}.{stamp}.sqlite3"
    counter = 1
    while target.exists():
        target = backup_dir / f"{db_path.stem}.v{version}.{stamp}-{counter}.sqlite3"
        counter += 1
    dest = sqlite3.connect(str(target))
    try:
        conn.backup(dest)
        dest.commit()
    finally:
        dest.close()
    return target


def apply_migrations(
    conn: sqlite3.Connection,
    *,
    db_path: Optional[Path] = None,
    migrations_dir: Optional[Path] = None,
    backup_dir: Optional[Path] = None,
    now_provider: Optional[Callable[[], str]] = None,
) -> Dict[str, object]:
    """应用所有未执行迁移，返回摘要。

    返回：{"from": int, "to": int, "applied": [{"version","name"}], "pre_backup": str|None}
    """
    now = now_provider or now_iso
    ensure_schema_version_table(conn)
    migrations = load_migrations(migrations_dir)
    start_version = current_version(conn)
    pending = [m for m in migrations if m.version > start_version]
    result: Dict[str, object] = {
        "from": start_version,
        "to": start_version,
        "applied": [],
        "pre_backup": None,
    }
    if not pending:
        return result

    pre_backup: Optional[Path] = None
    if db_path is not None and start_version > 0:
        backup_root = Path(backup_dir) if backup_dir is not None else Path(db_path).parent / "pre_migration"
        pre_backup = _pre_migration_backup(conn, Path(db_path), start_version, backup_root, now)
        result["pre_backup"] = str(pre_backup)

    applied: List[Dict[str, object]] = []
    for migration in pending:
        timestamp = now()
        script = (
            "BEGIN IMMEDIATE;\n"
            + migration.sql
            + "\n"
            + "INSERT INTO schema_version (version, name, applied_at, checksum) VALUES ("
            + str(migration.version)
            + ", "
            + _sql_literal(migration.name)
            + ", "
            + _sql_literal(timestamp)
            + ", "
            + _sql_literal(migration.checksum)
            + ");\nCOMMIT;\n"
        )
        try:
            conn.executescript(script)
        except BaseException:
            try:
                conn.rollback()
            except sqlite3.DatabaseError:
                pass
            raise
        check = integrity_check(conn)
        if check != "ok":
            raise RuntimeError(f"迁移 {migration.version} 后 integrity_check 失败: {check}")
        fk_issues = foreign_key_check(conn)
        if fk_issues:
            raise RuntimeError(f"迁移 {migration.version} 后 foreign_key_check 失败: {len(fk_issues)} 项")
        applied.append({"version": migration.version, "name": migration.name})

    result["applied"] = applied
    result["to"] = current_version(conn)
    return result


__all__ = [
    "MIGRATIONS_DIR",
    "Migration",
    "load_migrations",
    "ensure_schema_version_table",
    "current_version",
    "apply_migrations",
]
