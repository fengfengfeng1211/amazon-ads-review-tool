# -*- coding: utf-8 -*-
"""导出、导出历史与执行回检（Zhichi / T6，M5）。

关键口径（需求说明 v1.0 §5.5/§7、执行书 §4.3/§4.4、契约 07）：
- 导出前重新计算清单并校验：快照有效、源文件摘要不变、草稿 revision/digest 一致、规则启用、
  选中且确有变化的行、异常 ID/动作冲突/方向错误阻止整次导出、0 行禁止导出。
- 标准上传表：主表 ``商品推广活动`` 59 列 A–BG + 隐藏 ``SP_COLUMN_IDS`` / ``Config`` / ``Sheet5``；
  只写确认修改的行、按源顺序；中文填写（C=更新、暂停 R=已暂停、调价 AB=最终竞价数值）；
  展示指标列 AW:BG 留空；隐藏表与列结构不变。
- 写受管临时文件后读回校验，原表哈希不变，原子落盘；失败不产生半成品或已执行记录。
- 幂等键重放返回同一任务/导出；重新下载不产生第二条动作；导出/提交/观察三个状态分立。
- 回检只接受采集时点晚于参考时点（提交时间优先，缺省导出时间）、同范围、唯一匹配的可靠证据；
  结果 已匹配 / 仍为原值 / 不一致 / 待核验；撤销证据即重算，低质量证据不覆盖最新可靠观察。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..api.errors import ApiError
from ..db.connection import transaction
from ..imports import common as import_common
from ..review import service as review_service
from ..rules import constants as RC
from ..rules import service as rules_service
from . import template as tpl

JOB_KIND_EXPORT = "export_create"
STATUS_LABELS = {
    "matched": "已匹配",
    "unchanged": "仍为原值",
    "inconsistent": "不一致",
    "unverified": "待核验",
}
TEMPLATE_REL_PATH = Path("templates") / "sp_upload_template.xlsx"


# ---------------------------------------------------------------------------
# 通用辅助
# ---------------------------------------------------------------------------
def _load_json(text: Any, default: Any = None) -> Any:
    if text is None or str(text).strip() == "":
        return default
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return default


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _template_path(config) -> Path:
    return Path(config.data_dir) / TEMPLATE_REL_PATH


def load_template_bytes(config) -> Optional[bytes]:
    path = _template_path(config)
    if path.is_file():
        return path.read_bytes()
    return None


def _export_row(conn: sqlite3.Connection, export_id: Any) -> sqlite3.Row:
    eid = str(export_id or "").strip()
    if not eid:
        raise ApiError(400, "EXPORT_ID_REQUIRED", "缺少导出编号。", "请选择导出记录。", field="id")
    row = conn.execute("SELECT * FROM export_run WHERE id = ?", (eid,)).fetchone()
    if row is None:
        raise ApiError(404, "EXPORT_NOT_FOUND", "导出记录不存在。", "请刷新导出历史后重试。", field="id", value=eid)
    return row


def _manifest(row: Any) -> Dict[str, Any]:
    return _load_json(row["manifest_json"], {}) or {}


def _write_event(conn: sqlite3.Connection, *, scope_id: Optional[str], at: str, kind: str, action_id: Optional[str], evidence_snap: Optional[str], detail: Dict[str, Any]) -> str:
    event_id = import_common.new_id("E")
    conn.execute(
        "INSERT INTO event (id, scope_id, at, kind, action_id, term, evidence_snap, detail_json) VALUES (?, ?, ?, ?, ?, NULL, ?, ?)",
        (event_id, scope_id, at, kind, action_id, evidence_snap, json.dumps(detail, ensure_ascii=False)),
    )
    return event_id


def _parse_iso_at(value: Any, field_name: str = "submitted_at") -> Optional[str]:
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ApiError(400, "INVALID_TIMESTAMP", f"{field_name} 不是有效的 ISO8601 时间。", "请使用如 2027-01-04T10:00:00+08:00。", field=field_name, value=text)
    if parsed.tzinfo is None:
        raise ApiError(400, "INVALID_TIMESTAMP", f"{field_name} 必须带时区。", "请使用带时区的 ISO8601 时间。", field=field_name, value=text)
    return text


def _source_info(conn: sqlite3.Connection, snapshot: sqlite3.Row) -> Dict[str, Any]:
    batch = conn.execute("SELECT * FROM batch WHERE id = ?", (snapshot["batch_id"],)).fetchone()
    if batch is None:
        return {"batch_id": snapshot["batch_id"], "state": "missing"}
    return {
        "batch_id": batch["id"],
        "file_name": batch["logical_name"],
        "file_hash": batch["file_hash"],
        "blob_key": batch["blob_key"],
        "state": batch["state"],
        "imported_at": batch["imported_at"],
    }


def verify_source_integrity(config, conn: sqlite3.Connection, snapshot: sqlite3.Row) -> Dict[str, Any]:
    """校验绑定快照的源文件存在且哈希未变（原表摘要校验）。"""
    info = _source_info(conn, snapshot)
    if info.get("state") == "missing":
        raise ApiError(409, "SOURCE_BATCH_MISSING", "复核绑定快照对应的导入批次不存在。", "请重新创建复核。")
    if info.get("state") == "revoked":
        raise ApiError(409, "SOURCE_BATCH_REVOKED", "复核绑定快照的导入批次已被撤销。", "请基于当前生效快照重新复核。")
    blob_key = info.get("blob_key")
    if not blob_key:
        raise ApiError(409, "SOURCE_FILE_MISSING", "找不到导入原件副本，无法校验源文件摘要。", "请重新导入该报表后再复核。")
    source_path = Path(config.sources_dir) / blob_key
    try:
        source_path.resolve().relative_to(Path(config.sources_dir).resolve())
    except ValueError:
        raise ApiError(409, "SOURCE_FILE_MISSING", "导入原件路径异常。", "请重新导入该报表后再复核。")
    if not source_path.is_file():
        raise ApiError(409, "SOURCE_FILE_MISSING", "导入原件副本已丢失，无法校验源文件摘要。", "请重新导入该报表后再复核。")
    actual = _sha256(source_path.read_bytes())
    if actual != info.get("file_hash"):
        raise ApiError(
            409,
            "SOURCE_HASH_MISMATCH",
            "源文件副本内容与导入时记录的哈希不一致，已阻止导出。",
            "请确认原件未被修改，必要时重新导入该报表。",
        )
    info["source_sha256"] = actual
    return info


def _change_brief(change: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "row_id": change.get("row_id"),
        "src_row": change.get("src_row"),
        "entity": change.get("entity"),
        "campaign_id": change.get("campaign_id"),
        "campaign_name": change.get("campaign_name"),
        "group_id": change.get("group_id"),
        "group_name": change.get("group_name"),
        "target_id": change.get("target_id"),
        "target_name": change.get("target_name"),
        "raw_term": change.get("raw_term"),
        "term": change.get("term"),
        "match_type": change.get("match_type"),
        "target_kind": change.get("target_kind"),
        "sku": change.get("sku"),
        "asin": change.get("asin"),
        "rule_id": change.get("rule_id"),
        "rule_name": change.get("rule_name"),
        "why": change.get("why"),
        "note": change.get("note"),
        "action": change.get("action"),
        "action_label": change.get("action_label"),
        "field": change.get("field"),
        "before": change.get("before"),
        "after": change.get("after"),
        "before_u": change.get("before_u"),
        "after_u": change.get("after_u"),
        "state_before": change.get("state_before"),
        "bid_before_u": change.get("bid_before_u"),
    }


def _entity_key(before_json: Dict[str, Any]) -> List[Any]:
    return [
        str(before_json.get("campaign_id") or ""),
        str(before_json.get("group_id") or ""),
        str(before_json.get("entity") or ""),
        str(before_json.get("target_id") or ""),
    ]


# ---------------------------------------------------------------------------
# 幂等任务查找
# ---------------------------------------------------------------------------
def _find_export_job_by_key(ctx, idempotency_key: str) -> Optional[str]:
    try:
        conn = ctx.open_db()
    except Exception:  # noqa: BLE001
        return None
    try:
        rows = conn.execute(
            "SELECT id, payload_json FROM job WHERE kind = ? ORDER BY created_at DESC",
            (JOB_KIND_EXPORT,),
        ).fetchall()
    finally:
        conn.close()
    for row in rows:
        payload = _load_json(row["payload_json"], {}) or {}
        if payload.get("idempotency_key") == idempotency_key:
            return row["id"]
    return None


def _find_existing_export_by_key(conn: sqlite3.Connection, idempotency_key: str) -> Optional[str]:
    rows = conn.execute("SELECT id, manifest_json FROM export_run ORDER BY created_at DESC").fetchall()
    for row in rows:
        manifest = _load_json(row["manifest_json"], {}) or {}
        if manifest.get("idempotency_key") == idempotency_key:
            return row["id"]
    return None


# ---------------------------------------------------------------------------
# 创建导出（返回任务）
# ---------------------------------------------------------------------------
def create_export(ctx, conn: sqlite3.Connection, body: Dict[str, Any]) -> Dict[str, Any]:
    review_id = str(body.get("review_id") or "").strip()
    if not review_id:
        raise ApiError(400, "REVIEW_ID_REQUIRED", "缺少 review_id。", "请先预览复核清单再导出。", field="review_id")
    digest = str(body.get("digest") or "").strip()
    if not digest:
        raise ApiError(400, "DIGEST_REQUIRED", "导出确认必须携带预览摘要 digest。", "请先调用预览接口获取 digest。", field="digest")
    idempotency_key = str(body.get("idempotency_key") or "").strip()
    if not idempotency_key:
        raise ApiError(400, "IDEMPOTENCY_KEY_REQUIRED", "导出确认必须携带幂等键 idempotency_key。", "请为本次导出生成一次性请求 ID。", field="idempotency_key")
    if len(idempotency_key) > 200:
        raise ApiError(400, "BAD_REQUEST", "idempotency_key 过长（上限 200 字符）。", "请使用不超过 200 字符的幂等键。", field="idempotency_key")

    # 幂等：同 key 已提交过任务 → 返回同一任务（不重复生成导出/动作）
    existing_job = _find_export_job_by_key(ctx, idempotency_key)
    if existing_job is not None:
        job = ctx.jobs.get(existing_job) if ctx.jobs is not None else None
        return {"job_id": existing_job, "idempotent": True, "export_id": (job or {}).get("result_id")}

    # 立即校验：预览当前状态、digest、源文件摘要；失败不应等到 job
    preview = review_service.build_preview(conn, review_id, require_exportable=True)
    if digest != preview["digest"]:
        raise ApiError(
            409,
            "PREVIEW_STALE",
            "预览摘要已过期（复核草稿或清单在预览后发生了变化），请重新预览后确认。",
            "请先重新调用 /reviews/{id}/preview 获取最新 digest，再提交导出。",
            digest=digest,
            current_digest=preview["digest"],
            revision=preview["revision"],
        )
    if preview.get("blocked"):
        raise ApiError(
            422,
            "EXPORT_BLOCKED",
            f"存在 {preview['blocked']} 条被阻止的行（异常 ID/动作冲突/方向错误），已禁止整次导出。",
            "请先在预览中修正或取消被阻止的行，重新预览后再导出。",
            blocked_rows=preview.get("blocked_rows") or [],
        )
    if not preview.get("rows"):
        raise ApiError(
            422,
            "EXPORT_NO_ROWS",
            "没有可导出的确认修改行（0 行），禁止导出。",
            "请至少勾选一条确有变化的行并重新预览。",
        )
    snapshot = conn.execute("SELECT * FROM snapshot WHERE id = ?", (preview["snapshot_id"],)).fetchone()
    if snapshot is None:
        raise ApiError(409, "SNAPSHOT_MISSING", "绑定快照不存在。", "请重新创建复核。")
    verify_source_integrity(ctx.config, conn, snapshot)

    payload = {"review_id": review_id, "digest": digest, "idempotency_key": idempotency_key, "note": str(body.get("note") or "")}

    def _job(jctx):
        return run_export_job(ctx, jctx, payload)

    job_id = ctx.jobs.submit(JOB_KIND_EXPORT, _job, payload=payload, total=None, cancellable=False)
    return {"job_id": job_id, "review_id": review_id, "digest": digest}


def run_export_job(ctx, jctx, payload: Dict[str, Any]) -> str:
    config = ctx.config
    clock = ctx.clock
    review_id = str(payload.get("review_id") or "")
    digest = str(payload.get("digest") or "")
    idempotency_key = str(payload.get("idempotency_key") or "")
    jctx.set_stage("validating")
    conn = ctx.open_db()
    tmp_part: Optional[Path] = None
    placed_path: Optional[Path] = None
    try:
        # 同幂等键可能已被并发任务完成 → 直接返回既有导出
        existing_id = _find_existing_export_by_key(conn, idempotency_key)
        if existing_id is not None:
            jctx.set_stage("done")
            return existing_id

        preview = review_service.build_preview(conn, review_id, require_exportable=True)
        if digest != preview["digest"]:
            raise ApiError(
                409,
                "PREVIEW_STALE",
                "预览摘要已过期（复核草稿或清单在提交后发生变化），已拒绝导出。",
                "请重新预览获取最新 digest 后再确认导出。",
            )
        if preview.get("blocked"):
            raise ApiError(422, "EXPORT_BLOCKED", f"存在 {preview['blocked']} 条被阻止的行，已禁止整次导出。", "请修正或取消被阻止的行。")
        changes = list(preview.get("_changes") or [])
        if not changes:
            raise ApiError(422, "EXPORT_NO_ROWS", "没有可导出的确认修改行（0 行），禁止导出。", "请至少勾选一条确有变化的行。")

        snapshot = conn.execute("SELECT * FROM snapshot WHERE id = ?", (preview["snapshot_id"],)).fetchone()
        if snapshot is None:
            raise ApiError(409, "SNAPSHOT_MISSING", "绑定快照不存在。", "请重新创建复核。")
        source_before = verify_source_integrity(config, conn, snapshot)

        jctx.set_stage("building")
        template_bytes = load_template_bytes(config)
        try:
            xlsx_bytes, render_meta = tpl.build_export_workbook(template_bytes, changes, product=(preview.get("scope") or {}).get("product"))
        except tpl.TemplateError as exc:
            raise ApiError(422, exc.code, exc.message, exc.hint, **exc.extra) from exc

        jctx.set_stage("readback")
        try:
            readback = tpl.verify_export_bytes(
                xlsx_bytes,
                changes,
                product=(preview.get("scope") or {}).get("product"),
                render_meta=render_meta,
            )
        except tpl.ReadbackError as exc:
            raise ApiError(422, exc.code, exc.message, exc.hint, **exc.extra) from exc

        # 原表哈希不变（模板/源文件都不应被修改）
        if template_bytes is not None:
            now_template = load_template_bytes(config)
            if now_template is None or _sha256(now_template) != _sha256(template_bytes):
                raise ApiError(422, "TEMPLATE_CHANGED", "导出过程中上传表模板被修改，已放弃本次导出。", "请确认模板未被占用后重试。")
        source_after = verify_source_integrity(config, conn, snapshot)
        if source_after.get("source_sha256") != source_before.get("source_sha256"):
            raise ApiError(409, "SOURCE_HASH_MISMATCH", "导出过程中源文件发生变化，已放弃本次导出。", "请确认原件未被修改后重试。")

        jctx.set_stage("writing")
        export_id = import_common.new_id("EX")
        export_token = uuid.uuid4().hex
        file_key = f"{export_id}.xlsx"
        now = clock()
        scope_row = conn.execute("SELECT * FROM scope WHERE id = ?", (preview.get("scope", {}).get("scope_id") or snapshot["scope_id"],)).fetchone()
        scope = dict(scope_row) if scope_row is not None else {}
        product = scope.get("product") or ""
        day = snapshot["end_day"]
        safe_name = import_common.sanitize_filename(f"SP上传表_{product}_{day}_{export_id[-6:]}.xlsx")
        manifest = {
            "export_id": export_id,
            "review_id": review_id,
            "review_revision": preview["revision"],
            "digest": digest,
            "idempotency_key": idempotency_key,
            "snapshot_id": snapshot["id"],
            "scope_id": snapshot["scope_id"],
            "product": product,
            "store": scope.get("store"),
            "market": scope.get("market"),
            "currency": scope.get("currency"),
            "start_day": snapshot["start_day"],
            "end_day": snapshot["end_day"],
            "days": int(snapshot["days"]),
            "rules": {
                "id": preview.get("rules_id"),
                "owner": preview.get("rules_owner"),
                "ver": preview.get("rules_ver"),
                "name": preview.get("rules_name"),
            },
            "source": source_after,
            "created_at": now,
            "state": "generated",
            "file_key": file_key,
            "file_name": safe_name,
            "file_sha256": _sha256(xlsx_bytes),
            "file_size": len(xlsx_bytes),
            "row_count": len(changes),
            "rows": [_change_brief(c) for c in changes],
            "excluded_summary": preview.get("excluded_summary") or {},
            "blocked": 0,
            "template": {
                "source": render_meta.get("template_source"),
                "template_sha256": render_meta.get("template_sha256"),
            },
            "readback": readback,
            "submitted_at": None,
            "submitted_note": None,
            "note": payload.get("note") or "",
        }

        # 写受管临时文件并读回校验磁盘字节一致
        exports_dir = Path(config.exports_dir)
        exports_dir.mkdir(parents=True, exist_ok=True)
        target_path = exports_dir / file_key
        tmp_part = Path(config.tmp_dir) / f"export-{uuid.uuid4().hex}.part"
        tmp_part.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp_part, "wb") as fh:
            fh.write(xlsx_bytes)
        if _sha256(tmp_part.read_bytes()) != manifest["file_sha256"]:
            raise ApiError(422, "EXPORT_TMP_HASH_MISMATCH", "导出临时文件写入后哈希校验失败。", "请重试导出。")

        # 原子落盘 + 单事务提交业务记录（失败清理半成品）
        os.replace(str(tmp_part), str(target_path))
        tmp_part = None
        placed_path = target_path
        try:
            with transaction(conn):
                # 事务内再次检查幂等（防止并发重复）
                conn.execute(
                    "INSERT INTO export_run (id, review_id, token, created_at, file_key, file_hash, state, manifest_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'generated', ?)",
                    (export_id, review_id, export_token, now, file_key, manifest["file_sha256"], json.dumps(manifest, ensure_ascii=False)),
                )
                for change in changes:
                    action_id = import_common.new_id("AC")
                    entity = str(change.get("entity") or "")
                    action = str(change.get("action") or "")
                    before_json = {
                        "entity": entity,
                        "campaign_id": change.get("campaign_id"),
                        "group_id": change.get("group_id"),
                        "target_id": change.get("target_id"),
                        "campaign_name": change.get("campaign_name"),
                        "group_name": change.get("group_name"),
                        "raw_term": change.get("raw_term"),
                        "term": change.get("term"),
                        "match_type": change.get("match_type"),
                        "state": change.get("state_before"),
                        "bid_u": change.get("bid_before_u"),
                        "entity_key": [
                            str(change.get("campaign_id") or ""),
                            str(change.get("group_id") or ""),
                            entity,
                            str(change.get("target_id") or ""),
                        ],
                    }
                    if change.get("field") == "state":
                        desired_json = {
                            "action": action,
                            "action_label": RC.ACTION_LABELS.get(action, action),
                            "field": "state",
                            "state": change.get("after"),
                            "bid_u": None,
                        }
                    else:
                        desired_json = {
                            "action": action,
                            "action_label": RC.ACTION_LABELS.get(action, action),
                            "field": "bid_u",
                            "state": None,
                            "bid_u": change.get("after_u"),
                        }
                    conn.execute(
                        "INSERT INTO action (id, export_id, row_id, before_json, desired_json) VALUES (?, ?, ?, ?, ?)",
                        (
                            action_id,
                            export_id,
                            change.get("row_id"),
                            json.dumps(before_json, ensure_ascii=False),
                            json.dumps(desired_json, ensure_ascii=False),
                        ),
                    )
                _write_event(
                    conn,
                    scope_id=snapshot["scope_id"],
                    at=now,
                    kind="export_created",
                    action_id=None,
                    evidence_snap=snapshot["id"] if snapshot is not None else None,
                    detail={
                        "export_id": export_id,
                        "review_id": review_id,
                        "snapshot_id": snapshot["id"],
                        "row_count": len(changes),
                        "file_sha256": manifest["file_sha256"],
                        "idempotency_key": idempotency_key,
                        "digest": digest,
                        "rules_id": preview.get("rules_id"),
                    },
                )
        except BaseException:
            if placed_path is not None:
                try:
                    placed_path.unlink()
                except OSError:
                    pass
            raise
        placed_path = None  # 已提交，保留
        jctx.set_stage("done")
        return export_id
    finally:
        if tmp_part is not None and tmp_part.exists():
            try:
                tmp_part.unlink()
            except OSError:
                pass
        if placed_path is not None and placed_path.exists():
            # 仅在未提交成功时清理（成功时已置 None）
            try:
                placed_path.unlink()
            except OSError:
                pass
        conn.close()


# ---------------------------------------------------------------------------
# 导出历史 / 详情 / 下载 / 标记已提交
# ---------------------------------------------------------------------------
def _export_public_summary(conn: sqlite3.Connection, row: sqlite3.Row) -> Dict[str, Any]:
    manifest = _manifest(row)
    return {
        "export_id": row["id"],
        "review_id": row["review_id"],
        "created_at": row["created_at"],
        "state": row["state"],
        "scope_id": manifest.get("scope_id"),
        "product": manifest.get("product"),
        "store": manifest.get("store"),
        "market": manifest.get("market"),
        "snapshot_id": manifest.get("snapshot_id"),
        "start_day": manifest.get("start_day"),
        "end_day": manifest.get("end_day"),
        "days": manifest.get("days"),
        "rules": manifest.get("rules"),
        "source": manifest.get("source"),
        "row_count": manifest.get("row_count", 0),
        "file_name": manifest.get("file_name"),
        "file_sha256": manifest.get("file_sha256"),
        "file_size": manifest.get("file_size"),
        "submitted": bool(manifest.get("submitted_at")),
        "submitted_at": manifest.get("submitted_at"),
        "submitted_note": manifest.get("submitted_note"),
        "readback_ok": bool((manifest.get("readback") or {}).get("ok")),
    }


def list_exports(conn: sqlite3.Connection, filters: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    filters = filters or {}
    sql = "SELECT e.*, r.snap AS review_snap, r.rules AS review_rules FROM export_run e JOIN review r ON r.id = e.review_id"
    params: List[Any] = []
    if filters.get("review_id"):
        sql += " AND e.review_id = ?"
        params.append(str(filters["review_id"]).strip())
    if filters.get("scope_id"):
        sql += " AND json_extract(e.manifest_json, '$.scope_id') = ?"
        params.append(str(filters["scope_id"]).strip())
    if filters.get("product"):
        sql += " AND json_extract(e.manifest_json, '$.product') = ?"
        params.append(str(filters["product"]).strip())
    sql += " ORDER BY e.created_at DESC, e.id DESC"
    rows = conn.execute(sql, params).fetchall()
    submitted_filter = filters.get("submitted")
    if submitted_filter is not None and str(submitted_filter).strip() != "":
        want = str(submitted_filter).strip().lower() in ("true", "1", "yes", "是")
        rows = [r for r in rows if bool(_manifest(r).get("submitted_at")) == want]
    items = [_export_public_summary(conn, r) for r in rows]
    page = filters.get("page")
    page_size = filters.get("page_size")
    if page is not None or page_size is not None:
        try:
            p = max(1, int(page or 1))
            ps = min(500, max(1, int(page_size or 50)))
        except (TypeError, ValueError):
            raise ApiError(400, "BAD_REQUEST", "page/page_size 必须是正整数。", "请检查分页参数。")
        total = len(items)
        items = items[(p - 1) * ps : p * ps]
        return {"items": items, "total": total, "page": p, "page_size": ps}
    return {"items": items, "total": len(items)}


def get_export(conn: sqlite3.Connection, export_id: Any, *, config: Any = None) -> Dict[str, Any]:
    row = _export_row(conn, export_id)
    manifest = _manifest(row)
    actions = []
    # O-03：按源行顺序（ad_row.src_row）排序，其次 row_id 稳定顺序；与上传表主表行顺序一致
    for a in conn.execute(
        "SELECT ac.*, r.src_row AS src_row FROM action ac JOIN ad_row r ON r.id = ac.row_id "
        "WHERE ac.export_id = ? ORDER BY r.src_row ASC, ac.row_id ASC",
        (row["id"],),
    ).fetchall():
        actions.append(
            {
                "action_id": a["id"],
                "export_id": a["export_id"],
                "row_id": a["row_id"],
                "src_row": a["src_row"],
                "before": _load_json(a["before_json"], {}),
                "desired": _load_json(a["desired_json"], {}),
            }
        )
    file_info = _file_status(config, row, manifest)
    review_meta = None
    review_row = conn.execute("SELECT * FROM review WHERE id = ?", (row["review_id"],)).fetchone()
    if review_row is not None:
        review_meta = {"review_id": review_row["id"], "snapshot_id": review_row["snap"], "rules_id": review_row["rules"], "revision": int(review_row["revision"])}
    result = _export_public_summary(conn, row)
    result.update(
        {
            "token": row["token"],
            "manifest": manifest,
            "actions": actions,
            "review": review_meta,
            "file": file_info,
            "export_status": row["state"],
            "submit": {"submitted": bool(manifest.get("submitted_at")), "submitted_at": manifest.get("submitted_at"), "note": manifest.get("submitted_note")},
        }
    )
    return result


def _file_status(config: Any, row: sqlite3.Row, manifest: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    manifest = manifest if manifest is not None else _manifest(row)
    file_key = str(manifest.get("file_key") or row["file_key"] or "")
    info: Dict[str, Any] = {
        "file_key": file_key,
        "file_name": manifest.get("file_name"),
        "exists": False,
        "sha256_match": None,
        "size_bytes": None,
    }
    if config is None:
        return info
    try:
        path = _resolve_export_file(config, row, manifest)
    except ApiError:
        return info
    if path.is_file():
        data = path.read_bytes()
        info["exists"] = True
        info["size_bytes"] = len(data)
        info["sha256_match"] = bool(not manifest.get("file_sha256") or _sha256(data) == manifest.get("file_sha256"))
    return info


def _resolve_export_file(config, row: sqlite3.Row, manifest: Dict[str, Any]) -> Path:
    key = str(manifest.get("file_key") or row["file_key"] or "").strip()
    if not key or key != Path(key).name or ".." in key:
        raise ApiError(409, "EXPORT_FILE_INVALID", "导出文件键不合法。", "请从固定清单重建导出文件。")
    exports_dir = Path(config.exports_dir).resolve()
    path = (exports_dir / key).resolve()
    try:
        path.relative_to(exports_dir)
    except ValueError:
        raise ApiError(409, "EXPORT_FILE_INVALID", "导出文件路径越界。", "请从固定清单重建导出文件。")
    return path


def download_export(ctx, conn: sqlite3.Connection, export_id: Any) -> Tuple[bytes, Dict[str, Any]]:
    row = _export_row(conn, export_id)
    manifest = _manifest(row)
    path = _resolve_export_file(ctx.config, row, manifest)
    if not path.is_file():
        raise ApiError(
            409,
            "EXPORT_FILE_MISSING",
            "导出文件不存在（可能已被移动或清理）。",
            "请尝试从固定清单重建导出（标为新版本），或检查备份。",
        )
    data = path.read_bytes()
    actual = _sha256(data)
    if manifest.get("file_sha256") and actual != manifest.get("file_sha256"):
        raise ApiError(
            409,
            "EXPORT_FILE_HASH_MISMATCH",
            "导出文件内容与导出时记录的摘要不一致，已拒绝下载。",
            "请从固定清单重建导出并标为新版本。",
        )
    return data, {
        "file_name": manifest.get("file_name") or path.name,
        "file_sha256": actual,
        "file_size": len(data),
        "export_id": row["id"],
    }


def mark_submitted(ctx, conn: sqlite3.Connection, export_id: Any, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    body = body or {}
    row = _export_row(conn, export_id)
    manifest = _manifest(row)
    existing_at = manifest.get("submitted_at")
    provided_at = _parse_iso_at(body.get("submitted_at"), "submitted_at") if body.get("submitted_at") else None
    note_value = body.get("note")
    if note_value is not None and len(str(note_value)) > 1000:
        raise ApiError(400, "BAD_REQUEST", "提交备注过长（上限 1000 字符）。", "请精简备注。")
    if existing_at and provided_at is None and note_value is None:
        # 幂等：已标记提交且无新信息
        return get_export(conn, row["id"], config=ctx.config)
    now = ctx.clock()
    submitted_at = provided_at or existing_at or now
    if note_value is not None:
        manifest["submitted_note"] = str(note_value)
    elif "submitted_note" not in manifest:
        manifest["submitted_note"] = None
    manifest["submitted_at"] = submitted_at
    manifest["submitted_marked_at"] = manifest.get("submitted_marked_at") or now
    scope_id = manifest.get("scope_id")
    with transaction(conn):
        conn.execute("UPDATE export_run SET manifest_json = ? WHERE id = ?", (json.dumps(manifest, ensure_ascii=False), row["id"]))
        _write_event(
            conn,
            scope_id=scope_id,
            at=now,
            kind="export_submitted",
            action_id=None,
            evidence_snap=None,
            detail={
                "export_id": row["id"],
                "submitted_at": submitted_at,
                "previous_submitted_at": existing_at,
                "note": manifest.get("submitted_note"),
                "reference_time_source": "submitted_at",
            },
        )
    return get_export(conn, row["id"], config=ctx.config)


# ---------------------------------------------------------------------------
# 执行回检
# ---------------------------------------------------------------------------
def _event_rows(conn: sqlite3.Connection, kinds: Sequence[str]) -> List[Dict[str, Any]]:
    placeholders = ",".join("?" for _ in kinds)
    rows = conn.execute(
        f"SELECT * FROM event WHERE kind IN ({placeholders}) ORDER BY at ASC, id ASC",
        list(kinds),
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["detail"] = _load_json(item.get("detail_json"), {}) or {}
        result.append(item)
    return result


def _snapshot_maps(conn: sqlite3.Connection, scope_id: str) -> Dict[str, Dict[str, Any]]:
    rows = conn.execute(
        "SELECT s.*, b.state AS batch_state FROM snapshot s JOIN batch b ON b.id = s.batch_id "
        "WHERE s.scope_id = ? AND s.series = 'ads' ORDER BY s.start_day ASC, s.revision ASC",
        (scope_id,),
    ).fetchall()
    return {r["id"]: dict(r) for r in rows}


def _matching_rows(conn: sqlite3.Connection, snapshot_id: str, before: Dict[str, Any]) -> List[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM ad_row WHERE snap = ? AND entity IS ? AND campaign_id IS ? AND group_id IS ? AND target_id IS ?",
        (
            snapshot_id,
            before.get("entity"),
            before.get("campaign_id"),
            before.get("group_id"),
            before.get("target_id"),
        ),
    ).fetchall()


def _evidence_value(row: sqlite3.Row, field: str) -> Any:
    if field == "state":
        return row["state"]
    if field == "bid_u":
        return row["bid_u"]
    return None


def _is_missing_value(value: Any, field: str) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    return False


def _compare_evidence(observed: Any, expected: Any, before: Any, field: str) -> str:
    if field == "state":
        return "matched" if str(observed) == str(expected) else ("unchanged" if str(observed) == str(before) else "inconsistent")
    # bid_u 微单位整数精确比较
    try:
        obs = int(observed)
    except (TypeError, ValueError):
        return "inconsistent"
    if obs == expected:
        return "matched"
    if before is not None and obs == before:
        return "unchanged"
    return "inconsistent"


def _parse_at_sort(value: Any) -> Tuple[int, str]:
    if not value:
        return (0, "")
    text = str(value)
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return (1, text)
        return (1, dt.astimezone().isoformat())
    except ValueError:
        return (1, text)


def compute_checks(conn: sqlite3.Connection, export_id: Any) -> Dict[str, Any]:
    row = _export_row(conn, export_id)
    manifest = _manifest(row)
    scope_id = manifest.get("scope_id")
    created_at = manifest.get("created_at") or row["created_at"]
    submitted_at = manifest.get("submitted_at")
    reference_time = submitted_at or created_at
    reference_source = "submitted_at" if submitted_at else "export_created_at"

    actions = conn.execute("SELECT * FROM action WHERE export_id = ? ORDER BY row_id", (row["id"],)).fetchall()
    revokes = [
        e
        for e in _event_rows(conn, ["evidence_revoked"])
        if (e.get("detail") or {}).get("export_id") == row["id"]
    ]
    revoked_event_ids = {str((e["detail"] or {}).get("revoked_event_id")) for e in revokes if (e["detail"] or {}).get("revoked_event_id")}
    revoked_snapshot_ids = {str((e["detail"] or {}).get("revoked_snapshot_id")) for e in revokes if (e["detail"] or {}).get("revoked_snapshot_id")}

    snapshots = _snapshot_maps(conn, scope_id) if scope_id else {}
    explicit_events = [
        e
        for e in _event_rows(conn, ["execution_evidence"])
        if (e.get("detail") or {}).get("export_id") in (None, row["id"])
    ]
    explicit_by_action: Dict[str, List[Dict[str, Any]]] = {}
    for event in explicit_events:
        if event.get("action_id"):
            explicit_by_action.setdefault(str(event["action_id"]), []).append(event)

    # 后续同对象同字段的其他导出（仅展示，不用一次当前值证明多次历史动作）
    others = _later_exports_for_actions(conn, row, manifest, actions)

    items: List[Dict[str, Any]] = []
    summary = {"total": 0, "matched": 0, "unchanged": 0, "inconsistent": 0, "unverified": 0}
    for action in actions:
        before = _load_json(action["before_json"], {}) or {}
        desired = _load_json(action["desired_json"], {}) or {}
        field = desired.get("field") or ("state" if desired.get("state") is not None else "bid_u")
        expected = desired.get("state") if field == "state" else desired.get("bid_u")
        before_value = before.get("state") if field == "state" else before.get("bid_u")
        evidence_items: List[Dict[str, Any]] = []
        seen_event_ids = set()
        seen_snapshot_ids = set()

        # 1) 显式证据事件
        for event in explicit_by_action.get(str(action["id"]), []):
            event_id = str(event["id"])
            seen_event_ids.add(event_id)
            detail = event.get("detail") or {}
            snap_id = event.get("evidence_snap")
            snap = snapshots.get(str(snap_id)) if snap_id else None
            observed_at = detail.get("observed_at") or (snap.get("observed_at") if snap else None)
            revoked = event_id in revoked_event_ids or (snap_id is not None and str(snap_id) in revoked_snapshot_ids)
            item: Dict[str, Any] = {
                "evidence_id": event_id,
                "kind": "explicit",
                "snapshot_id": snap_id,
                "observed_at": observed_at,
                "observed": None,
                "valid": False,
                "revoked": revoked,
                "reason": None,
                "note": detail.get("note") or "",
                "source_event_at": event.get("at"),
            }
            if revoked:
                item["reason"] = "evidence_revoked"
                evidence_items.append(item)
                continue
            if snap is None:
                item["reason"] = "snapshot_missing"
                evidence_items.append(item)
                continue
            if snap.get("batch_state") == "revoked":
                item["reason"] = "snapshot_batch_revoked"
                evidence_items.append(item)
                continue
            if not observed_at:
                item["reason"] = "missing_collection_time"
                evidence_items.append(item)
                continue
            if _parse_at_sort(observed_at) <= _parse_at_sort(reference_time):
                item["reason"] = "before_reference_time"
                evidence_items.append(item)
                continue
            matches = _matching_rows(conn, str(snap_id), before)
            if len(matches) == 0:
                item["reason"] = "missing_target"
                evidence_items.append(item)
                continue
            if len(matches) > 1:
                item["reason"] = "ambiguous_target"
                evidence_items.append(item)
                continue
            observed = _evidence_value(matches[0], field)
            item["observed"] = observed
            if _is_missing_value(observed, field):
                item["reason"] = "missing_field"
                evidence_items.append(item)
                continue
            item["valid"] = True
            evidence_items.append(item)
            if snap_id is not None:
                seen_snapshot_ids.add(str(snap_id))

        # 2) 自动扫描：采集时点晚于参考时点的同范围快照（非撤销批次）
        for snap_id, snap in snapshots.items():
            if str(snap_id) in seen_snapshot_ids:
                continue
            if snap.get("batch_state") == "revoked":
                continue
            observed_at = snap.get("observed_at")
            if not observed_at:
                continue
            revoked = str(snap_id) in revoked_snapshot_ids
            if _parse_at_sort(observed_at) <= _parse_at_sort(reference_time):
                # 早于/等于参考时点的快照不作为证据（记录 ignored 便于解释，标记无效）
                continue
            matches = _matching_rows(conn, snap_id, before)
            item = {
                "evidence_id": f"snap:{snap_id}",
                "kind": "snapshot",
                "snapshot_id": snap_id,
                "observed_at": observed_at,
                "observed": None,
                "valid": False,
                "revoked": revoked,
                "reason": None,
                "note": "",
                "source_event_at": snap.get("created_at"),
            }
            if revoked:
                item["reason"] = "evidence_revoked"
                evidence_items.append(item)
                continue
            if len(matches) == 0:
                item["reason"] = "missing_target"
                evidence_items.append(item)
                continue
            if len(matches) > 1:
                item["reason"] = "ambiguous_target"
                evidence_items.append(item)
                continue
            observed = _evidence_value(matches[0], field)
            item["observed"] = observed
            if _is_missing_value(observed, field):
                item["reason"] = "missing_field"
                evidence_items.append(item)
                continue
            item["valid"] = True
            evidence_items.append(item)

        valid = [e for e in evidence_items if e["valid"] and not e["revoked"]]
        status = "unverified"
        observed_latest = None
        observed_at_latest = None
        evidence_ids_latest: List[str] = []
        reasons: List[str] = []
        note = ""
        if valid:
            # 按采集时点取最新可靠观察；同一时点多个值冲突 → 不一致/待核验
            ordered = sorted(valid, key=lambda e: _parse_at_sort(e.get("observed_at")))
            latest_at = ordered[-1].get("observed_at")
            latest_group = [e for e in ordered if e.get("observed_at") == latest_at]
            values = []
            for e in latest_group:
                values.append(e.get("observed"))
            distinct = []
            for v in values:
                if v not in distinct:
                    distinct.append(v)
            observed_latest = distinct[0] if len(distinct) == 1 else None
            observed_at_latest = latest_at
            evidence_ids_latest = [e["evidence_id"] for e in latest_group]
            if len(distinct) > 1:
                status = "inconsistent"
                reasons.append("conflicting_latest_evidence")
                observed_latest = distinct[0]
                note = "同一采集时点存在多个不同观察值：" + "、".join(str(v) for v in distinct)
            else:
                status = _compare_evidence(observed_latest, expected, before_value, field)
                if status == "unchanged":
                    note = f"截至 {observed_at_latest} 的快照仍为原值，未观察到变化。"
                elif status == "matched":
                    note = "本次快照值与目标一致，未证明是哪次操作导致。"
                else:
                    note = f"观察值与期望不一致：原值 {before_value}，期望 {expected}，观察 {observed_latest}。"
        else:
            for e in evidence_items:
                if e.get("revoked"):
                    reasons.append("evidence_revoked")
                elif e.get("reason"):
                    reasons.append(e["reason"])
            reasons = list(dict.fromkeys(reasons))
            if not evidence_items:
                reasons = ["no_later_reliable_evidence"]
                note = "尚无晚于参考时点且同范围唯一匹配的可靠证据，不能判未执行。"
            else:
                note = "证据不足（" + "、".join(reasons) + "），待核验，不能判未执行。"
                if "evidence_revoked" in reasons and len(reasons) == 1:
                    note = "相关证据已撤销，待核验，不能判未执行。"

        summary["total"] += 1
        summary[status] += 1
        items.append(
            {
                "action_id": action["id"],
                "row_id": action["row_id"],
                "entity": before.get("entity"),
                "campaign_id": before.get("campaign_id"),
                "group_id": before.get("group_id"),
                "target_id": before.get("target_id"),
                "campaign_name": before.get("campaign_name"),
                "group_name": before.get("group_name"),
                "term": before.get("raw_term") or before.get("term"),
                "match_type": before.get("match_type"),
                "action": desired.get("action"),
                "action_label": desired.get("action_label") or RC.ACTION_LABELS.get(desired.get("action"), desired.get("action")),
                "field": field,
                "before": before_value,
                "expected": expected,
                "export_status": row["state"],
                "submit": {"submitted": bool(submitted_at), "submitted_at": submitted_at, "note": manifest.get("submitted_note")},
                "observation": {
                    "status": status,
                    "status_label": STATUS_LABELS[status],
                    "observed": observed_latest,
                    "observed_at": observed_at_latest,
                    "evidence_ids": evidence_ids_latest,
                    "reasons": reasons,
                    "note": note,
                },
                "evidence": evidence_items,
                "later_exports": others.get(str(action["id"]), []),
            }
        )

    return {
        "export_id": row["id"],
        "review_id": row["review_id"],
        "scope_id": scope_id,
        "product": manifest.get("product"),
        "created_at": created_at,
        "export_status": row["state"],
        "submit": {"submitted": bool(submitted_at), "submitted_at": submitted_at, "note": manifest.get("submitted_note")},
        "reference_time": reference_time,
        "reference_time_source": reference_source,
        "summary": summary,
        "status_labels": STATUS_LABELS,
        "items": items,
        "note": "导出状态、用户确认已提交与观察结果三者独立；低质量/已撤销证据不覆盖最新可靠观察；不能以当前值证明多次历史动作。",
    }


def _later_exports_for_actions(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    manifest: Dict[str, Any],
    actions: Sequence[sqlite3.Row],
) -> Dict[str, List[Dict[str, Any]]]:
    """查找同范围、同实体/字段、晚于本导出的其他导出（分开显示各次导出）。"""
    if not actions:
        return {}
    scope_id = manifest.get("scope_id")
    created_at = manifest.get("created_at") or row["created_at"]
    current_keys = {}
    for a in actions:
        before = _load_json(a["before_json"], {}) or {}
        desired = _load_json(a["desired_json"], {}) or {}
        field = desired.get("field") or ("state" if desired.get("state") is not None else "bid_u")
        current_keys[str(a["id"])] = (tuple((before.get("entity_key") or _entity_key(before))), field)
    result: Dict[str, List[Dict[str, Any]]] = {str(a["id"]): [] for a in actions}
    other_rows = conn.execute(
        "SELECT e.* FROM export_run e WHERE e.id != ? ORDER BY e.created_at ASC",
        (row["id"],),
    ).fetchall()
    for other in other_rows:
        other_manifest = _manifest(other)
        if other_manifest.get("scope_id") != scope_id:
            continue
        other_created = other_manifest.get("created_at") or other["created_at"]
        if _parse_at_sort(other_created) <= _parse_at_sort(created_at):
            continue
        other_actions = conn.execute("SELECT * FROM action WHERE export_id = ?", (other["id"],)).fetchall()
        for oa in other_actions:
            obefore = _load_json(oa["before_json"], {}) or {}
            odesired = _load_json(oa["desired_json"], {}) or {}
            ofield = odesired.get("field") or ("state" if odesired.get("state") is not None else "bid_u")
            okey = tuple(obefore.get("entity_key") or _entity_key(obefore))
            for aid, (key, field) in current_keys.items():
                if key == okey and field == ofield:
                    result[aid].append(
                        {
                            "export_id": other["id"],
                            "created_at": other_created,
                            "action_id": oa["id"],
                            "row_id": oa["row_id"],
                            "action": odesired.get("action"),
                            "expected": odesired.get("state") if ofield == "state" else odesired.get("bid_u"),
                            "submitted_at": other_manifest.get("submitted_at"),
                        }
                    )
    return result


def record_evidence(ctx, conn: sqlite3.Connection, export_id: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    body = body or {}
    row = _export_row(conn, export_id)
    manifest = _manifest(row)
    scope_id = manifest.get("scope_id")
    action_id = str(body.get("action_id") or "").strip()
    if not action_id:
        raise ApiError(400, "ACTION_ID_REQUIRED", "缺少 action_id。", "请指定需要记录证据的动作。", field="action_id")
    action = conn.execute("SELECT * FROM action WHERE id = ? AND export_id = ?", (action_id, row["id"])).fetchone()
    if action is None:
        raise ApiError(422, "ACTION_NOT_IN_EXPORT", "该动作不属于本次导出。", "请核对 action_id。", field="action_id", value=action_id)
    snapshot_id = str(body.get("snapshot_id") or "").strip()
    if not snapshot_id:
        raise ApiError(400, "SNAPSHOT_ID_REQUIRED", "缺少 snapshot_id。", "请指定用于回检的状态快照。", field="snapshot_id")
    snapshot = conn.execute("SELECT * FROM snapshot WHERE id = ?", (snapshot_id,)).fetchone()
    if snapshot is None:
        raise ApiError(404, "SNAPSHOT_NOT_FOUND", "证据快照不存在。", "请导入或选择有效快照。", field="snapshot_id")
    if snapshot["series"] != "ads":
        raise ApiError(422, "SNAPSHOT_NOT_ADS", "回检证据只能来自广告报表快照。", "请选择广告快照。", field="snapshot_id")
    if scope_id and snapshot["scope_id"] != scope_id:
        raise ApiError(422, "EVIDENCE_SCOPE_MISMATCH", "证据快照与导出不属于同一产品范围。", "请使用同范围的状态数据。", field="snapshot_id")
    observed_at = _parse_iso_at(body.get("observed_at"), "observed_at") if body.get("observed_at") else None
    note_value = body.get("note")
    if note_value is not None and len(str(note_value)) > 500:
        raise ApiError(400, "BAD_REQUEST", "证据备注过长（上限 500 字符）。", "请精简备注。")
    now = ctx.clock()
    with transaction(conn):
        event_id = _write_event(
            conn,
            scope_id=scope_id,
            at=now,
            kind="execution_evidence",
            action_id=action_id,
            evidence_snap=snapshot_id,
            detail={
                "export_id": row["id"],
                "action_id": action_id,
                "observed_at": observed_at,
                "note": "" if note_value is None else str(note_value),
                "collection_time_source": "explicit_event" if observed_at else "snapshot.observed_at",
            },
        )
    return {
        "export_id": row["id"],
        "event_id": event_id,
        "evidence_id": event_id,
        "action_id": action_id,
        "snapshot_id": snapshot_id,
        "observed_at": observed_at or snapshot["observed_at"],
        "note": "" if note_value is None else str(note_value),
    }


def revoke_evidence(ctx, conn: sqlite3.Connection, export_id: Any, evidence_ref: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    body = body or {}
    row = _export_row(conn, export_id)
    manifest = _manifest(row)
    scope_id = manifest.get("scope_id")
    ref = str(evidence_ref or "").strip()
    if not ref and body.get("evidence_id"):
        ref = str(body.get("evidence_id")).strip()
    if not ref:
        raise ApiError(400, "EVIDENCE_ID_REQUIRED", "缺少要撤销的证据标识。", "请传入 evidence_id 或 snap:<snapshot_id>。", field="evidence_id")

    revoked_event_id = None
    revoked_snapshot_id = None
    if ref.startswith("snap:"):
        revoked_snapshot_id = ref[len("snap:") :].strip()
        snapshot = conn.execute("SELECT * FROM snapshot WHERE id = ?", (revoked_snapshot_id,)).fetchone()
        if snapshot is None:
            raise ApiError(404, "SNAPSHOT_NOT_FOUND", "要撤销的证据快照不存在。", "请核对证据标识。", field="evidence_id")
        if scope_id and snapshot["scope_id"] != scope_id:
            raise ApiError(422, "EVIDENCE_SCOPE_MISMATCH", "证据快照与导出不属于同一范围。", "请核对证据标识。", field="evidence_id")
        action_id = str(body.get("action_id") or "").strip() or None
        if action_id:
            action = conn.execute("SELECT id FROM action WHERE id = ? AND export_id = ?", (action_id, row["id"])).fetchone()
            if action is None:
                raise ApiError(422, "ACTION_NOT_IN_EXPORT", "动作不属于本次导出。", "请核对 action_id。", field="action_id")
    else:
        event = conn.execute("SELECT * FROM event WHERE id = ?", (ref,)).fetchone()
        if event is None or event["kind"] != "execution_evidence":
            raise ApiError(404, "EVIDENCE_NOT_FOUND", "要撤销的证据事件不存在或不是证据事件。", "请核对 evidence_id。", field="evidence_id")
        detail = _load_json(event["detail_json"], {}) or {}
        if detail.get("export_id") not in (None, row["id"]):
            raise ApiError(422, "EVIDENCE_EXPORT_MISMATCH", "该证据不属于本次导出。", "请核对 evidence_id。", field="evidence_id")
        revoked_event_id = str(event["id"])
        revoked_snapshot_id = event["evidence_snap"]
        action_id = event["action_id"]

    existing = None
    for ev in _event_rows(conn, ["evidence_revoked"]):
        det = ev.get("detail") or {}
        if det.get("export_id") != row["id"]:
            continue
        if revoked_event_id and det.get("revoked_event_id") == revoked_event_id:
            existing = ev
            break
        if revoked_snapshot_id and det.get("revoked_snapshot_id") == revoked_snapshot_id:
            existing = ev
            break
    if existing is not None:
        return {"export_id": row["id"], "revoked": True, "already_revoked": True, "event_id": existing["id"], "revoked_event_id": revoked_event_id, "revoked_snapshot_id": revoked_snapshot_id, "export_checks": compute_checks(conn, row["id"])}
    now = ctx.clock()
    with transaction(conn):
        event_id = _write_event(
            conn,
            scope_id=scope_id,
            at=now,
            kind="evidence_revoked",
            action_id=None,
            evidence_snap=None,
            detail={
                "export_id": row["id"],
                "revoked_event_id": revoked_event_id,
                "revoked_snapshot_id": revoked_snapshot_id,
                "revoked_action_id": action_id,
                "note": body.get("note") or "",
            },
        )
    return {
        "export_id": row["id"],
        "revoked": True,
        "already_revoked": False,
        "event_id": event_id,
        "revoked_event_id": revoked_event_id,
        "revoked_snapshot_id": revoked_snapshot_id,
        "export_checks": compute_checks(conn, row["id"]),
    }


__all__ = [
    "JOB_KIND_EXPORT",
    "STATUS_LABELS",
    "TEMPLATE_REL_PATH",
    "load_template_bytes",
    "verify_source_integrity",
    "create_export",
    "run_export_job",
    "list_exports",
    "get_export",
    "download_export",
    "mark_submitted",
    "compute_checks",
    "record_evidence",
    "revoke_evidence",
]
