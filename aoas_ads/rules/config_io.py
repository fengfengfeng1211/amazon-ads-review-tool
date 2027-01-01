# -*- coding: utf-8 -*-
"""旧 config.xlsx 导入与规则导出（兼容旧「规则」表格式；不修改原文件）。

旧表格式（见仓库旧工具 CONFIG_HEADERS）：
规则ID / 适用实体类型 / 条件序号 / 条件字段 / 比较符 / 阈值 / 与前条件逻辑 /
对应动作 / 标记颜色（HEX）/ 调价幅度（百分比）。

导入策略（契约 01 §8、执行书 §4.2、契约 06 §8）：
- 支持的动作/实体/指标进入规则集草案（默认 enabled=false，需用户显式启用/发布后才用于导出）；
- 优化Listing/检查详情页、商品广告层级、派生字段（产品阶段等）、销售额/ROAS 等白名单外字段
  在 unsupported 中逐项列出原因，不自动启用；
- 旧「设置」表仅作为 legacy_settings 回传，不自动覆盖新默认（契约 06 §7）。
"""

from __future__ import annotations

import io
from typing import Any, Dict, List, Optional, Tuple

from ..imports import common as import_common
from . import constants as C


class ConfigFileError(Exception):
    def __init__(self, code: str, message: str, hint: str = "", **extra: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.extra = {k: v for k, v in extra.items() if v is not None}

    def as_issue(self) -> Dict[str, Any]:
        item: Dict[str, Any] = {"code": self.code, "message": self.message, "hint": self.hint}
        item.update(self.extra)
        return item


def parse_legacy_config(data: bytes) -> Dict[str, Any]:
    """解析旧 config.xlsx 字节，返回结构化规则（未做白名单规范化，由 service 调引擎）。

    返回：
    {
      "rules": [ {id, name, entities, action, color, adj_percent?, conditions:[{field,op,value,logic}]} ... ],
      "issues": [ {code,message,hint,sheet,row,rule_id} ... ],
      "legacy_settings": {...},
      "sheet_name": "规则",
      "row_count": n
    }
    """
    try:
        workbook = import_common.open_workbook(data)
    except import_common.FileValidationError as exc:
        raise ConfigFileError(exc.code, exc.message, exc.hint, field="file") from exc
    try:
        sheet_names = list(workbook.sheetnames)
        if "规则" in sheet_names:
            ws = workbook["规则"]
        elif sheet_names:
            ws = workbook[sheet_names[0]]
        else:
            raise ConfigFileError("CONFIG_EMPTY", "config.xlsx 没有工作表，无法读取规则。", "请使用旧版 config.xlsx 模板。")
        rows = [list(row) for row in ws.iter_rows(values_only=True)]
        settings = _parse_settings_sheet(workbook) if "设置" in sheet_names else {}
    finally:
        try:
            workbook.close()
        except Exception:  # noqa: BLE001
            pass
    if not rows:
        raise ConfigFileError("CONFIG_EMPTY", "config.xlsx 的「规则」工作表为空。", "请确认表头位于第 1 行且包含规则配置。", sheet=ws.title)
    headers = [str(h).strip() if h is not None else "" for h in rows[0]]
    missing = [h for h in C.LEGACY_CONFIG_HEADERS if h not in headers]
    if missing:
        raise ConfigFileError(
            "CONFIG_HEADERS_MISSING",
            "config.xlsx 缺少必需列：" + "、".join(missing),
            "请使用旧版 config.xlsx 模板（表头位于第 1 行，文字勿修改）。",
            sheet=ws.title,
            missing=missing,
        )
    col = {h: headers.index(h) for h in C.LEGACY_CONFIG_HEADERS}
    issues: List[Dict[str, Any]] = []
    grouped: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    row_count = 0
    for row_no, row in enumerate(rows[1:], start=2):
        if row is None or all(v is None or str(v).strip() == "" for v in row):
            continue
        row_count += 1

        def get(header: str) -> Any:
            idx = col[header]
            return row[idx] if idx < len(row) else None

        rid_raw = get("规则ID")
        rid = str(rid_raw).strip() if rid_raw is not None else ""
        if not rid:
            issues.append(
                {"code": "RULE_ID_REQUIRED", "message": f"规则表第 {row_no} 行：规则ID 不能为空，已跳过该行。", "hint": "请填写规则ID。", "sheet": ws.title, "row": row_no}
            )
            continue
        try:
            seq = int(get("条件序号"))
        except (TypeError, ValueError):
            issues.append(
                {"code": "INVALID_CONDITION_SEQ", "message": f"规则表第 {row_no} 行：条件序号必须是数字，已跳过该行。", "hint": "请填写 1、2、3…", "sheet": ws.title, "row": row_no, "rule_id": rid}
            )
            continue
        entity_raw = str(get("适用实体类型") or "").strip()
        field_raw = str(get("条件字段") or "").strip()
        op_raw = str(get("比较符") or "").strip()
        thr_raw = get("阈值")
        logic_raw = get("与前条件逻辑")
        logic = "" if logic_raw is None or str(logic_raw).strip() in ("", "无", "-", "/", "—") else str(logic_raw).strip()
        action_raw = str(get("对应动作") or "").strip()
        color_raw = str(get("标记颜色（HEX）") or "").strip()
        adj_raw = get("调价幅度（百分比）")
        row_issues: List[str] = []
        if not entity_raw:
            row_issues.append("适用实体类型不能为空")
        if not field_raw:
            row_issues.append("条件字段不能为空")
        if not op_raw:
            row_issues.append("比较符不能为空")
        if thr_raw is None or str(thr_raw).strip() == "":
            row_issues.append("阈值不能为空")
        if not action_raw:
            row_issues.append("对应动作不能为空")
        if row_issues:
            issues.append(
                {"code": "ROW_INVALID", "message": f"规则表第 {row_no} 行：" + "；".join(row_issues), "hint": "请补全该行后重新导入。", "sheet": ws.title, "row": row_no, "rule_id": rid}
            )
            continue
        adj: Optional[float] = None
        if adj_raw is not None and str(adj_raw).strip() != "":
            try:
                adj = float(str(adj_raw).strip())
            except ValueError:
                issues.append(
                    {"code": "INVALID_ADJ", "message": f"规则表第 {row_no} 行：调价幅度必须是数字（如 20 表示 20%），已忽略该幅度。", "hint": "请填写数字百分比。", "sheet": ws.title, "row": row_no, "rule_id": rid}
                )
                adj = None
        if rid not in grouped:
            grouped[rid] = {
                "id": rid,
                "name": rid,
                "entities": entity_raw,
                "action": action_raw,
                "color": color_raw,
                "conditions": [],
                "legacy": True,
                "first_row": row_no,
            }
            order.append(rid)
        rule = grouped[rid]
        # 同一规则的实体/动作/颜色/幅度以首次出现为准，后续行补充条件
        if adj is not None and rule.get("adj_percent") is None:
            rule["adj_percent"] = adj
        rule["conditions"].append(
            {"field": field_raw, "op": op_raw, "value": thr_raw, "logic": logic, "seq": seq, "row": row_no}
        )
    rules: List[Dict[str, Any]] = []
    for rid in order:
        rule = grouped[rid]
        rule["conditions"].sort(key=lambda c: (int(c.get("seq") or 0), int(c.get("row") or 0)))
        rules.append(rule)
    return {
        "rules": rules,
        "issues": issues,
        "legacy_settings": settings,
        "sheet_name": ws.title,
        "row_count": row_count,
    }


def _parse_settings_sheet(workbook) -> Dict[str, Any]:
    """读取旧「设置」表（仅回传参考，不自动覆盖新默认）。"""
    try:
        ws = workbook["设置"]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
    except Exception:  # noqa: BLE001
        return {}
    result: Dict[str, Any] = {}
    for row in rows:
        if not row:
            continue
        cells = [c for c in row if c is not None and str(c).strip() != ""]
        if len(cells) >= 2:
            result[str(cells[0]).strip()] = cells[1]
    # 去掉表头行
    result.pop("设置项", None)
    result.pop("值", None)
    result.pop("说明", None)
    return {k: import_common.json_safe(v) for k, v in result.items()}


# ---------------------------------------------------------------------------
# 导出 config.xlsx
# ---------------------------------------------------------------------------
def export_config_xlsx(ruleset: Dict[str, Any], *, owner: Optional[str] = None) -> bytes:
    """把 V4 规则集转成旧 config.xlsx 兼容「规则」表（便于回看/另存），附扩展表。"""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "规则"
    ws.append(list(C.LEGACY_CONFIG_HEADERS))
    rules = ruleset.get("rules") or []
    for rule in rules:
        conditions = rule.get("conditions") or []
        if not conditions and rule.get("rank_condition"):
            conditions = [
                {
                    "field": "自然排名",
                    "label": "自然排名",
                    "op": rule["rank_condition"].get("op", "<="),
                    "value": rule["rank_condition"].get("position"),
                }
            ]
        action_label = rule.get("action_label") or C.ACTION_LABELS.get(rule.get("action"), rule.get("action"))
        delta = rule.get("bid_delta") or {}
        adj_percent: Any = ""
        if delta.get("type") == "percent":
            adj_percent = round(float(delta.get("value") or 0) * 100, 6)
        for idx, cond in enumerate(conditions):
            field = cond.get("field")
            field_label = C.FIELD_LABELS.get(field, cond.get("label") or field)
            value = cond.get("value")
            if field in C.RATIO_THRESHOLD_FIELDS and isinstance(value, (int, float)):
                value = round(float(value) * 100, 8)
            if idx == 0:
                logic_cell = ""
            else:
                logic_cell = "或" if rule.get("logic") == "or" else "且"
            ws.append(
                [
                    rule.get("id"),
                    "/".join(rule.get("entities") or []),
                    idx + 1,
                    field_label,
                    cond.get("op"),
                    value,
                    logic_cell,
                    action_label,
                    rule.get("color") or "",
                    adj_percent,
                ]
            )
    ws2 = wb.create_sheet("V4规则扩展")
    ws2.append(["规则ID", "名称", "启停", "优先级", "范围", "动作代码", "调价类型", "调价值", "备注"])
    for rule in rules:
        delta = rule.get("bid_delta") or {}
        ws2.append(
            [
                rule.get("id"),
                rule.get("name"),
                "是" if rule.get("enabled", True) else "否",
                rule.get("priority"),
                rule.get("scope"),
                rule.get("action"),
                delta.get("type") or "",
                delta.get("value") if delta else "",
                rule.get("note") or "",
            ]
        )
    ws3 = wb.create_sheet("说明")
    ws3.append(["说明项", "内容"])
    ws3.append(["规则集", f"{ruleset.get('id', '')} / owner={owner or ruleset.get('owner', '')} / ver={ruleset.get('ver', '')}"])
    ws3.append(["启用状态", "是" if ruleset.get("enabled") else "否"])
    ws3.append(["边界", "首期仅支持动作：暂停、降低竞价、提高竞价；暂停适用关键词/商品定向/广告活动/广告组；调价适用关键词/商品定向；指标白名单：CVR、ACOS、CPC、点击量、订单数、花费、展示量、点击率"])
    ws3.append(["未支持项", "优化Listing、检查详情页、商品广告层级、广告组默认竞价、派生字段不在导出中生成上传动作"])
    if ruleset.get("unsupported"):
        ws3.append(["导入时忽略规则数", len(ruleset.get("unsupported") or [])])
    player = wb.create_sheet("颜色对照表")
    player.append(["名称", "HEX", "说明"])
    for name, hexc, note in (
        ("浅红", "FFC7CE", "暂停"),
        ("浅橙", "FCE4D6", "降低竞价"),
        ("浅绿", "C6EFCE", "提高竞价"),
        ("浅黄", "FFF2CC", "观察"),
    ):
        player.append([name, hexc, note])
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def default_template_xlsx() -> bytes:
    """按旧 config.xlsx 结构生成“首期支持版”默认模板（移除 优化Listing/检查详情页/商品广告）。"""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "规则"
    ws.append(list(C.LEGACY_CONFIG_HEADERS))
    for rule in C.DEFAULT_TEMPLATE_RULES:
        conditions = rule["conditions"]
        action_label = rule["action"]
        color = rule.get("color") or ""
        adj = rule.get("adj_percent")
        for idx, cond in enumerate(conditions):
            field = cond["field"]
            value = cond["value"]
            logic = "" if idx == 0 else (cond.get("logic") or "且")
            ws.append(
                [
                    rule["id"],
                    "/".join(rule["entities"]),
                    idx + 1,
                    field,
                    cond["op"],
                    value,
                    logic,
                    action_label,
                    color,
                    adj if adj is not None else "",
                ]
            )
    ws2 = wb.create_sheet("设置")
    ws2.append(["设置项", "值"])
    ws2.append(["广告活动名称分隔符", "-"])
    ws2.append(["产品代码段序号", 4])
    ws2.append(["N列兜底", "否"])
    ws2.append(["新品期天数上限", 30])
    ws2.append(["成长期天数上限", 90])
    ws3 = wb.create_sheet("说明")
    ws3.append(["说明", "默认规则模板（首期支持版）：已移除 优化Listing、检查详情页、商品广告层级规则"])
    ws3.append(["启停", "导入后 rules.enabled 默认关闭，需用户在界面明确启用并发布后才用于导出"])
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


__all__ = [
    "ConfigFileError",
    "parse_legacy_config",
    "export_config_xlsx",
    "default_template_xlsx",
]
