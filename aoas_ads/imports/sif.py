# -*- coding: utf-8 -*-
"""SIF 自然位数据解析（优先「历史数据源」；支持表头映射、日期识别/界面补日期、字段保留、去重与冲突）。

字段对齐契约 01 §2.4 / 契约 02 §1.3：
- 术语归一化沿用 V3.3 normalize_keyword，保留原词 label；
- 仅正整数名次有效；来源明示“未收录”才记 not_indexed；空白/短横/零/解析错误分别记录；
- 同键重复且内容一致可去重；内容不同列为冲突，不自动挑最好名次，需在预览中确认保留行。
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import date
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from openpyxl.utils import column_index_from_string

from . import common

SIF_HISTORY_SHEET = "历史数据源"

SIF_FIELD_ALIASES: Dict[str, List[str]] = {
    "date": ["归档日", "采集日期", "日期", "日期时间"],
    "term": ["关键词", "搜索词"],
    "product": ["产品", "产品归属", "产品代码", "产品料号"],
    "variant": ["子体", "子体/ASIN", "子体ASIN", "子体 ASIN", "变体", "ASIN"],
    "rank": ["自然排名", "自然位排名", "排名", "自然位"],
    "status_text": ["收录状态", "索引状态", "自然位状态"],
    "detail": ["排名详情", "排名说明"],
    "translation": ["翻译", "翻译文本"],
    "organic_share": ["自然流量占比", "自然流量占比(%)", "自然流量占比（%）"],
    "total_share": ["总流量占比", "总流量占比(%)", "总流量占比（%）"],
    "weekly_volume": ["周搜索量", "周搜索量指数", "搜索量"],
    "aba_rank": ["周ABA排名", "ABA排名", "周ABA", "ABA"],
    "sp_rank": ["SP排名", "SP广告排名"],
    "sp_campaign": ["SP活动", "SP广告活动"],
    "suggested_bid": ["建议竞价", "建议竞价($)", "建议竞价(USD)"],
    "click_cvr": ["点击转化率", "点击转化率(%)", "点击转化率（%）", "转化率"],
    "competition": ["竞争集中度", "竞争度"],
}

REQUIRED_SIF_FIELDS = [
    ("term", "关键词"),
    ("rank", "自然排名"),
]

COL_FIELDS = (
    "term",
    "label",
    "variant",
    "position",
    "status",
    "detail",
    "translation",
    "organic_share",
    "total_share",
    "weekly_volume",
    "aba_rank",
    "sp_rank",
    "sp_campaign",
    "suggested_bid_u",
    "click_cvr",
    "competition",
    "extra_json",
    "src_row",
)

_MAX_ROW_LIST = 60


def detect_kind_from_headers(sheet_names: List[str], headers_by_sheet: Dict[str, List[str]]) -> Optional[str]:
    """自动判断导入类型：历史数据源/自然位表头 → sif；实体层级表头 → ads。"""
    if SIF_HISTORY_SHEET in sheet_names:
        return "sif"
    for headers in headers_by_sheet.values():
        cleaned = [common.clean_header(h) for h in headers]
        if "实体层级" in cleaned:
            return "ads"
    for headers in headers_by_sheet.values():
        cleaned = set(common.clean_header(h) for h in headers)
        if "关键词" in cleaned and ("自然排名" in cleaned or "排名" in cleaned or "自然位" in cleaned):
            return "sif"
    return None


def _pick_sheet(wb, requested: Optional[str]) -> Tuple[Optional[Any], List[str], List[Dict[str, Any]]]:
    sheets = common.workbook_sheets(wb)
    names = [s["title"] for s in sheets]
    if requested:
        if requested not in names:
            raise common.FileValidationError(
                "SHEET_NOT_FOUND",
                f"工作簿中不存在工作表「{requested}」。",
                "可用工作表：" + "、".join(names),
            )
        return wb[requested], names, sheets
    if SIF_HISTORY_SHEET in names:
        return wb[SIF_HISTORY_SHEET], names, sheets
    visible = [s["title"] for s in sheets if not s["hidden"]]
    if len(visible) == 1:
        return wb[visible[0]], names, sheets
    raise common.FileValidationError(
        "SHEET_SELECTION_REQUIRED",
        "未找到「历史数据源」工作表，且工作簿包含多个工作表：" + "、".join(names) + "，请先选择工作表。",
        "请在预览中指定 SIF 数据所在的工作表（sheet 参数）后重新校验。",
    )


def extract_sif(
    data: bytes,
    filename: str,
    *,
    sheet: Optional[str] = None,
    cancel_check: Optional[Callable[[], None]] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """阶段 A：读取 SIF 工作表表头与原始单元格（映射/日期/产品均在阶段 B 处理）。"""
    phase_a: Dict[str, Any] = {
        "kind": "sif",
        "sheet_name": None,
        "sheet_names": [],
        "detected_template": None,
        "headers": [],
        "header_fingerprint": None,
        "fatal_errors": [],
        "base_warnings": [],
        "row_count": 0,
    }
    rows: List[Dict[str, Any]] = []
    try:
        wb = common.open_workbook(data)
    except common.FileValidationError as exc:
        phase_a["fatal_errors"].append(common.make_issue(exc.code, exc.message, exc.hint))
        return phase_a, rows
    try:
        try:
            ws, names, _sheets = _pick_sheet(wb, sheet)
        except common.FileValidationError as exc:
            phase_a["sheet_names"] = [s["title"] for s in common.workbook_sheets(wb)]
            phase_a["fatal_errors"].append(common.make_issue(exc.code, exc.message, exc.hint))
            return phase_a, rows
        phase_a["sheet_names"] = names
        if ws is None:
            phase_a["fatal_errors"].append(
                common.make_issue("EMPTY_WORKBOOK", "工作簿中没有可读取的工作表。", "请确认 SIF 文件后重新上传。")
            )
            return phase_a, rows
        phase_a["sheet_name"] = ws.title
        phase_a["detected_template"] = "sif_history" if ws.title == SIF_HISTORY_SHEET else "sif_raw"
        headers_raw = common.sheet_row1(ws)
        headers = [common.clean_header(h) for h in headers_raw]
        phase_a["headers"] = headers
        phase_a["header_fingerprint"] = common.header_fingerprint(ws.title, headers_raw)
        processed = 0
        for rn, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            processed += 1
            if cancel_check is not None and processed % 200 == 0:
                cancel_check()
            if row is None:
                continue
            values = list(row)
            if not any(v is not None and not (isinstance(v, str) and v.strip() == "") for v in values):
                continue
            # 对齐到表头长度
            cells = [common.json_safe(values[i]) if i < len(values) else None for i in range(len(headers))]
            rows.append({"src_row": rn, "cells": cells})
        phase_a["row_count"] = len(rows)
        return phase_a, rows
    finally:
        try:
            wb.close()
        except Exception:  # noqa: BLE001
            pass


def _resolve_sif_mapping(
    phase_a: Dict[str, Any],
    options: Dict[str, Any],
    profile: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]]]:
    headers: List[str] = list(phase_a.get("headers") or [])
    header_index: Dict[str, int] = {}
    for idx, name in enumerate(headers):
        if name:
            header_index.setdefault(name, idx)
    field_map: Dict[str, str] = {}
    source = "default"
    warnings: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []
    if profile is not None:
        stored = (profile.get("mapping_json") or {}).get("field_map") or {}
        for field, header_name in stored.items():
            if header_name in header_index:
                field_map[field] = header_name
        source = "profile"
    # 自动识别（补足 profile 未覆盖的字段）
    auto_fields: Dict[str, str] = {}
    for field, aliases in SIF_FIELD_ALIASES.items():
        if field in field_map:
            continue
        for alias in aliases:
            if alias in header_index:
                auto_fields[field] = alias
                break
    user_map = options.get("field_map") or {}
    override_fields: Dict[str, str] = {}
    if isinstance(user_map, dict) and user_map:
        source = "user"
        for field, target in user_map.items():
            if target is None or str(target).strip() == "":
                continue
            key = str(target).strip()
            idx = None
            if key in header_index:
                idx = header_index[key]
                header_name = key
            else:
                letter = key.upper()
                if re.fullmatch(r"[A-Z]{1,3}", letter):
                    try:
                        ci = column_index_from_string(letter) - 1
                    except ValueError:
                        ci = -1
                    if 0 <= ci < len(headers):
                        idx = ci
                        header_name = headers[ci] or letter
                elif key.isdigit():
                    ci = int(key)
                    if 0 <= ci < len(headers):
                        idx = ci
                        header_name = headers[ci] or key
            if idx is None:
                errors.append(
                    common.make_issue(
                        "MAPPING_INVALID",
                        f"表头映射无法匹配字段「{field}」的列「{key}」。",
                        "请填写工作表中存在的表头名称或列字母（如 A、B）。",
                        sheet=phase_a.get("sheet_name"),
                        field=field,
                        value=key,
                    )
                )
                continue
            override_fields[field] = header_name
            field_map[field] = header_name
    for field, header_name in auto_fields.items():
        field_map.setdefault(field, header_name)
    columns: Dict[str, int] = {}
    for field, header_name in field_map.items():
        if header_name in header_index:
            columns[field] = header_index[header_name]
    if not field_map and source == "profile":
        source = "default"
    for field, label in REQUIRED_SIF_FIELDS:
        if field not in columns:
            errors.append(
                common.make_issue(
                    "MISSING_HEADER",
                    f"SIF 数据缺少必需字段「{label}」列（工作表「{phase_a.get('sheet_name')}」）。",
                    "请确认选择的是「历史数据源」工作表；若为原始导出，请在预览中设置表头映射（field_map）。",
                    sheet=phase_a.get("sheet_name"),
                    field=label,
                )
            )
    mapped_headers = set(field_map.values())
    unmapped = [h for h in headers if h and h not in mapped_headers]
    mapping_out = {
        "field_map": field_map,
        "columns": columns,
        "unmapped_headers": unmapped,
        "source": source,
    }
    return {"mapping": mapping_out, "unmapped_headers": unmapped, "columns": columns}, warnings, errors


# ---------------------------------------------------------------------------
# 排名、日期与字段解析
# ---------------------------------------------------------------------------
_DASH_VALUES = {"-", "--", "—", "–", "−", "－", "——"}
_NOT_INDEXED_TOKENS = ("未收录", "未索引", "not indexed", "not_indexed", "notindexed")


def parse_rank_value(value: Any) -> Tuple[Optional[int], str]:
    """返回 (position, status)：status ∈ ranked/not_indexed/zero/blank/dash/invalid。"""
    if value is None:
        return None, "blank"
    if isinstance(value, bool):
        return None, "invalid"
    if isinstance(value, (int, float)):
        if float(value) == 0:
            return None, "zero"
        if float(value) > 0 and float(value).is_integer():
            return int(value), "ranked"
        return None, "invalid"
    text = str(value).strip()
    if text == "":
        return None, "blank"
    low = text.lower()
    if any(token in low for token in _NOT_INDEXED_TOKENS):
        return None, "not_indexed"
    if text in _DASH_VALUES:
        return None, "dash"
    if re.fullmatch(r"[+-]?0+(\.0+)?", text):
        return None, "zero"
    if re.fullmatch(r"\d+", text):
        number = int(text)
        if number <= 0:
            return None, "zero"
        return number, "ranked"
    if re.fullmatch(r"\d+\.0+", text):
        number = int(float(text))
        if number <= 0:
            return None, "zero"
        return number, "ranked"
    return None, "invalid"


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    return False


def _content_signature(row: Dict[str, Any]) -> str:
    payload = {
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
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def process_sif(
    phase_a: Dict[str, Any],
    raw_rows: List[Dict[str, Any]],
    options: Dict[str, Any],
    settings: Dict[str, Any],
    *,
    profile: Optional[Dict[str, Any]] = None,
    profile_changed: bool = False,
    existing_scope_currency: Optional[Dict[str, str]] = None,
    stage_progress: Optional[Callable[[int], None]] = None,
) -> Dict[str, Any]:
    """阶段 B：映射、字段解析、日期、去重/冲突与产品/范围处理。"""
    sheet = phase_a.get("sheet_name")
    target = dict(options.get("target") or {})
    target.setdefault("store", "")
    target.setdefault("market", "")
    target.setdefault("product", "")
    target.setdefault("currency", "")
    target.setdefault("tz", "")
    coverage = str(options.get("coverage") or "full").strip() or "full"
    drop_rows = {int(r) for r in (options.get("drop_rows") or [])}
    default_day = common.validate_iso_day(options.get("default_day"))
    if options.get("day_range") and options["day_range"].get("start_day"):
        default_day = common.validate_iso_day(options["day_range"].get("start_day")) or default_day

    warnings: List[Dict[str, Any]] = list(phase_a.get("base_warnings") or [])
    errors: List[Dict[str, Any]] = list(phase_a.get("fatal_errors") or [])
    if phase_a.get("fatal_errors"):
        return {
            "rows": [],
            "products": [],
            "summary": {
                "sif_summary": {
                    "dates": [],
                    "keywords": 0,
                    "variants": 0,
                    "unmapped_headers": list(phase_a.get("headers") or []),
                },
                "warnings": warnings,
                "errors": errors,
            },
            "mapping": {"field_map": {}, "columns": {}, "unmapped_headers": [], "source": "default"},
            "day_range": _sif_day_range([], None, "none"),
            "warnings": warnings,
            "errors": errors,
            "conflicts": [],
            "processed": 0,
            "date_source": "none",
        }

    resolved, map_warnings, map_errors = _resolve_sif_mapping(phase_a, options, profile)
    warnings.extend(map_warnings)
    errors.extend(map_errors)
    mapping_out = resolved["mapping"]
    mapping_out["sheet_name"] = sheet
    mapping_out["header_fingerprint"] = phase_a.get("header_fingerprint")
    if profile is not None:
        mapping_out["profile_id"] = profile.get("id")
    if profile_changed:
        warnings.append(
            common.make_issue(
                "TEMPLATE_CHANGED",
                f"工作表「{sheet}」的表头与已确认映射不同，已重新识别字段，需重新确认导入。",
                "请核对预览中的表头映射是否正确；确认后将保存为新映射。",
                sheet=sheet,
            )
        )
    columns = resolved["columns"]
    headers: List[str] = list(phase_a.get("headers") or [])
    unmapped_headers = resolved["unmapped_headers"]
    unmapped_idx = [(h, headers.index(h)) for h in unmapped_headers if h in headers]

    def cell(row: Dict[str, Any], field: str) -> Any:
        idx = columns.get(field)
        if idx is None:
            return None
        cells = row.get("cells") or []
        return cells[idx] if idx < len(cells) else None

    store = str(target.get("store") or "").strip()
    market = str(target.get("market") or "").strip()
    currency = str(target.get("currency") or "").strip()
    target_product = str(target.get("product") or "").strip()
    if not store or not market:
        errors.append(
            common.make_issue(
                "TARGET_REQUIRED",
                "缺少店铺或站点信息，无法确定数据范围。",
                "请在预览中填写店铺（store）与站点（market）。",
                field="target",
            )
        )
    if not currency:
        warnings.append(
            common.make_issue(
                "CURRENCY_UNKNOWN",
                "未提供币种，范围币种将保留为未验证状态；不猜测币种、不换汇，也不做跨币种效率比较。",
                "请在预览中确认币种后重新校验。",
                field="currency",
            )
        )
    product_column_mapped = "product" in columns
    if not product_column_mapped and target_product:
        warnings.append(
            common.make_issue(
                "PRODUCT_FROM_TARGET",
                f"SIF 数据没有产品归属列，已按预览选择的产品「{target_product}」归属本次数据。",
                "如文件内混合多个产品，请确认源文件包含产品列或在映射中指定。",
                sheet=sheet,
                field="产品归属",
            )
        )

    parsed_rows: List[Dict[str, Any]] = []
    empty_keyword_rows: List[Dict[str, Any]] = []
    product_row_missing: List[int] = []
    missing_date_rows: List[Dict[str, Any]] = []
    invalid_date_rows: List[Dict[str, Any]] = []
    invalid_rank_rows: List[Dict[str, Any]] = []
    field_errors: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    dropped = 0
    processed = 0
    missing_product_error = False

    for raw in raw_rows:
        rn = int(raw["src_row"])
        if rn in drop_rows:
            dropped += 1
            continue
        processed += 1
        if stage_progress is not None and processed % 200 == 0:
            stage_progress(processed)
        term_raw = common.as_text(cell(raw, "term"))
        term_norm = common.normalize_term(term_raw) if term_raw else ""
        if not term_norm:
            empty_keyword_rows.append({"row": rn, "value": common.json_safe(cell(raw, "term"))})
            continue
        product_raw = common.as_text(cell(raw, "product")) if product_column_mapped else None
        if product_raw:
            product = product_raw
        elif target_product:
            product = target_product
            if product_column_mapped:
                product_row_missing.append(rn)
        else:
            product = ""
            missing_product_error = True

        variant = common.as_text(cell(raw, "variant")) or ""
        rank_raw = cell(raw, "rank")
        status_text_raw = cell(raw, "status_text")
        position, status = parse_rank_value(rank_raw)
        if _is_blank(rank_raw) and status_text_raw is not None and str(status_text_raw).strip() != "":
            alt_position, alt_status = parse_rank_value(status_text_raw)
            if alt_status != "invalid":
                position, status = alt_position, alt_status
        if status == "invalid":
            invalid_rank_rows.append({"row": rn, "value": common.json_safe(rank_raw)})

        detail = common.as_text(cell(raw, "detail"))
        translation = common.as_text(cell(raw, "translation"))
        organic_share, reason = common.parse_percent(cell(raw, "organic_share"))
        if reason:
            field_errors["自然流量占比"].append({"row": rn, "value": common.json_safe(cell(raw, "organic_share"))})
        total_share, reason = common.parse_percent(cell(raw, "total_share"))
        if reason:
            field_errors["总流量占比"].append({"row": rn, "value": common.json_safe(cell(raw, "total_share"))})
        weekly_volume, reason = common.parse_int(cell(raw, "weekly_volume"))
        if reason:
            field_errors["周搜索量"].append({"row": rn, "value": common.json_safe(cell(raw, "weekly_volume"))})
        aba_rank, reason = common.parse_int(cell(raw, "aba_rank"))
        if reason:
            field_errors["周ABA排名"].append({"row": rn, "value": common.json_safe(cell(raw, "aba_rank"))})
        sp_rank, reason = common.parse_int(cell(raw, "sp_rank"))
        if reason:
            field_errors["SP排名"].append({"row": rn, "value": common.json_safe(cell(raw, "sp_rank"))})
        sp_campaign = common.as_text(cell(raw, "sp_campaign"))
        suggested_bid_u, reason = common.parse_money_u(cell(raw, "suggested_bid"))
        if reason:
            field_errors["建议竞价"].append({"row": rn, "value": common.json_safe(cell(raw, "suggested_bid"))})
        click_cvr, reason = common.parse_percent(cell(raw, "click_cvr"))
        if reason:
            field_errors["点击转化率"].append({"row": rn, "value": common.json_safe(cell(raw, "click_cvr"))})
        competition_text = cell(raw, "competition")
        competition = common.as_text(competition_text) if not isinstance(competition_text, (int, float)) else str(competition_text)
        if competition is None and competition_text is not None:
            competition = str(competition_text)

        date_raw = cell(raw, "date") if "date" in columns else None
        date_parsed = common.parse_date_value(date_raw) if "date" in columns else None
        if "date" in columns:
            if date_parsed is None:
                if _is_blank(date_raw):
                    missing_date_rows.append({"row": rn, "value": None})
                else:
                    invalid_date_rows.append({"row": rn, "value": common.json_safe(date_raw)})
                    missing_date_rows.append({"row": rn, "value": common.json_safe(date_raw)})

        extra: Dict[str, Any] = {"_raw_date": common.json_safe(date_raw)}
        cells = raw.get("cells") or []
        for header_name, idx in unmapped_idx:
            value = cells[idx] if idx < len(cells) else None
            if _is_blank(value):
                continue
            extra[header_name] = value
        extra_json_text = json.dumps(extra, ensure_ascii=False)
        parsed_rows.append(
            {
                "src_row": rn,
                "term": term_norm,
                "label": term_raw,
                "variant": variant,
                "position": position,
                "status": status,
                "detail": detail,
                "translation": translation,
                "organic_share": organic_share,
                "total_share": total_share,
                "weekly_volume": weekly_volume,
                "aba_rank": aba_rank,
                "sp_rank": sp_rank,
                "sp_campaign": sp_campaign,
                "suggested_bid_u": suggested_bid_u,
                "click_cvr": click_cvr,
                "competition": competition,
                "extra_json": extra_json_text,
                "product_code": product,
                "day": date_parsed.isoformat() if date_parsed else None,
            }
        )

    # 若没有日期列，所有有效行都视为缺少日期（单日文件可由预览人工补日期）
    date_column_present = "date" in columns
    if not date_column_present:
        missing_date_rows = [{"row": r["src_row"], "value": None} for r in parsed_rows]

    # 基础警告/错误
    if empty_keyword_rows:
        for item in empty_keyword_rows:
            errors.append(
                common.make_issue(
                    "EMPTY_KEYWORD",
                    f"第 {item['row']} 行关键词为空（原值：{item['value']!r}），无法建立自然位记录。",
                    "请在源文件补齐关键词，或在预览中丢弃该行（drop_rows）。",
                    sheet=sheet,
                    row=item["row"],
                    field="关键词",
                    value=item["value"],
                )
            )
    if product_row_missing:
        warnings.append(
            common.make_issue(
                "PRODUCT_ROW_MISSING",
                f"有 {len(product_row_missing)} 行产品归属为空，已按预览选择的产品「{target_product}」归属。",
                "如文件混合多产品，请补齐产品列后重新上传。",
                sheet=sheet,
                field="产品归属",
                rows=product_row_missing[:_MAX_ROW_LIST],
            )
        )
    if missing_product_error:
        errors.append(
            common.make_issue(
                "TARGET_REQUIRED",
                "SIF 数据没有产品归属列，且预览未选择本次产品。",
                "请在预览中填写本次产品（product）或通过表头映射指定产品列。",
                sheet=sheet,
                field="product",
            )
        )
    if invalid_rank_rows:
        warnings.append(
            common.make_issue(
                "RANK_INVALID",
                f"有 {len(invalid_rank_rows)} 行自然排名无法解析为有效名次，已记为 invalid 状态。",
                "请核对源文件排名列原值（空白/短横/未收录/零/解析错误分别记录）。",
                sheet=sheet,
                field="自然排名",
                rows=[r["row"] for r in invalid_rank_rows[:_MAX_ROW_LIST]],
                values=[r["value"] for r in invalid_rank_rows[:10]],
            )
        )
    for label, items in field_errors.items():
        if not items:
            continue
        warnings.append(
            common.make_issue(
                "FIELD_PARSE_ERROR",
                f"「{label}」列有 {len(items)} 行无法解析为数值，已记为空。",
                "请核对源文件对应单元格格式。",
                sheet=sheet,
                field=label,
                rows=[i["row"] for i in items[:_MAX_ROW_LIST]],
                values=[i["value"] for i in items[:10]],
            )
        )

    # 日期与逐日归属
    distinct_dates = sorted({row["day"] for row in parsed_rows if row.get("day")})
    date_source = "metadata" if distinct_dates else "none"
    if missing_date_rows:
        if distinct_dates:
            # 多日文件中个别行缺日期/日期非法：禁止整批套用同一天
            rows_list = [r["row"] for r in missing_date_rows]
            errors.append(
                common.make_issue(
                    "DATE_MISSING_ROW",
                    f"多日文件中第 {'、'.join(map(str, rows_list[:_MAX_ROW_LIST]))} 行缺少或无法识别日期（原值：{invalid_date_rows[0]['value'] if invalid_date_rows else '空白'}），不能整批套用同一天。",
                    "请在源文件补齐日期或修正日期格式/日期列映射后重新上传；多日文件禁止整批套用同一天。",
                    sheet=sheet,
                    field="日期",
                    rows=rows_list[:_MAX_ROW_LIST],
                    values=[r["value"] for r in invalid_date_rows[:10]],
                )
            )
        elif invalid_date_rows:
            rows_list = [r["row"] for r in invalid_date_rows]
            errors.append(
                common.make_issue(
                    "DATE_INVALID",
                    f"有 {len(rows_list)} 行日期无法识别（第 {'、'.join(map(str, rows_list[:_MAX_ROW_LIST]))} 行），无法确定业务日。",
                    "请修正源文件日期或日期列映射；如为单日无日期文件，请清空无效日期或在预览中指定日期。",
                    sheet=sheet,
                    field="日期",
                    rows=rows_list[:_MAX_ROW_LIST],
                )
            )
        elif default_day:
            date_source = "user"
            for row in parsed_rows:
                row["day"] = default_day
            distinct_dates = [default_day]
            warnings.append(
                common.make_issue(
                    "DATE_ASSUMED_SINGLE",
                    f"文件未提供有效日期，已按预览人工指定的单日 {default_day} 处理。",
                    "请确认该文件仅包含这一天的数据；多日文件必须提供日期列。",
                    sheet=sheet,
                    field="日期",
                )
            )
        else:
            errors.append(
                common.make_issue(
                    "DATE_MISSING",
                    "未能识别 SIF 数据日期（缺少日期列或日期为空），需在预览中指定日期。",
                    "单日无日期文件请在预览中人工指定日期（day_range）；多日文件需提供日期列。",
                    sheet=sheet,
                    field="日期",
                )
            )
    # 未缺失行但默认日不生效；distinct_dates 即真实日期
    has_missing_dates = bool(missing_date_rows) and date_source != "user"
    sif_day_range = _sif_day_range(
        distinct_dates, default_day if date_source == "user" else None, date_source, has_missing_dates
    )

    # 逐行产品为空（无产品列且无 target.product）时归入 未识别? 错误已阻断，此处不落
    # 币种一致性提示
    product_set = {row["product_code"] for row in parsed_rows if row["product_code"]}
    if currency:
        for prod in sorted(product_set):
            existing = (existing_scope_currency or {}).get(f"{store}\x1f{market}\x1f{prod}")
            if existing and existing != currency:
                warnings.append(
                    common.make_issue(
                        "CURRENCY_MISMATCH",
                        f"产品 {prod} 已有范围币种为 {existing}，与本次 {currency} 不一致；保留原币种、不换汇。",
                        "请核对店铺/站点/币种是否填错，或分开维护不同币种范围。",
                        field="currency",
                    )
                )

    # 同键去重与冲突
    grouped: Dict[Tuple[str, str, str, str], List[Dict[str, Any]]] = defaultdict(list)
    for row in parsed_rows:
        if not row.get("day") or not row.get("product_code"):
            continue
        key = (row["product_code"], row["day"], row["term"], row["variant"])
        grouped[key].append(row)
    conflicts: List[Dict[str, Any]] = []
    resolutions = options.get("conflict_resolutions") or {}
    final_rows: List[Dict[str, Any]] = []
    deduped_rows = 0
    unresolved_conflicts = 0
    for key in sorted(grouped.keys()):
        rows = grouped[key]
        signatures = {_content_signature(r) for r in rows}
        if len(rows) == 1:
            final_rows.append(rows[0])
            continue
        if len(signatures) == 1:
            final_rows.append(rows[0])
            deduped_rows += len(rows) - 1
            continue
        # 内容不同 → 冲突
        conflict_id = f"C{len(conflicts) + 1}"
        entry = {
            "id": conflict_id,
            "key": {"product": key[0], "day": key[1], "term": key[2], "variant": key[3]},
            "rows": [
                {
                    "src_row": r["src_row"],
                    "label": r["label"],
                    "position": r["position"],
                    "status": r["status"],
                    "detail": r["detail"],
                }
                for r in rows
            ],
            "resolved_row": None,
            "resolved": False,
        }
        choice = resolutions.get(conflict_id)
        valid_rows = {r["src_row"]: r for r in rows}
        if choice is not None and choice != "":
            if str(choice) == "drop":
                entry["resolved_row"] = "drop"
                entry["resolved"] = True
                conflicts.append(entry)
                continue
            try:
                chosen = int(str(choice).strip())
            except ValueError:
                chosen = None
            if chosen in valid_rows:
                entry["resolved_row"] = chosen
                entry["resolved"] = True
                conflicts.append(entry)
                final_rows.append(valid_rows[chosen])
                continue
            errors.append(
                common.make_issue(
                    "CONFLICT_RESOLUTION_INVALID",
                    f"冲突 {conflict_id} 的保留行选择无效：{choice!r} 不在冲突行中。",
                    "请选择冲突行中的源行号，或填 \"drop\" 全部丢弃。",
                    sheet=sheet,
                    conflict_id=conflict_id,
                    value=choice,
                )
            )
        entry["resolved"] = False
        conflicts.append(entry)
        unresolved_conflicts += 1
        errors.append(
            common.make_issue(
                "SIF_CONFLICT_UNRESOLVED",
                f"同日同关键词同子体存在内容不同的重复行（第 {'、'.join(str(r['src_row']) for r in rows)} 行），需确认保留哪一行或丢弃。",
                "在预览中为该冲突选择保留的源行号（或 drop 丢弃）。",
                sheet=sheet,
                field="关键词",
                rows=[r["src_row"] for r in rows],
                conflict_id=conflict_id,
                value=key[2],
            )
        )
    if deduped_rows:
        warnings.append(
            common.make_issue(
                "DUPLICATE_ROW_DEDUPED",
                f"有 {deduped_rows} 行同键同内容重复行已去重。",
                "如需保留全部源行，请核对源文件是否重复导出。",
                sheet=sheet,
            )
        )

    # 汇总
    dates = sorted({r["day"] for r in final_rows if r.get("day")})
    terms = {r["term"] for r in final_rows}
    variants = {r["variant"] for r in final_rows}
    product_counts = Counter(r["product_code"] for r in final_rows)
    products = [
        {"product_code": prod, "rows": int(product_counts[prod]), "corrected_rows": 0, "corrections": []}
        for prod in sorted(product_counts, key=lambda p: (p == common.UNKNOWN_PRODUCT, -product_counts[p], p))
    ]
    sif_summary = {
        "dates": dates,
        "keywords": len(terms),
        "variants": len([v for v in variants if v != ""]),
        "unmapped_headers": unmapped_headers,
        "deduped_rows": deduped_rows,
        "conflicts": len(conflicts),
        "dropped_rows": dropped,
    }
    summary = {
        "sif_summary": sif_summary,
        "products": products,
        "data_rows": len(final_rows),
        "unknown_product_rows": int(product_counts.get(common.UNKNOWN_PRODUCT, 0)),
        "warnings": warnings,
        "errors": errors,
        "conflicts": conflicts,
        "day_range": sif_day_range,
        "attribution": "",
        "coverage": coverage,
    }
    return {
        "rows": final_rows,
        "products": products,
        "summary": summary,
        "mapping": mapping_out,
        "day_range": sif_day_range,
        "warnings": warnings,
        "errors": errors,
        "conflicts": conflicts,
        "processed": len(final_rows),
        "date_source": date_source,
    }


def _sif_day_range(
    dates: List[str], default_day: Optional[str], date_source: str, has_missing: bool = False
) -> Dict[str, Any]:
    if dates:
        return {
            "start_day": dates[0],
            "end_day": dates[-1],
            "days": len(dates),
            "dates": dates,
            "date_source": date_source,
            "confidence": "confirmed" if date_source in ("metadata", "user") and not has_missing else "needs_confirm",
            "candidates": [],
            "needs_confirm": bool(has_missing),
        }
    if default_day:
        return {
            "start_day": default_day,
            "end_day": default_day,
            "days": 1,
            "dates": [default_day],
            "date_source": "user",
            "confidence": "confirmed",
            "candidates": [],
            "needs_confirm": False,
        }
    return {
        "start_day": None,
        "end_day": None,
        "days": None,
        "dates": [],
        "date_source": "none",
        "confidence": "needs_confirm",
        "candidates": [],
        "needs_confirm": True,
    }


__all__ = [
    "SIF_HISTORY_SHEET",
    "SIF_FIELD_ALIASES",
    "COL_FIELDS",
    "extract_sif",
    "process_sif",
    "parse_rank_value",
    "detect_kind_from_headers",
]
