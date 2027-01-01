# -*- coding: utf-8 -*-
"""导入预览生命周期：上传暂存、后台解析任务、预览摘要、PATCH 修订、取消。

预览只写临时区（``<data_dir>/tmp/previews/<preview_id>/``）与任务元数据，不写正式业务表；
正式写入仅在确认（confirm）时由 ``commit.py`` 完成。
"""

from __future__ import annotations

import json
import re
import shutil
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..api.errors import ApiError
from ..config import AppConfig
from ..db.settings import all_settings
from ..db.connection import transaction
from ..jobs import JobCancelled
from . import ads, common, sif

PREVIEWS_SUBDIR = "previews"
CONFLICT_CHOICES = ("skip", "override", "save_inactive")
_STATE_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# 存储
# ---------------------------------------------------------------------------
def previews_root(config: AppConfig) -> Path:
    return config.tmp_dir / PREVIEWS_SUBDIR


def valid_preview_id(preview_id: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{4,64}", str(preview_id or "")))


def preview_dir(config: AppConfig, preview_id: str) -> Path:
    if not valid_preview_id(preview_id):
        raise ApiError(400, "BAD_REQUEST", "预览编号格式不正确。", "请从上传接口返回的预览编号中取值。", field="preview_id")
    return previews_root(config) / preview_id


def load_preview(config: AppConfig, preview_id: str) -> Optional[Dict[str, Any]]:
    directory = preview_dir(config, preview_id)
    data = common.read_json(directory / "preview.json", None)
    if not isinstance(data, dict):
        return None
    return data


def save_preview(config: AppConfig, preview_id: str, preview: Dict[str, Any]) -> None:
    common.write_json(preview_dir(config, preview_id) / "preview.json", preview)


def load_state(config: AppConfig, preview_id: str) -> Dict[str, Any]:
    with _STATE_LOCK:
        data = common.read_json(preview_dir(config, preview_id) / "state.json", None)
    if not isinstance(data, dict):
        data = {}
    data.setdefault("confirm_jobs", {})
    return data


def save_state(config: AppConfig, preview_id: str, state: Dict[str, Any]) -> None:
    with _STATE_LOCK:
        common.write_json(preview_dir(config, preview_id) / "state.json", state)


def update_state(config: AppConfig, preview_id: str, mutator) -> Dict[str, Any]:
    """线程安全地读-改-写 state.json（避免解析任务与确认任务互相覆盖状态字段）。"""
    with _STATE_LOCK:
        state = common.read_json(preview_dir(config, preview_id) / "state.json", None)
        if not isinstance(state, dict):
            state = {}
        state.setdefault("confirm_jobs", {})
        mutator(state)
        common.write_json(preview_dir(config, preview_id) / "state.json", state)
        return state


def public_view(preview: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in preview.items() if not str(k).startswith("_")}


# ---------------------------------------------------------------------------
# 创建预览与后台任务
# ---------------------------------------------------------------------------
def create_preview_storage(
    config: AppConfig,
    preview_id: str,
    filename: str,
    data: bytes,
) -> Dict[str, Any]:
    directory = preview_dir(config, preview_id)
    if directory.exists():
        raise ApiError(409, "PREVIEW_CONFLICT", "预览目录已存在，请重试。", "请重新上传文件。")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "source.xlsx").write_bytes(data)
    state = {"job_id": None, "confirm_jobs": {}, "confirmed": None}
    save_state(config, preview_id, state)
    return {
        "preview_id": preview_id,
        "filename": filename,
        "size": len(data),
        "hash": common.sha256_bytes(data),
    }


def _default_target(fields: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
    def pick(name: str, setting_key: str, default: str = "") -> str:
        value = fields.get(name)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
        stored = settings.get(setting_key)
        if stored is not None and str(stored).strip() != "":
            return str(stored).strip()
        return default

    attribution = fields.get("attribution")
    if attribution is None or str(attribution).strip() == "":
        attribution = settings.get("general.attribution") or ""
    return {
        "store": pick("store", "general.store"),
        "market": pick("market", "general.market"),
        "product": str(fields.get("product") or "").strip(),
        "currency": pick("currency", "general.currency"),
        "tz": pick("tz", "general.timezone"),
        "attribution": str(attribution or "").strip(),
    }


def _coerce_list_field(value: Any) -> List[int]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ApiError(400, "BAD_REQUEST", "drop_rows 必须是行号数组。", "请传入形如 [3, 5] 的整数数组。", field="drop_rows")
    out: List[int] = []
    for item in value:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            raise ApiError(400, "BAD_REQUEST", "drop_rows 中存在非整数行号。", "请传入整数行号。", field="drop_rows")
    return sorted(set(out))


def _effective_kind(data: bytes, requested_kind: str, requested_sheet: Optional[str]) -> str:
    if requested_kind in ("ads", "sif"):
        return requested_kind
    try:
        wb = common.open_workbook(data)
    except common.FileValidationError:
        return "ads"
    try:
        sheet_names = wb.sheetnames
        headers_by_sheet: Dict[str, List[Any]] = {}
        for ws in wb.worksheets:
            headers_by_sheet[ws.title] = common.sheet_row1(ws)
        detected = sif.detect_kind_from_headers(sheet_names, headers_by_sheet)
        return detected or "ads"
    finally:
        try:
            wb.close()
        except Exception:  # noqa: BLE001
            pass


def _extract(
    kind: str,
    data: bytes,
    filename: str,
    sheet: Optional[str],
    cancel_check=None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    if kind == "sif":
        return sif.extract_sif(data, filename, sheet=sheet, cancel_check=cancel_check)
    return ads.extract_ads(data, filename, sheet=sheet, cancel_check=cancel_check)


def parse_preview_job(
    config: AppConfig,
    clock,
    preview_id: str,
    requested_kind: str,
    form_fields: Dict[str, Any],
    *,
    cancel_check=None,
) -> Dict[str, Any]:
    """执行预览解析（同步函数；由 job worker 调用）。返回预览字典并落盘。"""
    directory = preview_dir(config, preview_id)
    source_path = directory / "source.xlsx"
    if not source_path.is_file():
        raise ApiError(404, "PREVIEW_NOT_FOUND", "预览临时文件不存在。", "请重新上传文件进行预览。")
    data = source_path.read_bytes()
    filename = str(form_fields.get("filename") or "upload.xlsx")
    file_hash = common.sha256_bytes(data)
    conn = None
    try:
        conn = _connect(config)
        settings = all_settings(conn)
        requested_sheet = (form_fields.get("sheet") or "").strip() or None
        effective_kind = _effective_kind(data, requested_kind, requested_sheet)
        if cancel_check is not None:
            cancel_check()
        phase_a, raw_rows = _extract(effective_kind, data, filename, requested_sheet, cancel_check=cancel_check)
        options: Dict[str, Any] = {
            "target": _default_target(form_fields, settings),
            "day_range": None,
            "confirm_year": None,
            "default_day": None,
            "sheet": requested_sheet,
            "coverage": str(form_fields.get("coverage") or "full").strip() or "full",
            "product_mapping": {},
            "field_map": {},
            "conflict_resolutions": {},
            "drop_rows": [],
            "_product_code_settings": {
                "separator": settings.get("product_code.separator"),
                "segment_index": settings.get("product_code.segment_index"),
                "legacy_mapping_enabled": settings.get("product_code.legacy_mapping_enabled"),
            },
        }
        # 表单可直接给出日期（可选）
        start_field = form_fields.get("start_day") or form_fields.get("day")
        end_field = form_fields.get("end_day")
        if start_field:
            if effective_kind == "sif" and not end_field:
                default_day = common.validate_iso_day(start_field)
                if default_day is None:
                    raise ApiError(400, "INVALID_DAY_RANGE", "填写的日期格式不正确。", "请使用 YYYY-MM-DD 格式。", field="day")
                options["default_day"] = default_day
            else:
                options["day_range"] = {"start_day": start_field, "end_day": end_field or start_field}
        # 将 raw_rows 写入 staging 文件
        common.write_jsonl(directory / "raw.jsonl", raw_rows)
        preview = {
            "preview_id": preview_id,
            "revision": 1,
            "kind": effective_kind,
            "requested_kind": requested_kind,
            "file": {
                "name": filename,
                "size": len(data),
                "hash": file_hash,
                "sheet_name": phase_a.get("sheet_name"),
                "detected_template": phase_a.get("detected_template"),
            },
            "target": {},
            "day_range": {},
            "products": [],
            "data_rows": 0,
            "entity_counts": None,
            "unknown_product_rows": 0,
            "sif_summary": None,
            "mapping": {},
            "warnings": [],
            "errors": [],
            "blocking_reasons": [],
            "duplicate": {
                "is_duplicate_file": False,
                "same_window_exists": False,
                "default_action": "skip",
                "options": list(CONFLICT_CHOICES),
                "same_file_batch_id": None,
                "same_window_versions": [],
            },
            "conflict": {"exists": False, "delta": {"added": 0, "changed": 0, "removed": 0, "unchanged": 0}},
            "conflicts": [],
            "coverage": options["coverage"],
            "can_confirm": False,
            "mapping_version": common.MAPPING_VERSION,
            "parser_ver": common.PARSER_VER_SIF if effective_kind == "sif" else common.PARSER_VER_ADS,
            "sheet_options": phase_a.get("sheet_names") or [],
            "_options": options,
            "_phase_a": phase_a,
        }
        return finalize_preview(config, conn, preview, settings, clock)
    finally:
        if conn is not None:
            conn.close()


def _connect(config: AppConfig):
    from ..db.connection import connect

    return connect(config.db_path)


def finalize_preview(
    config: AppConfig,
    conn,
    preview: Dict[str, Any],
    settings: Dict[str, Any],
    clock,
) -> Dict[str, Any]:
    """按当前选项重新执行阶段 B、重复/冲突计算并落盘 preview.json。"""
    preview_id = preview["preview_id"]
    directory = preview_dir(config, preview_id)
    raw_rows = list(common.iter_jsonl(directory / "raw.jsonl"))
    phase_a = preview.get("_phase_a") or {}
    options = preview.get("_options") or {}
    kind = preview["kind"]
    filename = preview["file"]["name"]
    now_iso = clock() if callable(clock) else str(clock)
    ref_day = _reference_day(settings, now_iso)
    passed_conn = conn is not None
    if conn is None:
        conn = _connect(config)
    try:
        target = options.get("target") or {}
        existing_currency = _collect_existing_currency(conn, target.get("store", ""), target.get("market", ""))
        opts = dict(options)
        opts["filename"] = filename
        if kind == "sif":
            profile, profile_changed = _lookup_mapping_profile(
                conn, "sif", phase_a.get("sheet_name") or "", phase_a.get("header_fingerprint") or ""
            )
            result = sif.process_sif(
                phase_a,
                raw_rows,
                opts,
                settings,
                profile=profile,
                profile_changed=profile_changed,
                existing_scope_currency=existing_currency,
            )
        else:
            result = ads.process_ads(
                phase_a,
                raw_rows,
                opts,
                settings,
                ref_day=ref_day,
                existing_scope_currency=existing_currency,
            )
        processed_rows = result.get("rows") or []
        common.write_jsonl(directory / "processed.jsonl", processed_rows)
        summary = _build_summary_dict(preview, phase_a, result, target, options)
        dup_meta = {**preview, **summary, "_phase_a": phase_a}
        dup, conflict, blocking = _compute_duplicate_and_conflict(conn, dup_meta, summary, processed_rows, settings)
        summary["duplicate"] = dup
        summary["conflict"] = conflict
        summary["blocking_reasons"] = blocking
        errors = summary.get("errors") or []
        day_range = summary.get("day_range") or {}
        unresolved_conflicts = [
            c for c in (summary.get("conflicts") or []) if not c.get("resolved")
        ] if kind == "sif" else []
        can_confirm = (
            not errors
            and not bool(day_range.get("needs_confirm"))
            and not unresolved_conflicts
        )
        summary["can_confirm"] = bool(can_confirm)
        summary["saved_at"] = now_iso
        # 保存 mapping profile 的预览展示 id（若有）
        new_preview = {
            **summary,
            "_options": options,
            "_phase_a": phase_a,
        }
        # 保留已有确认状态字段（若存在）
        if "_history" in preview:
            new_preview["_history"] = preview["_history"]
        save_preview(config, preview_id, new_preview)
        return new_preview
    finally:
        if not passed_conn and conn is not None:
            conn.close()


def _reference_day(settings: Dict[str, Any], now_iso: str) -> date:
    ref = common.validate_iso_day(settings.get("general.reference_day"))
    if ref:
        return date.fromisoformat(ref)
    try:
        return datetime.fromisoformat(str(now_iso).replace("Z", "+00:00")).date()
    except ValueError:
        return date.today()


def _collect_existing_currency(conn, store: str, market: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not store or not market or conn is None:
        return out
    try:
        rows = conn.execute(
            "SELECT store, market, product, currency FROM scope WHERE store = ? AND market = ?", (store, market)
        ).fetchall()
    except Exception:  # noqa: BLE001
        return out
    for row in rows:
        out[f"{row['store']}\x1f{row['market']}\x1f{row['product']}"] = row["currency"] or ""
    return out


def _lookup_mapping_profile(conn, kind: str, sheet_name: str, fingerprint: str):
    """返回 (profile_dict or None, profile_changed bool)。"""
    if conn is None or not sheet_name or not fingerprint:
        return None, False
    try:
        rows = conn.execute(
            "SELECT id, kind, sheet_name, header_fingerprint, mapping_json FROM mapping_profile "
            "WHERE kind = ? AND sheet_name = ?",
            (kind, sheet_name),
        ).fetchall()
    except Exception:  # noqa: BLE001
        return None, False
    matched = None
    changed = False
    for row in rows:
        if row["header_fingerprint"] == fingerprint:
            try:
                mapping = json.loads(row["mapping_json"])
            except (ValueError, TypeError):
                mapping = {}
            matched = {"id": row["id"], "mapping_json": mapping}
        else:
            changed = True
    if matched is not None:
        return matched, False
    return None, changed


def _build_summary_dict(
    preview: Dict[str, Any],
    phase_a: Dict[str, Any],
    result: Dict[str, Any],
    target: Dict[str, Any],
    options: Dict[str, Any],
) -> Dict[str, Any]:
    kind = preview["kind"]
    summary_base = result.get("summary") or {}
    mapping_out = result.get("mapping")
    if mapping_out is None and kind == "ads":
        mapping_out = {
            "profile_id": None,
            "source": "headers",
            "mapped_fields": (phase_a.get("mapping") or {}).get("headers", {}),
            "columns": (phase_a.get("mapping") or {}).get("columns", {}),
            "column_checks": (phase_a.get("mapping") or {}).get("column_checks", []),
            "unmapped_headers": (phase_a.get("mapping") or {}).get("unmapped_headers", []),
            "sheet": phase_a.get("sheet_name"),
            "header_fingerprint": phase_a.get("header_fingerprint"),
        }
    elif mapping_out is None:
        mapping_out = {}
    target_out = {
        "store": target.get("store", ""),
        "market": target.get("market", ""),
        "currency": target.get("currency", ""),
        "tz": target.get("tz", ""),
        "attribution": summary_base.get("attribution", target.get("attribution", "")) or target.get("attribution", ""),
    }
    if kind == "sif" or target.get("product"):
        target_out["product"] = target.get("product", "")
    data_rows = summary_base.get("data_rows", result.get("processed", 0))
    day_range = result.get("day_range") or summary_base.get("day_range") or {}
    # 契约 02 §3 样例：candidates 为 "start~end" 文本数组（内部解析仍保留结构化候选）
    day_range_out = dict(day_range)
    cands = day_range_out.get("candidates") or []
    if cands and isinstance(cands[0], dict):
        day_range_out["candidates"] = [f"{c.get('start_day')}~{c.get('end_day')}" for c in cands]
    base = {
        "preview_id": preview["preview_id"],
        "revision": preview.get("revision", 1),
        "kind": kind,
        "file": dict(preview.get("file") or {}),
        "target": target_out,
        "day_range": day_range_out,
        "products": result.get("products") or summary_base.get("products") or [],
        "data_rows": data_rows,
        "entity_counts": summary_base.get("entity_counts"),
        "unknown_product_rows": int(summary_base.get("unknown_product_rows", 0)),
        "sif_summary": summary_base.get("sif_summary"),
        "mapping": mapping_out,
        "warnings": result.get("warnings") or summary_base.get("warnings") or [],
        "errors": result.get("errors") or summary_base.get("errors") or [],
        "conflicts": result.get("conflicts") or summary_base.get("conflicts") or [],
        "product_conflicts": result.get("product_conflicts") or summary_base.get("product_conflicts") or [],
        "coverage": summary_base.get("coverage") or options.get("coverage") or "full",
        "mapping_version": preview.get("mapping_version") or common.MAPPING_VERSION,
        "parser_ver": preview.get("parser_ver") or (
            common.PARSER_VER_SIF if kind == "sif" else common.PARSER_VER_ADS
        ),
        "sheet_options": phase_a.get("sheet_names") or [],
    }
    if "source_row_count" in summary_base:
        base["source_row_count"] = summary_base["source_row_count"]
    return base


def _snapshot_keys_from_preview(
    preview: Dict[str, Any], processed_rows: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """按当前预览生成快照键（ads 按产品；sif 按产品+日期）。"""
    kind = preview["kind"]
    target = (preview.get("target") or {})
    store = target.get("store") or ""
    market = target.get("market") or ""
    coverage = preview.get("coverage") or "full"
    day_range = preview.get("day_range") or {}
    keys: List[Dict[str, Any]] = []
    if kind == "sif":
        days = sorted({r["day"] for r in processed_rows if r.get("day") and r.get("product_code")})
        pairs = sorted({(r["product_code"], r["day"]) for r in processed_rows if r.get("day") and r.get("product_code")})
        for product, day in pairs:
            keys.append(
                {
                    "scope_id": common.scope_id_for(store, market, product),
                    "product": product,
                    "series": "sif",
                    "start_day": day,
                    "end_day": day,
                    "days": 1,
                    "attribution": "",
                    "coverage": coverage,
                }
            )
        return keys
    start_day = day_range.get("start_day")
    end_day = day_range.get("end_day")
    if not start_day or not end_day or start_day > end_day:
        return []
    products: List[str] = []
    for row in processed_rows:
        code = row.get("product_code")
        if code and code not in products:
            products.append(code)
    attribution = target.get("attribution") or ""
    if not attribution or attribution == "unknown":
        attribution = "unknown"
    # ATTRIBUTION_UNKNOWN 时 process_ads 将 attribution 记为 unknown，与 summary attribution 对齐
    resolved_attribution = (preview.get("target") or {}).get("attribution") or ""
    if not resolved_attribution or resolved_attribution == "unknown":
        resolved_attribution = "unknown"
    for product in sorted(products):
        keys.append(
            {
                "scope_id": common.scope_id_for(store, market, product),
                "product": product,
                "series": "ads",
                "start_day": start_day,
                "end_day": end_day,
                "days": common.days_inclusive(start_day, end_day),
                "attribution": resolved_attribution,
                "coverage": coverage,
            }
        )
    return keys


def _ads_row_signature_from_db(row) -> str:
    return json.dumps(
        {
            "entity": row["entity"],
            "campaign_id": row["campaign_id"],
            "campaign_name": row["campaign_name"],
            "group_id": row["group_id"],
            "group_name": row["group_name"],
            "target_id": row["target_id"],
            "target_name": row["target_name"],
            "sku": row["sku"],
            "sku_list_json": row["sku_list_json"],
            "asin": row["asin"],
            "raw_term": row["raw_term"],
            "term": row["term"],
            "match_type": row["match_type"],
            "target_kind": row["target_kind"],
            "state": row["state"],
            "bid_u": row["bid_u"],
            "impressions": row["impressions"],
            "clicks": row["clicks"],
            "spend_u": row["spend_u"],
            "sales_u": row["sales_u"],
            "orders": row["orders"],
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def _ads_row_signature_from_processed(row: Dict[str, Any]) -> str:
    return json.dumps(
        {
            "entity": row.get("entity"),
            "campaign_id": row.get("campaign_id"),
            "campaign_name": row.get("campaign_name"),
            "group_id": row.get("group_id"),
            "group_name": row.get("group_name"),
            "target_id": row.get("target_id"),
            "target_name": row.get("target_name"),
            "sku": row.get("sku"),
            "sku_list_json": row.get("sku_list_json"),
            "asin": row.get("asin"),
            "raw_term": row.get("raw_term"),
            "term": row.get("term"),
            "match_type": row.get("match_type"),
            "target_kind": row.get("target_kind"),
            "state": row.get("state"),
            "bid_u": row.get("bid_u"),
            "impressions": row.get("impressions"),
            "clicks": row.get("clicks"),
            "spend_u": row.get("spend_u"),
            "sales_u": row.get("sales_u"),
            "orders": row.get("orders"),
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def _sif_row_signature(row: Dict[str, Any]) -> str:
    return json.dumps(
        {
            "label": row.get("label"),
            "position": row.get("position"),
            "status": row.get("status"),
            "detail": row.get("detail"),
            "translation": row.get("translation"),
            "organic_share": row.get("organic_share"),
            "total_share": row.get("total_share"),
            "weekly_volume": row.get("weekly_volume"),
            "aba_rank": row.get("aba_rank"),
            "sp_rank": row.get("sp_rank"),
            "sp_campaign": row.get("sp_campaign"),
            "suggested_bid_u": row.get("suggested_bid_u"),
            "click_cvr": row.get("click_cvr"),
            "competition": row.get("competition"),
            "extra_json": row.get("extra_json"),
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def parse_signature(preview: Dict[str, Any], options: Dict[str, Any]) -> str:
    """同文件“同解析口径”签名：目标范围、日期窗口、映射、覆盖范围、修正/丢弃选择一致才算重复文件。"""
    mapping = preview.get("mapping") or {}
    phase_a = preview.get("_phase_a") or {}
    day_range = preview.get("day_range") or {}
    payload = {
        "header_fingerprint": phase_a.get("header_fingerprint") or mapping.get("header_fingerprint"),
        "kind": preview.get("kind"),
        "sheet_name": phase_a.get("sheet_name") or (preview.get("file") or {}).get("sheet_name"),
        "coverage": preview.get("coverage") or options.get("coverage") or "full",
        "target": {
            key: (preview.get("target") or {}).get(key, "")
            for key in ("store", "market", "product", "currency", "tz", "attribution")
        },
        "product_mapping": options.get("product_mapping") or {},
        "product_code_settings": options.get("_product_code_settings") or {},
        "field_map": mapping.get("field_map") if isinstance(mapping.get("field_map"), dict) else (mapping.get("mapped_fields") or {}),
        "day_range": {
            "start_day": day_range.get("start_day"),
            "end_day": day_range.get("end_day"),
            "date_source": day_range.get("date_source"),
        },
        "drop_rows": options.get("drop_rows") or [],
        "conflict_resolutions": {str(k): str(v) for k, v in (options.get("conflict_resolutions") or {}).items()},
    }
    return common.sha256_text(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _compute_duplicate_and_conflict(
    conn,
    preview: Dict[str, Any],
    summary: Dict[str, Any],
    processed_rows: List[Dict[str, Any]],
    settings: Dict[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
    kind = preview["kind"]
    file_hash = preview["file"].get("hash") or ""
    parser_ver = preview.get("parser_ver") or (
        common.PARSER_VER_SIF if kind == "sif" else common.PARSER_VER_ADS
    )
    mapping_fp = (summary.get("mapping") or {}).get("header_fingerprint") or (
        (preview.get("_phase_a") or {}).get("header_fingerprint")
    ) or ""
    blocking: List[Dict[str, Any]] = []
    day_range = summary.get("day_range") or {}
    if day_range.get("needs_confirm"):
        blocking.append(
            {
                "code": "DATE_NEEDS_CONFIRM",
                "message": "日期/窗口尚未确认，确认前需先确认起止日期或年份。",
                "hint": "请在预览中确认或填写起止日期。",
            }
        )
    for err in summary.get("errors") or []:
        blocking.append({"code": err.get("code", "ERROR"), "message": err.get("message", "")})

    keys = _snapshot_keys_from_preview(preview, processed_rows)
    # 若范围记录已存在（ID 由历史导入生成），以数据库中的实际 scope_id 对齐
    if conn is not None and keys:
        target_for_scope = preview.get("target") or {}
        scope_rows = conn.execute(
            "SELECT id, product FROM scope WHERE store = ? AND market = ?",
            (target_for_scope.get("store") or "", target_for_scope.get("market") or ""),
        ).fetchall()
        scope_lookup = {row["product"]: row["id"] for row in scope_rows}
        for key in keys:
            actual = scope_lookup.get(key.get("product"))
            if actual:
                key["scope_id"] = actual
    same_file_batch = None
    current_sig = parse_signature(preview, preview.get("_options") or {})
    if conn is not None and file_hash:
        rows = conn.execute(
            "SELECT id, state, parser_ver, mapping_json FROM batch WHERE kind = ? AND file_hash = ? AND state != 'revoked' "
            "ORDER BY imported_at DESC, id DESC",
            (kind, file_hash),
        ).fetchall()
        for row in rows:
            if row["parser_ver"] != parser_ver:
                continue
            try:
                mapping = json.loads(row["mapping_json"] or "{}")
            except (ValueError, TypeError):
                mapping = {}
            stored_sig = mapping.get("parse_signature")
            if stored_sig:
                if stored_sig != current_sig:
                    continue
            else:
                stored_fp = mapping.get("header_fingerprint")
                if stored_fp and mapping_fp and stored_fp != mapping_fp:
                    continue
            same_file_batch = dict(row)
            break

    versions: List[Dict[str, Any]] = []
    delta = {"added": 0, "changed": 0, "removed": 0, "unchanged": 0, "retained": 0}
    for key in keys:
        rows = conn.execute(
            "SELECT s.id, s.batch_id, s.scope_id, s.series, s.start_day, s.end_day, s.days, s.attribution, s.coverage, "
            "s.revision, s.active, s.created_at, b.state AS batch_state, b.imported_at, b.idempotency_key "
            "FROM snapshot s JOIN batch b ON b.id = s.batch_id "
            "WHERE s.scope_id = ? AND s.series = ? AND s.start_day = ? AND s.end_day = ? "
            "AND s.attribution = ? AND s.coverage = ? AND b.state != 'revoked' "
            "ORDER BY s.revision DESC, s.id DESC",
            (
                key["scope_id"],
                key["series"],
                key["start_day"],
                key["end_day"],
                key["attribution"],
                key["coverage"],
            ),
        ).fetchall()
        active_snap = None
        for row in rows:
            item = dict(row)
            item["active"] = bool(row["active"])
            item["product"] = key["product"]
            versions.append(item)
            if row["active"] == 1:
                active_snap = item
        if kind == "ads":
            incoming = [r for r in processed_rows if r.get("product_code") == key["product"]]
            incoming_map = {}
            for r in incoming:
                k = _ads_db_key(r.get("entity"), r.get("campaign_id"), r.get("group_id"), r.get("target_id"), r.get("raw_term"), r.get("match_type"))
                incoming_map[k] = _ads_row_signature_from_processed(r)
            existing_map: Dict[Tuple, str] = {}
            if active_snap is not None:
                existing_rows = conn.execute("SELECT * FROM ad_row WHERE snap = ?", (active_snap["id"],)).fetchall()
                for er in existing_rows:
                    k = _ads_db_key(
                        er["entity"], er["campaign_id"], er["group_id"], er["target_id"], er["raw_term"], er["match_type"]
                    )
                    existing_map[k] = _ads_row_signature_from_db(er)
            for k, sig in incoming_map.items():
                if k not in existing_map:
                    delta["added"] += 1
                elif existing_map[k] != sig:
                    delta["changed"] += 1
                else:
                    delta["unchanged"] += 1
            for k in existing_map:
                if k not in incoming_map:
                    delta["removed"] += 1
        else:
            incoming = [
                r for r in processed_rows if r.get("product_code") == key["product"] and r.get("day") == key["start_day"]
            ]
            incoming_map = {(r["term"], r.get("variant") or ""): _sif_row_signature(r) for r in incoming}
            existing_map = {}
            if active_snap is not None:
                existing_rows = conn.execute("SELECT * FROM rank_day WHERE snap = ?", (active_snap["id"],)).fetchall()
                for er in existing_rows:
                    existing_map[(er["term"], er["variant"])] = _sif_row_signature(dict(er))
            for k, sig in incoming_map.items():
                if k not in existing_map:
                    delta["added"] += 1
                elif existing_map[k] != sig:
                    delta["changed"] += 1
                else:
                    delta["unchanged"] += 1
            for k in existing_map:
                if k not in incoming_map:
                    # 同日增量按合并处理，原有未覆盖词保留，不计为消失
                    delta["retained"] += 1

    same_window_exists = bool(versions)
    has_changes = (delta["added"] + delta["changed"] + delta["removed"]) > 0
    complete_duplicate = bool(same_file_batch) and not has_changes
    # 默认动作：只有“同文件哈希 + 同解析口径 + 无新增/变化行”的完全重复才默认跳过；
    # 同窗口已有数据但本次带来新日期/新增/变化行（如 SIF 历史文件追加一天或修正一词）时，
    # 默认按覆盖/合并处理（生成新版本），避免漏掉新日期或新增词；另存非生效仍由用户显式选择。
    if complete_duplicate:
        default_action = "skip"
    elif same_window_exists and has_changes:
        default_action = "override"
    else:
        default_action = "skip"
    dup = {
        "is_duplicate_file": bool(same_file_batch),
        "same_window_exists": same_window_exists,
        "default_action": default_action,
        "has_changes": bool(has_changes),
        "options": list(CONFLICT_CHOICES),
        "same_file_batch_id": same_file_batch["id"] if same_file_batch else None,
        "same_window_versions": versions[:60],
    }
    conflict = {"exists": bool(same_window_exists), "delta": delta}
    return dup, conflict, blocking


def _ads_db_key(entity, campaign_id, group_id, target_id, raw_term, match_type) -> Tuple:
    return (
        str(entity or ""),
        str(campaign_id or ""),
        str(group_id or ""),
        str(target_id or ""),
        str(raw_term or ""),
        str(match_type or ""),
    )


# ---------------------------------------------------------------------------
# PATCH / 取消
# ---------------------------------------------------------------------------
def patch_preview(
    config: AppConfig,
    conn,
    preview_id: str,
    body: Dict[str, Any],
    clock,
) -> Dict[str, Any]:
    preview = load_preview(config, preview_id)
    if preview is None:
        raise ApiError(404, "PREVIEW_NOT_FOUND", "预览不存在或已取消。", "请重新上传文件进行预览。")
    directory = preview_dir(config, preview_id)
    state = load_state(config, preview_id)
    if state.get("confirmed"):
        raise ApiError(409, "PREVIEW_ALREADY_CONFIRMED", "该预览已确认导入，不能再修改。", "如需修改，请重新上传并预览。")
    if "revision" in body and body.get("revision") is not None:
        try:
            given = int(body.get("revision"))
        except (TypeError, ValueError):
            raise ApiError(400, "BAD_REQUEST", "revision 必须是整数。", "请传入当前预览的 revision。", field="revision")
        if given != preview.get("revision"):
            raise ApiError(
                409,
                "PREVIEW_REVISION_MISMATCH",
                f"预览版本不一致（当前 revision={preview.get('revision')}，请求 {given}）。",
                "请刷新预览摘要后重新修改。",
            )
    options = preview.get("_options") or {}
    phase_a = preview.get("_phase_a") or {}
    kind = preview["kind"]
    reextract = False

    def require_str(value: Any, field: str) -> str:
        if value is None:
            return ""
        if not isinstance(value, (str, int, float)):
            raise ApiError(400, "BAD_REQUEST", f"{field} 必须是文本。", f"请检查 {field} 字段。", field=field)
        return str(value).strip()

    if "target" in body:
        target_patch = body.get("target")
        if not isinstance(target_patch, dict):
            raise ApiError(400, "BAD_REQUEST", "target 必须是对象。", "请传入 {store, market, ...}。", field="target")
        target = dict(options.get("target") or {})
        for key in ("store", "market", "product", "currency", "tz", "attribution"):
            if key in target_patch:
                target[key] = require_str(target_patch.get(key), f"target.{key}")
        options["target"] = target
    if "day_range" in body:
        dr = body.get("day_range")
        if not isinstance(dr, dict):
            raise ApiError(400, "BAD_REQUEST", "day_range 必须是对象。", "请传入 {start_day, end_day}。", field="day_range")
        start_raw = dr.get("start_day")
        end_raw = dr.get("end_day")
        start_day = common.validate_iso_day(start_raw)
        end_day = common.validate_iso_day(end_raw if end_raw is not None else start_raw)
        if not start_day or not end_day:
            raise ApiError(
                400, "INVALID_DAY_RANGE", "日期格式不正确（需为 YYYY-MM-DD）。", "请填写合法日期后重试。", field="day_range"
            )
        if start_day > end_day:
            raise ApiError(
                400, "INVALID_DAY_RANGE", "开始日期不能晚于截止日期。", "请调整起止日期。", field="day_range"
            )
        if kind == "sif":
            if start_day != end_day:
                raise ApiError(
                    400, "INVALID_DAY_RANGE", "SIF 数据为单日快照，补日期只能指定单日。", "请填写同一天或仅填 start_day。", field="day_range"
                )
            options["default_day"] = start_day
            options["day_range"] = None
        else:
            options["day_range"] = {"start_day": start_day, "end_day": end_day}
    if "default_day" in body or "day" in body:
        raw_day = body.get("default_day", body.get("day"))
        parsed_day = common.validate_iso_day(raw_day)
        if not parsed_day:
            raise ApiError(400, "INVALID_DAY_RANGE", "补日期格式不正确（需为 YYYY-MM-DD）。", "请填写合法日期。", field="day")
        options["default_day"] = parsed_day
    if "confirm_year" in body:
        year = body.get("confirm_year")
        try:
            year_int = int(str(year))
        except (TypeError, ValueError):
            raise ApiError(400, "BAD_REQUEST", "confirm_year 必须是年份数字。", "请传入如 2027 的年份。", field="confirm_year")
        if year_int < 2000 or year_int > 2100:
            raise ApiError(400, "BAD_REQUEST", "confirm_year 年份超出合理范围。", "请传入 2000–2100 之间的年份。", field="confirm_year")
        options["confirm_year"] = year_int
    if "sheet" in body:
        sheet = require_str(body.get("sheet"), "sheet")
        if sheet:
            sheet_names = phase_a.get("sheet_names") or []
            if sheet not in sheet_names:
                raise ApiError(
                    400,
                    "SHEET_NOT_FOUND",
                    f"工作簿中不存在工作表「{sheet}」。",
                    "可选工作表：" + "、".join(sheet_names),
                    field="sheet",
                )
            if sheet != options.get("sheet"):
                options["sheet"] = sheet
                reextract = True
        else:
            if options.get("sheet"):
                options["sheet"] = None
                reextract = True
    if "coverage" in body:
        coverage = require_str(body.get("coverage"), "coverage")
        if not coverage:
            raise ApiError(400, "BAD_REQUEST", "coverage 不能为空。", "请填写稳定的覆盖范围标识（默认 full）。", field="coverage")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", coverage):
            raise ApiError(
                400, "BAD_REQUEST", "coverage 只能包含字母、数字、点、下划线和连字符。", "请使用稳定的覆盖标识，例如 full 或 partial_A。", field="coverage"
            )
        options["coverage"] = coverage
    if "product_mapping" in body:
        pm = body.get("product_mapping")
        if pm is None:
            pm = {}
        if not isinstance(pm, dict):
            raise ApiError(400, "BAD_REQUEST", "product_mapping 必须是对象（原代码→新代码）。", "请传入形如 {\"X\": \"DEMO01\"} 的映射。", field="product_mapping")
        cleaned = {}
        for k, v in pm.items():
            cleaned[str(k)] = "" if v is None else str(v).strip()
        options["product_mapping"] = cleaned
    if "mapping" in body or "field_map" in body:
        mapping_body = body.get("mapping", body.get("field_map"))
        if mapping_body is None:
            mapping_body = {}
        if not isinstance(mapping_body, dict):
            raise ApiError(400, "BAD_REQUEST", "mapping 必须是对象。", "请传入 {\"field_map\": {字段: 表头}}。", field="mapping")
        if "field_map" in mapping_body and isinstance(mapping_body.get("field_map"), dict):
            field_map = mapping_body.get("field_map")
        else:
            field_map = mapping_body
        cleaned_map = {}
        for field, target in field_map.items():
            if target is None or str(target).strip() == "":
                continue
            cleaned_map[str(field)] = str(target).strip()
        options["field_map"] = cleaned_map
    if "conflict_resolutions" in body:
        resolutions = body.get("conflict_resolutions")
        if not isinstance(resolutions, dict):
            raise ApiError(400, "BAD_REQUEST", "conflict_resolutions 必须是对象（冲突ID→保留行号或 drop）。", "请传入 {\"C1\": 4}。", field="conflict_resolutions")
        merged = dict(options.get("conflict_resolutions") or {})
        for cid, choice in resolutions.items():
            if choice is None or str(choice).strip() == "":
                merged.pop(str(cid), None)
            else:
                merged[str(cid)] = choice
        options["conflict_resolutions"] = merged
    if "drop_rows" in body:
        options["drop_rows"] = _coerce_list_field(body.get("drop_rows"))
    if "attribution" in body:
        target = dict(options.get("target") or {})
        target["attribution"] = require_str(body.get("attribution"), "attribution")
        options["target"] = target

    preview["_options"] = options
    if reextract:
        data = (directory / "source.xlsx").read_bytes()
        phase_a, raw_rows = _extract(
            kind, data, preview["file"]["name"], options.get("sheet"), cancel_check=None
        )
        common.write_jsonl(directory / "raw.jsonl", raw_rows)
        preview["_phase_a"] = phase_a
        preview["sheet_options"] = phase_a.get("sheet_names") or []
        preview["file"]["sheet_name"] = phase_a.get("sheet_name")
        preview["file"]["detected_template"] = phase_a.get("detected_template")
    preview["revision"] = int(preview.get("revision", 1)) + 1
    settings = all_settings(conn)
    result = finalize_preview(config, conn, preview, settings, clock)
    return public_view(result)


def cancel_preview(config: AppConfig, preview_id: str, jobs=None) -> Dict[str, Any]:
    directory = preview_dir(config, preview_id)
    if not directory.exists():
        raise ApiError(404, "PREVIEW_NOT_FOUND", "预览不存在或已取消。", "请重新上传文件进行预览。")
    state = load_state(config, preview_id)
    if state.get("confirmed"):
        raise ApiError(409, "PREVIEW_ALREADY_CONFIRMED", "该预览已确认导入，不能取消。", "确认后的批次请在批次列表中撤销。")
    for key, job_id in (state.get("confirm_jobs") or {}).items():
        if jobs is not None and job_id:
            job = jobs.get(job_id)
            if job and job.get("state") in ("queued", "running", "ready"):
                raise ApiError(
                    409,
                    "CONFIRM_IN_PROGRESS",
                    "该预览的确认导入正在处理或已完成，不能取消预览。",
                    "请等待确认任务完成后，在批次列表中查看或撤销。",
                )
    # 取消仍在运行的预览解析任务（若有）
    job_id = state.get("job_id")
    if jobs is not None and job_id:
        try:
            jobs.cancel(job_id)
        except Exception:  # noqa: BLE001
            pass
    shutil.rmtree(directory, ignore_errors=True)
    return {"ok": True, "preview_id": preview_id, "cancelled": True}


def preview_upload_form_fields(form_fields: Dict[str, str], filename: str) -> Dict[str, Any]:
    fields: Dict[str, Any] = dict(form_fields or {})
    fields["filename"] = filename
    return fields


__all__ = [
    "CONFLICT_CHOICES",
    "previews_root",
    "preview_dir",
    "load_preview",
    "save_preview",
    "load_state",
    "save_state",
    "update_state",
    "public_view",
    "create_preview_storage",
    "parse_preview_job",
    "finalize_preview",
    "patch_preview",
    "cancel_preview",
    "preview_upload_form_fields",
    "parse_signature",
    "_compute_duplicate_and_conflict",
    "_lookup_mapping_profile",
    "_collect_existing_currency",
]
