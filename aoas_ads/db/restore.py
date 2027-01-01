# -*- coding: utf-8 -*-
"""完整备份恢复（第三阶段 M7 / T14）：预览校验、空目录试恢复、确认切换、失败回退。

流程（契约与任务卡 T9）：
1. ``preview_restore``：解析受管 ``backups/<backup_id>.zip``（不接受任意路径），校验清单、
   格式/版本、成员路径、大小与 SHA256；在临时新目录试恢复并执行
   SQLite ``integrity_check`` / ``foreign_key_check`` / 关键表行数 / 设置核对；
   返回将恢复的数据范围、版本、冲突/原件是否包含与当前库保护说明，不修改当前数据。
2. ``confirm_restore``：确认前重新校验备份文件摘要与预览绑定（备份已变化则 409 需重新预览）；
   再次在临时目录试恢复；恢复前自动生成当前数据完整备份（保护当前库）；
   通过受管目录切换（db / sources / exports）安装恢复结果，失败逐步回退并保留旧目录；
   成功后清理旧目录与过期临时预览缓存。

备份格式：
- v1（首批最小备份）：db + config，不含原件/导出文件；恢复时仅替换数据库目录，保留现有原件。
- v2（完整备份）：db + config + sources/** + exports/**，恢复时同时替换三者的受管目录。

安全约束：
- 只读受管 backups/ 目录内 ``BK-...zip``；拒绝路径分隔符、``..``、绝对路径与盘符引用。
- 拒绝 ZIP 内路径穿越/未知成员/目录项/加密成员/重复成员/缺件/大小或摘要不符。
- 数据库版本高于当前程序最大迁移版本时拒绝恢复；低版本在试恢复目录内升级并复检。
- 测试数据均为合成数据；恢复失败保留旧目录与旧库。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import threading
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..config import AppConfig, DEFAULT_SETTINGS, now_iso
from . import backup as backup_mod
from .bootstrap import initialize_database
from .connection import connect, foreign_key_check, integrity_check
from .migrations import current_version, load_migrations
from .settings import stored_settings

BACKUP_ID_RE = re.compile(r"^BK-[A-Za-z0-9_-]{1,80}$")
PREVIEW_ID_RE = re.compile(r"^RT-[0-9a-f]{16}$")
PREVIEW_PREFIX = "RT-"
SUPPORTED_FORMAT_VERSIONS = (1, 2)
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
MAX_BACKUP_UNCOMPRESSED_BYTES = 4 * 1024 * 1024 * 1024
CHUNK_SIZE = 1024 * 1024
MANAGED_DIRS = ("db", "sources", "exports")
BASE_MEMBERS = {backup_mod.DB_MEMBER, backup_mod.CONFIG_MEMBER}
STORED_DB_NAME = "aoas_v4.sqlite3"

# 恢复核对的关键业务表（schema v1 必须全部存在）
REQUIRED_TABLES = (
    "scope",
    "settings",
    "mapping_profile",
    "batch",
    "snapshot",
    "ad_row",
    "rank_day",
    "tracked",
    "job",
    "rule_set",
    "review",
    "candidate",
    "export_run",
    "action",
    "event",
)
COUNT_TABLES = (
    "scope",
    "batch",
    "snapshot",
    "ad_row",
    "rank_day",
    "tracked",
    "rule_set",
    "review",
    "candidate",
    "export_run",
    "action",
    "event",
    "settings",
    "job",
)

_RESTORE_LOCK = threading.Lock()


class RestoreError(Exception):
    """恢复流程错误（由 API 层转换为标准错误响应）。"""

    def __init__(self, status: int, code: str, message: str, hint: str = "", **extra: Any) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message)
        self.hint = str(hint)
        self.extra = {k: v for k, v in extra.items() if v is not None}

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"code": self.code, "message": self.message, "hint": self.hint}
        payload.update(self.extra)
        return payload


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _latest_schema_version() -> int:
    migrations = load_migrations()
    return max([m.version for m in migrations], default=0)


def _new_preview_id() -> str:
    return PREVIEW_PREFIX + uuid.uuid4().hex[:16]


def _previews_dir(config: AppConfig) -> Path:
    return config.tmp_dir / "restore-previews"


def _stage_root(config: AppConfig, token: str) -> Path:
    return config.tmp_dir / f"restore-stage-{token}"


def _validate_preview_id(preview_id: Any) -> str:
    if not isinstance(preview_id, str) or not PREVIEW_ID_RE.match(preview_id.strip()):
        raise RestoreError(
            400,
            "INVALID_RESTORE_PREVIEW",
            "恢复预览编号格式不正确。",
            "请重新点击“预览恢复”获取新的预览编号。",
        )
    return preview_id.strip()


def resolve_backup_path(config: AppConfig, backup_id: Any, file_name: Any = None) -> Path:
    """把受管备份引用解析为 ``backups/`` 内的路径；拒绝任何路径穿越或外部路径。"""
    if not isinstance(backup_id, str) or not backup_id.strip():
        raise RestoreError(400, "INVALID_BACKUP_REF", "未提供备份编号。", "请从备份列表中选择受管备份。")
    ref = backup_id.strip()
    if any(sep in ref for sep in ("/", "\\", "\x00", ":")) or ".." in ref or not BACKUP_ID_RE.match(ref):
        raise RestoreError(
            400,
            "INVALID_BACKUP_REF",
            "备份编号包含非法字符或路径，已拒绝访问。",
            "只能使用备份列表中的受管备份编号（形如 BK-...）。",
        )
    if file_name is not None:
        if not isinstance(file_name, str) or file_name != Path(file_name).name or any(
            sep in file_name for sep in ("/", "\\", "\x00", ":")
        ):
            raise RestoreError(
                400,
                "INVALID_BACKUP_REF",
                "备份文件名包含非法路径，已拒绝访问。",
                "只能使用受管 backups 目录中的备份文件名。",
            )
        if file_name != f"{ref}.zip":
            raise RestoreError(
                400,
                "INVALID_BACKUP_REF",
                "备份文件名与备份编号不一致。",
                "请使用备份列表返回的 backup_id 和 file_name。",
            )
    backups_dir = config.backups_dir
    try:
        base = backups_dir.resolve()
    except OSError:
        raise RestoreError(404, "BACKUP_NOT_FOUND", "未找到备份目录。", "请先在“数据中心”生成备份。")
    candidate = (base / f"{ref}.zip").resolve()
    try:
        candidate.relative_to(base)
    except ValueError:
        raise RestoreError(400, "INVALID_BACKUP_REF", "备份路径越界，已拒绝访问。", "只能使用受管备份。")
    if candidate.parent != base:
        raise RestoreError(400, "INVALID_BACKUP_REF", "备份路径越界，已拒绝访问。", "只能使用受管备份。")
    if not candidate.is_file():
        raise RestoreError(
            404,
            "BACKUP_NOT_FOUND",
            "指定的备份不存在。",
            "请刷新备份列表后重新选择备份。",
            backup_id=ref,
        )
    return candidate


# ---------------------------------------------------------------------------
# ZIP 与清单校验
# ---------------------------------------------------------------------------
def _safe_relative_member(name: str) -> Tuple[str, str]:
    """校验 ZIP 内受管成员路径（不允许绝对路径、盘符、``..`` 或反斜杠）。"""
    if not name or "\x00" in name or "\\" in name:
        raise RestoreError(422, "BACKUP_CORRUPTED", "备份内包含非法文件路径。", "备份可能已损坏或被篡改，请更换其他备份。")
    if name.startswith("/") or ":" in name:
        raise RestoreError(422, "BACKUP_CORRUPTED", "备份内包含绝对路径或盘符。", "备份可能已被篡改，请更换其他备份。")
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise RestoreError(422, "BACKUP_CORRUPTED", "备份内包含越界路径（..）。", "备份可能已被篡改，请更换其他备份。")
    if len(parts) == 1:
        expected = parts[0]
        if expected in (backup_mod.MANIFEST_MEMBER, backup_mod.DB_MEMBER, backup_mod.CONFIG_MEMBER):
            return "base", expected
        raise RestoreError(422, "BACKUP_CORRUPTED", "备份内包含未预期的文件。", "请使用本程序生成的备份文件。")
    prefix = parts[0]
    if prefix not in ("sources", "exports"):
        raise RestoreError(422, "BACKUP_CORRUPTED", "备份内包含未预期的目录。", "请使用本程序生成的备份文件。")
    rel = "/".join(parts[1:])
    return prefix, rel


def _read_member_limited(zf: zipfile.ZipFile, name: str, limit: int) -> bytes:
    info = zf.getinfo(name)
    if info.is_dir():
        raise RestoreError(422, "BACKUP_CORRUPTED", "备份内包含非法目录项。", "备份可能已损坏，请更换其他备份。")
    if info.flag_bits & 0x1:
        raise RestoreError(422, "BACKUP_CORRUPTED", "备份内包含加密成员，无法校验。", "请使用本程序生成的未加密备份。")
    if info.file_size > limit:
        raise RestoreError(422, "BACKUP_CORRUPTED", "备份清单文件过大，已拒绝读取。", "备份可能已损坏，请更换其他备份。")
    with zf.open(info, "r") as fh:
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise RestoreError(422, "BACKUP_CORRUPTED", "备份清单文件过大，已拒绝读取。", "备份可能已损坏，请更换其他备份。")
    return data


def _hash_member(zf: zipfile.ZipFile, name: str) -> Tuple[str, int]:
    info = zf.getinfo(name)
    if info.is_dir():
        raise RestoreError(422, "BACKUP_CORRUPTED", "备份内包含非法目录项。", "备份可能已损坏，请更换其他备份。")
    if info.flag_bits & 0x1:
        raise RestoreError(422, "BACKUP_CORRUPTED", "备份内包含加密成员，无法校验。", "请使用本程序生成的未加密备份。")
    digest = hashlib.sha256()
    total = 0
    with zf.open(info, "r") as fh:
        for chunk in iter(lambda: fh.read(CHUNK_SIZE), b""):
            total += len(chunk)
            if total > MAX_BACKUP_UNCOMPRESSED_BYTES:
                raise RestoreError(422, "BACKUP_CORRUPTED", "备份解压后体积超过允许上限。", "请确认备份来源，或联系维护者。")
            digest.update(chunk)
    return digest.hexdigest(), total


def load_backup_descriptor(config: AppConfig, path: Path) -> Dict[str, Any]:
    """读取并完整校验备份 zip 的清单、版本、成员路径、大小与摘要。

    返回描述字典（manifest、config、members、digest、size、format_version、targets、warnings）。
    """
    try:
        size_bytes = path.stat().st_size
        file_digest = _sha256_file(path)
    except OSError as exc:
        raise RestoreError(404, "BACKUP_NOT_FOUND", f"无法读取备份文件：{exc}", "请刷新备份列表后重试。")
    try:
        zf = zipfile.ZipFile(path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise RestoreError(
            422,
            "BACKUP_CORRUPTED",
            "备份文件已损坏，无法作为 ZIP 读取。",
            "请选择其他未损坏的备份；当前数据不会被修改。",
        ) from exc
    with zf:
        try:
            infos = zf.infolist()
        except (zipfile.BadZipFile, OSError) as exc:
            raise RestoreError(422, "BACKUP_CORRUPTED", "备份文件已损坏，无法列出内容。", "当前数据不会被修改。") from exc
        names = [info.filename for info in infos]
        if len(names) != len(set(names)):
            raise RestoreError(422, "BACKUP_CORRUPTED", "备份内包含重复文件条目。", "备份可能已损坏或被篡改。")
        if backup_mod.MANIFEST_MEMBER not in names:
            raise RestoreError(422, "BACKUP_CORRUPTED", "备份缺少清单文件 manifest.json。", "请更换其他备份。")
        try:
            manifest_raw = _read_member_limited(zf, backup_mod.MANIFEST_MEMBER, MAX_MANIFEST_BYTES)
            manifest = json.loads(manifest_raw.decode("utf-8"))
        except RestoreError:
            raise
        except (UnicodeDecodeError, ValueError) as exc:
            raise RestoreError(422, "BACKUP_CORRUPTED", "备份清单不是合法的 JSON。", "请更换其他备份。") from exc
        if not isinstance(manifest, dict):
            raise RestoreError(422, "BACKUP_CORRUPTED", "备份清单格式不正确。", "请更换其他备份。")

        format_version = manifest.get("format_version", 1)
        if not isinstance(format_version, int) or format_version not in SUPPORTED_FORMAT_VERSIONS:
            raise RestoreError(
                422,
                "BACKUP_VERSION_INCOMPATIBLE",
                f"备份格式版本 {format_version!r} 不受当前程序支持。",
                f"当前支持格式版本：{', '.join(str(v) for v in SUPPORTED_FORMAT_VERSIONS)}。",
                format_version=format_version,
            )
        schema_version = manifest.get("schema_version")
        if not isinstance(schema_version, int) or schema_version < 1:
            raise RestoreError(422, "BACKUP_CORRUPTED", "备份清单缺少有效的数据库版本。", "请更换其他备份。")
        latest = _latest_schema_version()
        if schema_version > latest:
            raise RestoreError(
                422,
                "BACKUP_VERSION_INCOMPATIBLE",
                f"备份数据库版本（v{schema_version}）高于当前程序支持的版本（v{latest}），已拒绝恢复。",
                "请升级程序到生成该备份的版本后再恢复，或选择兼容的旧备份；当前数据不会被修改。",
                schema_version=schema_version,
                current_schema_version=latest,
            )
        declared_id = manifest.get("backup_id")
        if not isinstance(declared_id, str) or declared_id != path.stem:
            raise RestoreError(422, "BACKUP_CORRUPTED", "备份清单的备份编号与文件名不一致。", "请更换其他备份。")

        includes = manifest.get("includes")
        if not isinstance(includes, list) or not all(isinstance(x, str) for x in includes):
            raise RestoreError(422, "BACKUP_CORRUPTED", "备份清单的包含内容字段无效。", "请更换其他备份。")
        if "db" not in includes or "config" not in includes:
            raise RestoreError(422, "BACKUP_CORRUPTED", "备份清单未包含数据库或配置。", "请更换其他备份。")
        sources_included = bool(manifest.get("sources_included", False))
        exports_included = bool(manifest.get("exports_included", False))
        if format_version == 1:
            if "sources" in includes or "exports" in includes or sources_included:
                raise RestoreError(422, "BACKUP_CORRUPTED", "备份格式版本与清单包含内容不一致。", "请更换其他备份。")
            targets = ["db"]
        else:
            if "sources" not in includes or not sources_included:
                raise RestoreError(422, "BACKUP_CORRUPTED", "完整备份清单缺少原件包含标识。", "请更换其他备份。")
            targets = ["db", "sources", "exports"]

        files_raw = manifest.get("files")
        if not isinstance(files_raw, list) or not files_raw:
            raise RestoreError(422, "BACKUP_CORRUPTED", "备份清单缺少文件摘要列表。", "请更换其他备份。")
        declared: Dict[str, Dict[str, Any]] = {}
        for entry in files_raw:
            if not isinstance(entry, dict):
                raise RestoreError(422, "BACKUP_CORRUPTED", "备份清单中的文件摘要格式无效。", "请更换其他备份。")
            name = entry.get("name")
            sha = entry.get("sha256")
            size = entry.get("size_bytes")
            if not isinstance(name, str) or not isinstance(sha, str) or not re.match(r"^[0-9a-f]{64}$", sha):
                raise RestoreError(422, "BACKUP_CORRUPTED", "备份清单中的文件摘要格式无效。", "请更换其他备份。")
            if not isinstance(size, int) or size < 0:
                raise RestoreError(422, "BACKUP_CORRUPTED", "备份清单中的文件大小无效。", "请更换其他备份。")
            if name in declared:
                raise RestoreError(422, "BACKUP_CORRUPTED", "备份清单中存在重复文件。", "请更换其他备份。")
            _safe_relative_member(name)
            declared[name] = entry
        if backup_mod.DB_MEMBER not in declared or backup_mod.CONFIG_MEMBER not in declared:
            raise RestoreError(422, "BACKUP_CORRUPTED", "备份清单缺少数据库或配置文件条目。", "请更换其他备份。")

        actual_members: Dict[str, str] = {}
        for name in names:
            if name == backup_mod.MANIFEST_MEMBER:
                continue
            kind, rel = _safe_relative_member(name)
            if kind in ("sources", "exports") and format_version < 2:
                raise RestoreError(422, "BACKUP_CORRUPTED", "最小备份中包含未预期的原件或导出文件。", "备份可能已被篡改。")
            if kind == "base" and rel == backup_mod.MANIFEST_MEMBER:
                continue
            actual_members[name] = kind
        if set(actual_members) != set(declared):
            missing = sorted(set(declared) - set(actual_members))
            unexpected = sorted(set(actual_members) - set(declared))
            raise RestoreError(
                422,
                "BACKUP_CORRUPTED",
                "备份文件内容与清单不一致（缺件或多余文件）。",
                "请更换其他备份；当前数据不会被修改。",
                missing=missing[:10],
                unexpected=unexpected[:10],
            )
        total_uncompressed = 0
        for name, entry in declared.items():
            try:
                digest, actual_size = _hash_member(zf, name)
            except (zipfile.BadZipFile, OSError, KeyError) as exc:
                raise RestoreError(422, "BACKUP_CORRUPTED", "备份成员读取失败或已损坏。", "请更换其他备份。") from exc
            total_uncompressed += actual_size
            if total_uncompressed > MAX_BACKUP_UNCOMPRESSED_BYTES:
                raise RestoreError(422, "BACKUP_CORRUPTED", "备份解压后体积超过允许上限。", "请确认备份来源。")
            if actual_size != entry["size_bytes"]:
                raise RestoreError(
                    422,
                    "BACKUP_CORRUPTED",
                    f"备份成员大小与清单不一致：{name}",
                    "备份可能已损坏或被替换，请更换其他备份；当前数据不会被修改。",
                    member=name,
                )
            if digest != entry["sha256"]:
                raise RestoreError(
                    422,
                    "BACKUP_CORRUPTED",
                    f"备份成员摘要校验失败：{name}",
                    "备份可能已损坏或被篡改，请更换其他备份；当前数据不会被修改。",
                    member=name,
                )

        try:
            config_raw = _read_member_limited(zf, backup_mod.CONFIG_MEMBER, MAX_MANIFEST_BYTES)
            config_payload = json.loads(config_raw.decode("utf-8"))
        except RestoreError:
            raise
        except (UnicodeDecodeError, ValueError) as exc:
            raise RestoreError(422, "BACKUP_CORRUPTED", "备份配置文件不是合法的 JSON。", "请更换其他备份。") from exc
        if not isinstance(config_payload, dict) or not isinstance(config_payload.get("settings"), dict):
            raise RestoreError(422, "BACKUP_CORRUPTED", "备份配置文件缺少设置内容。", "请更换其他备份。")
        if config_payload.get("schema_version") not in (None, schema_version):
            raise RestoreError(422, "BACKUP_CORRUPTED", "备份配置与数据库版本不一致。", "请更换其他备份。")

    inventory = manifest.get("sources_inventory")
    if not isinstance(inventory, list):
        inventory = []
    source_members = {n[len("sources/"):] for n in declared if n.startswith("sources/")}
    missing_originals: List[str] = []
    for item in inventory:
        if not isinstance(item, dict):
            continue
        blob_key = item.get("blob_key")
        present = bool(item.get("source_present"))
        if not present or not isinstance(blob_key, str) or not blob_key:
            continue
        rel = blob_key.replace("\\", "/")
        if rel.startswith("sources/"):
            rel = rel[len("sources/"):]
        if rel not in source_members:
            missing_originals.append(rel)

    warnings: List[str] = []
    if format_version == 1:
        warnings.append(
            "该备份为最小备份（仅数据库与设置），未包含 sources/ 原件与 exports/ 导出文件；"
            "恢复后现有原件与导出目录将保持不变，备份中不存在的批次可能缺少原件。"
        )
    else:
        if exports_included:
            warnings.append("恢复将同时替换受管原件（sources/）与导出文件（exports/）。")
        if missing_originals:
            warnings.append(f"备份清单中有 {len(missing_originals)} 个原件条目未在备份文件中找到（可能原件原本缺失）。")
    warnings.append("备份包含本地业务数据，请妥善保存，勿上传公开渠道或发送给不可信人员。")

    return {
        "manifest": manifest,
        "config": config_payload,
        "declared": declared,
        "digest": file_digest,
        "size_bytes": size_bytes,
        "format_version": format_version,
        "schema_version": schema_version,
        "app_version": manifest.get("app_version"),
        "created_at": manifest.get("created_at"),
        "includes": includes,
        "sources_included": sources_included,
        "exports_included": exports_included,
        "targets": targets,
        "source_members": sorted(source_members),
        "export_members": sorted(n[len("exports/"):] for n in declared if n.startswith("exports/")),
        "missing_originals": missing_originals,
        "sources_inventory": inventory,
        "warning": manifest.get("warning", ""),
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 试恢复与核对
# ---------------------------------------------------------------------------
def _required_tables_present(conn: sqlite3.Connection) -> List[str]:
    present = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    return [name for name in REQUIRED_TABLES if name not in present]


def _table_counts(conn: sqlite3.Connection) -> Dict[str, int]:
    present = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    counts: Dict[str, int] = {}
    for table in COUNT_TABLES:
        if table in present:
            counts[table] = int(conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"])
    return counts


def _settings_check(conn: sqlite3.Connection, config_settings: Dict[str, Any]) -> Tuple[bool, int, List[str]]:
    stored = stored_settings(conn)
    mismatched: List[str] = []
    for key, value in stored.items():
        if key not in config_settings or config_settings[key] != value:
            mismatched.append(key)
    for key in DEFAULT_SETTINGS:
        if key not in config_settings:
            mismatched.append(key)
    return (not mismatched), len(stored), sorted(set(mismatched))


def _extract_members(path: Path, descriptor: Dict[str, Any], stage_dir: Path) -> Dict[str, Any]:
    """把备份成员安全解包到临时新目录（不触碰当前数据目录）。"""
    stage_db = stage_dir / "db" / STORED_DB_NAME
    (stage_dir / "db").mkdir(parents=True, exist_ok=True)
    (stage_dir / "sources").mkdir(parents=True, exist_ok=True)
    (stage_dir / "exports").mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(path, "r") as zf:
            for name in descriptor["declared"]:
                if name == backup_mod.DB_MEMBER:
                    target = stage_db
                elif name == backup_mod.CONFIG_MEMBER:
                    target = stage_dir / "config.json"
                elif name.startswith("sources/"):
                    target = stage_dir / "sources" / name[len("sources/"):]
                elif name.startswith("exports/"):
                    target = stage_dir / "exports" / name[len("exports/"):]
                else:
                    continue
                try:
                    target.resolve().relative_to(stage_dir.resolve())
                except ValueError:
                    raise RestoreError(422, "BACKUP_CORRUPTED", "备份成员路径越界。", "备份可能已被篡改。")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(name, "r") as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, CHUNK_SIZE)
    except RestoreError:
        raise
    except (zipfile.BadZipFile, OSError, KeyError) as exc:
        raise RestoreError(422, "BACKUP_CORRUPTED", "解包备份到临时目录失败。", "备份可能已损坏，请更换其他备份。") from exc
    return {"stage_dir": stage_dir, "db_path": stage_db}


def _verify_staged_db(
    config: AppConfig,
    stage_dir: Path,
    descriptor: Dict[str, Any],
    stage_db: Path,
) -> Dict[str, Any]:
    """在临时目录内试恢复并执行完整性/外键/行数/设置核对；必要时升级低版本库。"""
    if not stage_db.is_file():
        raise RestoreError(422, "BACKUP_CORRUPTED", "备份中缺少数据库文件。", "请更换其他备份。")
    conn = connect(stage_db, read_only=False)
    try:
        check = integrity_check(conn)
        if check != "ok":
            raise RestoreError(
                422,
                "BACKUP_CORRUPTED",
                "备份数据库完整性检查未通过，已拒绝恢复。",
                "请选择其他正常备份；当前数据不会被修改。",
                integrity_check=check,
            )
        fk_issues = foreign_key_check(conn)
        if fk_issues:
            raise RestoreError(
                422,
                "BACKUP_CORRUPTED",
                f"备份数据库外键检查发现 {len(fk_issues)} 项异常，已拒绝恢复。",
                "请选择其他正常备份；当前数据不会被修改。",
                foreign_key_issues=len(fk_issues),
            )
        missing_tables = _required_tables_present(conn)
        if missing_tables:
            raise RestoreError(
                422,
                "BACKUP_CORRUPTED",
                "备份数据库缺少必需的数据表。",
                "备份不是由 AOAS Ads V4 生成的完整数据库。",
                missing_tables=missing_tables[:10],
            )
        db_version = current_version(conn)
        if db_version != descriptor["schema_version"]:
            raise RestoreError(
                422,
                "BACKUP_CORRUPTED",
                "备份清单版本与数据库实际版本不一致。",
                "备份可能已损坏或被替换，请更换其他备份。",
            )
        settings_ok, settings_count, mismatched = _settings_check(conn, descriptor["config"]["settings"])
        if not settings_ok:
            raise RestoreError(
                422,
                "BACKUP_CORRUPTED",
                "备份配置/设置与数据库内容不一致，已拒绝恢复。",
                "请更换其他备份；当前数据不会被修改。",
                settings_mismatch=mismatched[:10],
            )
        backup_counts = _table_counts(conn)
    finally:
        conn.close()

    upgrade_required = db_version < _latest_schema_version()
    migration_result: Optional[Dict[str, Any]] = None
    post_counts = backup_counts
    post_version = db_version
    if upgrade_required:
        staged_config = AppConfig(
            data_dir=stage_dir,
            app_version=config.app_version,
            mode=config.mode,
        )
        try:
            migration_result = initialize_database(staged_config, clock=now_iso)
        except Exception as exc:  # noqa: BLE001
            raise RestoreError(
                422,
                "BACKUP_UPGRADE_FAILED",
                f"备份数据库升级失败：{exc}",
                "请更换与当前程序版本匹配的备份；当前数据不会被修改。",
            ) from exc
        conn = connect(stage_db, read_only=False)
        try:
            check = integrity_check(conn)
            if check != "ok":
                raise RestoreError(422, "BACKUP_CORRUPTED", "试恢复升级后完整性检查未通过。", "当前数据不会被修改。")
            if foreign_key_check(conn):
                raise RestoreError(422, "BACKUP_CORRUPTED", "试恢复升级后外键检查未通过。", "当前数据不会被修改。")
            post_counts = _table_counts(conn)
            post_version = current_version(conn)
            # 清理临时升级产生的迁移前副本（原备份 zip 已保留）
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
        pre_migration_dir = stage_dir / "db" / "pre_migration"
        if pre_migration_dir.exists():
            shutil.rmtree(pre_migration_dir, ignore_errors=True)

    # 清理可能残留的 WAL/SHM 伴随文件（切换前必须干净）
    for suffix in ("-wal", "-shm"):
        leftover = Path(str(stage_db) + suffix)
        if leftover.exists():
            try:
                leftover.unlink()
            except OSError:
                pass

    # 源文件与导出文件核对（按清单计数）
    source_count = len(descriptor["source_members"])
    export_count = len(descriptor["export_members"])
    return {
        "integrity_ok": True,
        "foreign_keys_ok": True,
        "settings_ok": True,
        "settings_count": settings_count,
        "backup_schema_version": db_version,
        "schema_version": post_version,
        "upgrade_required": upgrade_required,
        "migrations": migration_result,
        "counts": backup_counts,
        "restored_counts": post_counts,
        "sources_restored": source_count,
        "exports_restored": export_count,
    }


def _run_trial_restore(
    config: AppConfig,
    path: Path,
    descriptor: Dict[str, Any],
    token: str,
) -> Dict[str, Any]:
    stage_dir = _stage_root(config, token)
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)
    try:
        extracted = _extract_members(path, descriptor, stage_dir)
        verified = _verify_staged_db(config, stage_dir, descriptor, extracted["db_path"])
        verified["stage_dir"] = stage_dir
        verified["stage_db"] = extracted["db_path"]
        return verified
    except RestoreError:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise RestoreError(
            422,
            "BACKUP_CORRUPTED",
            f"试恢复备份失败：{exc}",
            "请更换其他备份；当前数据不会被修改。",
        ) from exc


# ---------------------------------------------------------------------------
# 当前数据状态与恢复前保护
# ---------------------------------------------------------------------------
def _open_current_readonly(config: AppConfig) -> Optional[sqlite3.Connection]:
    if not config.db_path.is_file():
        return None
    try:
        return connect(config.db_path, read_only=True)
    except sqlite3.Error:
        return None


def _current_counts(config: AppConfig) -> Dict[str, Any]:
    conn = _open_current_readonly(config)
    out: Dict[str, Any] = {
        "db_present": config.db_path.is_file(),
        "schema_version": None,
        "counts": {},
        "has_data": False,
    }
    if conn is None:
        out["has_data"] = bool(_list_files(config.sources_dir)) or bool(_list_files(config.exports_dir))
        return out
    try:
        out["schema_version"] = current_version(conn)
        out["counts"] = _table_counts(conn)
    except sqlite3.Error:
        out["counts"] = {}
    finally:
        conn.close()
    counts = out["counts"]
    business_tables = [t for t in COUNT_TABLES if t not in ("settings", "job")]
    has_rows = any(counts.get(t, 0) > 0 for t in business_tables)
    out["has_data"] = bool(has_rows or _list_files(config.sources_dir) or _list_files(config.exports_dir))
    return out


def _list_files(root: Path) -> List[Path]:
    return [p for p in backup_mod._iter_managed_files(root)] if root.is_dir() else []


def _jobs_busy(config: AppConfig) -> bool:
    conn = _open_current_readonly(config)
    if conn is None:
        return False
    try:
        row = conn.execute("SELECT COUNT(*) AS c FROM job WHERE state IN ('queued', 'running')").fetchone()
        return bool(row and int(row["c"]) > 0)
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _write_restore_log(config: AppConfig, event: str, detail: Dict[str, Any]) -> None:
    try:
        directory = config.logs_dir
        directory.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"at": now_iso(), "event": event, "detail": detail}, ensure_ascii=False)
        with open(directory / "restore.log", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# 预览
# ---------------------------------------------------------------------------
def preview_restore(
    config: AppConfig,
    *,
    backup_id: Any,
    file_name: Any = None,
    clock: Optional[Callable[[], str]] = None,
) -> Dict[str, Any]:
    """校验备份并试恢复到临时目录，返回可确认的恢复预览（不修改当前数据）。"""
    now = clock or now_iso
    path = resolve_backup_path(config, backup_id, file_name)
    descriptor = load_backup_descriptor(config, path)
    preview_id = _new_preview_id()
    try:
        trial = _run_trial_restore(config, path, descriptor, preview_id)
    finally:
        stage_dir = _stage_root(config, preview_id)
        shutil.rmtree(stage_dir, ignore_errors=True)
    current = _current_counts(config)

    preview = {
        "preview_id": preview_id,
        "backup_id": descriptor["manifest"].get("backup_id", path.stem),
        "file_name": path.name,
        "backup_sha256": descriptor["digest"],
        "backup_size_bytes": descriptor["size_bytes"],
        "format_version": descriptor["format_version"],
        "created_at": descriptor["created_at"],
        "backup_app_version": descriptor["app_version"],
        "backup_schema_version": descriptor["schema_version"],
        "schema_version": trial["schema_version"],
        "upgrade_required": trial["upgrade_required"],
        "includes": descriptor["includes"],
        "sources_included": descriptor["sources_included"],
        "exports_included": descriptor["exports_included"],
        "sources_in_backup": len(descriptor["source_members"]),
        "exports_in_backup": len(descriptor["export_members"]),
        "sources_inventory_count": len(descriptor["sources_inventory"]),
        "missing_originals": descriptor["missing_originals"],
        "restore_targets": list(descriptor["targets"]),
        "checks": {
            "manifest_ok": True,
            "files_ok": True,
            "integrity_ok": trial["integrity_ok"],
            "foreign_keys_ok": trial["foreign_keys_ok"],
            "settings_ok": trial["settings_ok"],
            "settings_count": trial["settings_count"],
            "version_ok": True,
        },
        "current": current,
        "to_restore": {
            "schema_version": trial["schema_version"],
            "counts": trial["counts"],
            "restored_counts": trial["restored_counts"],
            "settings_count": trial["settings_count"],
            "sources_restored": trial["sources_restored"],
            "exports_restored": trial["exports_restored"],
        },
        "conflicts": _compare_current_and_backup(current, trial["counts"]),
        "current_protection": {
            "auto_backup": bool(current["has_data"]),
            "message": (
                "确认恢复前会自动完整备份当前数据到 backups/（含数据库、设置、原件与导出文件），"
                "若恢复失败将保留原数据目录。当前恢复操作不会自动删除现有 backups/。"
            ),
        },
        "warnings": list(descriptor["warnings"]),
        "can_confirm": True,
        "previewed_at": now(),
    }
    _save_preview_token(config, preview_id, preview)
    return preview


def _compare_current_and_backup(current: Dict[str, Any], backup_counts: Dict[str, int]) -> List[Dict[str, Any]]:
    conflicts: List[Dict[str, Any]] = []
    cur_counts = current.get("counts") or {}
    for table in ("scope", "batch", "snapshot", "ad_row", "rank_day", "tracked", "rule_set", "review", "export_run", "action"):
        before = int(cur_counts.get(table, 0) or 0)
        after = int(backup_counts.get(table, 0) or 0)
        if before or after:
            conflicts.append({"table": table, "current": before, "backup": after, "delta": after - before})
    return conflicts


def _save_preview_token(config: AppConfig, preview_id: str, preview: Dict[str, Any]) -> None:
    directory = _previews_dir(config)
    directory.mkdir(parents=True, exist_ok=True)
    token_payload = {
        "preview_id": preview_id,
        "backup_id": preview["backup_id"],
        "file_name": preview["file_name"],
        "backup_sha256": preview["backup_sha256"],
        "backup_size_bytes": preview["backup_size_bytes"],
        "previewed_at": preview["previewed_at"],
    }
    target = directory / f"{preview_id}.json"
    tmp = directory / f".{preview_id}.tmp"
    tmp.write_text(json.dumps(token_payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, target)


def _load_preview_token(config: AppConfig, preview_id: str) -> Dict[str, Any]:
    target = _previews_dir(config) / f"{preview_id}.json"
    if not target.is_file():
        raise RestoreError(
            409,
            "RESTORE_PREVIEW_STALE",
            "恢复预览已失效或不存在，请重新预览。",
            "请重新点击“预览恢复”并确认，当前数据未被修改。",
        )
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        raise RestoreError(409, "RESTORE_PREVIEW_STALE", "恢复预览记录损坏，请重新预览。", "当前数据未被修改。")
    if not isinstance(data, dict):
        raise RestoreError(409, "RESTORE_PREVIEW_STALE", "恢复预览记录无效，请重新预览。", "当前数据未被修改。")
    return data


# ---------------------------------------------------------------------------
# 目录切换与回退
# ---------------------------------------------------------------------------
def _move_dir(src: Path, dst: Path) -> None:
    """受管目录移动（同盘原子重命名优先）；测试可替换此函数模拟失败。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(str(src), str(dst))
    except OSError:
        shutil.move(str(src), str(dst))


def _swap_managed_dirs(config: AppConfig, stage_dir: Path, targets: List[str], token: str) -> Path:
    """逐个替换受管目录（db/sources/exports）；任一步失败则回退并保留旧目录。"""
    data_dir = config.data_dir
    old_root = data_dir / f".restore-old-{token}"
    old_root.mkdir(parents=True, exist_ok=True)
    records: List[Dict[str, Any]] = []
    try:
        for name in targets:
            target = data_dir / name
            staged = stage_dir / name
            old = old_root / name
            record: Dict[str, Any] = {"name": name, "old_moved": False, "old": old, "new_placed": False, "created_empty": False}
            records.append(record)
            if target.exists():
                _move_dir(target, old)
                record["old_moved"] = True
            if staged.exists():
                _move_dir(staged, target)
                record["new_placed"] = True
            else:
                target.mkdir(parents=True, exist_ok=True)
                record["created_empty"] = True
    except Exception:
        # 回退：移除新目录/空目录，把旧目录移回原位
        for record in reversed(records):
            target = data_dir / record["name"]
            if record["new_placed"] and target.exists():
                shutil.rmtree(target, ignore_errors=True)
            elif record["created_empty"] and target.exists():
                shutil.rmtree(target, ignore_errors=True)
            if record["old_moved"] and record["old"].exists():
                try:
                    _move_dir(record["old"], target)
                except Exception:  # noqa: BLE001
                    pass
        # 仅在旧目录已全部回迁、根目录为空时清理临时目录；残留数据绝不删除
        try:
            if old_root.exists() and not any(old_root.iterdir()):
                old_root.rmdir()
        except OSError:
            pass
        raise
    # 成功后清理旧目录
    shutil.rmtree(old_root, ignore_errors=True)
    return old_root


def _cleanup_preview_caches(config: AppConfig) -> None:
    """恢复后清理与旧库绑定的临时预览缓存/预览令牌（不影响 instance.json 与备份）。"""
    previews = config.tmp_dir / "previews"
    if previews.is_dir():
        for child in previews.iterdir():
            try:
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink()
            except OSError:
                pass
    restore_previews = _previews_dir(config)
    if restore_previews.is_dir():
        for child in restore_previews.glob("RT-*.json"):
            try:
                child.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# 确认恢复
# ---------------------------------------------------------------------------
def confirm_restore(
    config: AppConfig,
    *,
    preview_id: Any,
    backup_id: Any,
    confirm: Any = False,
    file_name: Any = None,
    clock: Optional[Callable[[], str]] = None,
    jobs: Any = None,
) -> Dict[str, Any]:
    """按预览结果执行完整恢复：重新校验 → 试恢复 → 备份当前库 → 切换目录（失败回退）。"""
    now = clock or now_iso
    if confirm is not True:
        raise RestoreError(
            400,
            "RESTORE_NEEDS_CONFIRM",
            "恢复操作需要显式确认。",
            "请先在预览中核对内容，再提交 confirm=true 进行确认。",
        )
    preview_id = _validate_preview_id(preview_id)
    if not _RESTORE_LOCK.acquire(blocking=False):
        raise RestoreError(409, "RESTORE_BUSY", "已有另一个恢复操作正在进行。", "请等待当前恢复结束后再试。")
    try:
        if jobs is not None:
            try:
                if getattr(jobs, "_queue", None) is not None and not jobs._queue.empty():
                    raise RestoreError(409, "RESTORE_BUSY", "存在正在运行的任务，暂时无法恢复。", "请等待导入/导出任务结束后再试。")
            except RestoreError:
                raise
            except Exception:  # noqa: BLE001
                pass
        if _jobs_busy(config):
            raise RestoreError(
                409,
                "RESTORE_BUSY",
                "存在排队或运行中的导入/导出任务，暂时无法恢复。",
                "请等待任务结束后重试；当前数据未被修改。",
            )
        token = _load_preview_token(config, preview_id)
        if token.get("backup_id") != backup_id:
            raise RestoreError(409, "RESTORE_PREVIEW_STALE", "备份编号与预览不一致，请重新预览。", "当前数据未被修改。")
        path = resolve_backup_path(config, backup_id, file_name or token.get("file_name"))
        try:
            current_digest = _sha256_file(path)
            current_size = path.stat().st_size
        except OSError:
            raise RestoreError(404, "BACKUP_NOT_FOUND", "备份文件已不存在，请重新预览。", "当前数据未被修改。")
        if current_digest != token.get("backup_sha256") or current_size != token.get("backup_size_bytes"):
            raise RestoreError(
                409,
                "RESTORE_PREVIEW_STALE",
                "备份文件在预览后发生变化，请重新预览后再确认。",
                "当前数据未被修改。",
            )
        descriptor = load_backup_descriptor(config, path)

        stage_token = f"confirm-{uuid.uuid4().hex[:12]}"
        stage_dir = _stage_root(config, stage_token)
        try:
            try:
                extracted = _extract_members(path, descriptor, stage_dir)
                verified = _verify_staged_db(config, stage_dir, descriptor, extracted["db_path"])
            except RestoreError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise RestoreError(422, "BACKUP_CORRUPTED", f"试恢复失败：{exc}", "当前数据不会被修改。") from exc

            current = _current_counts(config)
            pre_backup: Optional[Dict[str, Any]] = None
            if current["has_data"]:
                try:
                    pre_backup = backup_mod.create_backup(
                        config,
                        note=f"恢复前自动备份（恢复备份 {descriptor['manifest'].get('backup_id', path.stem)}）",
                        clock=clock,
                        full=True,
                    )
                except Exception as exc:  # noqa: BLE001
                    raise RestoreError(
                        500,
                        "RESTORE_BACKUP_FAILED",
                        f"恢复前自动备份当前数据失败：{exc}",
                        "已中止恢复，当前数据目录未改动。请检查磁盘空间与权限后重试。",
                    ) from exc

            try:
                _swap_managed_dirs(config, stage_dir, descriptor["targets"], stage_token)
            except Exception as exc:  # noqa: BLE001
                raise RestoreError(
                    500,
                    "RESTORE_FAILED",
                    f"恢复切换失败：{exc}",
                    "已回退并保留原数据目录；恢复前自动备份（如有）仍在 backups/ 中。",
                ) from exc
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)

        # 清理与旧库绑定的临时预览缓存与预览令牌
        _cleanup_preview_caches(config)
        for leftover in config.tmp_dir.glob("restore-stage-*"):
            shutil.rmtree(leftover, ignore_errors=True)

        # 恢复后复检（只读）
        conn = _open_current_readonly(config)
        post_checks: Dict[str, Any] = {"integrity_ok": False, "foreign_keys_ok": False, "settings_ok": False}
        post_counts: Dict[str, int] = {}
        post_version: Optional[int] = None
        if conn is not None:
            try:
                post_checks["integrity_ok"] = integrity_check(conn) == "ok"
                post_checks["foreign_keys_ok"] = not foreign_key_check(conn)
                post_version = current_version(conn)
                post_counts = _table_counts(conn)
                settings_ok, settings_count, _ = _settings_check(conn, descriptor["config"]["settings"])
                post_checks["settings_ok"] = settings_ok
                post_checks["settings_count"] = settings_count
            finally:
                conn.close()

        restored_at = now()
        result = {
            "status": "restored",
            "restored_at": restored_at,
            "backup_id": descriptor["manifest"].get("backup_id", path.stem),
            "preview_id": preview_id,
            "format_version": descriptor["format_version"],
            "schema_version": post_version,
            "includes": descriptor["includes"],
            "restore_targets": list(descriptor["targets"]),
            "sources_restored": len(descriptor["source_members"]) if "sources" in descriptor["targets"] else 0,
            "exports_restored": len(descriptor["export_members"]) if "sources" in descriptor["targets"] else 0,
            "sources_kept_current": "sources" not in descriptor["targets"],
            "counts": post_counts or verified["restored_counts"],
            "checks": post_checks,
            "warnings": list(descriptor["warnings"]),
            "current_before": current,
            "pre_restore_backup": pre_backup,
            "upgrade": verified.get("migrations") if verified.get("upgrade_required") else None,
            "message": "恢复完成。如恢复前自动备份存在，可在备份列表中再次恢复以回滚。",
        }
        _write_restore_log(
            config,
            "restore_confirm",
            {
                "backup_id": result["backup_id"],
                "preview_id": preview_id,
                "format_version": descriptor["format_version"],
                "pre_restore_backup_id": (pre_backup or {}).get("backup_id"),
                "counts": result["counts"],
            },
        )
        return result
    finally:
        _RESTORE_LOCK.release()


__all__ = [
    "RestoreError",
    "resolve_backup_path",
    "load_backup_descriptor",
    "preview_restore",
    "confirm_restore",
    "PREVIEW_PREFIX",
    "SUPPORTED_FORMAT_VERSIONS",
]
