# -*- coding: utf-8 -*-
"""T6 第二阶段合成夹具：旧 config.xlsx、标准 SP 上传表模板、规则/导出专用合成广告表。

全部为合成数据，运行时在临时目录/内存生成，不读取、不复制任何真实业务文件或真实模板。
"""

from __future__ import annotations

import io
from typing import Any, Dict, List, Optional, Sequence

from . import imports_fixtures as IF
from .generator import xlsx_bytes

LEGACY_HEADERS = [
    "规则ID",
    "适用实体类型",
    "条件序号",
    "条件字段",
    "比较符",
    "阈值",
    "与前条件逻辑",
    "对应动作",
    "标记颜色（HEX）",
    "调价幅度（百分比）",
]

# 仅测试用规则 R1：点击量 >= 10 建议降低竞价 10%
R1_ROWS: List[List[Any]] = [
    ["R1", "关键词/商品定向", 1, "点击量", ">=", 10, "", "降低竞价", "FCE4D6", 10],
]

# 旧配置中首期不支持项的混入样本（商品广告层级、优化Listing、检查详情页、派生字段、销售额）
UNSUPPORTED_ROWS: List[List[Any]] = [
    ["规则4", "商品广告", 1, "点击量", ">", 8, "", "暂停", "FFC7CE", ""],
    ["规则4", "商品广告", 2, "订单数量", "=", 0, "且", "暂停", "FFC7CE", ""],
    ["规则5", "关键词/商品定向", 1, "展示量", ">", 5000, "", "优化Listing", "DDEBF7", ""],
    ["规则5", "关键词/商品定向", 2, "点击率", "<", 0.2, "且", "优化Listing", "DDEBF7", ""],
    ["规则6", "关键词/商品定向", 1, "点击量", ">", 50, "", "检查详情页", "FFF2CC", ""],
    ["规则6", "关键词/商品定向", 2, "转化率", "<", 2, "且", "检查详情页", "FFF2CC", ""],
    ["规则7", "关键词/商品定向", 1, "产品阶段", "=", "新品期", "", "降低竞价", "FCE4D6", 10],
    ["规则8", "关键词/商品定向", 1, "销售额", "<", 10, "", "降低竞价", "FCE4D6", 10],
]


def legacy_config_sheets(rules: Optional[Sequence[Sequence[Any]]] = None, *, include_settings: bool = True) -> List[Dict[str, Any]]:
    rule_rows = [list(LEGACY_HEADERS)] + [list(r) for r in (rules if rules is not None else (R1_ROWS + UNSUPPORTED_ROWS))]
    sheets: List[Dict[str, Any]] = [{"title": "规则", "rows": rule_rows}]
    if include_settings:
        sheets.append(
            {
                "title": "设置",
                "rows": [
                    ["设置项", "值", "说明"],
                    ["参考日期", "", "测试占位"],
                    ["广告活动名称分隔符", "-", "旧设置仅回传，不自动覆盖新默认"],
                    ["产品代码段序号", 2, ""],
                    ["N列兜底", "否", ""],
                    ["新品期天数上限", 30, ""],
                    ["成长期天数上限", 90, ""],
                    ["生成HTML看板", "否", ""],
                ],
            }
        )
    return sheets


def legacy_config_xlsx(rules: Optional[Sequence[Sequence[Any]]] = None, *, include_settings: bool = True) -> bytes:
    return xlsx_bytes(legacy_config_sheets(rules, include_settings=include_settings), creator="AOAS V4 synthetic legacy config")


def r1_only_config_xlsx() -> bytes:
    """仅包含 R1（点击量>=10 → 降低竞价 10%）的合成旧配置。"""
    return legacy_config_xlsx(R1_ROWS, include_settings=False)


def threshold15_config_xlsx() -> bytes:
    """试算用：点击量 >= 15 → 降低竞价 10%。"""
    return legacy_config_xlsx(
        [["R1", "关键词/商品定向", 1, "点击量", ">=", 15, "", "降低竞价", "FCE4D6", 10]],
        include_settings=False,
    )


def natural_observe_config_xlsx() -> bytes:
    """仅自然位观察规则（自然排名 <= 20 观察，不进入上传表）。"""
    return legacy_config_xlsx(
        [["R_obs", "关键词/商品定向", 1, "点击量", ">=", 0, "", "观察", "FFF2CC", ""]],
        include_settings=False,
    )


def standard_template_bytes() -> bytes:
    """合成标准 SP 上传表模板（59 列 + 隐藏 SP_COLUMN_IDS/Config/Sheet5）。"""
    from aoas_ads.export.template import synthetic_template_bytes

    return synthetic_template_bytes()


def ads_paused_sheets() -> List[Dict[str, Any]]:
    """S1 基准 + 一条已暂停关键词（点击 20、订单 0、出价 0.60），用于已暂停保护测试。"""
    sheets = IF.ads_s1_sheets()
    rows = sheets[0]["rows"]
    rows.append(
        IF.ads_row(
            entity="关键词",
            campaign_id="C1",
            campaign_name=IF.C1_NAME,
            group_id="G1",
            group_name="组G1",
            state="已暂停",
            keyword_text="paused term",
            keyword_id="00103",
            match_type="精准",
            bid="0.60",
            impressions=1000,
            clicks=20,
            spend=10,
            sales=0,
            orders=0,
            report_start="2027-01-03",
            report_end="2027-01-03",
        )
    )
    return sheets


def ads_entities_sheets() -> List[Dict[str, Any]]:
    """S1 基准 + 一条商品定向行（T0001，点击 20、出价 0.80），用于暂停层级测试。"""
    sheets = IF.ads_s1_sheets()
    rows = sheets[0]["rows"]
    rows.append(
        IF.ads_row(
            entity="商品定向",
            campaign_id="C1",
            campaign_name=IF.C1_NAME,
            group_id="G1",
            group_name="组G1",
            state="已启用",
            targeting_expression='asin="B0DEMO0099"',
            targeting_id="T0001",
            targeting_name="ASIN 定向",
            impressions=1000,
            clicks=20,
            spend=10,
            sales=0,
            orders=0,
            bid="0.80",
            report_start="2027-01-03",
            report_end="2027-01-03",
        )
    )
    return sheets


def ads_duplicate_entity_sheets() -> List[Dict[str, Any]]:
    """S1 基准 + 同实体重复行（同活动/组/关键词 ID 00101，匹配方式不同），用于重复实体冲突测试。"""
    sheets = IF.ads_s1_sheets()
    rows = sheets[0]["rows"]
    rows.append(
        IF.ads_row(
            entity="关键词",
            campaign_id="C1",
            campaign_name=IF.C1_NAME,
            group_id="G1",
            group_name="组G1",
            state="已启用",
            keyword_text="demo term",
            keyword_id="00101",
            match_type="广泛",
            bid="0.50",
            impressions=1000,
            clicks=20,
            spend=10,
            sales=40,
            orders=2,
            report_start="2027-01-03",
            report_end="2027-01-03",
        )
    )
    return sheets


def template_with_custom_hidden_marker() -> bytes:
    """在合成模板的隐藏表 Config 写入标记值，用于验证导出保留自定义隐藏表内容。"""
    from openpyxl import load_workbook

    from aoas_ads.export.template import build_synthetic_template_workbook

    wb = build_synthetic_template_workbook()
    wb["Config"]["A1"] = "合成标记配置表（自定义）"
    wb["Sheet5"]["B2"] = "custom-marker"
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


__all__ = [
    "LEGACY_HEADERS",
    "R1_ROWS",
    "UNSUPPORTED_ROWS",
    "legacy_config_sheets",
    "legacy_config_xlsx",
    "r1_only_config_xlsx",
    "threshold15_config_xlsx",
    "natural_observe_config_xlsx",
    "standard_template_bytes",
    "ads_paused_sheets",
    "ads_entities_sheets",
    "ads_duplicate_entity_sheets",
    "template_with_custom_hidden_marker",
]
