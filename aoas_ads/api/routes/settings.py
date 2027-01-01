# -*- coding: utf-8 -*-
"""设置项管理接口（Panshi / T10 · FR-47）。

- ``GET /api/v1/settings``：返回全部设置项的当前值、默认值、可编辑标记、中文标签/说明/类型/分组与校验约束。
- ``PUT /api/v1/settings``：部分更新 ``{"values": {...}}``，白名单 + 类型 + 范围 + 关系校验，
  事务写入 settings 表并记录 ``settings_update`` 事件；``rules.enabled`` 只读，由规则集接口控制。

不改变 DEFAULT_SETTINGS 中已确认的默认业务阈值。
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from datetime import date
from typing import Any, Dict, List, Optional

from ...config import DEFAULT_SETTINGS
from ...db.connection import transaction
from ...db.settings import all_settings, set_setting
from ..errors import ApiError

SETTINGS_SCHEMA_VERSION = 1
EVENT_KIND_SETTINGS_UPDATE = "settings_update"

GROUP_ORDER = ("general", "product_code", "product_phase", "value_tier", "window", "overview", "rules")
GROUP_LABELS = {
    "general": "通用",
    "overview": "总览",
    "product_code": "产品代码解析",
    "product_phase": "产品阶段",
    "value_tier": "价值分层",
    "window": "广告窗口",
    "rules": "规则",
}


class _SettingsError(ApiError):
    """设置校验错误：确保响应始终包含 field/value（含 value=null 的情况）。"""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        hint: str,
        *,
        field: str,
        value: Any,
        key: Optional[str] = None,
    ) -> None:
        super().__init__(status, code, message, hint)
        self._field = field
        self._value = value
        self._key = key

    def to_dict(self, trace_id: Optional[str] = None) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "hint": self.hint,
            "field": self._field,
            "value": self._value,
        }
        if self._key is not None:
            payload["key"] = self._key
        if trace_id:
            payload["trace_id"] = trace_id
        return payload


def _spec(
    key: str,
    *,
    label: str,
    description: str,
    type_name: str,
    constraints: Optional[Dict[str, Any]] = None,
    editable: bool = True,
    readonly_reason: Optional[str] = None,
) -> Dict[str, Any]:
    group = key.split(".", 1)[0]
    spec: Dict[str, Any] = {
        "key": key,
        "group": group,
        "group_label": GROUP_LABELS.get(group, group),
        "label": label,
        "description": description,
        "type": type_name,
        "editable": bool(editable),
        "constraints": copy.deepcopy(constraints or {}),
    }
    if not editable:
        spec["readonly_reason"] = readonly_reason or ("该设置项由其他接口控制，不能通过设置接口修改。")
    return spec


_REFERENCE_DAY_CONSTRAINTS = {
    "format": "YYYY-MM-DD",
    "nullable": True,
    "empty_as_null": True,
    "note": "空字符串或 null 统一存为 null；仅接受真实存在的公历日期。",
}

SETTING_SPECS: List[Dict[str, Any]] = [
    # ---- 通用 ----
    _spec(
        "general.reference_day",
        label="参考日期",
        description="日期计算与产品阶段判断的参考业务日；留空表示按当前业务日期或导入时确认。",
        type_name="date",
        constraints=_REFERENCE_DAY_CONSTRAINTS,
    ),
    _spec(
        "general.currency",
        label="默认币种",
        description="导入预览使用的默认币种代码；留空表示未指定，不猜测币种、不做汇率换算。",
        type_name="string",
        constraints={
            "allow_empty": True,
            "pattern": "^[A-Z]{3}$",
            "format": "ISO 4217 三位大写字母（如 USD、CNY）",
            "note": "空字符串表示未指定；不会自动猜测或换算币种。",
        },
    ),
    _spec(
        "general.timezone",
        label="默认时区",
        description="导入与时间显示使用的基础时区标识（如 Asia/Shanghai）；留空表示未指定。",
        type_name="string",
        constraints={
            "allow_empty": True,
            "min_length": 0,
            "max_length": 64,
            "pattern": "^[A-Za-z][A-Za-z0-9_+\\-]*(?:/[A-Za-z0-9_+\\-]+)*$",
            "examples": ["Asia/Shanghai", "UTC", "America/Los_Angeles"],
            "note": "仅基础格式校验，不校验时区是否存在，不自动推断时区或偏移。",
        },
    ),
    # ---- 产品代码解析 ----
    _spec(
        "product_code.separator",
        label="广告活动名称分隔符",
        description="按新命名格式拆分广告活动名称时使用的分隔符（新默认 -）；旧 config.xlsx 的分隔符仅在显式启用旧映射时生效。",
        type_name="string",
        constraints={
            "min_length": 1,
            "max_length": 8,
            "pattern": "^\\S+$",
            "examples": ["-", "_", "/", "|"],
            "note": "非空且不含空白字符；多字符分隔符也可用，长度上限 8。",
        },
    ),
    _spec(
        "product_code.segment_index",
        label="产品代码段序号",
        description="按分隔符拆分广告活动名称后，取第几段作为产品料号（从 1 开始；新命名默认第 4 段）。",
        type_name="integer",
        constraints={"min": 1, "max": 20, "note": "从 1 开始计数；默认 4 表示第 4 段。"},
    ),
    _spec(
        "product_code.sku_fallback",
        label="SKU 前缀兜底",
        description="活动名称解析产品代码失败时，按所属广告组 SKU 前缀严格多数兜底。",
        type_name="boolean",
        constraints={"note": "true 启用，false 关闭；不影响显式映射表。"},
    ),
    _spec(
        "product_code.sku_prefix_legacy_regex_fallback",
        label="SKU 旧式正则兜底",
        description="SKU 中没有 _/- 分隔时，是否回退旧 V3.3 正则 [A-Za-z]{2,5}\\d{3,6} 提取前缀。",
        type_name="boolean",
        constraints={"note": "仅在启用 SKU 前缀兜底且无分隔符候选时生效。"},
    ),
    _spec(
        "product_code.legacy_mapping_enabled",
        label="启用旧产品映射",
        description="是否启用旧 config.xlsx 显式提供的产品代码映射及旧分隔符/段位设置；默认关闭，不自动覆盖新默认。",
        type_name="boolean",
        constraints={"note": "开启后旧配置的分隔符/段位设置才生效。"},
    ),
    _spec(
        "product_code.n_column_fallback",
        label="N 列兜底",
        description="旧 V3.3 兼容的 N 列（SKU/产品）兜底开关；默认关闭。",
        type_name="boolean",
        constraints={},
    ),
    # ---- 产品阶段 ----
    _spec(
        "product_phase.new_max_days",
        label="新品期天数上限",
        description="产品阶段“新品期”的最大已开启天数；必须严格小于成长期天数上限。",
        type_name="integer",
        constraints={
            "min": 1,
            "max": 3650,
            "less_than": "product_phase.growth_max_days",
            "note": "新 < 成长期；仅保留设置项，不在首期规则指标白名单内。",
        },
    ),
    _spec(
        "product_phase.growth_max_days",
        label="成长期天数上限",
        description="产品阶段“成长期”的最大已开启天数；必须严格大于新品期天数上限。",
        type_name="integer",
        constraints={
            "min": 1,
            "max": 3650,
            "greater_than": "product_phase.new_max_days",
            "note": "新 < 成长期；仅保留设置项，不在首期规则指标白名单内。",
        },
    ),
    # ---- 价值分层 ----
    _spec(
        "value_tier.rank_bands",
        label="自然排名价值分段",
        description=(
            "按自然排名名次（正整数）分档给系数，按 max_position 从小到大匹配；最后一段 max_position 必须为 null（不设上限）。"
            "默认 ≤5→4、≤15→3、≤48→2、其余→1。"
        ),
        type_name="array",
        constraints={
            "item_type": "object",
            "min_items": 1,
            "max_items": 20,
            "required_fields": ["max_position", "coef"],
            "item_schema": {
                "max_position": {"type": "integer", "nullable": True, "min": 1, "note": "仅最后一段可为 null"},
                "coef": {"type": "integer", "min": 0, "max": 100},
            },
            "order": "max_position 严格递增；仅最后一段可为 null（不设上限）",
            "examples": copy.deepcopy(DEFAULT_SETTINGS["value_tier.rank_bands"]),
        },
    ),
    _spec(
        "value_tier.aba_bands",
        label="周 ABA 排名价值分段",
        description=(
            "按周 ABA 排名分档给系数，按 max_rank 从小到大匹配；最后一段 max_rank 必须为 null（不设上限）。"
            "默认 ≤10000→4、≤200000→3、≤500000→2、其余→1。"
        ),
        type_name="array",
        constraints={
            "item_type": "object",
            "min_items": 1,
            "max_items": 20,
            "required_fields": ["max_rank", "coef"],
            "item_schema": {
                "max_rank": {"type": "integer", "nullable": True, "min": 1, "note": "仅最后一段可为 null"},
                "coef": {"type": "integer", "min": 0, "max": 100},
            },
            "order": "max_rank 严格递增；仅最后一段可为 null（不设上限）",
            "examples": copy.deepcopy(DEFAULT_SETTINGS["value_tier.aba_bands"]),
        },
    ),
    _spec(
        "value_tier.total_bands",
        label="合计得分价值层级",
        description=(
            "按自然排名系数 + ABA 系数合计得分分层；各段须从 0 起连续覆盖至无上限且互不重叠，最高段 max 必须为 null。"
            "默认 ≥5 高价值、3–4 中价值、≤2 低价值。"
        ),
        type_name="array",
        constraints={
            "item_type": "object",
            "min_items": 1,
            "max_items": 20,
            "required_fields": ["min", "max", "label"],
            "item_schema": {
                "min": {"type": "integer", "min": 0, "max": 1000000},
                "max": {"type": "integer", "nullable": True, "min": 0, "max": 1000000},
                "label": {"type": "string", "min_length": 1, "max_length": 20},
            },
            "order": "区间互不重叠、无空档，按 min 覆盖 0 至无上限；显示顺序可保持默认高→低",
            "unique_labels": True,
            "examples": copy.deepcopy(DEFAULT_SETTINGS["value_tier.total_bands"]),
        },
    ),
    _spec(
        "value_tier.aba_main_max",
        label="主表默认周 ABA 阈值",
        description="自然位主表默认仅展示周 ABA 排名 ≤ 该阈值的词；null 表示关闭该默认过滤（默认 1,000,000）。",
        type_name="integer",
        constraints={
            "min": 0,
            "max": 1000000000,
            "nullable": True,
            "note": "null 表示不按默认阈值过滤；0 仍按数值过滤。",
        },
    ),
    # ---- 广告窗口 ----
    _spec(
        "window.default_days",
        label="默认广告窗口天数",
        description="界面默认展示/查询的广告窗口天数；常用 1（单日）、7、30，也可使用其他正整数。",
        type_name="integer",
        constraints={
            "min": 1,
            "max": 3650,
            "recommended": [1, 7, 30],
            "note": "允许任意正整数 1–3650，不限于 1/7/30。",
        },
    ),
    # ---- 总览（DEFAULT_SETTINGS 中的其余键）----
    _spec(
        "overview.compare_day",
        label="总览默认对比日",
        description="总览页默认对比业务日；留空表示未选择对比期。",
        type_name="date",
        constraints=_REFERENCE_DAY_CONSTRAINTS,
    ),
    # ---- 规则（只读）----
    _spec(
        "rules.enabled",
        label="全局规则主开关",
        description=(
            "所有规则的总开关；关闭时所有产品与通用规则均不启用（master_disabled）。"
            "由规则集发布或全局开关接口控制，不能通过设置接口直接改写。"
        ),
        type_name="boolean",
        constraints={"readonly_by": "rules_global_switch"},
        editable=False,
        readonly_reason="由规则集发布接口或 POST /api/v1/rulesets/global-switch 控制，设置接口只读展示。",
    ),
]

_SPEC_BY_KEY: Dict[str, Dict[str, Any]] = {item["key"]: item for item in SETTING_SPECS}
if set(_SPEC_BY_KEY) != set(DEFAULT_SETTINGS):
    missing = sorted(set(DEFAULT_SETTINGS) - set(_SPEC_BY_KEY))
    extra = sorted(set(_SPEC_BY_KEY) - set(DEFAULT_SETTINGS))
    raise RuntimeError(f"设置 schema 与 DEFAULT_SETTINGS 不一致：缺少 {missing}，多出 {extra}")


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_iso_date(key: str, value: Any) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _SettingsError(
            422,
            "INVALID_SETTING_TYPE",
            f"设置项 {key} 必须是 YYYY-MM-DD 日期字符串，或 null/空字符串。",
            "请使用形如 2027-01-03 的日期；留空请传 null 或 \"\"。",
            field=key,
            value=value,
            key=key,
        )
    text = value.strip()
    if text == "":
        return None
    if len(text) != 10 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise _SettingsError(
            422,
            "INVALID_SETTING_FORMAT",
            f"设置项 {key} 的日期格式无效：{value!r} 不是 YYYY-MM-DD。",
            "请填写真实存在的日期，例如 2027-01-03；或留空（null/空字符串）。",
            field=key,
            value=value,
            key=key,
        )
    try:
        date.fromisoformat(text)
    except ValueError:
        raise _SettingsError(
            422,
            "INVALID_SETTING_FORMAT",
            f"设置项 {key} 的日期无效：{value!r} 不是真实存在的公历日期。",
            "请检查年月日是否正确，例如 2027-01-03。",
            field=key,
            value=value,
            key=key,
        )
    return text


def _validate_int(
    key: str,
    value: Any,
    *,
    min_value: int,
    max_value: int,
    nullable: bool = False,
) -> Optional[int]:
    label = _SPEC_BY_KEY[key]["label"]
    if value is None and nullable:
        return None
    if not _is_strict_int(value):
        suffix = "整数或 null" if nullable else "整数"
        raise _SettingsError(
            422,
            "INVALID_SETTING_TYPE",
            f"设置项 {key}（{label}）必须是{suffix}，不能传入布尔值、小数或文本。",
            f"请传入 {min_value}–{max_value} 范围内的整数" + ("，或 null。" if nullable else "。"),
            field=key,
            value=value,
            key=key,
        )
    if value < min_value or value > max_value:
        raise _SettingsError(
            422,
            "INVALID_SETTING_RANGE",
            f"设置项 {key}（{label}）超出范围：{value} 不在 {min_value}–{max_value} 内。",
            f"请调整为 {min_value}–{max_value} 范围内的整数。",
            field=key,
            value=value,
            key=key,
        )
    return int(value)


def _validate_bool(key: str, value: Any) -> bool:
    if not isinstance(value, bool):
        label = _SPEC_BY_KEY[key]["label"]
        raise _SettingsError(
            422,
            "INVALID_SETTING_TYPE",
            f"设置项 {key}（{label}）必须是布尔值 true 或 false。",
            "请传入 JSON 布尔值 true/false，不要传字符串或数字。",
            field=key,
            value=value,
            key=key,
        )
    return value


def _validate_cumulative_bands(key: str, value: Any, limit_field: str, limit_label: str) -> List[Dict[str, Any]]:
    spec = _SPEC_BY_KEY[key]
    label = spec["label"]
    if not isinstance(value, list):
        raise _SettingsError(
            422,
            "INVALID_SETTING_TYPE",
            f"设置项 {key}（{label}）必须是分段对象数组。",
            f"请传入形如 [{{\"{limit_field}\": 5, \"coef\": 4}}, ...] 的数组。",
            field=key,
            value=value,
            key=key,
        )
    if len(value) < 1 or len(value) > 20:
        raise _SettingsError(
            422,
            "INVALID_SETTING_RANGE",
            f"设置项 {key}（{label}）的分段数量必须为 1–20 段，当前为 {len(value)} 段。",
            "请保留至少 1 段、最多 20 段的分段配置。",
            field=key,
            value=value,
            key=key,
        )
    out: List[Dict[str, Any]] = []
    prev_limit: Optional[int] = None
    allowed_fields = {limit_field, "coef"}
    for index, raw_item in enumerate(value):
        field_base = f"{key}[{index}]"
        if not isinstance(raw_item, dict):
            raise _SettingsError(
                422,
                "INVALID_SETTING_TYPE",
                f"设置项 {key} 第 {index + 1} 段必须是对象。",
                f"每段必须包含 {limit_field} 与 coef 字段。",
                field=field_base,
                value=raw_item,
                key=key,
            )
        extra_keys = [k for k in raw_item.keys() if k not in allowed_fields]
        if extra_keys:
            extra_key = extra_keys[0]
            raise _SettingsError(
                422,
                "INVALID_SETTING_VALUE",
                f"设置项 {key} 第 {index + 1} 段存在不支持的字段：{extra_key}。",
                f"每段仅支持 {limit_field} 与 coef 两个字段，请移除多余字段。",
                field=f"{field_base}.{extra_key}",
                value=raw_item.get(extra_key),
                key=key,
            )
        if "coef" not in raw_item:
            raise _SettingsError(
                422,
                "INVALID_SETTING_VALUE",
                f"设置项 {key} 第 {index + 1} 段缺少 coef 字段。",
                "每段必须同时提供名次上限与 coef 系数。",
                field=f"{field_base}.coef",
                value=None,
                key=key,
            )
        if limit_field not in raw_item:
            raise _SettingsError(
                422,
                "INVALID_SETTING_VALUE",
                f"设置项 {key} 第 {index + 1} 段缺少 {limit_field} 字段。",
                f"每段必须同时提供 {limit_field} 与 coef；最后一段 {limit_field} 传 null 表示不设上限。",
                field=f"{field_base}.{limit_field}",
                value=None,
                key=key,
            )
        coef = raw_item["coef"]
        if not _is_strict_int(coef):
            raise _SettingsError(
                422,
                "INVALID_SETTING_TYPE",
                f"设置项 {key} 第 {index + 1} 段的 coef 必须是整数。",
                "coef 请传入 0–100 的整数。",
                field=f"{field_base}.coef",
                value=coef,
                key=key,
            )
        if coef < 0 or coef > 100:
            raise _SettingsError(
                422,
                "INVALID_SETTING_RANGE",
                f"设置项 {key} 第 {index + 1} 段的 coef 超出范围：{coef} 不在 0–100 内。",
                "coef 请调整为 0–100 的整数。",
                field=f"{field_base}.coef",
                value=coef,
                key=key,
            )
        limit = raw_item[limit_field]
        is_last = index == len(value) - 1
        if limit is None:
            if not is_last:
                raise _SettingsError(
                    422,
                    "INVALID_SETTING_BANDS",
                    f"设置项 {key} 第 {index + 1} 段的 {limit_field} 不能为 null：只有最后一段可不设上限。",
                    f"请把 null 仅放在最后一段，并保证 {limit_label} 严格递增。",
                    field=f"{field_base}.{limit_field}",
                    value=None,
                    key=key,
                )
        else:
            if not _is_strict_int(limit):
                raise _SettingsError(
                    422,
                    "INVALID_SETTING_TYPE",
                    f"设置项 {key} 第 {index + 1} 段的 {limit_field} 必须是正整数或 null。",
                    "名次上限请传入正整数；最后一段传 null 表示不设上限。",
                    field=f"{field_base}.{limit_field}",
                    value=limit,
                    key=key,
                )
            if limit < 1:
                raise _SettingsError(
                    422,
                    "INVALID_SETTING_RANGE",
                    f"设置项 {key} 第 {index + 1} 段的 {limit_label} 必须为正整数，当前为 {limit}。",
                    "自然排名/周 ABA 排名上限请使用 ≥1 的整数；不设上限请用 null。",
                    field=f"{field_base}.{limit_field}",
                    value=limit,
                    key=key,
                )
            if prev_limit is not None and limit <= prev_limit:
                raise _SettingsError(
                    422,
                    "INVALID_SETTING_BANDS",
                    f"设置项 {key} 的 {limit_field} 必须严格递增：第 {index + 1} 段 {limit} 不大于上一段 {prev_limit}。",
                    f"请按{limit_label}从小到大排列各分段，且不要重复或倒序。",
                    field=f"{field_base}.{limit_field}",
                    value=limit,
                    key=key,
                )
            prev_limit = limit
        out.append({limit_field: limit, "coef": int(coef)})
    last_limit = out[-1][limit_field]
    if last_limit is not None:
        raise _SettingsError(
            422,
            "INVALID_SETTING_BANDS",
            f"设置项 {key} 最后一段的 {limit_field} 必须为 null（覆盖所有剩余名次）。",
            "请在最后增加不设上限的兜底分段（上限为 null）。",
            field=f"{key}[{len(out) - 1}].{limit_field}",
            value=last_limit,
            key=key,
        )
    return out


def _validate_total_bands(key: str, value: Any) -> List[Dict[str, Any]]:
    label = _SPEC_BY_KEY[key]["label"]
    if not isinstance(value, list):
        raise _SettingsError(
            422,
            "INVALID_SETTING_TYPE",
            f"设置项 {key}（{label}）必须是分段对象数组。",
            "请传入形如 [{\"min\": 5, \"max\": null, \"label\": \"高\"}, ...] 的数组。",
            field=key,
            value=value,
            key=key,
        )
    if len(value) < 1 or len(value) > 20:
        raise _SettingsError(
            422,
            "INVALID_SETTING_RANGE",
            f"设置项 {key}（{label}）的分段数量必须为 1–20 段，当前为 {len(value)} 段。",
            "请保留至少 1 段、最多 20 段的分层配置。",
            field=key,
            value=value,
            key=key,
        )
    out: List[Dict[str, Any]] = []
    seen_labels = set()
    allowed_fields = {"min", "max", "label"}
    for index, raw_item in enumerate(value):
        field_base = f"{key}[{index}]"
        if not isinstance(raw_item, dict):
            raise _SettingsError(
                422,
                "INVALID_SETTING_TYPE",
                f"设置项 {key} 第 {index + 1} 段必须是对象。",
                "每段必须包含 min、max、label 字段。",
                field=field_base,
                value=raw_item,
                key=key,
            )
        extra_keys = [k for k in raw_item.keys() if k not in allowed_fields]
        if extra_keys:
            extra_key = extra_keys[0]
            raise _SettingsError(
                422,
                "INVALID_SETTING_VALUE",
                f"设置项 {key} 第 {index + 1} 段存在不支持的字段：{extra_key}。",
                "每段仅支持 min、max、label 三个字段，请移除多余字段。",
                field=f"{field_base}.{extra_key}",
                value=raw_item.get(extra_key),
                key=key,
            )
        for required in ("min", "max", "label"):
            if required not in raw_item:
                raise _SettingsError(
                    422,
                    "INVALID_SETTING_VALUE",
                    f"设置项 {key} 第 {index + 1} 段缺少 {required} 字段。",
                    "每段必须同时提供 min、max、label；最高段 max 传 null 表示无上限。",
                    field=f"{field_base}.{required}",
                    value=None,
                    key=key,
                )
        min_value = raw_item["min"]
        max_value = raw_item["max"]
        raw_label = raw_item["label"]
        if not _is_strict_int(min_value):
            raise _SettingsError(
                422,
                "INVALID_SETTING_TYPE",
                f"设置项 {key} 第 {index + 1} 段的 min 必须是整数。",
                "min 请传入 0–1000000 的整数。",
                field=f"{field_base}.min",
                value=min_value,
                key=key,
            )
        if min_value < 0 or min_value > 1000000:
            raise _SettingsError(
                422,
                "INVALID_SETTING_RANGE",
                f"设置项 {key} 第 {index + 1} 段的 min 超出范围：{min_value} 不在 0–1000000 内。",
                "min 请调整为 0–1000000 的整数。",
                field=f"{field_base}.min",
                value=min_value,
                key=key,
            )
        if max_value is not None:
            if not _is_strict_int(max_value):
                raise _SettingsError(
                    422,
                    "INVALID_SETTING_TYPE",
                    f"设置项 {key} 第 {index + 1} 段的 max 必须是整数或 null。",
                    "max 请传入非负整数；最高段传 null 表示无上限。",
                    field=f"{field_base}.max",
                    value=max_value,
                    key=key,
                )
            if max_value < 0 or max_value > 1000000:
                raise _SettingsError(
                    422,
                    "INVALID_SETTING_RANGE",
                    f"设置项 {key} 第 {index + 1} 段的 max 超出范围：{max_value} 不在 0–1000000 内。",
                    "max 请调整为 0–1000000 的整数或 null。",
                    field=f"{field_base}.max",
                    value=max_value,
                    key=key,
                )
            if max_value < min_value:
                raise _SettingsError(
                    422,
                    "INVALID_SETTING_BANDS",
                    f"设置项 {key} 第 {index + 1} 段的上限 {max_value} 不能小于下限 {min_value}。",
                    "请确保每段 max ≥ min；最高段 max 可为 null。",
                    field=f"{field_base}.max",
                    value=max_value,
                    key=key,
                )
        if not isinstance(raw_label, str):
            raise _SettingsError(
                422,
                "INVALID_SETTING_TYPE",
                f"设置项 {key} 第 {index + 1} 段的 label 必须是文本。",
                "label 请传入 1–20 个字符的中文层级名称，如 高/中/低。",
                field=f"{field_base}.label",
                value=raw_label,
                key=key,
            )
        label_text = raw_label.strip()
        if not label_text or len(label_text) > 20:
            raise _SettingsError(
                422,
                "INVALID_SETTING_FORMAT",
                f"设置项 {key} 第 {index + 1} 段的 label 必须为 1–20 个非空字符。",
                "请填写简短的中文层级名称，如 高、中、低。",
                field=f"{field_base}.label",
                value=raw_label,
                key=key,
            )
        if label_text in seen_labels:
            raise _SettingsError(
                422,
                "INVALID_SETTING_VALUE",
                f"设置项 {key} 的层级标签不能重复：{label_text}。",
                "每个价值层级请使用唯一标签，便于筛选与展示。",
                field=f"{field_base}.label",
                value=raw_label,
                key=key,
            )
        seen_labels.add(label_text)
        out.append({"min": int(min_value), "max": None if max_value is None else int(max_value), "label": label_text})

    indexed = sorted(enumerate(out), key=lambda pair: pair[1]["min"])
    expected = 0
    for rank, (orig_index, band) in enumerate(indexed):
        if band["min"] != expected:
            if band["min"] > expected:
                reason = f"缺少覆盖 {expected}–{band['min'] - 1} 的分段"
            else:
                reason = f"与上一分段重叠（期望下一段从 {expected} 开始）"
            raise _SettingsError(
                422,
                "INVALID_SETTING_BANDS",
                f"设置项 {key} 的价值层级分段必须从 0 起连续覆盖且互不重叠：{reason}。",
                "请调整各段 min/max，使分段从 0 到无上限连续覆盖且不重叠。",
                field=f"{key}[{orig_index}].min",
                value=band["min"],
                key=key,
            )
        if band["max"] is None:
            if rank != len(indexed) - 1:
                raise _SettingsError(
                    422,
                    "INVALID_SETTING_BANDS",
                    f"设置项 {key} 只有最高分段可以不设上限（max=null），但第 {orig_index + 1} 段还有后续区间。",
                    "请把 max=null 只放在最高分段，并保证其他分段 max 有明确上限。",
                    field=f"{key}[{orig_index}].max",
                    value=None,
                    key=key,
                )
            expected = None  # type: ignore[assignment]
        else:
            expected = band["max"] + 1
            if rank == len(indexed) - 1:
                raise _SettingsError(
                    422,
                    "INVALID_SETTING_BANDS",
                    f"设置项 {key} 的最高分段必须覆盖到无上限（max=null），当前最高段 max 为 {band['max']}。",
                    "请把最高分段的 max 调整为 null，避免更高得分没有层级。",
                    field=f"{key}[{orig_index}].max",
                    value=band["max"],
                    key=key,
                )
    return out


def _validate_setting_value(key: str, value: Any) -> Any:
    spec = _SPEC_BY_KEY[key]
    if key in ("general.reference_day", "overview.compare_day"):
        return _validate_iso_date(key, value)
    if key == "general.currency":
        if not isinstance(value, str):
            raise _SettingsError(
                422,
                "INVALID_SETTING_TYPE",
                f"设置项 {key}（{spec['label']}）必须是字符串或空字符串。",
                "请传入 3 位大写币种代码（如 USD、CNY）或空字符串。",
                field=key,
                value=value,
                key=key,
            )
        if value == "":
            return ""
        if not re.fullmatch(r"[A-Z]{3}", value):
            raise _SettingsError(
                422,
                "INVALID_SETTING_FORMAT",
                f"设置项 {key}（{spec['label']}）格式无效：{value!r} 不是 3 位大写币种代码。",
                "请使用 ISO 4217 三位大写字母（如 USD、CNY、EUR），或留空字符串表示未指定。",
                field=key,
                value=value,
                key=key,
            )
        return value
    if key == "general.timezone":
        if not isinstance(value, str):
            raise _SettingsError(
                422,
                "INVALID_SETTING_TYPE",
                f"设置项 {key}（{spec['label']}）必须是字符串或空字符串。",
                "请传入如 Asia/Shanghai 的时区标识，或留空字符串。",
                field=key,
                value=value,
                key=key,
            )
        if value == "":
            return ""
        if len(value) > 64 or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+)*", value):
            raise _SettingsError(
                422,
                "INVALID_SETTING_FORMAT",
                f"设置项 {key}（{spec['label']}）格式无效：{value!r} 不是预期的时区标识格式。",
                "请使用 Area/City（如 Asia/Shanghai）或 UTC 等基础格式；仅做格式校验，不自动推断或补全。",
                field=key,
                value=value,
                key=key,
            )
        return value
    if key == "product_code.separator":
        if not isinstance(value, str):
            raise _SettingsError(
                422,
                "INVALID_SETTING_TYPE",
                f"设置项 {key}（{spec['label']}）必须是字符串。",
                "请传入 1–8 个非空白字符的分隔符，如 -、_、/。",
                field=key,
                value=value,
                key=key,
            )
        if not re.fullmatch(r"\S{1,8}", value):
            raise _SettingsError(
                422,
                "INVALID_SETTING_FORMAT",
                f"设置项 {key}（{spec['label']}）格式无效：{value!r} 必须为 1–8 个非空白字符。",
                "请使用 -、_、/、| 等非空且不含空白的 1–8 个字符作为分隔符。",
                field=key,
                value=value,
                key=key,
            )
        return value
    if key in ("product_code.sku_fallback", "product_code.sku_prefix_legacy_regex_fallback",
               "product_code.legacy_mapping_enabled", "product_code.n_column_fallback", "rules.enabled"):
        return _validate_bool(key, value)
    if key == "product_code.segment_index":
        return _validate_int(key, value, min_value=1, max_value=20, nullable=False)
    if key == "product_phase.new_max_days":
        return _validate_int(key, value, min_value=1, max_value=3650, nullable=False)
    if key == "product_phase.growth_max_days":
        return _validate_int(key, value, min_value=1, max_value=3650, nullable=False)
    if key == "window.default_days":
        return _validate_int(key, value, min_value=1, max_value=3650, nullable=False)
    if key == "value_tier.aba_main_max":
        return _validate_int(key, value, min_value=0, max_value=1_000_000_000, nullable=True)
    if key == "value_tier.rank_bands":
        return _validate_cumulative_bands(key, value, "max_position", "自然排名上限")
    if key == "value_tier.aba_bands":
        return _validate_cumulative_bands(key, value, "max_rank", "周 ABA 排名上限")
    if key == "value_tier.total_bands":
        return _validate_total_bands(key, value)
    raise _SettingsError(
        422,
        "UNKNOWN_SETTING_KEY",
        f"未知设置项：{key}",
        "只允许修改已注册的可编辑设置项；可用 GET /api/v1/settings 查看键名与约束。",
        field=key,
        value=value,
        key=key,
    )


def _validate_updates(updates_raw: Dict[str, Any], current_values: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(updates_raw, dict):
        raise _SettingsError(
            400,
            "BAD_REQUEST",
            "values 必须是对象（键为设置项 key）。",
            "请提交 {\"values\": {\"product_code.separator\": \"-\", ...}}。",
            field="values",
            value=updates_raw,
        )
    normalized: Dict[str, Any] = {}
    for key, raw_value in updates_raw.items():
        if not isinstance(key, str) or key not in _SPEC_BY_KEY:
            raise _SettingsError(
                422,
                "UNKNOWN_SETTING_KEY",
                f"未知设置项：{key}",
                "只允许修改已注册的可编辑设置项；可用 GET /api/v1/settings 查看全部键名与约束。",
                field=str(key),
                value=raw_value,
                key=str(key),
            )
        spec = _SPEC_BY_KEY[key]
        if not spec.get("editable", True):
            raise _SettingsError(
                422,
                "SETTING_READONLY",
                f"设置项 {key} 为只读，不能通过设置接口修改。",
                f"{spec.get('readonly_reason') or '该设置项由其他接口控制。'} 请使用对应的规则集接口。",
                field=key,
                value=raw_value,
                key=key,
            )
        normalized[key] = _validate_setting_value(key, raw_value)

    # 跨字段关系：新品期 < 成长期（按更新后的生效值判断）
    if "product_phase.new_max_days" in normalized or "product_phase.growth_max_days" in normalized:
        merged = copy.deepcopy(current_values)
        merged.update(normalized)
        new_days = merged.get("product_phase.new_max_days")
        growth_days = merged.get("product_phase.growth_max_days")
        if _is_strict_int(new_days) and _is_strict_int(growth_days) and new_days >= growth_days:
            trigger_key = (
                "product_phase.new_max_days"
                if "product_phase.new_max_days" in normalized
                else "product_phase.growth_max_days"
            )
            raise _SettingsError(
                422,
                "INVALID_SETTING_RELATION",
                f"产品阶段阈值关系无效：新品期天数上限（{new_days}）必须小于成长期天数上限（{growth_days}）。",
                "请同时调整 product_phase.new_max_days 与 product_phase.growth_max_days，使新品期 < 成长期。",
                field=trigger_key,
                value=normalized.get(trigger_key),
                key=trigger_key,
            )
    return normalized


def _build_view(ctx, conn) -> Dict[str, Any]:
    merged = all_settings(conn)
    defaults = copy.deepcopy(DEFAULT_SETTINGS)
    updated_rows = conn.execute("SELECT key, updated_at FROM settings").fetchall()
    updated_map = {row["key"]: row["updated_at"] for row in updated_rows}

    items: List[Dict[str, Any]] = []
    for spec in SETTING_SPECS:
        key = spec["key"]
        item: Dict[str, Any] = {
            "key": key,
            "value": copy.deepcopy(merged.get(key)),
            "default": copy.deepcopy(defaults.get(key)),
            "editable": bool(spec.get("editable", True)),
            "type": spec["type"],
            "group": spec["group"],
            "group_label": spec["group_label"],
            "label": spec["label"],
            "description": spec["description"],
            "constraints": copy.deepcopy(spec["constraints"]),
            "updated_at": updated_map.get(key),
        }
        if not item["editable"]:
            item["readonly_reason"] = spec.get("readonly_reason", "")
        items.append(item)

    groups = [
        {
            "id": group_id,
            "label": GROUP_LABELS[group_id],
            "keys": [spec["key"] for spec in SETTING_SPECS if spec["group"] == group_id],
        }
        for group_id in GROUP_ORDER
        if any(spec["group"] == group_id for spec in SETTING_SPECS)
    ]
    known_keys = set(_SPEC_BY_KEY)
    extra_values = {key: value for key, value in merged.items() if key not in known_keys}
    editable_keys = [spec["key"] for spec in SETTING_SPECS if spec.get("editable", True)]
    readonly_keys = [spec["key"] for spec in SETTING_SPECS if not spec.get("editable", True)]

    return {
        "items": items,
        "groups": groups,
        "values": merged,
        "defaults": defaults,
        "editable_keys": editable_keys,
        "readonly_keys": readonly_keys,
        "extra_values": extra_values,
        "rules_global_switch": {
            "key": "rules.enabled",
            "current": bool(merged.get("rules.enabled", False)),
            "control_endpoint": "POST /api/v1/rulesets/global-switch",
            "note": "全局规则主开关由规则集发布/全局开关接口控制，不属于设置 PUT 可写白名单。",
        },
        "meta": {
            "settings_schema_version": SETTINGS_SCHEMA_VERSION,
            "app_version": ctx.config.app_version,
            "mode": ctx.mode,
            "storage": "settings 表（SQLite）；未存储键回退 DEFAULT_SETTINGS 默认值",
        },
    }


def _apply_updates(ctx, conn, updates_raw: Dict[str, Any]) -> Dict[str, Any]:
    current = all_settings(conn)
    normalized = _validate_updates(updates_raw, current)

    changes: List[Dict[str, Any]] = []
    unchanged: List[str] = []
    for key, new_value in normalized.items():
        old_value = copy.deepcopy(current.get(key))
        if old_value != new_value:
            changes.append({"key": key, "from": old_value, "to": new_value})
        else:
            unchanged.append(key)

    now = ctx.clock()
    event_id: Optional[str] = None
    if changes:
        with transaction(conn):
            for change in changes:
                set_setting(conn, change["key"], change["to"], ctx.clock)
            event_id = "E" + uuid.uuid4().hex[:16].upper()
            detail = {
                "source": "settings_api",
                "keys": [change["key"] for change in changes],
                "changes": changes,
            }
            conn.execute(
                "INSERT INTO event (id, scope_id, at, kind, action_id, term, evidence_snap, detail_json) "
                "VALUES (?, NULL, ?, ?, NULL, NULL, NULL, ?)",
                (event_id, now, EVENT_KIND_SETTINGS_UPDATE, json.dumps(detail, ensure_ascii=False)),
            )

    view = _build_view(ctx, conn)
    view.update(
        {
            "updated": changes,
            "updated_keys": [change["key"] for change in changes],
            "unchanged_keys": unchanged,
            "no_change": not changes,
            "event_id": event_id,
            "saved_at": now,
        }
    )
    return view


def register(router):
    @router.get("/api/v1/settings")
    def settings_get(ctx, req):
        conn = ctx.open_db(read_only=True)
        try:
            return _build_view(ctx, conn)
        finally:
            conn.close()

    @router.put("/api/v1/settings")
    def settings_put(ctx, req):
        body = req.json()
        if "values" not in body:
            raise _SettingsError(
                400,
                "BAD_REQUEST",
                "请求体缺少 values 对象。",
                "请提交 {\"values\": {\"product_code.separator\": \"-\", ...}}，仅包含需要修改的设置项。",
                field="values",
                value=None,
            )
        updates_raw = body.get("values")
        if not isinstance(updates_raw, dict):
            raise _SettingsError(
                400,
                "BAD_REQUEST",
                "values 必须是对象（键为设置项 key）。",
                "请提交 {\"values\": {...}} 形式的部分更新，键名可用 GET /api/v1/settings 查看。",
                field="values",
                value=updates_raw,
            )
        conn = ctx.open_db()
        try:
            return _apply_updates(ctx, conn, updates_raw)
        finally:
            conn.close()


__all__ = [
    "SETTING_SPECS",
    "SETTINGS_SCHEMA_VERSION",
    "EVENT_KIND_SETTINGS_UPDATE",
    "register",
]
