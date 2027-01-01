# -*- coding: utf-8 -*-
"""备份能力：手动最小备份（v1）+ 完整备份（v2）+ 元数据清单。

- 备份产物为受管 ``backups/<backup_id>.zip`` 独立文件。
- 最小备份（默认，保留首批契约与旧测试行为）包含：
  ``db.sqlite3``（SQLite Backup API 副本）、``config.json``（设置/配置导出）、
  ``manifest.json``（清单、文件摘要、原件清单摘要与提示）。
- 完整备份（``full=True``，M7/T14）额外包含受管原件 ``sources/**``
  与导出文件 ``exports/**``，用于在空目录完整恢复。
- 不访问受管目录之外的任意路径；所有文件摘要均记录在清单中供恢复前校验。
- 恢复逻辑见 ``aoas_ads/db/restore.py``（preview/confirm、试恢复与失败回退）。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import paths
from ..config import AppConfig, now_iso
from .bootstrap import initialize_database
from .connection import connect, integrity_check
from .migrations import current_version
from .settings import all_settings

BACKUP_PREFIX = "BK-"
DB_MEMBER = "db.sqlite3"
CONFIG_MEMBER = "config.json"
MANIFEST_MEMBER = "manifest.json"
BACKUP_WARNING = (
    "最小备份仅包含数据库与配置/设置，未包含 sources/ 原始报表与 exports/ 导出文件；"
    "如需恢复受管原件或使用完整备份，请创建完整备份或使用恢复功能"
    "（恢复前会自动备份当前库并校验；最小备份仅恢复数据库）。"
)
FULL_BACKUP_WARNING = "完整备份包含本地业务数据（数据库、设置、受管原件与导出文件），请妥善保存，勿上传公开渠道。"
INCLUDES_MINIMAL = ["db", "config"]
INCLUDES_FULL = ["db", "config", "sources", "exports"]
FORMAT_VERSION_MINIMAL = 1
FORMAT_VERSION_FULL = 2


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_present(config: AppConfig, blob_key: Optional[str]) -> bool:
    """判断受管原件是否存在于数据目录。

    blob_key 约定为相对 ``sources/`` 的受管键（如 ``ads_S1.xlsx`` 或内容寻址键）；
    兼容以 ``sources/...`` 开头（相对数据目录）的历史写法。越界路径一律视为不存在。
    """
    if not blob_key:
        return False
    roots = [config.sources_dir, config.data_dir]
    for root in roots:
        try:
            base = root.resolve()
            candidate = (base / blob_key).resolve()
            candidate.relative_to(base)
        except (ValueError, OSError):
            continue
        if candidate.is_file():
            return True
    return False


def _make_backup_id(created_at: str) -> str:
    # 备份 ID 仅由时间与随机片段组成，不包含用户数据。
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{BACKUP_PREFIX}{stamp}-{uuid.uuid4().hex[:8]}"


def _sources_inventory(conn: sqlite3.Connection, config: AppConfig) -> List[Dict[str, Any]]:
    try:
        rows = list(
            conn.execute(
                "SELECT id, kind, logical_name, file_hash, blob_key, imported_at, state "
                "FROM batch ORDER BY imported_at, id"
            )
        )
    except sqlite3.Error:
        return []
    inventory: List[Dict[str, Any]] = []
    for row in rows:
        blob_key = row["blob_key"]
        inventory.append(
            {
                "batch_id": row["id"],
                "kind": row["kind"],
                "logical_name": row["logical_name"],
                "file_hash": row["file_hash"],
                "blob_key": blob_key,
                "imported_at": row["imported_at"],
                "state": row["state"],
                "source_present": _source_present(config, blob_key),
            }
        )
    return inventory


def _iter_managed_files(root: Path) -> List[Tuple[str, Path]]:
    """枚举受管子目录下的普通文件，返回 (相对 posix 路径, 绝对路径)，越界/符号链接忽略。"""
    if not root.is_dir():
        return []
    base = root.resolve()
    result: List[Tuple[str, Path]] = []
    for current_root, dirs, files in os.walk(base, followlinks=False):
        dirs.sort()
        files.sort()
        cur_path = Path(current_root)
        for name in files:
            path = cur_path / name
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                rel = path.resolve().relative_to(base)
            except (OSError, ValueError):
                continue
            parts = rel.parts
            if any(part in ("", ".", "..") for part in parts):
                continue
            result.append(("/".join(parts), path))
    return result


def _managed_member_entries(config: AppConfig) -> Tuple[List[Dict[str, Any]], List[Tuple[str, Path]]]:
    """收集完整备份需要打包的 sources/ 与 exports/ 文件清单（含摘要与大小）。"""
    entries: List[Dict[str, Any]] = []
    copies: List[Tuple[str, Path]] = []
    for prefix, root in (("sources", config.sources_dir), ("exports", config.exports_dir)):
        for rel, path in _iter_managed_files(root):
            try:
                size_bytes = path.stat().st_size
                digest = _sha256_file(path)
            except OSError:
                continue
            member = f"{prefix}/{rel}"
            entries.append({"name": member, "sha256": digest, "size_bytes": size_bytes})
            copies.append((member, path))
    return entries, copies


def create_backup(
    config: AppConfig,
    *,
    note: str = "",
    clock: Optional[Callable[[], str]] = None,
    full: bool = False,
) -> Dict[str, Any]:
    """生成一次独立备份 zip 并返回元数据（路径、大小、SHA256、清单摘要）。

    - ``full=False``（默认）：保持首批最小备份格式（v1，db+config），不破坏既有接口/测试。
    - ``full=True``：完整备份格式（v2，db+config+sources+exports），含本地业务数据，
      用于完整恢复与一键回滚。
    """
    now = clock or now_iso
    config.ensure_dirs()
    if not config.db_path.exists():
        initialize_database(config, clock=now)

    created_at = now()
    backup_id = _make_backup_id(created_at)
    backups_dir = config.backups_dir
    backups_dir.mkdir(parents=True, exist_ok=True)
    tmp_db = config.tmp_dir / f"backup-{backup_id}.sqlite3"
    tmp_db.parent.mkdir(parents=True, exist_ok=True)
    final_path = backups_dir / f"{backup_id}.zip"
    part_path = backups_dir / f".{backup_id}.zip.part"

    source = connect(config.db_path)
    try:
        schema_version = current_version(source)
        settings_export = all_settings(source)
        inventory = _sources_inventory(source, config)

        target = sqlite3.connect(str(tmp_db))
        try:
            source.backup(target)
            target.commit()
        finally:
            target.close()
    finally:
        source.close()

    try:
        # 验证副本完整性后再打包
        verify = connect(tmp_db, read_only=True)
        try:
            check = integrity_check(verify)
            if check != "ok":
                raise RuntimeError(f"备份数据库副本完整性检查失败: {check}")
        finally:
            verify.close()

        db_bytes = tmp_db.read_bytes()
        config_payload = {
            "app_version": config.app_version,
            "schema_version": schema_version,
            "exported_at": created_at,
            "data_layout": list(paths.SUBDIRS),
            "settings": settings_export,
        }
        config_bytes = json.dumps(config_payload, ensure_ascii=False, indent=2).encode("utf-8")
        note_text = (note or "").strip()[:500]
        files: List[Dict[str, Any]] = [
            {"name": DB_MEMBER, "sha256": _sha256_bytes(db_bytes), "size_bytes": len(db_bytes)},
            {"name": CONFIG_MEMBER, "sha256": _sha256_bytes(config_bytes), "size_bytes": len(config_bytes)},
        ]
        extra_copies: List[Tuple[str, Path]] = []
        if full:
            managed_entries, extra_copies = _managed_member_entries(config)
            files.extend(managed_entries)
            includes = list(INCLUDES_FULL)
            format_version = FORMAT_VERSION_FULL
            warning = FULL_BACKUP_WARNING
            sources_included = True
            exports_included = True
            restore_supported = True
        else:
            includes = list(INCLUDES_MINIMAL)
            format_version = FORMAT_VERSION_MINIMAL
            warning = BACKUP_WARNING
            sources_included = False
            exports_included = False
            restore_supported = False
        manifest = {
            "backup_id": backup_id,
            "created_at": created_at,
            "app_version": config.app_version,
            "schema_version": schema_version,
            "includes": includes,
            "note": note_text,
            "files": files,
            "sources_included": sources_included,
            "exports_included": exports_included,
            "sources_inventory": inventory,
            "restore_supported": restore_supported,
            "warning": warning,
            "format_version": format_version,
        }
        manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

        with zipfile.ZipFile(part_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(MANIFEST_MEMBER, manifest_bytes)
            zf.writestr(CONFIG_MEMBER, config_bytes)
            zf.writestr(DB_MEMBER, db_bytes)
            for member, path in extra_copies:
                zf.write(path, arcname=member)
        os.replace(part_path, final_path)
    except BaseException:
        for leftover in (tmp_db, part_path):
            try:
                if leftover.exists():
                    leftover.unlink()
            except OSError:
                pass
        raise
    else:
        try:
            if tmp_db.exists():
                tmp_db.unlink()
        except OSError:
            pass

    size_bytes = final_path.stat().st_size
    sha256 = _sha256_file(final_path)
    result: Dict[str, Any] = {
        "backup_id": backup_id,
        "created_at": created_at,
        "size_bytes": size_bytes,
        "includes": includes,
        "note": note_text,
        "path": str(final_path),
        "file_name": final_path.name,
        "sha256": sha256,
        "schema_version": schema_version,
        "app_version": config.app_version,
        "sources_included": sources_included,
        "source_count": len(inventory),
        "warning": warning,
    }
    if full:
        result["format_version"] = format_version
        result["exports_included"] = exports_included
        result["restore_supported"] = restore_supported
        result["file_count"] = len(files)
    return result


def _read_manifest_from_zip(path: Path) -> Optional[Dict[str, Any]]:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            raw = zf.read(MANIFEST_MEMBER)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            return None
        return data
    except (OSError, KeyError, zipfile.BadZipFile, ValueError, UnicodeDecodeError):
        return None


def list_backups(config: AppConfig) -> List[Dict[str, Any]]:
    """列出受管备份目录中的备份元数据（按创建时间倒序）。"""
    directory = config.backups_dir
    if not directory.is_dir():
        return []
    items: List[Dict[str, Any]] = []
    for path in sorted(directory.glob("*.zip"), key=lambda p: p.name, reverse=True):
        if path.name.startswith("."):
            continue
        manifest = _read_manifest_from_zip(path)
        try:
            size_bytes = path.stat().st_size
        except OSError:
            size_bytes = 0
        if manifest is None:
            items.append(
                {
                    "backup_id": path.stem,
                    "created_at": None,
                    "size_bytes": size_bytes,
                    "includes": [],
                    "note": "",
                    "path": str(path),
                    "file_name": path.name,
                    "sha256": None,
                    "schema_version": None,
                    "app_version": None,
                    "sources_included": False,
                    "exports_included": False,
                    "source_count": 0,
                    "format_version": None,
                    "restore_supported": False,
                    "warning": BACKUP_WARNING,
                    "valid": False,
                    "error": "备份清单无法读取或已损坏。",
                }
            )
            continue
        items.append(
            {
                "backup_id": manifest.get("backup_id", path.stem),
                "created_at": manifest.get("created_at"),
                "size_bytes": size_bytes,
                "includes": manifest.get("includes", []),
                "note": manifest.get("note", ""),
                "path": str(path),
                "file_name": path.name,
                "sha256": _sha256_file(path),
                "schema_version": manifest.get("schema_version"),
                "app_version": manifest.get("app_version"),
                "sources_included": bool(manifest.get("sources_included", False)),
                "exports_included": bool(manifest.get("exports_included", False)),
                "source_count": len(manifest.get("sources_inventory", []) or []),
                "format_version": manifest.get("format_version", 1),
                "restore_supported": bool(manifest.get("restore_supported", False)),
                "warning": manifest.get("warning", BACKUP_WARNING),
                "valid": True,
                "manifest": manifest,
            }
        )
    items.sort(key=lambda it: (it.get("created_at") or "", it.get("backup_id") or ""), reverse=True)
    return items


__all__ = [
    "create_backup",
    "list_backups",
    "BACKUP_WARNING",
    "FULL_BACKUP_WARNING",
    "BACKUP_PREFIX",
    "DB_MEMBER",
    "CONFIG_MEMBER",
    "MANIFEST_MEMBER",
    "INCLUDES_MINIMAL",
    "INCLUDES_FULL",
]
