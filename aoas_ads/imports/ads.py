# -*- coding: utf-8 -*-
"""广告报表解析（V3 兼容模板）：表头识别、列校验、实体行保留、产品代码解析、日期窗口识别。

分两阶段：
- ``extract_ads``：只依赖文件内容（工作表/表头/原始行），结果可缓存到 staging；
- ``process_ads``：依赖预览选项（日期/范围/产品修正映射/丢弃行），产生产品拆分后的行与摘要。
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from ..adapters import v33
from . import common

KNOWN_ENTITIES = ("广告活动", "广告组", "商品广告", "关键词", "商品定向")
ENTITY_OTHER = "其他"

# 字段 -> 表头别名（按顺序匹配；优先表头文字，其次核对 V3 兼容列号）
ADS_FIELD_ALIASES: Dict[str, List[str]] = {
    "entity": ["实体层级"],
    "campaign_id": ["广告活动编号"],
    "group_id": ["广告组编号"],
    "campaign_name": ["广告活动名称", "广告活动名称（参考）"],
    "campaign_name_ref": ["广告活动名称（参考）"],
    "group_name": ["广告组名称"],
    "campaign_portfolio": ["广告组合名称"],
    "start_date": ["开始日期"],
    "state": ["状态"],
    "sku": ["SKU"],
    "group_default_bid": ["广告组默认竞价"],
    "bid": ["竞价"],
    "keyword_text": ["关键词文本", "投放词"],
    "match_type": ["匹配类型"],
    "targeting_expression": ["拓展商品投放表达式", "商品投放表达式", "投放表达式"],
    "targeting_name": ["商品投放名称"],
    "keyword_id": ["关键词编号", "关键词ID", "关键词 ID", "关键词投放编号"],
    "targeting_id": ["商品投放编号", "商品定向编号", "定向编号", "Targeting ID", "商品投放ID"],
    "ad_id": ["商品广告编号", "广告编号", "广告ID", "商品广告ID"],
    "asin": ["ASIN"],
    "impressions": ["展示量"],
    "clicks": ["点击量"],
    "ctr": ["点击率"],
    "spend": ["花费"],
    "sales": ["销售额"],
    "orders": ["订单数"],
    "cvr": ["转化率"],
    "acos": ["ACOS"],
    "cpc": ["CPC"],
    "roas": ["ROAS"],
}

# 表内日期元数据字段（报告期，不是广告活动开始日期）
ADS_METADATA_START_ALIASES = ["报告开始日期", "报表开始日期", "报告起始日期"]
ADS_METADATA_END_ALIASES = ["报告截止日期", "报表截止日期", "报告结束日期"]
METADATA_SHEET_NAMES = ("报表信息", "元数据", "Report Info")

# V3 兼容模板已知列号（0 基），只用于交叉校验/提示，不替代按表头识别
ADS_EXPECTED_INDEX: Dict[str, int] = {
    "实体层级": 1,
    "广告活动编号": 3,
    "广告组编号": 4,
    "广告活动名称": 9,
    "广告活动名称（参考）": 11,
    "广告组合名称": 13,
    "开始日期": 14,
    "状态": 17,
    "SKU": 21,
    "广告组默认竞价": 25,
    "竞价": 27,
    "关键词文本": 28,
    "匹配类型": 31,
    "拓展商品投放表达式": 35,
    "商品投放名称": 36,
    "展示量": 43,
    "点击量": 44,
    "点击率": 45,
    "花费": 46,
    "销售额": 47,
    "订单数": 48,
    "转化率": 50,
    "ACOS": 51,
    "CPC": 52,
    "ROAS": 53,
}

REQUIRED_ADS_FIELDS = [
    ("entity", "实体层级"),
    ("campaign_id", "广告活动编号"),
    ("campaign_name", "广告活动名称"),
]

OPTIONAL_WARN_FIELDS = [
    ("state", "状态"),
    ("sku", "SKU"),
    ("bid", "竞价"),
    ("impressions", "展示量"),
    ("clicks", "点击量"),
    ("spend", "花费"),
    ("sales", "销售额"),
    ("orders", "订单数"),
]

ID_FIELD_BY_ENTITY = {
    "广告活动": ("campaign_id", "广告活动编号"),
    "广告组": ("group_id", "广告组编号"),
    "商品广告": ("ad_id", "商品广告编号"),
    "关键词": ("keyword_id", "关键词编号"),
    "商品定向": ("targeting_id", "商品投放编号"),
}

STANDARD_UPLOAD_SHEETS = {"商品推广活动", "SP_COLUMN_IDS", "Config", "Sheet5"}

_AUTO_TARGET_KINDS = {"close-match", "loose-match", "substitutes", "complements"}
_ASIN_RE = re.compile(r"\bB0[A-Z0-9]{6,}\b", re.IGNORECASE)

_MAX_ROW_LIST = 60
_MAX_RAW_JSON_FIELD = 4000


def _dedupe_keep_order(items: Iterable[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def detect_standard_upload(sheet_names: List[str], first_rows: Dict[str, List[Any]]) -> Optional[Dict[str, str]]:
    """识别已导出的标准上传表 / 带操作列工作簿（禁止作为原始广告报表导入）。"""
    names = set(sheet_names)
    if "商品推广活动" in names:
        return {"reason": "包含「商品推广活动」工作表（标准上传表结构）"}
    if names & {"SP_COLUMN_IDS", "Config", "Sheet5"}:
        hit = sorted(names & {"SP_COLUMN_IDS", "Config", "Sheet5"})
        return {"reason": "包含标准上传表配置工作表：" + "、".join(hit)}
    for title, row in first_rows.items():
        headers = [common.clean_header(h) for h in row if common.clean_header(h)]
        if "操作" in headers:
            return {"reason": f"工作表「{title}」表头包含「操作」列"}
    return None


def _resolve_mapping(headers: List[str]) -> Dict[str, Any]:
    """按表头别名解析字段映射与列号交叉校验。"""
    header_index: Dict[str, int] = {}
    ordered_headers: List[str] = []
    for idx, raw in enumerate(headers):
        name = common.clean_header(raw)
        if not name:
            continue
        ordered_headers.append(name)
        header_index.setdefault(name, idx)
    resolved_headers: Dict[str, str] = {}
    columns: Dict[str, int] = {}
    used_headers = set()
    for field, aliases in ADS_FIELD_ALIASES.items():
        for alias in aliases:
            if alias in header_index:
                resolved_headers[field] = alias
                columns[field] = header_index[alias]
                used_headers.add(alias)
                break
    # 元数据日期字段
    meta_start = None
    meta_end = None
    for alias in ADS_METADATA_START_ALIASES:
        if alias in header_index:
            meta_start = alias
            break
    for alias in ADS_METADATA_END_ALIASES:
        if alias in header_index:
            meta_end = alias
            break
    for alias in (meta_start, meta_end):
        if alias:
            used_headers.add(alias)
    unmapped = [h for h in ordered_headers if h not in used_headers]
    column_checks = []
    for field, alias in resolved_headers.items():
        expected = ADS_EXPECTED_INDEX.get(alias)
        if expected is not None and columns.get(field) != expected:
            column_checks.append(
                {
                    "field": field,
                    "header": alias,
                    "expected_index": expected,
                    "actual_index": columns.get(field),
                }
            )
    return {
        "headers": resolved_headers,
        "columns": columns,
        "unmapped_headers": unmapped,
        "column_checks": column_checks,
        "metadata_start_header": meta_start,
        "metadata_end_header": meta_end,
        "all_headers": ordered_headers,
    }


def _row_has_data(row: Iterable[Any]) -> bool:
    for value in row:
        if value is None:
            continue
        if isinstance(value, str) and value.strip() == "":
            continue
        return True
    return False


def _pick_sheet(wb, requested: Optional[str]) -> Tuple[Optional[Any], List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """选择广告数据工作表：按表头识别；多表时优先单一匹配。"""
    sheets_info = common.workbook_sheets(wb)
    names = [s["title"] for s in sheets_info]
    first_rows: Dict[str, List[Any]] = {}
    for ws in wb.worksheets:
        first_rows[ws.title] = common.sheet_row1(ws)
    standard = detect_standard_upload(names, first_rows)
    if standard:
        return None, sheets_info, standard
    if requested:
        if requested not in names:
            raise common.FileValidationError(
                "SHEET_NOT_FOUND",
                f"工作簿中不存在工作表「{requested}」。",
                "可用工作表：" + "、".join(names),
            )
        ws = wb[requested]
        headers = [common.clean_header(h) for h in first_rows.get(requested, [])]
        if "实体层级" not in headers:
            return ws, sheets_info, {"reason": "指定工作表首行缺少「实体层级」表头"}
        return ws, sheets_info, None
    candidates = []
    for s in sheets_info:
        if s["hidden"]:
            continue
        row = first_rows.get(s["title"], [])
        headers = [common.clean_header(h) for h in row]
        if "实体层级" in headers and ("广告活动名称" in headers or "广告活动名称（参考）" in headers):
            candidates.append(s["title"])
    if len(candidates) == 1:
        return wb[candidates[0]], sheets_info, None
    if len(candidates) > 1:
        raise common.FileValidationError(
            "SHEET_SELECTION_REQUIRED",
            "工作簿中存在多个疑似广告数据的工作表：" + "、".join(candidates) + "，请先选择工作表。",
            "在预览中指定 sheet 参数后重新校验。",
        )
    # 没有匹配表头的工作表：返回第一个可见表，交给后续缺表头错误说明
    for s in sheets_info:
        if not s["hidden"]:
            return wb[s["title"]], sheets_info, None
    return (wb.worksheets[0] if wb.worksheets else None), sheets_info, None


def _read_metadata_sheet(wb) -> Dict[str, Any]:
    """读取可选「报表信息」工作表的报告起止日期。"""
    result: Dict[str, Any] = {"start": None, "end": None, "found": False}
    for name in METADATA_SHEET_NAMES:
        if name not in wb.sheetnames:
            continue
        ws = wb[name]
        for row in ws.iter_rows(min_row=1, max_row=30, values_only=True):
            values = list(row) if row is not None else []
            if not values:
                continue
            key = common.clean_header(values[0]) if values else ""
            val = None
            for cell in values[1:]:
                if cell is not None and str(cell).strip() != "":
                    val = cell
                    break
            if not key or val is None:
                continue
            if key in ADS_METADATA_START_ALIASES or key in ("开始日期", "起始日期"):
                parsed = common.parse_date_value(val)
                if parsed:
                    result["start"] = parsed
                    result["found"] = True
            elif key in ADS_METADATA_END_ALIASES or key in ("结束日期", "截止日期"):
                parsed = common.parse_date_value(val)
                if parsed:
                    result["end"] = parsed
                    result["found"] = True
    return result


def _collect_metadata_dates(
    wb, ws, mapping: Dict[str, Any], raw_rows: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """表内日期元数据：优先报表信息工作表，其次表头字段「报告开始日期/报告截止日期」。"""
    from_sheet = _read_metadata_sheet(wb)
    pairs: List[Tuple[date, date]] = []
    meta_errors: List[Dict[str, Any]] = []
    if from_sheet.get("start") and from_sheet.get("end"):
        pairs.append((from_sheet["start"], from_sheet["end"]))
    start_header = mapping.get("metadata_start_header")
    end_header = mapping.get("metadata_end_header")
    if start_header and end_header:
        seen = set()
        for row in raw_rows:
            raw = row.get("raw_json") or {}
            s_val = raw.get(start_header)
            e_val = raw.get(end_header)
            if s_val is None and e_val is None:
                continue
            s_day = common.parse_date_value(s_val)
            e_day = common.parse_date_value(e_val)
            if s_day is None or e_day is None:
                key = ("invalid", s_val, e_val)
                if key not in seen:
                    seen.add(key)
                    meta_errors.append(
                        common.make_issue(
                            "DATE_METADATA_INVALID",
                            f"表内报告日期无法识别：开始日期={s_val!r}，截止日期={e_val!r}。",
                            "请在预览中人工填写起止日期。",
                            field="报告日期",
                        )
                    )
                continue
            if (s_day, e_day) not in pairs:
                pairs.append((s_day, e_day))
    elif start_header or end_header:
        # 只有一个日期字段，无法组成窗口
        pass
    distinct = _dedupe_pairs(pairs)
    if not distinct:
        return {"found": False, "pairs": [], "needs_confirm": False, "errors": meta_errors, "conflict": False}
    valid = []
    errors = list(meta_errors)
    for s_day, e_day in distinct:
        if s_day > e_day:
            errors.append(
                common.make_issue(
                    "DATE_RANGE_INVALID",
                    f"表内报告开始日期 {s_day.isoformat()} 晚于截止日期 {e_day.isoformat()}。",
                    "请在预览中修正起止日期。",
                    field="报告日期",
                )
            )
            continue
        valid.append((s_day, e_day))
    if not valid:
        return {"found": True, "pairs": [], "needs_confirm": True, "errors": errors, "conflict": False}
    conflict = len(valid) > 1
    return {
        "found": True,
        "pairs": [(s.isoformat(), e.isoformat()) for s, e in valid],
        "needs_confirm": conflict,
        "errors": errors,
        "conflict": conflict,
    }


def _dedupe_pairs(pairs: List[Tuple[date, date]]) -> List[Tuple[date, date]]:
    seen = set()
    out: List[Tuple[date, date]] = []
    for pair in pairs:
        if pair not in seen:
            seen.add(pair)
            out.append(pair)
    return out


def extract_ads(
    data: bytes,
    filename: str,
    *,
    sheet: Optional[str] = None,
    cancel_check: Optional[Callable[[], None]] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """阶段 A：从 .xlsx 提取表头映射与原始行（不依赖预览选项）。"""
    phase_a: Dict[str, Any] = {
        "kind": "ads",
        "sheet_name": None,
        "sheet_names": [],
        "detected_template": None,
        "mapping": {},
        "header_fingerprint": None,
        "metadata_date": {},
        "fatal_errors": [],
        "base_warnings": [],
        "row_count": 0,
    }
    raw_rows: List[Dict[str, Any]] = []
    try:
        wb = common.open_workbook(data)
    except common.FileValidationError as exc:
        phase_a["fatal_errors"].append(common.make_issue(exc.code, exc.message, exc.hint))
        return phase_a, raw_rows
    try:
        try:
            ws, sheets_info, special = _pick_sheet(wb, sheet)
        except common.FileValidationError as exc:
            phase_a["sheet_names"] = [s["title"] for s in common.workbook_sheets(wb)]
            phase_a["fatal_errors"].append(common.make_issue(exc.code, exc.message, exc.hint))
            return phase_a, raw_rows
        phase_a["sheet_names"] = [s["title"] for s in sheets_info]
        if special is not None:
            if "标准上传" in special.get("reason", "") or "商品推广活动" in special.get("reason", "") or "配置工作表" in special.get("reason", ""):
                phase_a["detected_template"] = "sp_upload_rejected"
                phase_a["fatal_errors"].append(
                    common.make_issue(
                        "STANDARD_UPLOAD_REJECTED",
                        "该工作簿疑似已导出的标准上传表或带操作列的工作簿，不能作为原始广告报表导入。",
                        "请上传从广告后台导出的原始广告报表（第 1 行为表头、无「操作」列、不含标准上传表结构）。",
                        sheet=ws.title if ws is not None else None,
                    )
                )
            else:
                phase_a["fatal_errors"].append(
                    common.make_issue(
                        "SHEET_NOT_ADS",
                        f"工作表表头不符合广告报表模板：{special.get('reason')}",
                        "请确认选择的是原始广告数据工作表，第 1 行为表头且包含「实体层级」「广告活动名称」等列。",
                        sheet=ws.title if ws is not None else None,
                    )
                )
            return phase_a, raw_rows
        if ws is None:
            phase_a["fatal_errors"].append(
                common.make_issue("EMPTY_WORKBOOK", "工作簿中没有可读取的工作表。", "请重新导出报表后上传。")
            )
            return phase_a, raw_rows
        phase_a["sheet_name"] = ws.title
        headers_raw = common.sheet_row1(ws)
        mapping = _resolve_mapping(headers_raw)
        phase_a["mapping"] = mapping
        phase_a["header_fingerprint"] = common.header_fingerprint(ws.title, headers_raw)
        phase_a["detected_template"] = "v3_ads" if ("entity" in mapping["headers"] or "campaign_name" in mapping["headers"]) else "unknown"
        if mapping["column_checks"]:
            for check in mapping["column_checks"]:
                phase_a["base_warnings"].append(
                    common.make_issue(
                        "COLUMN_POSITION_CHANGED",
                        f"表头「{check['header']}」位于第 {check['actual_index'] + 1} 列，与 V3 模板已知列号第 {check['expected_index'] + 1} 列不同；已按表头文字识别。",
                        "请确认报表模板是否变化；如字段识别有误，请核对表头后重新导出。",
                        sheet=ws.title,
                        field=check["field"],
                    )
                )
        missing_required = []
        for field, label in REQUIRED_ADS_FIELDS:
            if field not in mapping["headers"]:
                missing_required.append(f"{label}")
        if missing_required:
            phase_a["fatal_errors"].append(
                common.make_issue(
                    "MISSING_REQUIRED_HEADER",
                    "广告报表缺少必需表头：" + "、".join(missing_required) + f"（工作表「{ws.title}」）。",
                    "请确认第 1 行为表头且列名与模板一致，或选择正确的工作表。",
                    sheet=ws.title,
                    field="、".join(missing_required),
                )
            )
            return phase_a, raw_rows
        # 读取数据行
        cols = mapping["columns"]
        all_headers = mapping["all_headers"]
        header_idx = {}
        for idx, raw in enumerate(headers_raw):
            name = common.clean_header(raw)
            if name and name not in header_idx:
                header_idx[name] = idx
        ordered_header_pairs = [(common.clean_header(h), idx) for idx, h in enumerate(headers_raw) if common.clean_header(h)]
        processed = 0
        for rn, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            processed += 1
            if cancel_check is not None and processed % 200 == 0:
                cancel_check()
            if row is None or not _row_has_data(row):
                continue

            def cell(field: str) -> Any:
                idx = cols.get(field)
                if idx is None:
                    return None
                return row[idx] if idx < len(row) else None

            raw_json: Dict[str, Any] = {}
            for header_name, idx in ordered_header_pairs:
                value = row[idx] if idx < len(row) else None
                if value is None:
                    continue
                if isinstance(value, str) and value.strip() == "":
                    continue
                raw_json[header_name] = common.json_safe(value)
            rec: Dict[str, Any] = {
                "src_row": rn,
                "entity": common.as_text(cell("entity")),
                "campaign_id": common.as_text(cell("campaign_id")),
                "campaign_name": common.as_text(cell("campaign_name")),
                "group_id": common.as_text(cell("group_id")),
                "group_name": common.as_text(cell("group_name")),
                "campaign_name_ref": common.as_text(cell("campaign_name_ref")),
                "keyword_id_raw": common.json_safe(cell("keyword_id")),
                "targeting_id_raw": common.json_safe(cell("targeting_id")),
                "ad_id_raw": common.json_safe(cell("ad_id")),
                "sku": common.as_text(cell("sku")),
                "asin": common.as_text(cell("asin")),
                "keyword_text": common.json_safe(cell("keyword_text")),
                "targeting_expression": common.json_safe(cell("targeting_expression")),
                "targeting_name": common.as_text(cell("targeting_name")),
                "match_type": common.as_text(cell("match_type")),
                "state": common.as_text(cell("state")),
                "bid": common.json_safe(cell("bid")),
                "impressions": common.json_safe(cell("impressions")),
                "clicks": common.json_safe(cell("clicks")),
                "spend": common.json_safe(cell("spend")),
                "sales": common.json_safe(cell("sales")),
                "orders": common.json_safe(cell("orders")),
                "raw_json": raw_json,
                "_has_keyword_col": "keyword_id" in cols,
                "_has_targeting_col": "targeting_id" in cols,
                "_has_ad_col": "ad_id" in cols,
            }
            raw_rows.append(rec)
        phase_a["row_count"] = len(raw_rows)
        phase_a["metadata_date"] = _collect_metadata_dates(wb, ws, mapping, raw_rows)
        # 缺列提示（可选指标列）
        for field, label in OPTIONAL_WARN_FIELDS:
            if field not in mapping["headers"]:
                hint = "该字段将记为空（不按 0 处理）。"
                if field in ("sales", "orders"):
                    hint = "该字段将记为空（不按 0 处理），相关比率可能无法计算。"
                phase_a["base_warnings"].append(
                    common.make_issue(
                        "MISSING_COLUMN",
                        f"广告报表缺少「{label}」列，{hint}",
                        "如报表模板应有此列，请核对是否选择了正确的原始报表文件。",
                        sheet=ws.title,
                        field=label,
                    )
                )
        return phase_a, raw_rows
    finally:
        try:
            wb.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# 日期与窗口识别
# ---------------------------------------------------------------------------
_RANGE_MD_RE = re.compile(
    r"(?<![\d])(\d{1,2})[.\-/](\d{1,2})\s*[~～至]\s*(\d{1,2})[.\-/](\d{1,2})(?![\d])"
)
_SINGLE_MD_RE = re.compile(r"(?<![\d])(\d{1,2})[.\-/](\d{1,2})(?![\d])")
_FULL_RANGE_RE = re.compile(
    r"(?<![\d])(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})\s*[~～至]\s*(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})(?![\d])"
)
_SINGLE_FULL_RE = re.compile(r"(?<![\d])(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})(?![\d])")


def _safe_date(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_filename_date_candidates(filename: str, ref_day: date) -> Optional[Dict[str, Any]]:
    """从文件名解析日期候选（不套当年）：完整日期优先，其次 M.D~M.D，再单日 M.D。"""
    name = str(filename or "")
    m = _FULL_RANGE_RE.search(name)
    if m:
        start = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        end = _safe_date(int(m.group(4)), int(m.group(5)), int(m.group(6)))
        if start and end:
            return {
                "candidates": [_candidate(start, end)],
                "needs_confirm": False,
                "match_type": "full_range",
            }
    m = _RANGE_MD_RE.search(name)
    if m:
        m1, d1, m2, d2 = (int(m.group(i)) for i in range(1, 5))
        cands: List[Dict[str, Any]] = []
        cross_year = (m1, d1) > (m2, d2)
        for year in (ref_day.year - 1, ref_day.year):
            s = _safe_date(year, m1, d1)
            e = _safe_date(year + 1 if cross_year else year, m2, d2)
            if s and e and s <= e:
                cands.append(_candidate(s, e))
        if cands:
            cands.sort(key=lambda c: abs((date.fromisoformat(c["end_day"]) - ref_day).days))
            return {
                "candidates": cands,
                "needs_confirm": bool(cross_year),
                "match_type": "md_range",
            }
    m = _SINGLE_FULL_RE.search(name)
    if m:
        d = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d:
            return {
                "candidates": [_candidate(d, d)],
                "needs_confirm": False,
                "match_type": "full_single",
            }
    m = _SINGLE_MD_RE.search(name)
    if m:
        m1, d1 = int(m.group(1)), int(m.group(2))
        cands = []
        for year in (ref_day.year - 1, ref_day.year):
            d = _safe_date(year, m1, d1)
            if d:
                cands.append(_candidate(d, d))
        if cands:
            cands.sort(key=lambda c: abs((date.fromisoformat(c["end_day"]) - ref_day).days))
            return {"candidates": cands, "needs_confirm": True, "match_type": "md_single"}
    return None


def _candidate(start: date, end: date) -> Dict[str, Any]:
    return {
        "start_day": start.isoformat(),
        "end_day": end.isoformat(),
        "days": 1 + (end - start).days,
    }


def _day_range_payload(start_day: Optional[str], end_day: Optional[str]) -> Dict[str, Any]:
    if start_day and end_day:
        return {
            "start_day": start_day,
            "end_day": end_day,
            "days": common.days_inclusive(start_day, end_day),
        }
    return {"start_day": None, "end_day": None, "days": None}


def resolve_ads_day_range(
    phase_a: Dict[str, Any],
    filename: str,
    options: Dict[str, Any],
    ref_day: date,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """返回 (day_range 字段, warnings, errors)，并记录阻断原因。"""
    warnings: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []
    sheet = phase_a.get("sheet_name")

    # 1) 用户显式指定（PATCH day_range）
    user_range = options.get("day_range") or None
    if user_range and (user_range.get("start_day") or user_range.get("end_day")):
        start_day = common.validate_iso_day(user_range.get("start_day"))
        end_day = common.validate_iso_day(user_range.get("end_day") or user_range.get("start_day"))
        if not start_day or not end_day:
            errors.append(
                common.make_issue(
                    "DATE_INVALID",
                    "人工填写的起止日期格式不正确（需为 YYYY-MM-DD）。",
                    "请填写合法的开始日期和截止日期。",
                    field="日期",
                )
            )
            return (
                {
                    **_day_range_payload(None, None),
                    "date_source": "user",
                    "confidence": "needs_confirm",
                    "candidates": [],
                    "needs_confirm": True,
                },
                warnings,
                errors,
            )
        if start_day > end_day:
            errors.append(
                common.make_issue(
                    "DATE_RANGE_INVALID",
                    f"开始日期 {start_day} 晚于截止日期 {end_day}。",
                    "请调整起止日期，使开始日期不晚于截止日期。",
                    field="日期",
                )
            )
            return (
                {
                    **_day_range_payload(start_day, end_day),
                    "date_source": "user",
                    "confidence": "needs_confirm",
                    "candidates": [],
                    "needs_confirm": True,
                },
                warnings,
                errors,
            )
        return (
            {
                **_day_range_payload(start_day, end_day),
                "date_source": "user",
                "confidence": "confirmed",
                "candidates": [{"start_day": start_day, "end_day": end_day, "days": common.days_inclusive(start_day, end_day)}],
                "needs_confirm": False,
            },
            warnings,
            errors,
        )

    # 2) 表内元数据
    meta = phase_a.get("metadata_date") or {}
    errors.extend(meta.get("errors") or [])
    meta_candidates: List[Dict[str, Any]] = []
    for pair in meta.get("pairs") or []:
        s_raw, e_raw = pair
        s_day = s_raw if isinstance(s_raw, date) else date.fromisoformat(str(s_raw))
        e_day = e_raw if isinstance(e_raw, date) else date.fromisoformat(str(e_raw))
        meta_candidates.append(_candidate(s_day, e_day))
    confirm_year = options.get("confirm_year")
    if meta_candidates:
        chosen = meta_candidates[0]
        if confirm_year is not None:
            matched = [c for c in meta_candidates if date.fromisoformat(c["end_day"]).year == int(confirm_year)]
            if not matched:
                errors.append(
                    common.make_issue(
                        "DATE_YEAR_INVALID",
                        f"所选年份 {confirm_year} 与表内报告日期候选不匹配。",
                        "请选择候选列表中列出的年份。",
                        field="日期",
                    )
                )
            else:
                chosen = matched[0]
                return (
                    {
                        **chosen,
                        "date_source": "user",
                        "confidence": "confirmed",
                        "candidates": meta_candidates,
                        "needs_confirm": False,
                    },
                    warnings,
                    errors,
                )
        needs_confirm = bool(meta.get("needs_confirm"))
        if needs_confirm:
            warnings.append(
                common.make_issue(
                    "DATE_METADATA_CONFLICT",
                    "表内报告日期存在多个不同取值，需确认采用哪一段起止日期。",
                    "请在预览中确认或修改起止日期。",
                    sheet=sheet,
                    field="日期",
                )
            )
        confidence = "needs_confirm" if needs_confirm else "confirmed"
        if not needs_confirm:
            return (
                {
                    **chosen,
                    "date_source": "metadata",
                    "confidence": confidence,
                    "candidates": meta_candidates,
                    "needs_confirm": False,
                },
                warnings,
                errors,
            )
        # 需要确认年份/多候选：支持 confirm_year 选择候选
        if confirm_year is not None:
            matched = [c for c in meta_candidates if date.fromisoformat(c["end_day"]).year == int(confirm_year)]
            if matched:
                return (
                    {
                        **matched[0],
                        "date_source": "user",
                        "confidence": "confirmed",
                        "candidates": meta_candidates,
                        "needs_confirm": False,
                    },
                    warnings,
                    errors,
                )
        return (
            {
                **chosen,
                "date_source": "metadata",
                "confidence": "needs_confirm",
                "candidates": meta_candidates,
                "needs_confirm": True,
            },
            warnings,
            errors,
        )

    # 3) 文件名候选
    parsed = parse_filename_date_candidates(filename, ref_day)
    if parsed and parsed["candidates"]:
        candidates = parsed["candidates"]
        chosen = candidates[0]
        if parsed["needs_confirm"]:
            if confirm_year is not None:
                matched = [c for c in candidates if date.fromisoformat(c["end_day"]).year == int(confirm_year)]
                if not matched:
                    errors.append(
                        common.make_issue(
                            "DATE_YEAR_INVALID",
                            f"所选年份 {confirm_year} 不在文件名日期候选中。",
                            "可选截止年份：" + "、".join(sorted({str(date.fromisoformat(c["end_day"]).year) for c in candidates})),
                            field="日期",
                            value=str(confirm_year),
                        )
                    )
                    return (
                        {
                            **chosen,
                            "date_source": "filename",
                            "confidence": "needs_confirm",
                            "candidates": candidates,
                            "needs_confirm": True,
                        },
                        warnings,
                        errors,
                    )
                chosen = matched[0]
                return (
                    {
                        **chosen,
                        "date_source": "user",
                        "confidence": "confirmed",
                        "candidates": candidates,
                        "needs_confirm": False,
                    },
                    warnings,
                    errors,
                )
            warnings.append(
                common.make_issue(
                    "DATE_NEEDS_CONFIRM",
                    f"从文件名识别到跨年日期候选 {candidates[0]['start_day']} ~ {candidates[0]['end_day']}，需确认年份。",
                    "请在预览中确认截止年份或直接填写起止日期。",
                    sheet=sheet,
                    field="日期",
                )
            )
            return (
                {
                    **chosen,
                    "date_source": "filename",
                    "confidence": "needs_confirm",
                    "candidates": candidates,
                    "needs_confirm": True,
                },
                warnings,
                errors,
            )
        return (
            {
                **chosen,
                "date_source": "filename",
                "confidence": "confirmed",
                "candidates": candidates,
                "needs_confirm": False,
            },
            warnings,
            errors,
        )

    # 4) 无法识别
    errors.append(
        common.make_issue(
            "DATE_MISSING",
            "未能从报表或文件名识别报告日期，且不得用活动开始日期或导入日期替代。",
            "请在预览中人工填写报表起止日期。",
            sheet=sheet,
            field="日期",
        )
    )
    return (
        {
            **_day_range_payload(None, None),
            "date_source": "none",
            "confidence": "needs_confirm",
            "candidates": [],
            "needs_confirm": True,
        },
        warnings,
        errors,
    )


# ---------------------------------------------------------------------------
# 产品代码解析
# ---------------------------------------------------------------------------
def parse_product_from_campaign_name(
    campaign_name: Optional[str], settings: Dict[str, Any]
) -> Tuple[Optional[str], Optional[str], str]:
    """返回 (产品代码, 依据, 原始段文本)；解析失败返回 (None, None, raw_segment)。"""
    if not campaign_name or not str(campaign_name).strip():
        return None, None, ""
    name = str(campaign_name).strip()
    sep = str(settings.get("product_code.separator") or "-")
    try:
        seg = int(settings.get("product_code.segment_index") or 4)
    except (TypeError, ValueError):
        seg = 4
    legacy_enabled = bool(settings.get("product_code.legacy_mapping_enabled", False))
    parts = [p.strip() for p in name.split(sep)] if sep else [name]
    raw_segment = parts[seg - 1] if 1 <= seg <= len(parts) else ""
    if legacy_enabled:
        code = v33.legacy_parse_product_code(name, sep, seg)
        if code:
            return code, "旧配置解析", raw_segment
        return None, None, raw_segment
    if 1 <= seg <= len(parts):
        candidate = parts[seg - 1].strip()
        if _valid_product_code(candidate):
            return candidate, "新命名第4段" if seg == 4 else f"新命名第{seg}段", raw_segment
    return None, None, raw_segment


def _valid_product_code(text: str) -> bool:
    if not text or len(text) > 64:
        return False
    if re.search(r"\s", text):
        return False
    return bool(re.search(r"[A-Za-z0-9]", text)) and bool(re.match(r"^[A-Za-z0-9][A-Za-z0-9._]*$", text))


def _classify_target_kind(expression: Optional[str]) -> Optional[str]:
    if not expression:
        return None
    expr = str(expression).strip()
    low = expr.lower()
    if low in _AUTO_TARGET_KINDS:
        return low
    if "asin=" in low or _ASIN_RE.search(expr):
        return "ASIN"
    if "category" in low or "类目" in expr:
        return "类目"
    return "其他"


def process_ads(
    phase_a: Dict[str, Any],
    raw_rows: List[Dict[str, Any]],
    options: Dict[str, Any],
    settings: Dict[str, Any],
    *,
    ref_day: date,
    existing_scope_currency: Optional[Dict[str, str]] = None,
    stage_progress: Optional[Callable[[int], None]] = None,
) -> Dict[str, Any]:
    """阶段 B：按预览选项生成产品拆分后的行、摘要与警告/错误。"""
    target = dict(options.get("target") or {})
    target.setdefault("store", "")
    target.setdefault("market", "")
    target.setdefault("product", "")
    target.setdefault("currency", "")
    target.setdefault("tz", "")
    attribution = (target.get("attribution") or "").strip()
    coverage = str(options.get("coverage") or "full").strip() or "full"
    drop_rows = {int(r) for r in (options.get("drop_rows") or [])}
    product_mapping = {str(k): str(v) for k, v in (options.get("product_mapping") or {}).items()}

    warnings: List[Dict[str, Any]] = list(phase_a.get("base_warnings") or [])
    errors: List[Dict[str, Any]] = list(phase_a.get("fatal_errors") or [])
    sheet = phase_a.get("sheet_name")
    mapping = phase_a.get("mapping") or {}
    id_cols_present = {
        "keyword_id": "keyword_id" in (mapping.get("headers") or {}),
        "targeting_id": "targeting_id" in (mapping.get("headers") or {}),
        "ad_id": "ad_id" in (mapping.get("headers") or {}),
        "campaign_id": "campaign_id" in (mapping.get("headers") or {}),
        "group_id": "group_id" in (mapping.get("headers") or {}),
    }
    # 日期窗口
    day_range, date_warnings, date_errors = resolve_ads_day_range(phase_a, options.get("filename", ""), options, ref_day)
    warnings.extend(date_warnings)
    errors.extend(date_errors)

    if not attribution:
        attribution = "unknown"
        warnings.append(
            common.make_issue(
                "ATTRIBUTION_UNKNOWN",
                "未提供归因口径，已记为 unknown（待核），不猜测归因窗口。",
                "请在预览中填写归因口径（如 7d）后再确认。",
                field="attribution",
            )
        )

    # 若存在 fatal 错误（文件/表头），直接返回空结果
    if phase_a.get("fatal_errors"):
        return {
            "rows": [],
            "products": [],
            "summary": {
                "data_rows": 0,
                "entity_counts": _empty_entity_counts(),
                "unknown_product_rows": 0,
                "day_range": day_range,
                "warnings": warnings,
                "errors": errors,
                "product_conflicts": [],
            },
            "product_conflicts": [],
            "day_range": day_range,
            "warnings": warnings,
            "errors": errors,
            "corrections": [],
            "error_rows": [],
            "processed": 0,
        }

    # 预处理：实体/ID 列对应、campaign 名称与组 SKU 映射
    kept_raw: List[Dict[str, Any]] = []
    empty_entity_rows: List[int] = []
    unknown_entity_rows: List[int] = []
    numeric_id_rows: List[Dict[str, Any]] = []
    field_errors: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    missing_id_rows: Dict[str, List[int]] = defaultdict(list)

    campaign_names: Dict[str, str] = {}
    group_campaign: Dict[str, str] = {}
    group_skus: Dict[str, List[str]] = defaultdict(list)
    campaign_skus: Dict[str, List[str]] = defaultdict(list)
    for row in raw_rows:
        cid = row.get("campaign_id")
        cname = row.get("campaign_name") or row.get("campaign_name_ref")
        if cid and cname and cid not in campaign_names:
            campaign_names[cid] = cname
        gid = row.get("group_id")
        if gid and cid:
            group_campaign.setdefault(gid, cid)
    for row in raw_rows:
        entity = row.get("entity")
        sku_text = row.get("sku")
        if entity == "商品广告" and sku_text:
            gid = row.get("group_id")
            cid = row.get("campaign_id")
            for part in str(sku_text).split("|"):
                token = part.strip()
                if not token:
                    continue
                if gid:
                    group_skus[gid].append(token)
                if cid:
                    campaign_skus[cid].append(token)

    # 逐行解析与产品归属
    parsed_rows: List[Dict[str, Any]] = []
    conflict_counter: Counter = Counter()
    corrections: Counter = Counter()
    basis_counts: Counter = Counter()
    product_rows_counter: Counter = Counter()
    product_corrections: Dict[str, Counter] = defaultdict(Counter)
    product_basis: Dict[str, Counter] = defaultdict(Counter)
    processed_count = 0
    dropped_rows = 0
    valid_entities = set(KNOWN_ENTITIES)

    for row in raw_rows:
        rn = int(row["src_row"])
        if rn in drop_rows:
            dropped_rows += 1
            continue
        entity = row.get("entity")
        if not entity:
            empty_entity_rows.append(rn)
            entity_stored = common.UNKNOWN_PRODUCT
            entity_category = ENTITY_OTHER
        elif entity in valid_entities:
            entity_stored = entity
            entity_category = entity
        else:
            unknown_entity_rows.append(rn)
            entity_stored = entity
            entity_category = ENTITY_OTHER
        cid = row.get("campaign_id")
        gid = row.get("group_id")
        cname = row.get("campaign_name") or row.get("campaign_name_ref")
        if not cname and cid:
            cname = campaign_names.get(cid)
        if not cname and gid:
            cname = campaign_names.get(group_campaign.get(gid, ""))
        product_from_name, basis, raw_segment = parse_product_from_campaign_name(cname, settings)
        final_product: Optional[str] = None
        final_basis: Optional[str] = None
        original_value: Any = product_from_name if product_from_name is not None else (raw_segment or "")
        correction_from = None

        if product_from_name is not None and product_from_name in product_mapping:
            mapped = product_mapping[product_from_name]
            new_code = mapped if mapped.strip() else common.UNKNOWN_PRODUCT
            if new_code != product_from_name:
                final_product = new_code
                final_basis = "映射表"
                correction_from = product_from_name
            else:
                final_product = product_from_name
                final_basis = basis
        elif product_from_name is not None:
            final_product = product_from_name
            final_basis = basis
        else:
            sku_source = None
            if entity == "商品广告":
                sku_source = row.get("sku")
            elif entity in ("关键词", "商品定向"):
                sku_source = "|".join(sorted(set(group_skus.get(gid, [])))) if gid else None
            elif entity == "广告组":
                sku_source = "|".join(sorted(set(group_skus.get(gid, [])))) if gid else None
            elif entity == "广告活动":
                sku_source = "|".join(sorted(set(campaign_skus.get(cid, [])))) if cid else None
            sku_code = None
            if bool(settings.get("product_code.sku_fallback", True)) and sku_source:
                sku_code = v33.sku_majority_code(sku_source)
            if sku_code:
                final_product = sku_code
                final_basis = "SKU前缀严格多数"
                correction_from = raw_segment or ""
            else:
                final_product = common.UNKNOWN_PRODUCT
                final_basis = "未识别"

        # 冲突检测：新命名解析成功时，若 SKU 前缀严格多数指向不同产品则单列（不改变归属）
        if product_from_name is not None and not (product_from_name in product_mapping):
            sku_source = None
            if entity == "商品广告":
                sku_source = row.get("sku")
            elif entity in ("关键词", "商品定向", "广告组"):
                sku_source = "|".join(sorted(set(group_skus.get(gid, [])))) if gid else None
            elif entity == "广告活动":
                sku_source = "|".join(sorted(set(campaign_skus.get(cid, [])))) if cid else None
            if sku_source:
                sku_code = v33.sku_majority_code(sku_source)
                if sku_code and sku_code != product_from_name:
                    key = (cid or "", product_from_name, sku_code, cname or "")
                    conflict_counter[key] += 1

        product_rows_counter[final_product] += 1
        product_basis[final_product][final_basis or "未识别"] += 1
        if correction_from is not None:
            corrections[(str(correction_from), final_product, final_basis or "")] += 1
            product_corrections[final_product][(str(correction_from), final_basis or "")] += 1

        # 目标 ID 与实体相关字段
        target_id_raw: Any = None
        if entity == "关键词":
            target_id_raw = row.get("keyword_id_raw")
        elif entity == "商品定向":
            target_id_raw = row.get("targeting_id_raw")
        elif entity == "商品广告":
            target_id_raw = row.get("ad_id_raw")
        elif entity == "广告组":
            target_id_raw = gid
        elif entity == "广告活动":
            target_id_raw = cid
        target_id, target_id_numeric = common.as_id_text(target_id_raw)
        campaign_id_text, cid_numeric = common.as_id_text(row.get("campaign_id"))
        group_id_text, gid_numeric = common.as_id_text(row.get("group_id"))
        if target_id_numeric and target_id_raw is not None:
            numeric_id_rows.append({"row": rn, "entity": entity_stored, "field": "目标编号"})
        if cid_numeric and row.get("campaign_id") is not None:
            numeric_id_rows.append({"row": rn, "entity": entity_stored, "field": "广告活动编号"})
        if gid_numeric and row.get("group_id") is not None:
            numeric_id_rows.append({"row": rn, "entity": entity_stored, "field": "广告组编号"})
        if entity in valid_entities and target_id is None:
            missing_id_rows[entity].append(rn)

        # 关键词/定向文本
        raw_term = None
        term = None
        target_kind = None
        match_type = row.get("match_type")
        if entity_stored == "关键词":
            raw_term = common.as_text(row.get("keyword_text"))
            term = common.normalize_term(raw_term) if raw_term else None
        elif entity_stored == "商品定向":
            expr = common.as_text(row.get("targeting_expression"))
            raw_term = expr
            target_kind = _classify_target_kind(expr)
            if expr in _AUTO_TARGET_KINDS:
                match_type = match_type or None
        else:
            # 非关键词/定向实体：保留源文本到 raw_term（若有），不参与关键词汇总
            maybe_text = common.as_text(row.get("keyword_text"))
            raw_term = maybe_text if maybe_text else None
            if entity_stored == "商品广告":
                expr = common.as_text(row.get("targeting_expression"))
                target_kind = _classify_target_kind(expr) if expr else None

        # 数值字段
        impressions, r = common.parse_int(row.get("impressions"))
        _collect_field_error(field_errors, "展示量", rn, row.get("impressions"), r)
        clicks, r = common.parse_int(row.get("clicks"))
        _collect_field_error(field_errors, "点击量", rn, row.get("clicks"), r)
        spend_u, r = common.parse_money_u(row.get("spend"))
        _collect_field_error(field_errors, "花费", rn, row.get("spend"), r)
        sales_u, r = common.parse_money_u(row.get("sales"))
        _collect_field_error(field_errors, "销售额", rn, row.get("sales"), r)
        orders, r = common.parse_int(row.get("orders"))
        _collect_field_error(field_errors, "订单数", rn, row.get("orders"), r)
        bid_u, r = common.parse_money_u(row.get("bid"))
        _collect_field_error(field_errors, "竞价", rn, row.get("bid"), r)
        if bid_u is not None and bid_u < 0:
            bid_u = None

        sku_text = row.get("sku")
        sku_list = [p.strip() for p in str(sku_text).split("|") if p.strip()] if sku_text else []

        if entity_stored == "关键词":
            target_name = raw_term
        elif entity_stored == "商品定向":
            target_name = row.get("targeting_name") or raw_term
        elif entity_stored == "商品广告":
            target_name = row.get("asin") or row.get("sku")
        elif entity_stored == "广告组":
            target_name = row.get("group_name")
        elif entity_stored == "广告活动":
            target_name = cname
        else:
            target_name = row.get("targeting_name") or raw_term

        parsed_row = {
            "src_row": rn,
            "entity": entity_stored,
            "entity_category": entity_category,
            "campaign_id": campaign_id_text,
            "campaign_name": cname,
            "group_id": group_id_text,
            "group_name": row.get("group_name"),
            "target_id": target_id,
            "target_name": target_name,
            "sku": sku_text,
            "sku_list_json": json.dumps(sku_list, ensure_ascii=False),
            "asin": row.get("asin"),
            "raw_term": raw_term,
            "term": term,
            "match_type": match_type if entity_stored == "关键词" else (match_type if entity_stored == "商品定向" and target_kind in _AUTO_TARGET_KINDS else None),
            "target_kind": target_kind,
            "state": row.get("state"),
            "bid_u": bid_u,
            "impressions": impressions,
            "clicks": clicks,
            "spend_u": spend_u,
            "sales_u": sales_u,
            "orders": orders,
            "raw_json": json.dumps(row.get("raw_json") or {}, ensure_ascii=False),
            "product_code": final_product,
            "product_basis": final_basis,
        }
        parsed_rows.append(parsed_row)
        processed_count += 1
        if stage_progress is not None and processed_count % 200 == 0:
            stage_progress(processed_count)

    # 组装警告
    if empty_entity_rows:
        warnings.append(
            common.make_issue(
                "EMPTY_ENTITY",
                f"有 {len(empty_entity_rows)} 行缺少实体层级，已保留原行并归入「其他/未识别」，不参与汇总。",
                "请核对源文件第 1 行表头与数据是否错位。",
                sheet=sheet,
                rows=empty_entity_rows[:_MAX_ROW_LIST],
            )
        )
    if unknown_entity_rows:
        warnings.append(
            common.make_issue(
                "UNKNOWN_ENTITY",
                f"有 {len(unknown_entity_rows)} 行实体类型不在已知层级中，已保留原行并归入「其他/未识别」，不参与汇总。",
                "如需汇总，请确认实体层级文字是否为 广告活动/广告组/商品广告/关键词/商品定向。",
                sheet=sheet,
                rows=unknown_entity_rows[:_MAX_ROW_LIST],
            )
        )
    if numeric_id_rows:
        warnings.append(
            common.make_issue(
                "NUMERIC_ID_FORMAT",
                f"有 {len(numeric_id_rows)} 处编号在源文件中为数值格式，可能已丢失前导零或精度。",
                "请将编号列设为文本格式后重新导出，避免编号匹配异常。",
                sheet=sheet,
                rows=[item["row"] for item in numeric_id_rows[:_MAX_ROW_LIST]],
            )
        )
    for entity_name, rows in missing_id_rows.items():
        if not rows:
            continue
        field_label = ID_FIELD_BY_ENTITY.get(entity_name, ("target_id", "目标编号"))[1]
        missing_header = not id_cols_present.get(ID_FIELD_BY_ENTITY.get(entity_name, ("", ""))[0], False)
        message = (
            f"{entity_name}有 {len(rows)} 行缺少{field_label}（表头缺失或单元格为空），已保留空值。"
            if missing_header
            else f"{entity_name}有 {len(rows)} 行缺少{field_label}（单元格为空），已保留空值。"
        )
        warnings.append(
            common.make_issue(
                "MISSING_TARGET_ID",
                message,
                "请确认报表是否包含实体编号列，或在源文件中补齐编号。",
                sheet=sheet,
                field=field_label,
                rows=rows[:_MAX_ROW_LIST],
            )
        )
    for label, items in field_errors.items():
        if not items:
            continue
        warnings.append(
            common.make_issue(
                "FIELD_PARSE_ERROR",
                f"「{label}」列有 {len(items)} 行无法解析为数值，已记为空（不按 0 处理）。",
                "请核对源文件对应单元格是否为数值格式；必要时在 Excel 中修正后重新导出。",
                sheet=sheet,
                field=label,
                rows=[item["row"] for item in items[:_MAX_ROW_LIST]],
                values=[item["value"] for item in items[:10]],
            )
        )

    # 重复实体 ID 检测
    dup_map: Dict[Tuple[str, str], List[int]] = defaultdict(list)
    for row in parsed_rows:
        if row["target_id"] is not None and row["entity"] in KNOWN_ENTITIES:
            dup_map[(row["entity"], row["target_id"])].append(row["src_row"])
    for (entity_name, target_id), rows in dup_map.items():
        if len(rows) > 1:
            warnings.append(
                common.make_issue(
                    "DUPLICATE_ENTITY_ID",
                    f"{entity_name}编号「{target_id}」重复出现 {len(rows)} 次（第 {'、'.join(map(str, rows[:_MAX_ROW_LIST]))} 行）。",
                    "请核对是否为重复行或编号缺失；所有原行已保留，未静默去重。",
                    sheet=sheet,
                    entity=entity_name,
                    value=target_id,
                    rows=rows[:_MAX_ROW_LIST],
                )
            )

    # 产品冲突
    product_conflicts: List[Dict[str, Any]] = []
    for (cid, parsed_code, sku_code, cname), count in sorted(conflict_counter.items()):
        product_conflicts.append(
            {
                "campaign_id": cid or None,
                "campaign_name": cname or None,
                "parsed_product": parsed_code,
                "sku_product": sku_code,
                "rows": count,
                "resolution": "按新命名第4段优先，未改为 SKU 前缀产品",
            }
        )
    if product_conflicts:
        warnings.append(
            common.make_issue(
                "PRODUCT_CONFLICT",
                f"有 {len(product_conflicts)} 个广告活动的新命名解析产品与 SKU 前缀多数派不一致（共 {sum(c['rows'] for c in product_conflicts)} 行），已按新命名解析归属并单列冲突。",
                "请核对活动命名或 SKU 前缀；如需改为其他产品，可在预览中设置产品代码映射。",
                sheet=sheet,
                conflicts=product_conflicts,
            )
        )
    if product_rows_counter.get(common.UNKNOWN_PRODUCT, 0):
        warnings.append(
            common.make_issue(
                "UNKNOWN_PRODUCT",
                f"有 {product_rows_counter[common.UNKNOWN_PRODUCT]} 行无法识别产品代码，已归入隔离范围「未识别」，不并入任何真实产品。",
                "请检查活动名称第 4 段或广告组 SKU 前缀，或设置产品代码映射。",
                sheet=sheet,
                product=common.UNKNOWN_PRODUCT,
            )
        )
    # 币种/目标确认
    store = str(target.get("store") or "").strip()
    market = str(target.get("market") or "").strip()
    currency = str(target.get("currency") or "").strip()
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
    else:
        for prod in sorted(product_rows_counter):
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

    products: List[Dict[str, Any]] = []
    ordered_products = sorted(
        product_rows_counter.keys(), key=lambda p: (p == common.UNKNOWN_PRODUCT, -product_rows_counter[p], p)
    )
    total_corrected = sum(corrections.values())
    for prod in ordered_products:
        corr_items = []
        for (cfrom, cbasis), count in sorted(product_corrections.get(prod, {}).items()):
            corr_items.append({"from": cfrom, "to": prod, "basis": cbasis, "rows": count})
        corrected_rows = sum(item["rows"] for item in corr_items)
        products.append(
            {
                "product_code": prod,
                "rows": int(product_rows_counter[prod]),
                "corrected_rows": int(corrected_rows),
                "corrections": corr_items,
                "basis_counts": dict(product_basis.get(prod, {})),
            }
        )

    entity_counts = _empty_entity_counts()
    for row in parsed_rows:
        cat = row["entity_category"]
        entity_counts[cat] = entity_counts.get(cat, 0) + 1

    summary = {
        "data_rows": len(parsed_rows),
        "entity_counts": entity_counts,
        "unknown_product_rows": int(product_rows_counter.get(common.UNKNOWN_PRODUCT, 0)),
        "day_range": day_range,
        "warnings": warnings,
        "errors": errors,
        "product_conflicts": product_conflicts,
        "dropped_rows": dropped_rows,
        "total_corrections": int(total_corrected),
        "attribution": attribution,
        "coverage": coverage,
    }
    return {
        "rows": parsed_rows,
        "products": products,
        "summary": summary,
        "product_conflicts": product_conflicts,
        "day_range": day_range,
        "warnings": warnings,
        "errors": errors,
        "corrections": [
            {"from": cfrom, "to": to, "basis": cbasis, "rows": n}
            for (cfrom, to, cbasis), n in sorted(corrections.items())
        ],
        "error_rows": [],
        "processed": len(parsed_rows),
    }


def _collect_field_error(
    field_errors: Dict[str, List[Dict[str, Any]]], label: str, rn: int, raw: Any, reason: Optional[str]
) -> None:
    if reason == "invalid":
        field_errors[label].append({"row": rn, "value": common.json_safe(raw)})


def _empty_entity_counts() -> Dict[str, int]:
    counts = {name: 0 for name in KNOWN_ENTITIES}
    counts[ENTITY_OTHER] = 0
    return counts


__all__ = [
    "KNOWN_ENTITIES",
    "ENTITY_OTHER",
    "ADS_FIELD_ALIASES",
    "extract_ads",
    "process_ads",
    "resolve_ads_day_range",
    "parse_filename_date_candidates",
    "parse_product_from_campaign_name",
    "detect_standard_upload",
]
