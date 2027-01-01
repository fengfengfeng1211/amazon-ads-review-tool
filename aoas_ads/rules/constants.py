# -*- coding: utf-8 -*-
"""规则白名单、别名与默认模板常量（需求说明 v1.0 §3/§5.5，执行书 §4.2，契约 06 §8）。

硬边界：
- 动作仅：暂停、降低竞价、提高竞价（另加仅观察，不产生上传动作）。
- 暂停仅适用于：关键词、商品定向、广告活动、广告组。
- 调价仅适用于：关键词、商品定向；不提供广告组默认竞价调整。
- 指标白名单：CVR、ACOS、CPC、点击量、订单数、花费、展示量、点击率。
- 首期不支持：优化Listing、检查详情页、商品广告层级、商品广告暂停、派生字段（产品阶段等）、
  销售额/ROAS 等非白名单字段参与命中条件。
"""

from __future__ import annotations

from typing import Dict, List, Tuple

# ---------------------------------------------------------------------------
# 动作
# ---------------------------------------------------------------------------
ACTION_PAUSE = "pause"
ACTION_LOWER = "lower_bid"
ACTION_RAISE = "raise_bid"
ACTION_OBSERVE = "observe"

ACTION_LABELS: Dict[str, str] = {
    ACTION_PAUSE: "暂停",
    ACTION_LOWER: "降低竞价",
    ACTION_RAISE: "提高竞价",
    ACTION_OBSERVE: "观察",
}
ALLOWED_ACTIONS = (ACTION_PAUSE, ACTION_LOWER, ACTION_RAISE, ACTION_OBSERVE)
UPLOAD_ACTIONS = (ACTION_PAUSE, ACTION_LOWER, ACTION_RAISE)
BID_ACTIONS = (ACTION_LOWER, ACTION_RAISE)

# 旧写法别名（保持与旧 config.xlsx / 旧工具兼容）
ACTION_ALIASES: Dict[str, str] = {
    "暂停": ACTION_PAUSE,
    "pause": ACTION_PAUSE,
    "降低竞价": ACTION_LOWER,
    "lower_bid": ACTION_LOWER,
    "大幅降": ACTION_LOWER,
    "小幅降": ACTION_LOWER,
    "降": ACTION_LOWER,
    "提高竞价": ACTION_RAISE,
    "raise_bid": ACTION_RAISE,
    "提价": ACTION_RAISE,
    "提": ACTION_RAISE,
    "观察": ACTION_OBSERVE,
    "observe": ACTION_OBSERVE,
    "仅观察": ACTION_OBSERVE,
}

# 旧版不支持动作（导入时标记为 unsupported，不自动启用）
UNSUPPORTED_ACTIONS = ("优化Listing", "检查详情页", "优化listing", "检查详情")

# ---------------------------------------------------------------------------
# 实体层级
# ---------------------------------------------------------------------------
ENTITY_KEYWORD = "关键词"
ENTITY_TARGETING = "商品定向"
ENTITY_CAMPAIGN = "广告活动"
ENTITY_GROUP = "广告组"
ENTITY_PRODUCT_AD = "商品广告"

ENTITY_LABELS = (ENTITY_KEYWORD, ENTITY_TARGETING, ENTITY_CAMPAIGN, ENTITY_GROUP)
PAUSE_ENTITIES = (ENTITY_KEYWORD, ENTITY_TARGETING, ENTITY_CAMPAIGN, ENTITY_GROUP)
BID_ENTITIES = (ENTITY_KEYWORD, ENTITY_TARGETING)
UNSUPPORTED_ENTITIES = (ENTITY_PRODUCT_AD,)

ENTITY_ALIASES: Dict[str, str] = {
    "关键词": ENTITY_KEYWORD,
    "keyword": ENTITY_KEYWORD,
    "keywords": ENTITY_KEYWORD,
    "商品定向": ENTITY_TARGETING,
    "商品投放": ENTITY_TARGETING,
    "targeting": ENTITY_TARGETING,
    "product_targeting": ENTITY_TARGETING,
    "广告活动": ENTITY_CAMPAIGN,
    "活动": ENTITY_CAMPAIGN,
    "campaign": ENTITY_CAMPAIGN,
    "广告组": ENTITY_GROUP,
    "组": ENTITY_GROUP,
    "group": ENTITY_GROUP,
    "ad_group": ENTITY_GROUP,
    "商品广告": ENTITY_PRODUCT_AD,
    "product_ad": ENTITY_PRODUCT_AD,
    "ad": ENTITY_PRODUCT_AD,
    "全部": "ALL",
    "all": "ALL",
}

# 广告报表中参与规则评估的实体（商品广告/未知层级不参与首期动作）
AD_ROW_RULE_ENTITIES = (ENTITY_KEYWORD, ENTITY_TARGETING, ENTITY_CAMPAIGN, ENTITY_GROUP)

# ---------------------------------------------------------------------------
# 指标白名单
# ---------------------------------------------------------------------------
FIELD_IMPRESSIONS = "impressions"
FIELD_CLICKS = "clicks"
FIELD_CTR = "ctr"
FIELD_SPEND = "spend"
FIELD_ORDERS = "orders"
FIELD_CVR = "cvr"
FIELD_ACOS = "acos"
FIELD_CPC = "cpc"

METRIC_WHITELIST: Tuple[str, ...] = (
    FIELD_CVR,
    FIELD_ACOS,
    FIELD_CPC,
    FIELD_CLICKS,
    FIELD_ORDERS,
    FIELD_SPEND,
    FIELD_IMPRESSIONS,
    FIELD_CTR,
)
RATIO_FIELDS = (FIELD_CVR, FIELD_ACOS, FIELD_CTR, FIELD_CPC)
# 以金额（主币种单位）参与阈值比较的字段（ad_row 以微单位存）
MONEY_FIELDS = (FIELD_SPEND, FIELD_CPC)

FIELD_LABELS: Dict[str, str] = {
    FIELD_CVR: "转化率",
    FIELD_ACOS: "ACOS",
    FIELD_CPC: "CPC",
    FIELD_CLICKS: "点击量",
    FIELD_ORDERS: "订单数",
    FIELD_SPEND: "花费",
    FIELD_IMPRESSIONS: "展示量",
    FIELD_CTR: "点击率",
}

# 旧 config.xlsx 中的表头名/常见别名 -> 规范字段
FIELD_ALIASES: Dict[str, str] = {
    "cvr": FIELD_CVR,
    "转化率": FIELD_CVR,
    "订单转化率": FIELD_CVR,
    "acos": FIELD_ACOS,
    "cpc": FIELD_CPC,
    "clicks": FIELD_CLICKS,
    "点击量": FIELD_CLICKS,
    "点击": FIELD_CLICKS,
    "orders": FIELD_ORDERS,
    "订单数": FIELD_ORDERS,
    "订单数量": FIELD_ORDERS,
    "订单": FIELD_ORDERS,
    "spend": FIELD_SPEND,
    "花费": FIELD_SPEND,
    "impressions": FIELD_IMPRESSIONS,
    "展示量": FIELD_IMPRESSIONS,
    "曝光量": FIELD_IMPRESSIONS,
    "ctr": FIELD_CTR,
    "点击率": FIELD_CTR,
    # 白名单外（导入时标记 unsupported）
    "销售额": "sales",
    "sales": "sales",
    "roas": "roas",
    "ROAS": "roas",
    "产品阶段": "product_stage",
    "产品代码": "product_code",
    "广告开启日期": "start_date",
    "广告已开启天数": "days_open",
}

# 旧 config.xlsx 中条件字段可写原表列字母；按 V3/V4 广告表 0 基列索引映射（契约 02）。
# Excel 列字母（1 基）→ 0 基行索引 = 字母序号 - 1，与
# tests/v4/fixtures/imports_fixtures.py ADS_FIELD_INDEX 对齐（如 AS=点击量、AZ=ACOS）。
LEGACY_COLUMN_LETTER_FIELDS: Dict[str, str] = {
    "AR": FIELD_IMPRESSIONS,  # 索引 43 展示量
    "AS": FIELD_CLICKS,       # 索引 44 点击量
    "AT": FIELD_CTR,          # 索引 45 点击率
    "AU": FIELD_SPEND,        # 索引 46 花费
    "AV": "sales",            # 索引 47 销售额（不在白名单）
    "AW": FIELD_ORDERS,       # 索引 48 订单数
    "AY": FIELD_CVR,          # 索引 50 转化率
    "AZ": FIELD_ACOS,         # 索引 51 ACOS
    "BA": FIELD_CPC,          # 索引 52 CPC
    "BB": "roas",             # 索引 53 ROAS（不在白名单）
}
LEGACY_COLUMN_LETTER_FIELDS_ALT: Dict[str, str] = {}

FIELD_UNSUPPORTED_REASONS: Dict[str, str] = {
    "sales": "首期规则指标不支持「销售额」",
    "roas": "首期规则指标不支持「ROAS」",
    "product_stage": "产品阶段为派生字段，首期规则指标不支持",
    "product_code": "产品代码为派生字段，首期规则指标不支持",
    "start_date": "广告开启日期为派生字段，首期规则指标不支持",
    "days_open": "广告已开启天数为派生字段，首期规则指标不支持",
}

VALID_OPS = (">", ">=", "<", "<=", "=", "!=")
OP_ALIASES = {
    "==": "=",
    "＝": "=",
    "≥": ">=",
    "≤": "<=",
    "＞": ">",
    "＜": "<",
    "！=": "!=",
    "或": "!=",
}

RATIO_THRESHOLD_FIELDS = (FIELD_CVR, FIELD_ACOS, FIELD_CTR)

# 旧版默认颜色（柔和色），导入/默认模板沿用
OLD_COLOR_TO_NEW = {"FF0000": "FFC7CE", "FFC000": "FCE4D6", "00B050": "C6EFCE"}
COLOR_NAME_TO_HEX = {
    "浅红": "FFC7CE",
    "淡红": "F4CCCC",
    "中红": "FF9999",
    "浅橙": "FCE4D6",
    "淡橙": "FFD8B0",
    "亮橙黄": "FFD966",
    "浅黄": "FFF2CC",
    "淡黄": "FFEB9C",
    "浅绿": "C6EFCE",
    "淡绿": "D9EAD3",
    "中绿": "B6D7A8",
    "浅蓝": "DDEBF7",
    "淡蓝": "CFE2F3",
    "中蓝": "A4C2F4",
    "浅紫": "E4DFEC",
    "淡紫": "D9D2E9",
    "中紫": "B4A7D6",
    "浅灰": "F2F2F2",
    "中灰": "D9D9D9",
    "深灰": "BFBFBF",
}

PAUSED_STATE_TEXTS = ("已暂停", "paused", "Paused", "PAUSED", "暂停")
PAUSED_UPLOAD_VALUE = "已暂停"

# 旧 config.xlsx 规则表表头（必须位于第 1 行）
LEGACY_CONFIG_HEADERS: List[str] = [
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

# 首期允许的默认模板规则（移除优化Listing/检查详情页与商品广告层级）。
# 规则之间为“或”，每条规则内默认“且”。来源：旧 DEFAULT_RULES 的 1a/1b/2/3/7。
DEFAULT_TEMPLATE_RULES: List[Dict] = [
    {
        "id": "规则1a",
        "name": "点击量>15 且 订单=0 → 暂停",
        "entities": ["关键词", "商品定向"],
        "action": "暂停",
        "color": "FFC7CE",
        "conditions": [
            {"field": "点击量", "op": ">", "value": 15, "logic": ""},
            {"field": "订单数量", "op": "=", "value": 0, "logic": "且"},
        ],
    },
    {
        "id": "规则1b",
        "name": "点击量>15 且 ACOS>30% → 降低竞价 30%",
        "entities": ["关键词", "商品定向"],
        "action": "降低竞价",
        "color": "FFD8B0",
        "adj_percent": 30,
        "conditions": [
            {"field": "点击量", "op": ">", "value": 15, "logic": ""},
            {"field": "ACOS", "op": ">", "value": 30, "logic": "且"},
        ],
    },
    {
        "id": "规则2",
        "name": "有单且 ACOS 22%~30% → 降低竞价 10%",
        "entities": ["关键词", "商品定向"],
        "action": "降低竞价",
        "color": "FCE4D6",
        "adj_percent": 10,
        "conditions": [
            {"field": "订单数量", "op": ">", "value": 0, "logic": ""},
            {"field": "ACOS", "op": ">", "value": 22, "logic": "且"},
            {"field": "ACOS", "op": "<", "value": 30, "logic": "且"},
        ],
    },
    {
        "id": "规则3",
        "name": "CPC<0.3 且有单且 ACOS<22% → 提高竞价 10%",
        "entities": ["关键词", "商品定向"],
        "action": "提高竞价",
        "color": "C6EFCE",
        "adj_percent": 10,
        "conditions": [
            {"field": "CPC", "op": "<", "value": 0.3, "logic": ""},
            {"field": "订单数量", "op": ">", "value": 0, "logic": "且"},
            {"field": "ACOS", "op": "<", "value": 22, "logic": "且"},
        ],
    },
    {
        "id": "规则7",
        "name": "花费>50 且 订单=0 → 暂停",
        "entities": ["关键词", "商品定向"],
        "action": "暂停",
        "color": "FFC7CE",
        "conditions": [
            {"field": "花费", "op": ">", "value": 50, "logic": ""},
            {"field": "订单数量", "op": "=", "value": 0, "logic": "且"},
        ],
    },
]
DEFAULT_TEMPLATE_REMOVED_NOTES: List[Dict[str, str]] = [
    {"rule_id": "规则4", "reason": "商品广告层级暂停首期不支持，已移除"},
    {"rule_id": "规则5", "reason": "动作「优化Listing」首期不支持，已移除"},
    {"rule_id": "规则6", "reason": "动作「检查详情页」首期不支持，已移除"},
]

# 规则集 owner
OWNER_COMMON = "common"

SCHEMA_VERSION = 1

__all__ = [name for name in dir() if not name.startswith("_")]
