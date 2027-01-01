# -*- coding: utf-8 -*-
"""确认导入与落库事务。

- 预览临时区只保存解析结果；确认时校验 revision / 文件哈希 / 映射版本 / 可确认状态。
- 重复处理：skip（默认，不写正式数据）、override（新 revision 生效，旧版保留）、
  save_inactive（写为 inactive 批次/快照，不改变当前生效版本）。
- 原件落盘到受管 ``sources/``，先写临时文件并校验哈希；业务行、索引、生效版本、事件
  在单个事务中提交，失败清理本次孤立原件并保留前一有效版本。
- 撤销、恢复旧版本、影响预览见 ``batches.py``。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import uuid
from typing import Any, Dict, List, Optional, Tuple

from ..api.errors import ApiError
from ..db.connection import transaction
from ..db.settings import all_settings
from . import common, preview as preview_mod

JOB_KIND_PREVIEW = "import_preview"
JOB_KIND_CONFIRM = "import_confirm"


# ---------------------------------------------------------------------------
# 确认接口入口
# ---------------------------------------------------------------------------
def confirm_preview(ctx, preview_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    config = ctx.config
    preview = preview_mod.load_preview(config, preview_id)
    if preview is None:
        raise ApiError(404, "PREVIEW_NOT_FOUND", "预览不存在或已取消。", "请重新上传文件进行预览。")
    revision = body.get("revision")
    if revision is None:
        raise ApiError(400, "BAD_REQUEST", "确认请求必须携带预览 revision。", "请在请求体中提供当前预览的 revision。", field="revision")
    try:
        revision_int = int(revision)
    except (TypeError, ValueError):
        raise ApiError(400, "BAD_REQUEST", "revision 必须是整数。", "请传入当前预览的 revision。", field="revision")
    current_revision = int(preview.get("revision", 0))
    if revision_int != current_revision:
        raise ApiError(
            409,
            "PREVIEW_REVISION_MISMATCH",
            f"预览摘要已变化（当前 revision={current_revision}，请求 {revision_int}），需重新确认。",
            "请刷新预览摘要，核对后重新确认。",
        )
    choice = body.get("conflict_choice")
    if choice is None or choice == "":
        # 未显式指定时跟随预览给出的默认动作（完全重复=skip；含新增/变化行=override）
        choice = (preview.get("duplicate") or {}).get("default_action") or "skip"
    if choice not in preview_mod.CONFLICT_CHOICES:
        raise ApiError(
            400,
            "BAD_REQUEST",
            "conflict_choice 只能是 skip / override / save_inactive。",
            "请选择跳过、覆盖为新版本或另存为非生效批次。",
            field="conflict_choice",
        )
    if not preview.get("can_confirm"):
        blocking = preview.get("blocking_reasons") or []
        raise ApiError(
            422,
            "PREVIEW_NOT_CONFIRMABLE",
            "预览存在未解决的错误或待确认项，暂不能确认导入。",
            "请先修正预览中的错误/待确认项（日期、缺失表头、冲突等）。",
            blocking_reasons=blocking,
            errors=preview.get("errors") or [],
        )
    idempotency_key = body.get("idempotency_key")
    if idempotency_key is not None:
        idempotency_key = str(idempotency_key).strip()
        if not idempotency_key:
            idempotency_key = None
        elif len(idempotency_key) > 200:
            raise ApiError(400, "BAD_REQUEST", "idempotency_key 过长。", "请使用不超过 200 字符的幂等键。", field="idempotency_key")

    state = preview_mod.load_state(config, preview_id)
    # 幂等：同一 key 已提交/完成 → 返回同一任务
    if idempotency_key:
        existing_job = _find_job_by_key(ctx, idempotency_key)
        if existing_job is not None:
            return {"job_id": existing_job}
        stored_job = state.get("confirm_jobs", {}).get(idempotency_key)
        if stored_job and ctx.jobs is not None:
            job = ctx.jobs.get(stored_job)
            if job is not None and job.get("state") in ("queued", "running", "ready"):
                return {"job_id": stored_job}

    payload = {
        "preview_id": preview_id,
        "revision": current_revision,
        "conflict_choice": choice,
        "idempotency_key": idempotency_key,
    }

    def _job_fn(jctx):
        return run_confirm_job(ctx, jctx, preview_id, payload)

    job_id = ctx.jobs.submit(
        JOB_KIND_CONFIRM,
        _job_fn,
        payload=payload,
        total=None,
        cancellable=True,
    )
    def _record_confirm_job(state: Dict[str, Any]) -> None:
        state.setdefault("confirm_jobs", {})[idempotency_key or f"job:{job_id}"] = job_id

    preview_mod.update_state(config, preview_id, _record_confirm_job)
    return {"job_id": job_id}


def _find_job_by_key(ctx, idempotency_key: str) -> Optional[str]:
    """按 idempotency_key 查找已有的确认任务（跨进程重启后仍可幂等）。"""
    try:
        conn = ctx.open_db()
    except Exception:  # noqa: BLE001
        return None
    try:
        rows = conn.execute(
            "SELECT id, payload_json, state FROM job WHERE kind = ? ORDER BY created_at DESC",
            (JOB_KIND_CONFIRM,),
        ).fetchall()
    finally:
        conn.close()
    for row in rows:
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (ValueError, TypeError):
            continue
        if payload.get("idempotency_key") == idempotency_key:
            return row["id"]
    return None


def cancel_confirm_job(ctx, job_id: str) -> Optional[Dict[str, Any]]:
    """取消确认任务（仅排队/可取消阶段有效；事务阶段不可取消）。"""
    if ctx.jobs is None:
        return None
    return ctx.jobs.cancel(job_id)


# ---------------------------------------------------------------------------
# 确认任务执行（job worker）
# ---------------------------------------------------------------------------
def run_confirm_job(ctx, jctx, preview_id: str, payload: Dict[str, Any]) -> Optional[str]:
    config = ctx.config
    clock = ctx.clock
    jctx.set_stage("reading")
    preview = preview_mod.load_preview(config, preview_id)
    if preview is None:
        raise ApiError(404, "PREVIEW_NOT_FOUND", "预览不存在或已取消。", "请重新上传文件进行预览。")
    if int(preview.get("revision", 0)) != int(payload.get("revision", -1)):
        raise ApiError(
            409,
            "PREVIEW_REVISION_MISMATCH",
            "预览摘要已变化，需重新确认。",
            "请刷新预览摘要，核对后重新确认。",
        )
    if not preview.get("can_confirm"):
        raise ApiError(
            422,
            "PREVIEW_NOT_CONFIRMABLE",
            "预览存在未解决的错误或待确认项，暂不能确认导入。",
            "请先修正预览中的错误/待确认项。",
        )
    jctx.check_cancelled()
    directory = preview_mod.preview_dir(config, preview_id)
    source_path = directory / "source.xlsx"
    if not source_path.is_file():
        raise ApiError(409, "PREVIEW_EXPIRED", "预览对应的源文件已丢失，请重新上传预览。", "请重新上传文件并预览确认。")
    source_bytes = source_path.read_bytes()
    actual_hash = common.sha256_bytes(source_bytes)
    expected_hash = (preview.get("file") or {}).get("hash")
    if expected_hash and actual_hash != expected_hash:
        raise ApiError(
            409,
            "PREVIEW_EXPIRED",
            "预览对应的源文件内容已变化，文件哈希不一致，请重新预览。",
            "请重新上传该文件并生成新的预览。",
        )
    if preview.get("mapping_version") not in (None, common.MAPPING_VERSION):
        raise ApiError(
            409,
            "MAPPING_VERSION_CHANGED",
            "表头映射版本已变化，请重新预览后确认。",
            "请重新上传文件并生成新的预览。",
        )
    jctx.set_stage("parsing")
    processed_rows = list(common.iter_jsonl(directory / "processed.jsonl"))

    conn = ctx.open_db()
    try:
        settings = all_settings(conn)
        choice = payload.get("conflict_choice") or "skip"
        idempotency_key = payload.get("idempotency_key")

        # 幂等：该 key 已生成批次 → 返回既有批次
        if idempotency_key:
            row = conn.execute("SELECT id FROM batch WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
            if row is not None:
                _mark_confirmed(config, preview_id, row["id"], idempotency_key, skipped=False)
                jctx.set_stage("done")
                return row["id"]

        dup, conflict, blocking = preview_mod._compute_duplicate_and_conflict(
            conn, preview, preview, processed_rows, settings
        )
        duplicate_present = bool(dup.get("is_duplicate_file") or dup.get("same_window_exists"))

        if duplicate_present and choice == "skip":
            existing_id = dup.get("same_file_batch_id") or _first_batch_from_versions(dup)
            with transaction(conn):
                _write_event(
                    conn,
                    scope_id=None,
                    at=clock(),
                    kind="import_skip",
                    detail={
                        "preview_id": preview_id,
                        "kind": preview.get("kind"),
                        "file_hash": preview.get("file", {}).get("hash"),
                        "file_name": preview.get("file", {}).get("name"),
                        "choice": "skip",
                        "same_file_batch_id": dup.get("same_file_batch_id"),
                        "same_window_snapshot_ids": [v.get("id") for v in (dup.get("same_window_versions") or [])],
                        "idempotency_key": idempotency_key,
                    },
                )
            _mark_confirmed(config, preview_id, existing_id, idempotency_key, skipped=True)
            jctx.set_stage("done")
            return existing_id

        # 写入阶段（事务提交阶段不可取消）
        jctx.set_stage("writing")
        jctx.check_cancelled()
        if ctx.jobs is not None:
            try:
                ctx.jobs.update(jctx.job_id, cancellable=False)
            except Exception:  # noqa: BLE001
                pass
        batch_state = "inactive" if choice == "save_inactive" else "active"
        blob_key, blob_created = _store_blob(config, source_bytes, expected_hash, preview.get("file", {}).get("name"))
        batch_id = None
        try:
            with transaction(conn):
                batch_id = _write_batch_transaction(
                    conn,
                    ctx,
                    preview,
                    processed_rows,
                    payload,
                    dup,
                    batch_state,
                    blob_key,
                    preview_id,
                )
            _mark_confirmed(config, preview_id, batch_id, idempotency_key, skipped=False)
        except BaseException:
            _cleanup_blob(config, blob_key, blob_created)
            raise
        jctx.set_stage("indexing")
        jctx.set_stage("done")
        return batch_id
    finally:
        conn.close()


def _mark_confirmed(config, preview_id: str, batch_id: Optional[str], idempotency_key: Optional[str], *, skipped: bool) -> None:
    def _apply(state: Dict[str, Any]) -> None:
        state["confirmed"] = {
            "batch_id": batch_id,
            "skipped": bool(skipped),
            "idempotency_key": idempotency_key,
        }

    preview_mod.update_state(config, preview_id, _apply)
    try:
        preview = preview_mod.load_preview(config, preview_id)
        if preview is not None:
            preview["confirmed_batch_id"] = batch_id
            preview["confirmed_skipped"] = bool(skipped)
            preview_mod.save_preview(config, preview_id, preview)
    except Exception:  # noqa: BLE001
        pass


def _first_batch_from_versions(dup: Dict[str, Any]) -> Optional[str]:
    active = [v for v in (dup.get("same_window_versions") or []) if v.get("active")]
    if active:
        return active[0].get("batch_id")
    versions = dup.get("same_window_versions") or []
    if versions:
        return versions[0].get("batch_id")
    return None


# ---------------------------------------------------------------------------
# 受管原件
# ---------------------------------------------------------------------------
def _store_blob(config, source_bytes: bytes, expected_hash: Optional[str], filename: str) -> Tuple[str, bool]:
    """把原件写入 sources/<blob_key>；返回 (blob_key, 是否本次新建)。"""
    file_hash = expected_hash or common.sha256_bytes(source_bytes)
    safe_name = common.sanitize_filename(filename or "upload.xlsx")
    blob_key = f"{file_hash[:16]}-{safe_name}"
    sources_dir = config.sources_dir
    sources_dir.mkdir(parents=True, exist_ok=True)
    target = (sources_dir / blob_key).resolve()
    try:
        target.relative_to(sources_dir.resolve())
    except ValueError:
        raise ApiError(400, "BAD_REQUEST", "文件名不合法，无法保存原件。", "请重新命名文件后上传。")
    if target.is_file():
        if common.sha256_bytes(target.read_bytes()) == file_hash:
            return blob_key, False
        # 极端情况：同名不同内容，追加随机后缀避免覆盖受管原件
        blob_key = f"{file_hash[:16]}-{uuid.uuid4().hex[:6]}-{safe_name}"
        target = sources_dir / blob_key
    part = config.tmp_dir / f"blob-{uuid.uuid4().hex}.part"
    part.parent.mkdir(parents=True, exist_ok=True)
    with open(part, "wb") as fh:
        fh.write(source_bytes)
    verify = common.sha256_bytes(part.read_bytes())
    if verify != file_hash:
        try:
            part.unlink()
        except OSError:
            pass
        raise ApiError(422, "FILE_HASH_MISMATCH", "原件写入后哈希校验失败，已放弃本次导入。", "请重试；如仍失败请检查磁盘状态。")
    os.replace(str(part), str(target))
    if common.sha256_bytes(target.read_bytes()) != file_hash:
        try:
            target.unlink()
        except OSError:
            pass
        raise ApiError(422, "FILE_HASH_MISMATCH", "原件落盘后哈希校验失败，已清理本次文件。", "请重试。")
    return blob_key, True


def _cleanup_blob(config, blob_key: Optional[str], created: bool) -> None:
    if not created or not blob_key:
        return
    try:
        path = config.sources_dir / blob_key
        if path.is_file():
            path.unlink()
    except OSError:
        pass


# ---------------------------------------------------------------------------
# 事务写入
# ---------------------------------------------------------------------------
def _upsert_scope(conn, store: str, market: str, product: str, currency: str, tz: str, now: str) -> str:
    row = conn.execute(
        "SELECT id, currency, tz FROM scope WHERE store = ? AND market = ? AND product = ?",
        (store, market, product),
    ).fetchone()
    if row is not None:
        new_currency = row["currency"] or ""
        new_tz = row["tz"] or ""
        if not new_currency and currency:
            new_currency = currency
        if not new_tz and tz:
            new_tz = tz
        if new_currency != (row["currency"] or "") or new_tz != (row["tz"] or ""):
            conn.execute("UPDATE scope SET currency = ?, tz = ? WHERE id = ?", (new_currency, new_tz, row["id"]))
        return row["id"]
    sid = common.scope_id_for(store, market, product)
    existing = conn.execute("SELECT id FROM scope WHERE id = ?", (sid,)).fetchone()
    if existing is not None:
        # 极端 hash 冲突：改用随机 id 但保持唯一
        sid = common.new_id("S")
    conn.execute(
        "INSERT INTO scope (id, store, market, product, currency, tz, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (sid, store, market, product, currency or "", tz or "", now),
    )
    return sid


def _write_event(conn, *, scope_id: Optional[str], at: str, kind: str, detail: Dict[str, Any], term: Optional[str] = None) -> str:
    event_id = common.new_id("E")
    conn.execute(
        "INSERT INTO event (id, scope_id, at, kind, term, action_id, evidence_snap, detail_json) "
        "VALUES (?, ?, ?, ?, ?, NULL, NULL, ?)",
        (event_id, scope_id, at, kind, term, json.dumps(detail, ensure_ascii=False)),
    )
    return event_id


def _build_mapping_json(
    preview: Dict[str, Any],
    payload: Dict[str, Any],
    batch_state: str,
    blob_key: str,
) -> Dict[str, Any]:
    options = preview.get("_options") or {}
    phase_a = preview.get("_phase_a") or {}
    mapping = preview.get("mapping") or {}
    products = preview.get("products") or []
    corrections = []
    for prod in products:
        for item in prod.get("corrections") or []:
            corrections.append({**item, "product": prod.get("product_code")})
    return {
        "mapping_version": preview.get("mapping_version") or common.MAPPING_VERSION,
        "parser_ver": preview.get("parser_ver"),
        "kind": preview.get("kind"),
        "sheet_name": (preview.get("file") or {}).get("sheet_name"),
        "header_fingerprint": phase_a.get("header_fingerprint"),
        "headers": mapping.get("mapped_fields") or mapping.get("field_map") or {},
        "columns": mapping.get("columns") or {},
        "column_checks": mapping.get("column_checks") or [],
        "unmapped_headers": mapping.get("unmapped_headers") or [],
        "mapping_source": mapping.get("source"),
        "profile_id": mapping.get("profile_id"),
        "date_source": (preview.get("day_range") or {}).get("date_source"),
        "date_confidence": (preview.get("day_range") or {}).get("confidence"),
        "day_range": preview.get("day_range"),
        "target": preview.get("target"),
        "coverage": preview.get("coverage"),
        "commit_choice": payload.get("conflict_choice"),
        "batch_state": batch_state,
        "product_mapping": options.get("product_mapping") or {},
        "product_code_settings": options.get("_product_code_settings") or {},
        "corrections": corrections,
        "product_conflicts": preview.get("product_conflicts") or [],
        "conflicts_resolved": [
            {"id": c.get("id"), "key": c.get("key"), "resolved_row": c.get("resolved_row")}
            for c in (preview.get("conflicts") or [])
            if c.get("resolved")
        ],
        "drop_rows": options.get("drop_rows") or [],
        "deduped_rows": (preview.get("sif_summary") or {}).get("deduped_rows", 0) if isinstance(preview.get("sif_summary"), dict) else 0,
        "blob_key": blob_key,
        "idempotency_key": payload.get("idempotency_key"),
        "preview_id": preview.get("preview_id"),
        "preview_revision": preview.get("revision"),
        "parse_signature": preview_mod.parse_signature(preview, options),
    }


def _save_mapping_profile(conn, kind: str, sheet_name: str, fingerprint: str, payload: Dict[str, Any], now: str) -> str:
    if not sheet_name or not fingerprint:
        return ""
    row = conn.execute(
        "SELECT id FROM mapping_profile WHERE kind = ? AND sheet_name = ? AND header_fingerprint = ?",
        (kind, sheet_name, fingerprint),
    ).fetchone()
    text = json.dumps(payload, ensure_ascii=False)
    if row is not None:
        conn.execute("UPDATE mapping_profile SET mapping_json = ?, updated_at = ? WHERE id = ?", (text, now, row["id"]))
        return row["id"]
    mid = common.new_id("M")
    conn.execute(
        "INSERT INTO mapping_profile (id, kind, sheet_name, header_fingerprint, mapping_json, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (mid, kind, sheet_name, fingerprint, text, now, now),
    )
    return mid


def _write_batch_transaction(
    conn,
    ctx,
    preview: Dict[str, Any],
    processed_rows: List[Dict[str, Any]],
    payload: Dict[str, Any],
    dup: Dict[str, Any],
    batch_state: str,
    blob_key: str,
    preview_id: str,
) -> str:
    now = ctx.clock()
    kind = preview["kind"]
    target = preview.get("target") or {}
    store = str(target.get("store") or "")
    market = str(target.get("market") or "")
    currency = str(target.get("currency") or "")
    tz = str(target.get("tz") or "")
    coverage = preview.get("coverage") or "full"
    file_info = preview.get("file") or {}
    file_hash = file_info.get("hash") or ""
    filename = file_info.get("name") or "upload.xlsx"
    parser_ver = preview.get("parser_ver") or (
        common.PARSER_VER_SIF if kind == "sif" else common.PARSER_VER_ADS
    )
    batch_id = common.new_id("B")
    mapping_json = _build_mapping_json(preview, payload, batch_state, blob_key)
    duplicate_of = None
    if payload.get("conflict_choice") != "skip" and dup.get("is_duplicate_file") and dup.get("same_file_batch_id"):
        duplicate_of = dup.get("same_file_batch_id")
    conn.execute(
        "INSERT INTO batch (id, kind, file_hash, logical_name, blob_key, imported_at, parser_ver, mapping_json, state, "
        "revoked_at, row_count, duplicate_of, idempotency_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)",
        (
            batch_id,
            kind,
            file_hash,
            filename,
            blob_key,
            now,
            parser_ver,
            json.dumps(mapping_json, ensure_ascii=False),
            batch_state,
            len(processed_rows),
            duplicate_of,
            payload.get("idempotency_key"),
        ),
    )

    active_snapshots: List[str] = []
    inactive_snapshots: List[str] = []
    deactivated_snapshots: List[str] = []
    scope_products: Dict[str, str] = {}
    snapshots_by_scope: Dict[str, List[str]] = {}
    scopes_for_rows: Dict[str, List[str]] = {}
    days_seen: Dict[str, List[str]] = {}

    if kind == "ads":
        day_range = preview.get("day_range") or {}
        start_day = day_range.get("start_day")
        end_day = day_range.get("end_day")
        if not start_day or not end_day or start_day > end_day:
            raise ApiError(422, "DATE_MISSING", "报告日期尚未确认，无法确认导入。", "请先在预览中确认起止日期。")
        days = common.days_inclusive(start_day, end_day)
        attribution = str(mapping_json.get("target", {}).get("attribution") or "")
        if not attribution or attribution == "unknown":
            attribution = "unknown"
        rows_by_product: Dict[str, List[Dict[str, Any]]] = {}
        for row in processed_rows:
            rows_by_product.setdefault(row.get("product_code") or common.UNKNOWN_PRODUCT, []).append(row)
        for product in sorted(rows_by_product):
            scope_id = _upsert_scope(conn, store, market, product, currency, tz, now)
            scope_products[scope_id] = product
            key_params = (scope_id, "ads", start_day, end_day, attribution, coverage)
            existing = conn.execute(
                "SELECT s.id, s.revision, s.active, s.batch_id FROM snapshot s JOIN batch b ON b.id = s.batch_id "
                "WHERE s.scope_id = ? AND s.series = ? AND s.start_day = ? AND s.end_day = ? AND s.attribution = ? "
                "AND s.coverage = ? AND b.state != 'revoked' ORDER BY s.revision DESC",
                key_params,
            ).fetchall()
            max_rev = max([int(r["revision"]) for r in existing], default=0)
            new_rev = max_rev + 1
            active_flag = 1 if batch_state == "active" else 0
            if active_flag:
                for r in existing:
                    if r["active"] == 1:
                        conn.execute("UPDATE snapshot SET active = 0 WHERE id = ?", (r["id"],))
                        deactivated_snapshots.append(r["id"])
            snap_id = common.new_id("P")
            conn.execute(
                "INSERT INTO snapshot (id, batch_id, scope_id, series, start_day, end_day, days, observed_at, attribution, "
                "coverage, revision, active, created_at) VALUES (?, ?, ?, 'ads', ?, ?, ?, NULL, ?, ?, ?, ?, ?)",
                (snap_id, batch_id, scope_id, start_day, end_day, days, attribution, coverage, new_rev, active_flag, now),
            )
            if active_flag:
                active_snapshots.append(snap_id)
            else:
                inactive_snapshots.append(snap_id)
            snapshots_by_scope.setdefault(scope_id, []).append(snap_id)
            scopes_for_rows.setdefault(scope_id, []).extend([start_day, end_day])
            days_seen.setdefault(scope_id, []).extend([start_day, end_day])
            ad_row_batch: List[Tuple[Any, ...]] = []
            ad_row_sql = (
                "INSERT INTO ad_row (id, snap, src_row, entity, campaign_id, campaign_name, group_id, group_name, "
                "target_id, target_name, sku, sku_list_json, asin, raw_term, term, match_type, target_kind, state, "
                "bid_u, impressions, clicks, spend_u, sales_u, orders, raw_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            )
            for row in rows_by_product[product]:
                ad_row_batch.append(
                    (
                        common.new_id("R"),
                        snap_id,
                        int(row.get("src_row")),
                        row.get("entity") or "",
                        row.get("campaign_id"),
                        row.get("campaign_name"),
                        row.get("group_id"),
                        row.get("group_name"),
                        row.get("target_id"),
                        row.get("target_name"),
                        row.get("sku"),
                        row.get("sku_list_json"),
                        row.get("asin"),
                        row.get("raw_term"),
                        row.get("term"),
                        row.get("match_type"),
                        row.get("target_kind"),
                        row.get("state"),
                        row.get("bid_u"),
                        row.get("impressions"),
                        row.get("clicks"),
                        row.get("spend_u"),
                        row.get("sales_u"),
                        row.get("orders"),
                        row.get("raw_json") or "{}",
                    )
                )
                if len(ad_row_batch) >= 2000:
                    conn.executemany(ad_row_sql, ad_row_batch)
                    ad_row_batch.clear()
            if ad_row_batch:
                conn.executemany(ad_row_sql, ad_row_batch)
                ad_row_batch.clear()
    else:
        rows_by_group: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        for row in processed_rows:
            day = row.get("day")
            if not day:
                raise ApiError(422, "DATE_MISSING", "SIF 数据缺少业务日，无法确认导入。", "请先在预览中指定或修正日期。")
            rows_by_group.setdefault((row.get("product_code") or common.UNKNOWN_PRODUCT, day), []).append(row)
        for (product, day) in sorted(rows_by_group):
            scope_id = _upsert_scope(conn, store, market, product, currency, tz, now)
            scope_products[scope_id] = product
            key_params = (scope_id, "sif", day, day, "", coverage)
            existing = conn.execute(
                "SELECT s.id, s.revision, s.active, s.batch_id FROM snapshot s JOIN batch b ON b.id = s.batch_id "
                "WHERE s.scope_id = ? AND s.series = ? AND s.start_day = ? AND s.end_day = ? AND s.attribution = ? "
                "AND s.coverage = ? AND b.state != 'revoked' ORDER BY s.revision DESC",
                key_params,
            ).fetchall()
            max_rev = max([int(r["revision"]) for r in existing], default=0)
            new_rev = max_rev + 1
            active_flag = 1 if batch_state == "active" else 0
            active_snap = next((r for r in existing if r["active"] == 1), None)
            if active_flag:
                for r in existing:
                    if r["active"] == 1:
                        conn.execute("UPDATE snapshot SET active = 0 WHERE id = ?", (r["id"],))
                        deactivated_snapshots.append(r["id"])
            merged: Dict[Tuple[str, str], Dict[str, Any]] = {}
            if active_snap is not None:
                for er in conn.execute("SELECT * FROM rank_day WHERE snap = ?", (active_snap["id"],)).fetchall():
                    merged[(er["term"], er["variant"])] = dict(er)
            for row in rows_by_group[(product, day)]:
                merged[(row["term"], row.get("variant") or "")] = row
            snap_id = common.new_id("P")
            conn.execute(
                "INSERT INTO snapshot (id, batch_id, scope_id, series, start_day, end_day, days, observed_at, attribution, "
                "coverage, revision, active, created_at) VALUES (?, ?, ?, 'sif', ?, ?, 1, NULL, '', ?, ?, ?, ?)",
                (snap_id, batch_id, scope_id, day, day, coverage, new_rev, active_flag, now),
            )
            if active_flag:
                active_snapshots.append(snap_id)
            else:
                inactive_snapshots.append(snap_id)
            snapshots_by_scope.setdefault(scope_id, []).append(snap_id)
            scopes_for_rows.setdefault(scope_id, []).append(day)
            days_seen.setdefault(scope_id, []).append(day)
            for key in sorted(merged):
                r = merged[key]
                conn.execute(
                    "INSERT INTO rank_day (snap, term, label, variant, position, status, detail, translation, "
                    "organic_share, total_share, weekly_volume, aba_rank, sp_rank, sp_campaign, suggested_bid_u, "
                    "click_cvr, competition, extra_json, src_row) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        snap_id,
                        r.get("term"),
                        r.get("label") if r.get("label") is not None else r.get("term"),
                        r.get("variant") or "",
                        r.get("position"),
                        r.get("status"),
                        r.get("detail"),
                        r.get("translation"),
                        r.get("organic_share"),
                        r.get("total_share"),
                        r.get("weekly_volume"),
                        r.get("aba_rank"),
                        r.get("sp_rank"),
                        r.get("sp_campaign"),
                        r.get("suggested_bid_u"),
                        r.get("click_cvr"),
                        r.get("competition"),
                        r.get("extra_json") if isinstance(r.get("extra_json"), str) else json.dumps(r.get("extra_json") or {}, ensure_ascii=False),
                        int(r.get("src_row") or 1),
                    ),
                )

    # 保存表头映射配置（首次确认后按表头指纹复用；模板变化重新确认）
    phase_a = preview.get("_phase_a") or {}
    sheet_name = (preview.get("file") or {}).get("sheet_name") or ""
    fingerprint = phase_a.get("header_fingerprint") or ""
    mapping = preview.get("mapping") or {}
    profile_payload = {
        "field_map": mapping.get("field_map") or mapping.get("mapped_fields") or {},
        "columns": mapping.get("columns") or {},
        "header_fingerprint": fingerprint,
        "sheet_name": sheet_name,
        "mapping_version": preview.get("mapping_version") or common.MAPPING_VERSION,
    }
    _save_mapping_profile(conn, kind, sheet_name, fingerprint, profile_payload, now)

    # 被替代的旧批次状态更新为 inactive（仍有生效快照则 active）
    for old_snap_id in set(deactivated_snapshots):
        old_row = conn.execute("SELECT batch_id FROM snapshot WHERE id = ?", (old_snap_id,)).fetchone()
        if old_row is None or old_row["batch_id"] == batch_id:
            continue
        old_batch_id = old_row["batch_id"]
        old_state_row = conn.execute("SELECT state FROM batch WHERE id = ?", (old_batch_id,)).fetchone()
        if old_state_row is None or old_state_row["state"] == "revoked":
            continue
        has_active = conn.execute(
            "SELECT 1 FROM snapshot WHERE batch_id = ? AND active = 1 LIMIT 1", (old_batch_id,)
        ).fetchone()
        new_state = "active" if has_active else "inactive"
        if new_state != old_state_row["state"]:
            conn.execute("UPDATE batch SET state = ? WHERE id = ?", (new_state, old_batch_id))

    # 事件记录（每个受影响范围一条）
    event_detail = {
        "batch_id": batch_id,
        "kind": kind,
        "choice": payload.get("conflict_choice"),
        "batch_state": batch_state,
        "file_hash": file_hash,
        "file_name": filename,
        "parser_ver": parser_ver,
        "mapping_version": preview.get("mapping_version") or common.MAPPING_VERSION,
        "row_count": len(processed_rows),
        "idempotency_key": payload.get("idempotency_key"),
        "preview_id": preview_id,
        "active_snapshots": active_snapshots,
        "inactive_snapshots": inactive_snapshots,
        "deactivated_snapshots": deactivated_snapshots,
        "duplicate_of": duplicate_of,
    }
    if scope_products:
        for scope_id, product in scope_products.items():
            detail = dict(event_detail)
            detail["product"] = product
            detail["days"] = sorted(set(days_seen.get(scope_id, [])))
            detail["snapshot_ids"] = snapshots_by_scope.get(scope_id, [])
            detail["active_snapshots"] = [s for s in active_snapshots if s in detail["snapshot_ids"]]
            detail["inactive_snapshots"] = [s for s in inactive_snapshots if s in detail["snapshot_ids"]]
            detail["deactivated_snapshots"] = [
                s
                for s in deactivated_snapshots
                if s in _snapshots_of_scope_any(conn, scope_id)
            ]
            _write_event(conn, scope_id=scope_id, at=now, kind="import_confirm", detail=detail)
    else:
        _write_event(conn, scope_id=None, at=now, kind="import_confirm", detail=event_detail)
    return batch_id


def _snapshots_of_scope_any(conn, scope_id: str) -> set:
    rows = conn.execute("SELECT id FROM snapshot WHERE scope_id = ?", (scope_id,)).fetchall()
    return {r["id"] for r in rows}


__all__ = [
    "JOB_KIND_PREVIEW",
    "JOB_KIND_CONFIRM",
    "confirm_preview",
    "cancel_confirm_job",
    "run_confirm_job",
    "_write_batch_transaction",
    "_store_blob",
]
