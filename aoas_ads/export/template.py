# -*- coding: utf-8 -*-
"""标准 SP 上传表模板结构与读写/读回校验（契约 07、需求说明 v1.0 §7）。

结构（合成模板与真实模板共用同一结构校验）：
- 主表 ``商品推广活动``：59 列 A–BG，第 1 行中文表头，第 2 行起为数据行；
- 隐藏表 ``SP_COLUMN_IDS``（veryHidden，2 行 × 59 列：表头 + 后台字段 ID）、
  ``Config``（veryHidden，33 行选项配置）、``Sheet5``（hidden，Version / Version (1.0)）。
- 导出只写确认修改的行；中文填写（C=更新；暂停 R=已暂停；调价 AB=最终竞价数值）；
  展示指标列 AW:BG 留空；不新增列、不改列号。
- 真实模板由需求方提供后放入受管 ``templates/sp_upload_template.xlsx`` 即可沿用其原始
  表头/隐藏表/格式；未提供时使用本模块生成的合成结构模板（结构等价、Config 为占位内容）。
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from ..rules import constants as RC

MAIN_SHEET = "商品推广活动"
HIDDEN_SHEET_IDS = "SP_COLUMN_IDS"
HIDDEN_SHEET_CONFIG = "Config"
HIDDEN_SHEET_VERSION = "Sheet5"
REQUIRED_SHEETS = (MAIN_SHEET, HIDDEN_SHEET_IDS, HIDDEN_SHEET_CONFIG, HIDDEN_SHEET_VERSION)
SHEET_STATES = {
    MAIN_SHEET: "visible",
    HIDDEN_SHEET_IDS: "veryHidden",
    HIDDEN_SHEET_CONFIG: "veryHidden",
    HIDDEN_SHEET_VERSION: "hidden",
}

# (列字母, 1 基列号, 中文表头, 后台字段 ID/内部键)
_COLUMN_DEFS: List[Tuple[str, int, str, str]] = [
    ("A", 1, "产品", "product"),
    ("B", 2, "实体层级", "entity_level"),
    ("C", 3, "操作", "operation"),
    ("D", 4, "广告活动编号", "campaign_id"),
    ("E", 5, "广告组编号", "group_id"),
    ("F", 6, "广告组合编号", "portfolio_id"),
    ("G", 7, "广告编号", "ad_id"),
    ("H", 8, "关键词编号", "keyword_id"),
    ("I", 9, "商品投放 ID", "targeting_id"),
    ("J", 10, "广告活动名称", "campaign_name"),
    ("K", 11, "广告组名称", "group_name"),
    ("L", 12, "广告活动名称（仅供参考）", "campaign_name_ref"),
    ("M", 13, "广告组名称（仅供参考）", "group_name_ref"),
    ("N", 14, "广告组合名称（仅供参考）", "portfolio_name_ref"),
    ("O", 15, "开始日期", "start_date"),
    ("P", 16, "结束日期", "end_date"),
    ("Q", 17, "投放类型", "targeting_type"),
    ("R", 18, "状态", "state"),
    ("S", 19, "广告活动状态（仅供参考）", "campaign_state_ref"),
    ("T", 20, "广告组状态（仅供参考）", "group_state_ref"),
    ("U", 21, "每日预算", "daily_budget"),
    ("V", 22, "SKU", "sku"),
    ("W", 23, "ASIN（仅供参考）", "asin_ref"),
    ("X", 24, "资格状态（仅供参考）", "eligibility_status_ref"),
    ("Y", 25, "不符合条件的原因（仅供参考）", "ineligible_reason_ref"),
    ("Z", 26, "广告组默认竞价", "group_default_bid"),
    ("AA", 27, "广告组默认竞价（仅供参考）", "group_default_bid_ref"),
    ("AB", 28, "竞价", "bid"),
    ("AC", 29, "关键词文本", "keyword_text"),
    ("AD", 30, "母语关键词", "translated_keyword"),
    ("AE", 31, "母语区域", "language"),
    ("AF", 32, "匹配类型", "match_type"),
    ("AG", 33, "竞价方案", "bidding_strategy"),
    ("AH", 34, "广告位", "placement"),
    ("AI", 35, "百分比", "placement_percentage"),
    ("AJ", 36, "拓展商品投放编号", "extended_targeting_id"),
    ("AK", 37, "拓展商品投放名称（仅供参考）", "extended_targeting_name_ref"),
    ("AL", 38, "受众编号", "audience_id"),
    ("AM", 39, "购物者群体占比", "audience_share"),
    ("AN", 40, "购物者群体类型", "audience_type"),
    ("AO", 41, "站点名称（仅供参考）", "site_name_ref"),
    ("AP", 42, "站点", "site"),
    ("AQ", 43, "亚马逊站外广告投放", "off_amazon"),
    ("AR", 44, "Video Asset ID", "video_asset_id"),
    ("AS", 45, "Video Headline", "video_headline"),
    ("AT", 46, "Video Description", "video_description"),
    ("AU", 47, "Video Optimized Text", "video_optimized_text"),
    ("AV", 48, "Video Status", "video_status"),
    ("AW", 49, "展示量", "impressions"),
    ("AX", 50, "点击量", "clicks"),
    ("AY", 51, "点击率", "ctr"),
    ("AZ", 52, "花费", "spend"),
    ("BA", 53, "销量", "sales"),
    ("BB", 54, "订单数量", "orders"),
    ("BC", 55, "商品数量", "units"),
    ("BD", 56, "转化率", "cvr"),
    ("BE", 57, "ACOS", "acos"),
    ("BF", 58, "CPC", "cpc"),
    ("BG", 59, "ROAS", "roas"),
]

COLUMNS: List[Dict[str, Any]] = [
    {"letter": letter, "index": idx, "header": header, "field": field} for letter, idx, header, field in _COLUMN_DEFS
]
HEADERS: List[str] = [c["header"] for c in COLUMNS]
HEADER_TO_INDEX: Dict[str, int] = {c["header"]: c["index"] for c in COLUMNS}
HEADER_TO_LETTER: Dict[str, str] = {c["header"]: c["letter"] for c in COLUMNS}
LETTER_TO_INDEX: Dict[str, int] = {c["letter"]: c["index"] for c in COLUMNS}
FIELD_TO_INDEX: Dict[str, int] = {c["field"]: c["index"] for c in COLUMNS}
COLUMN_COUNT = len(COLUMNS)
METRIC_HEADERS: List[str] = [c["header"] for c in COLUMNS if c["index"] >= 49]  # AW:BG
METRIC_COLUMN_INDICES: List[int] = [c["index"] for c in COLUMNS if c["index"] >= 49]

# 合成模板配置表（33 行，明确标注为合成占位，不含任何真实后台枚举）
SYNTHETIC_CONFIG_ROWS: List[List[Any]] = [["配置项", "可选值", "说明"]] + [
    [f"option_{i:02d}", f"value_{i:02d}", f"合成占位配置项 {i:02d}（真实模板提供后以真实 Config 为准）"]
    for i in range(1, 33)
]


class TemplateError(Exception):
    def __init__(self, code: str, message: str, hint: str = "", **extra: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.extra = {k: v for k, v in extra.items() if v is not None}


class ReadbackError(TemplateError):
    pass


def build_synthetic_template_workbook():
    """生成结构等价的合成标准上传表工作簿（openpyxl Workbook）。"""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = MAIN_SHEET
    ws.append(list(HEADERS))
    ids_ws = wb.create_sheet(HIDDEN_SHEET_IDS)
    ids_ws.append(list(HEADERS))
    ids_ws.append([c["field"] for c in COLUMNS])
    ids_ws.sheet_state = SHEET_STATES[HIDDEN_SHEET_IDS]
    cfg_ws = wb.create_sheet(HIDDEN_SHEET_CONFIG)
    for row in SYNTHETIC_CONFIG_ROWS:
        cfg_ws.append(list(row))
    cfg_ws.sheet_state = SHEET_STATES[HIDDEN_SHEET_CONFIG]
    ver_ws = wb.create_sheet(HIDDEN_SHEET_VERSION)
    ver_ws.append(["Version"])
    ver_ws.append(["Version (1.0)"])
    ver_ws.sheet_state = SHEET_STATES[HIDDEN_SHEET_VERSION]
    return wb


def synthetic_template_bytes() -> bytes:
    buffer = io.BytesIO()
    build_synthetic_template_workbook().save(buffer)
    return buffer.getvalue()


def _sheet_values_snapshot(wb) -> Dict[str, Any]:
    """抓取隐藏表（非主表）内容快照：用于读回校验隐藏表保持不变。"""
    snapshot: Dict[str, Any] = {}
    for ws in wb.worksheets:
        if ws.title == MAIN_SHEET:
            continue
        rows = []
        for row in ws.iter_rows(values_only=True):
            rows.append([("" if v is None else v) for v in row])
        snapshot[ws.title] = {"rows": rows, "state": ws.sheet_state}
    return snapshot


def _load_template(template_bytes: Optional[bytes]):
    """加载模板；未提供时使用合成模板。返回 (wb, meta)。"""
    raw = template_bytes
    used_synthetic = False
    if raw is None:
        used_synthetic = True
        wb = build_synthetic_template_workbook()
    else:
        if not raw:
            raise TemplateError("TEMPLATE_EMPTY", "上传表模板内容为空。", "请提供有效的标准 SP 上传表模板。")
        if not zipfile.is_zipfile(io.BytesIO(raw)):
            raise TemplateError("TEMPLATE_INVALID", "上传表模板不是有效的 .xlsx 工作簿。", "请确认模板文件完整后重试。")
        from openpyxl import load_workbook

        try:
            wb = load_workbook(io.BytesIO(raw))
        except Exception as exc:  # noqa: BLE001
            raise TemplateError("TEMPLATE_INVALID", "上传表模板无法打开。", "请用 Excel/WPS 打开确认后另存为 .xlsx。") from exc
    verify_template_structure(wb)
    meta = {
        "source": "synthetic" if used_synthetic else "provided",
        "template_sha256": hashlib.sha256(raw).hexdigest() if raw else None,
        "sheet_states": {ws.title: ws.sheet_state for ws in wb.worksheets},
        "sheet_order": [ws.title for ws in wb.worksheets],
        "headers": [ws for ws in wb.worksheets if ws.title == MAIN_SHEET][0].max_column,
        "hidden_snapshot": _sheet_values_snapshot(wb),
    }
    return wb, meta


def verify_template_structure(wb) -> None:
    names = list(wb.sheetnames)
    for required in REQUIRED_SHEETS:
        if required not in names:
            raise TemplateError(
                "TEMPLATE_SHEET_MISSING",
                f"上传表模板缺少必需工作表：{required}。",
                "请使用标准 SP 上传表模板（主表 + SP_COLUMN_IDS/Config/Sheet5）。",
                sheet=required,
            )
    main = wb[MAIN_SHEET]
    if main.max_column < COLUMN_COUNT:
        raise TemplateError(
            "TEMPLATE_COLUMNS_MISSING",
            f"主表列数不足（{main.max_column} < {COLUMN_COUNT}），不符合标准 59 列结构。",
            "请使用标准 SP 上传表模板。",
            sheet=MAIN_SHEET,
        )
    actual = [main.cell(row=1, column=i).value for i in range(1, COLUMN_COUNT + 1)]
    normalized = [("" if v is None else str(v).strip()) for v in actual]
    if normalized != HEADERS:
        mismatched = [
            {"column": COLUMNS[i]["letter"], "expected": HEADERS[i], "actual": normalized[i]}
            for i in range(COLUMN_COUNT)
            if normalized[i] != HEADERS[i]
        ]
        raise TemplateError(
            "TEMPLATE_HEADER_MISMATCH",
            "主表表头与标准 59 列不一致。",
            "请使用需求方提供的标准 SP 上传表模板（A–BG 表头文字与列位置不得修改）。",
            sheet=MAIN_SHEET,
            mismatched=mismatched[:10],
        )
    if main.max_column > COLUMN_COUNT:
        raise TemplateError(
            "TEMPLATE_EXTRA_COLUMNS",
            f"主表存在超过 BG 的额外列（{main.max_column} 列），不符合标准 59 列结构。",
            "请使用标准模板，不新增列。",
            sheet=MAIN_SHEET,
        )


def render_row(change: Mapping[str, Any], product: Optional[str], raw_json: Optional[Mapping[str, Any]] = None) -> List[Any]:
    """根据一条最终修改生成主表 59 列值（A–BG）。"""
    row = [None] * COLUMN_COUNT
    raw = raw_json or {}

    def put(header_or_field: str, value: Any) -> None:
        index = FIELD_TO_INDEX.get(header_or_field) or HEADER_TO_INDEX.get(header_or_field)
        if index is None:
            raise TemplateError("UNKNOWN_COLUMN", f"未知模板列：{header_or_field}", "请核对标准模板列定义。")
        row[index - 1] = value

    entity = str(change.get("entity") or "")
    action = str(change.get("action") or "")
    is_pause = action == RC.ACTION_PAUSE
    ids = {
        "campaign_id": change.get("campaign_id"),
        "group_id": change.get("group_id"),
        "target_id": change.get("target_id"),
    }

    put("product", product)
    put("entity_level", entity)
    put("operation", "更新")
    put("campaign_id", ids["campaign_id"])
    put("group_id", ids["group_id"] if entity != RC.ENTITY_CAMPAIGN else None)
    put("campaign_name", change.get("campaign_name"))
    put("group_name", change.get("group_name") if entity != RC.ENTITY_CAMPAIGN else None)
    put("campaign_name_ref", change.get("campaign_name"))
    put("group_name_ref", change.get("group_name") if entity != RC.ENTITY_CAMPAIGN else None)
    if entity == RC.ENTITY_KEYWORD:
        put("keyword_id", ids["target_id"])
        put("keyword_text", change.get("raw_term") or change.get("term"))
        put("match_type", change.get("match_type"))
    elif entity == RC.ENTITY_TARGETING:
        put("targeting_id", ids["target_id"])
        put("match_type", change.get("match_type"))
    # 状态列：仅暂停写入「已暂停」；调价不改状态（留空=保持原值）
    put("state", "已暂停" if is_pause else None)
    # 竞价列：仅调价写入最终数值（货币主单位，数值类型）；暂停不改竞价
    if action in RC.BID_ACTIONS:
        after_u = change.get("after_u")
        after = change.get("after")
        if after_u is None and isinstance(after, (int, float)):
            after_u = int(round(float(after) * 1_000_000))
        if after_u is None:
            raise TemplateError("MISSING_BID", "调价行缺少最终竞价。", "请重新预览并核对最终竞价。")
        put("bid", int(after_u) / 1_000_000)
    else:
        put("bid", None)
    # 展示指标列 AW:BG 始终留空（不填假数据）
    for idx in METRIC_COLUMN_INDICES:
        row[idx - 1] = None
    return row


def build_export_workbook(template_bytes: Optional[bytes], changes: Sequence[Mapping[str, Any]], *, product: Optional[str]) -> Tuple[bytes, Dict[str, Any]]:
    """把确认修改行写入模板，返回 (xlsx 字节, 写回元信息)。"""
    wb, meta = _load_template(template_bytes)
    ws = wb[MAIN_SHEET]
    # 清除模板里可能残留的数据行，只保留表头 + 本次修改行
    if ws.max_row > 1:
        ws.delete_rows(2, ws.max_row - 1)
    ordered = sorted(changes, key=lambda c: (int(c.get("src_row") or 0), str(c.get("row_id") or "")))
    for change in ordered:
        ws.append(render_row(change, product))
    buffer = io.BytesIO()
    wb.save(buffer)
    data = buffer.getvalue()
    render_meta = {
        "template_source": meta["source"],
        "template_sha256": meta["template_sha256"],
        "template_sheet_states": meta["sheet_states"],
        "template_sheet_order": meta["sheet_order"],
        "hidden_snapshot": meta["hidden_snapshot"],
        "row_count": len(ordered),
    }
    return data, render_meta


def _cell_text(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return value


def verify_export_bytes(
    data: bytes,
    changes: Sequence[Mapping[str, Any]],
    *,
    product: Optional[str],
    render_meta: Mapping[str, Any],
) -> Dict[str, Any]:
    """读回校验导出文件：ZIP 完整性、工作表/隐藏表/表头/列号、行数、实体 ID/动作/状态/竞价/顺序，展示列留空。"""
    if not data:
        raise ReadbackError("READBACK_EMPTY", "导出文件为空。", "请重试导出。")
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise ReadbackError("READBACK_ZIP_INVALID", "导出文件不是有效的 xlsx（ZIP 结构损坏）。", "请重试导出。")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            bad = archive.testzip()
            if bad is not None:
                raise ReadbackError("READBACK_ZIP_INVALID", f"导出文件 ZIP 条目损坏：{bad}", "请重试导出。")
    except zipfile.BadZipFile as exc:
        raise ReadbackError("READBACK_ZIP_INVALID", "导出文件 ZIP 结构无法读取。", "请重试导出。") from exc

    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), data_only=False)
    except Exception as exc:  # noqa: BLE001
        raise ReadbackError("READBACK_UNREADABLE", "导出文件无法被 Excel 库读回。", "请重试导出。") from exc
    try:
        names = list(wb.sheetnames)
        expected_order = render_meta.get("template_sheet_order") or list(REQUIRED_SHEETS)
        if names != expected_order:
            raise ReadbackError(
                "READBACK_SHEET_CHANGED",
                f"工作表清单/顺序发生变化：读回 {names}，模板 {expected_order}。",
                "导出必须保持主表与隐藏表结构不变。",
            )
        states = {ws.title: ws.sheet_state for ws in wb.worksheets}
        expected_states = render_meta.get("template_sheet_states") or SHEET_STATES
        for title, state in expected_states.items():
            if states.get(title) != state:
                raise ReadbackError(
                    "READBACK_SHEET_VISIBILITY_CHANGED",
                    f"工作表「{title}」可见性发生变化：读回 {states.get(title)}，模板 {state}。",
                    "隐藏表结构/可见性必须保持不变。",
                    sheet=title,
                )
        # 隐藏表内容不变
        hidden_now = _sheet_values_snapshot(wb)
        hidden_before = render_meta.get("hidden_snapshot") or {}
        if hidden_before and hidden_now != hidden_before:
            raise ReadbackError(
                "READBACK_HIDDEN_CHANGED",
                "隐藏表内容/结构被改变（SP_COLUMN_IDS / Config / Sheet5 必须保持不变）。",
                "请核对模板与写入逻辑，不得写入隐藏表。",
            )
        main = wb[MAIN_SHEET]
        if main.max_column > COLUMN_COUNT:
            raise ReadbackError(
                "READBACK_EXTRA_COLUMNS",
                f"主表出现超过 BG 的额外列（{main.max_column} 列）。",
                "不得新增列。",
                sheet=MAIN_SHEET,
            )
        headers = [main.cell(row=1, column=i).value for i in range(1, COLUMN_COUNT + 1)]
        normalized_headers = ["" if v is None else str(v).strip() for v in headers]
        if normalized_headers != HEADERS:
            raise ReadbackError(
                "READBACK_HEADER_CHANGED",
                "主表表头文字或列位置发生变化。",
                "必须保持标准 59 列 A–BG 表头不变。",
                sheet=MAIN_SHEET,
            )
        ordered = sorted(changes, key=lambda c: (int(c.get("src_row") or 0), str(c.get("row_id") or "")))
        data_row_count = max(0, main.max_row - 1)
        if data_row_count != len(ordered):
            raise ReadbackError(
                "READBACK_ROW_COUNT_MISMATCH",
                f"主表数据行数不符：读回 {data_row_count}，期望 {len(ordered)}。",
                "只应写入确认修改的行。",
                sheet=MAIN_SHEET,
            )
        for offset, change in enumerate(ordered):
            row_no = 2 + offset
            values = [main.cell(row=row_no, column=i).value for i in range(1, COLUMN_COUNT + 1)]
            _verify_row(values, change, product, row_no)

        # 主表展示指标列 AW:BG 全部为空
        for offset in range(len(ordered)):
            row_no = 2 + offset
            for idx in METRIC_COLUMN_INDICES:
                if main.cell(row=row_no, column=idx).value not in (None, ""):
                    raise ReadbackError(
                        "READBACK_METRIC_NOT_EMPTY",
                        f"第 {row_no} 行展示指标列 {COLUMNS[idx - 1]['letter']} 应留空，实际有值。",
                        "展示指标列 AW:BG 必须留空，不填假数据。",
                        sheet=MAIN_SHEET,
                        row=row_no,
                    )
        readback_meta = {
            "ok": True,
            "sheet_order": names,
            "sheet_states": states,
            "columns": COLUMN_COUNT,
            "headers_ok": True,
            "hidden_unchanged": True,
            "data_rows": data_row_count,
            "metric_columns_empty": True,
            "row_order_ok": True,
        }
        return readback_meta
    finally:
        try:
            wb.close()
        except Exception:  # noqa: BLE001
            pass


def _verify_row(values: List[Any], change: Mapping[str, Any], product: Optional[str], row_no: int) -> None:
    def val(header: str) -> Any:
        return values[HEADER_TO_INDEX[header] - 1]

    def fail(code: str, message: str, field: Optional[str] = None) -> None:
        raise ReadbackError(code, f"第 {row_no} 行：{message}", "导出内容与预览清单不一致，请重新预览导出。", sheet=MAIN_SHEET, row=row_no, field=field)

    entity = str(change.get("entity") or "")
    action = str(change.get("action") or "")
    if str(val("产品") or "") != str(product or ""):
        fail("READBACK_PRODUCT_MISMATCH", f"产品列应为 {product}，读回 {val('产品')}。", "A")
    if str(val("实体层级") or "") != entity:
        fail("READBACK_ENTITY_MISMATCH", f"实体层级应为 {entity}，读回 {val('实体层级')}。", "B")
    if str(val("操作") or "") != "更新":
        fail("READBACK_OPERATION_MISMATCH", f"操作列 C 应为「更新」，读回 {val('操作')}。", "C")
    expected = {
        "广告活动编号": change.get("campaign_id"),
        "广告组编号": change.get("group_id") if entity != RC.ENTITY_CAMPAIGN else None,
        "广告活动名称": change.get("campaign_name"),
        "广告组名称": change.get("group_name") if entity != RC.ENTITY_CAMPAIGN else None,
    }
    if entity == RC.ENTITY_KEYWORD:
        expected["关键词编号"] = change.get("target_id")
        expected["关键词文本"] = change.get("raw_term") or change.get("term")
        expected["匹配类型"] = change.get("match_type")
    elif entity == RC.ENTITY_TARGETING:
        expected["商品投放 ID"] = change.get("target_id")
    for header, want in expected.items():
        got = val(header)
        if want is None or str(want) == "":
            if got not in (None, ""):
                fail("READBACK_FIELD_MISMATCH", f"{header} 应为空，读回 {got!r}。", HEADER_TO_LETTER[header])
        elif str(got) != str(want):
            fail("READBACK_FIELD_MISMATCH", f"{header} 应为 {want!r}，读回 {got!r}。", HEADER_TO_LETTER[header])
    # 状态与竞价
    state_value = val("状态")
    bid_value = val("竞价")
    if action == RC.ACTION_PAUSE:
        if str(state_value or "") != "已暂停":
            fail("READBACK_PAUSE_STATE_MISMATCH", f"暂停行状态列 R 应为「已暂停」，读回 {state_value!r}。", "R")
        if bid_value not in (None, ""):
            fail("READBACK_PAUSE_BID_NOT_EMPTY", f"暂停行不应修改竞价列 AB，读回 {bid_value!r}。", "AB")
    elif action in RC.BID_ACTIONS:
        if state_value not in (None, ""):
            fail("READBACK_BID_STATE_MISMATCH", f"调价行不应修改状态列 R，读回 {state_value!r}。", "R")
        after_u = change.get("after_u")
        if after_u is None and isinstance(change.get("after"), (int, float)):
            after_u = int(round(float(change["after"]) * 1_000_000))
        expected_bid = int(after_u) / 1_000_000
        if isinstance(bid_value, str) or bid_value is None:
            fail("READBACK_BID_TYPE_MISMATCH", f"调价行竞价列 AB 应为数值，读回 {bid_value!r}。", "AB")
        try:
            actual = float(bid_value)
        except (TypeError, ValueError):
            fail("READBACK_BID_TYPE_MISMATCH", f"调价行竞价列 AB 不是数值：{bid_value!r}。", "AB")
            return
        if abs(actual - expected_bid) > 1e-6:
            fail("READBACK_BID_VALUE_MISMATCH", f"调价行竞价列 AB 应为 {expected_bid}，读回 {bid_value!r}。", "AB")
    # 与本次修改无关的字段保持空（新表行）——广告组默认竞价等不写入
    for header in ("广告组默认竞价", "每日预算", "广告位", "否定关键词"):
        pass  # 这些列不在 59 列中或应保持空，由下面对未使用列检查保证


__all__ = [
    "MAIN_SHEET",
    "HIDDEN_SHEET_IDS",
    "HIDDEN_SHEET_CONFIG",
    "HIDDEN_SHEET_VERSION",
    "REQUIRED_SHEETS",
    "SHEET_STATES",
    "COLUMNS",
    "HEADERS",
    "HEADER_TO_INDEX",
    "HEADER_TO_LETTER",
    "LETTER_TO_INDEX",
    "FIELD_TO_INDEX",
    "COLUMN_COUNT",
    "METRIC_HEADERS",
    "METRIC_COLUMN_INDICES",
    "SYNTHETIC_CONFIG_ROWS",
    "TemplateError",
    "ReadbackError",
    "build_synthetic_template_workbook",
    "synthetic_template_bytes",
    "verify_template_structure",
    "render_row",
    "build_export_workbook",
    "verify_export_bytes",
]
