# -*- coding: utf-8 -*-
"""规则引擎：规范化/校验/条件求值/动作建议（无 HTTP、无数据库依赖）。

口径（需求说明 v1.0 §5.5、执行书 §4.2、契约 06 §8）：
- 指标白名单：CVR、ACOS、CPC、点击量、订单数、花费、展示量、点击率；阈值按口径存小数（0.3=30%）。
- 分母为 0 或字段缺失 → 实测值未知，该条件不命中；AND/OR 仅在最终真值为真时命中。
- 已暂停保护：状态为已暂停的行不被任何规则命中（暂停/调价均保护）。
- 动作边界：暂停→关键词/商品定向/广告活动/广告组；调价→关键词/商品定向；
  商品广告、优化Listing、检查详情页、广告组默认竞价、派生字段均按“首期不支持”列入 unsupported。
- 自然位观察规则（action=observe / scope=natural / rank_condition）只产生观察告警，不生成上传动作。
"""

from __future__ import annotations

import re
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import constants as C

MICRO = 1_000_000
BID_QUANT = Decimal("0.01")


class RuleValidationError(Exception):
    """规则校验失败（含中文问题列表）。"""

    def __init__(self, issues: List[Dict[str, Any]]):
        self.issues = issues or [{"code": "RULE_INVALID", "message": "规则配置不合法。", "hint": ""}]
        first = self.issues[0]
        super().__init__(first.get("message") or "规则配置不合法。")

    @property
    def message(self) -> str:
        return self.issues[0].get("message") or "规则配置不合法。"


class _Unsupported(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class _Invalid(Exception):
    def __init__(self, code: str, message: str, hint: str = "", field: Optional[str] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.field = field


def _issue(code: str, message: str, hint: str = "", **extra: Any) -> Dict[str, Any]:
    item: Dict[str, Any] = {"code": code, "message": message, "hint": hint}
    for key, value in extra.items():
        if value is not None:
            item[key] = value
    return item


# ---------------------------------------------------------------------------
# 规范化辅助
# ---------------------------------------------------------------------------
def _as_float(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or value is None:
        raise _Invalid("INVALID_NUMBER", f"{field_name} 必须是数字。", "请填写数字阈值。", field=field_name)
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip().replace(",", "")
        text = re.sub(r"[\s%％$¥￥€£]", "", text)
        if text == "":
            raise _Invalid("INVALID_NUMBER", f"{field_name} 不能为空。", "请填写数字阈值。", field=field_name)
        try:
            number = float(text)
        except ValueError:
            raise _Invalid("INVALID_NUMBER", f"{field_name} 不是有效数字：{value}", "请填写数字阈值。", field=field_name)
    if number != number or number in (float("inf"), float("-inf")):
        raise _Invalid("INVALID_NUMBER", f"{field_name} 不是有限数字。", "请填写数字阈值。", field=field_name)
    return number


def _parse_op(raw: Any) -> str:
    text = str(raw or "").strip()
    text = C.OP_ALIASES.get(text, text)
    # 兼容 > 与 >＝ 等全角组合
    text = text.replace("＝", "=")
    if text not in C.VALID_OPS:
        raise _Invalid(
            "INVALID_OP",
            f"比较符不合法：{raw!s}（允许 > >= < <= = !=）。",
            "请填写 >、>=、<、<=、= 或 !=。",
            field="op",
        )
    return text


def _parse_color(raw: Any, action_label: Optional[str]) -> Tuple[str, List[Dict[str, Any]]]:
    warnings: List[Dict[str, Any]] = []
    default = {
        C.ACTION_PAUSE: "FFC7CE",
        C.ACTION_LOWER: "FCE4D6",
        C.ACTION_RAISE: "C6EFCE",
        C.ACTION_OBSERVE: "FFF2CC",
    }.get(action_label or "", "F2F2F2")
    if raw is None or str(raw).strip() == "":
        return default, warnings
    text = str(raw).strip()
    match = re.fullmatch(r"#?([0-9A-Fa-f]{6})", text)
    if match:
        color = match.group(1).upper()
        return C.OLD_COLOR_TO_NEW.get(color, color), warnings
    name = re.sub(r"\s+", "", text)
    if name in C.COLOR_NAME_TO_HEX:
        return C.COLOR_NAME_TO_HEX[name], warnings
    warnings.append(_issue("INVALID_COLOR", f"标记颜色无法识别（{text}），已使用默认颜色 {default}。", "请填写 6 位 HEX 或颜色名称。"))
    return default, warnings


def _parse_action(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        raise _Invalid("ACTION_REQUIRED", "规则缺少动作。", "请填写暂停、降低竞价或提高竞价。", field="action")
    if text in C.UNSUPPORTED_ACTIONS or "优化listing" in text.lower() or "检查详情" in text:
        raise _Unsupported(f"首期不支持动作「{text}」")
    normalized = C.ACTION_ALIASES.get(text) or C.ACTION_ALIASES.get(text.lower())
    if normalized is None:
        raise _Invalid(
            "UNKNOWN_ACTION",
            f"未知动作：{text}（首期仅支持暂停、降低竞价、提高竞价）。",
            "请使用暂停 / 降低竞价 / 提高竞价。",
            field="action",
        )
    return normalized


def _parse_entities(raw: Any, action: str, warnings: List[Dict[str, Any]]) -> List[str]:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        if action == C.ACTION_OBSERVE:
            return list(C.AD_ROW_RULE_ENTITIES)
        if action in C.BID_ACTIONS:
            raise _Invalid("ENTITIES_REQUIRED", "调价规则必须指定适用实体（关键词/商品定向）。", "请指定 entities。", field="entities")
        raw = ["全部"]
    if isinstance(raw, str):
        tokens = [t.strip() for t in re.split(r"[、,，/;；|]+", raw) if t.strip()]
    elif isinstance(raw, (list, tuple, set)):
        tokens = [str(t).strip() for t in raw if str(t).strip()]
    else:
        tokens = [str(raw).strip()]

    if not tokens:
        raise _Invalid("ENTITIES_REQUIRED", "规则适用实体不能为空。", "请指定适用实体。", field="entities")

    entities: List[str] = []
    explicit_unsupported: List[str] = []
    for token in tokens:
        mapped = C.ENTITY_ALIASES.get(token) or C.ENTITY_ALIASES.get(token.lower())
        if mapped is None:
            raise _Invalid(
                "UNKNOWN_ENTITY",
                f"未知实体层级：{token}。",
                "首期支持：关键词、商品定向、广告活动、广告组。",
                field="entities",
            )
        if mapped == "ALL":
            for expanded in (C.ENTITY_KEYWORD, C.ENTITY_TARGETING):
                if expanded not in entities:
                    entities.append(expanded)
            continue
        if mapped in C.UNSUPPORTED_ENTITIES:
            explicit_unsupported.append(mapped)
            continue
        if mapped not in entities:
            entities.append(mapped)

    if explicit_unsupported:
        if not entities:
            raise _Unsupported("首期不支持商品广告层级（暂停/调价均不适用于商品广告）")
        warnings.append(
            _issue(
                "ENTITY_REMOVED",
                "已移除首期不支持的层级：商品广告。",
                "首期仅支持关键词、商品定向、广告活动、广告组。",
            )
        )
    if not entities:
        if action == C.ACTION_OBSERVE:
            entities = list(C.AD_ROW_RULE_ENTITIES)
        else:
            raise _Invalid("ENTITIES_REQUIRED", "规则适用实体不能为空。", "请指定适用实体。", field="entities")

    if action in C.BID_ACTIONS:
        invalid = [e for e in entities if e not in C.BID_ENTITIES]
        if invalid:
            raise _Unsupported(f"调价仅支持关键词/商品定向，不支持层级：{'、'.join(invalid)}（含广告组默认竞价）")
    elif action == C.ACTION_PAUSE:
        invalid = [e for e in entities if e not in C.PAUSE_ENTITIES]
        if invalid:
            raise _Unsupported(f"暂停不支持层级：{'、'.join(invalid)}")
    return entities


def _resolve_field(raw: Any) -> str:
    """把字段名/旧列字母映射到规范字段；白名单外字段返回原名以便判 unsupported。"""
    text = str(raw or "").strip()
    if not text:
        raise _Invalid("FIELD_REQUIRED", "条件字段不能为空。", "请填写白名单指标字段。", field="field")
    if text in C.METRIC_WHITELIST:
        return text
    if text in C.FIELD_ALIASES:
        return C.FIELD_ALIASES[text]
    lower = text.lower()
    if lower in C.FIELD_ALIASES:
        return C.FIELD_ALIASES[lower]
    upper = text.upper()
    if upper in C.LEGACY_COLUMN_LETTER_FIELDS:
        return C.LEGACY_COLUMN_LETTER_FIELDS[upper]
    if upper in C.LEGACY_COLUMN_LETTER_FIELDS_ALT:
        return C.LEGACY_COLUMN_LETTER_FIELDS_ALT[upper]
    raise _Invalid("UNKNOWN_FIELD", f"无法识别的条件字段：{text}。", "首期指标仅支持 CVR、ACOS、CPC、点击量、订单数、花费、展示量、点击率。", field="field")


def _parse_condition(
    raw: Any,
    *,
    legacy_percent: bool,
    index: int,
    warnings: List[Dict[str, Any]],
) -> Dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise _Invalid("INVALID_CONDITION", f"第 {index} 个条件格式不正确。", "条件必须是包含字段/比较符/阈值的对象。")
    field_raw = raw.get("field", raw.get("字段", raw.get("条件字段")))
    field = _resolve_field(field_raw)
    if field not in C.METRIC_WHITELIST:
        reason = C.FIELD_UNSUPPORTED_REASONS.get(field) or f"首期规则指标不支持「{field}」"
        raise _Unsupported(reason)
    op = _parse_op(raw.get("op", raw.get("operator", raw.get("比较符"))))
    value_raw = raw.get("value", raw.get("threshold", raw.get("阈值")))
    is_percent_text = isinstance(value_raw, str) and ("%" in value_raw or "％" in value_raw)
    value = _as_float(value_raw, "阈值")
    if field in C.RATIO_THRESHOLD_FIELDS:
        if is_percent_text:
            value = value / 100.0
        elif legacy_percent:
            # 旧 config.xlsx 的 ACOS/转化率/点击率阈值按百分数数字书写（30=30%、0.2=0.2%）
            value = value / 100.0
    return {
        "field": field,
        "op": op,
        "value": value,
        "raw_field": str(field_raw),
        "label": C.FIELD_LABELS.get(field, field),
    }


def _parse_bid_delta(raw: Mapping[str, Any], action: str, warnings: List[Dict[str, Any]]) -> Dict[str, Any]:
    if action not in C.BID_ACTIONS:
        return None
    delta: Optional[Dict[str, Any]] = None
    if raw.get("bid_delta") is not None:
        item = raw.get("bid_delta")
        if not isinstance(item, Mapping):
            raise _Invalid("INVALID_DELTA", "bid_delta 必须是 {type, value} 对象。", "如 {\"type\":\"percent\",\"value\":0.1}。", field="bid_delta")
        delta_type = str(item.get("type") or "percent").strip().lower()
        if delta_type in ("百分比", "percent", "pct", "%"):
            delta_type = "percent"
        elif delta_type in ("金额", "amount", "money", "currency"):
            delta_type = "amount"
        else:
            raise _Invalid("INVALID_DELTA", "调价幅度类型只能是 percent 或 amount。", "请使用 percent（小数，0.1=10%）或 amount（主币种金额）。", field="bid_delta")
        delta = {"type": delta_type, "value": _as_float(item.get("value"), "调价幅度")}
    elif raw.get("bid_delta_percent") is not None:
        delta = {"type": "percent", "value": _as_float(raw.get("bid_delta_percent"), "调价幅度")}
    elif raw.get("bid_delta_amount") is not None:
        delta = {"type": "amount", "value": _as_float(raw.get("bid_delta_amount"), "调价幅度")}
    elif raw.get("adj_percent") is not None:
        delta = {"type": "percent", "value": _as_float(raw.get("adj_percent"), "调价幅度") / 100.0}
    elif raw.get("adj") is not None:
        delta = {"type": "percent", "value": _as_float(raw.get("adj"), "调价幅度") / 100.0}
    if delta is None:
        raise _Invalid("DELTA_REQUIRED", "降低/提高竞价规则必须填写调价幅度。", "请提供 bid_delta（percent 小数或 amount 金额）。", field="bid_delta")
    if delta["value"] <= 0:
        raise _Invalid("INVALID_DELTA", "调价幅度必须大于 0。", "请填写正的调价幅度。", field="bid_delta")
    if delta["type"] == "percent" and delta["value"] > 5:
        raise _Invalid("INVALID_DELTA", "百分比调价幅度过大（应使用小数，如 0.1 表示 10%）。", "请以小数形式填写，如 0.1。", field="bid_delta")
    return delta


def _derive_logic(raw: Mapping[str, Any], raw_conditions: Sequence[Any], warnings: List[Dict[str, Any]]) -> str:
    logic_raw = raw.get("logic")
    if logic_raw is not None and str(logic_raw).strip() != "":
        text = str(logic_raw).strip().lower()
        if text in ("or", "或"):
            return "or"
        if text in ("and", "且", "与"):
            return "and"
        raise _Invalid("INVALID_LOGIC", "逻辑只能是 and/且 或 or/或。", "请使用 and 或 or。", field="logic")
    row_logics = set()
    for idx, item in enumerate(raw_conditions):
        if idx == 0 or not isinstance(item, Mapping):
            continue
        value = item.get("logic", item.get("与前条件逻辑"))
        text = str(value or "").strip().lower()
        if text in ("or", "或"):
            row_logics.add("or")
        elif text in ("and", "且", "与"):
            row_logics.add("and")
    if row_logics == {"or", "and"}:
        warnings.append(_issue("MIXED_LOGIC", "规则内混用且/或，按「或」处理；建议拆成多条规则。", "旧配置建议规则内只用「且」。"))
        return "or"
    if row_logics == {"or"}:
        return "or"
    return "and"


def normalize_rule(
    raw: Mapping[str, Any],
    *,
    index: int = 0,
    legacy_percent: bool = False,
    strict: bool = False,
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """规范化单条规则。

    返回 ``(rule, warnings, unsupported_info)``：
    - 合法支持：rule=dict，unsupported=None；
    - 首期不支持：rule=None，unsupported={rule_id, name, reason, raw}（不自动启用）；
    - 非法（strict=True 抛 RuleValidationError）。
    """
    warnings: List[Dict[str, Any]] = []
    if not isinstance(raw, Mapping):
        raise RuleValidationError([_issue("RULE_INVALID", f"第 {index + 1} 条规则格式不正确。", "规则应为 JSON 对象。")])
    raw_id = raw.get("id", raw.get("rule_id", raw.get("规则ID", raw.get("key"))))
    rule_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else f"R{index + 1:03d}"
    name = str(raw.get("name", raw.get("名称", rule_id)) or rule_id).strip()
    try:
        action = _parse_action(raw.get("action", raw.get("对应动作", raw.get("动作"))))
        scope_raw = str(raw.get("scope", raw.get("范围", "")) or "").strip().lower()
        rank_condition_raw = raw.get("rank_condition")
        natural_scope = scope_raw in ("natural", "自然位", "sif", "observe_rank") or rank_condition_raw is not None
        if natural_scope and action != C.ACTION_OBSERVE:
            raise _Unsupported("自然位规则仅允许观察（observe），不能生成上传动作")
        entities = _parse_entities(raw.get("entities", raw.get("entity_scope", raw.get("适用实体类型", raw.get("适用实体")))), action, warnings)
        raw_conditions = raw.get("conditions", raw.get("条件", []))
        if raw_conditions is None:
            raw_conditions = []
        if isinstance(raw_conditions, Mapping):
            raw_conditions = [raw_conditions]
        if not isinstance(raw_conditions, (list, tuple)):
            raise _Invalid("INVALID_CONDITIONS", "conditions 必须是条件数组。", "请提供条件列表。", field="conditions")
        conditions: List[Dict[str, Any]] = []
        for cond_index, cond_raw in enumerate(raw_conditions):
            conditions.append(_parse_condition(cond_raw, legacy_percent=legacy_percent, index=cond_index, warnings=warnings))

        rank_condition = None
        if rank_condition_raw is not None:
            if not isinstance(rank_condition_raw, Mapping):
                raise _Invalid("INVALID_RANK_CONDITION", "rank_condition 必须是对象。", "如 {\"op\":\"<=\",\"position\":20}。", field="rank_condition")
            rank_op = _parse_op(rank_condition_raw.get("op", "<="))
            pos_value = _as_float(rank_condition_raw.get("position", rank_condition_raw.get("value")), "自然排名阈值")
            if pos_value <= 0:
                raise _Invalid("INVALID_RANK_CONDITION", "自然排名阈值必须为正整数。", "请填写正整数名次。", field="rank_condition")
            rank_condition = {"op": rank_op, "position": int(pos_value)}

        if action in C.BID_ACTIONS:
            # 调价仅关键词/商品定向已由 _parse_entities 校验
            pass
        if action != C.ACTION_OBSERVE and not conditions:
            raise _Invalid("CONDITIONS_REQUIRED", "规则至少需要一个条件。", "请添加条件数组。", field="conditions")
        if action == C.ACTION_OBSERVE and not conditions and rank_condition is None:
            raise _Invalid("CONDITIONS_REQUIRED", "观察规则至少需要一个条件或 rank_condition。", "请添加条件。", field="conditions")

        logic = _derive_logic(raw, raw_conditions, warnings)
        bid_delta = _parse_bid_delta(raw, action, warnings)
        priority_raw = raw.get("priority", raw.get("优先级", index + 1))
        try:
            priority = int(str(priority_raw).strip())
        except (TypeError, ValueError):
            raise _Invalid("INVALID_PRIORITY", "优先级必须是整数（数字越小越优先）。", "请填写整数优先级。", field="priority")
        enabled_raw = raw.get("enabled", raw.get("启停", True))
        if isinstance(enabled_raw, str):
            enabled = enabled_raw.strip().lower() not in ("false", "0", "否", "停用", "no")
        else:
            enabled = bool(enabled_raw)
        color, color_warnings = _parse_color(raw.get("color", raw.get("标记颜色", raw.get("标记颜色（HEX）"))), action)
        warnings.extend(color_warnings)
        note = str(raw.get("note", raw.get("备注", "")) or "").strip()
        rule: Dict[str, Any] = {
            "id": rule_id,
            "name": name,
            "enabled": enabled,
            "priority": priority,
            "scope": "natural" if natural_scope else "ads",
            "entities": entities,
            "action": action,
            "action_label": C.ACTION_LABELS[action],
            "bid_delta": bid_delta,
            "logic": logic,
            "conditions": conditions,
            "rank_condition": rank_condition,
            "color": color,
            "note": note,
            "source_index": index,
        }
        return rule, warnings, None
    except _Unsupported as exc:
        return None, warnings, {"rule_id": rule_id, "name": name, "reason": exc.reason, "raw": _json_safe_raw(raw)}
    except _Invalid as exc:
        issue = _issue(exc.code, f"规则「{name}」：{exc.message}", exc.hint, rule_id=rule_id, index=index, field=exc.field)
        if strict:
            raise RuleValidationError([issue]) from exc
        return None, warnings + [issue], None


def _json_safe_raw(raw: Mapping[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in raw.items():
        if isinstance(value, (str, int, float, bool)) or value is None:
            out[str(key)] = value
        elif isinstance(value, (list, tuple, dict)):
            try:
                import json

                json.dumps(value, ensure_ascii=False)
                out[str(key)] = value
            except (TypeError, ValueError):
                out[str(key)] = str(value)
        else:
            out[str(key)] = str(value)
    return out


def normalize_rules(
    raw_rules: Any,
    *,
    legacy_percent: bool = False,
    strict: bool = False,
) -> Dict[str, Any]:
    """规范化整套规则。

    返回 ``{"rules": [...], "unsupported": [...], "issues": [...], "warnings": [...]}``。
    ``strict=True`` 时任何非法规则都会抛出 RuleValidationError（API 编辑保存用）；
    ``strict=False``（旧配置导入用）跳过非法规则并把原因记入 issues/unsupported。
    """
    if raw_rules is None:
        raw_rules = []
    if not isinstance(raw_rules, (list, tuple)):
        raise RuleValidationError([_issue("RULES_INVALID", "规则列表必须是数组。", "请提供 rules: [...]。", field="rules")])
    rules: List[Dict[str, Any]] = []
    unsupported: List[Dict[str, Any]] = []
    issues: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    seen_ids: set = set()
    for index, raw in enumerate(raw_rules):
        try:
            rule, rule_warnings, unsupported_info = normalize_rule(
                raw, index=index, legacy_percent=legacy_percent, strict=strict
            )
        except RuleValidationError as exc:
            if strict:
                raise
            issues.extend(exc.issues)
            continue
        warnings.extend(rule_warnings)
        if unsupported_info is not None:
            unsupported.append(unsupported_info)
            continue
        if rule is None:
            continue
        if rule["id"] in seen_ids:
            issue = _issue("DUPLICATE_RULE_ID", f"规则 ID 重复：{rule['id']}。", "请为每条规则设置唯一 ID。", rule_id=rule["id"], field="id")
            if strict:
                raise RuleValidationError([issue])
            issues.append(issue)
            continue
        seen_ids.add(rule["id"])
        rules.append(rule)
    rules.sort(key=lambda r: (int(r.get("priority") or 0), int(r.get("source_index") or 0)))
    return {"rules": rules, "unsupported": unsupported, "issues": issues, "warnings": warnings}


# ---------------------------------------------------------------------------
# 指标求值
# ---------------------------------------------------------------------------
def row_value(row: Mapping[str, Any]) -> Dict[str, Any]:
    """把 ad_row 映射为白名单指标值（未知返回 None；不把缺失/零分母当 0）。"""
    def _num(key: str) -> Optional[float]:
        value = row.get(key)
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    impressions = _num("impressions")
    clicks = _num("clicks")
    orders = _num("orders")
    spend_u = row.get("spend_u")
    sales_u = row.get("sales_u")
    spend = (float(spend_u) / MICRO) if spend_u is not None else None
    sales = (float(sales_u) / MICRO) if sales_u is not None else None
    return {
        "impressions": impressions,
        "clicks": clicks,
        "orders": orders,
        "spend": spend,
        "sales": sales,
        "ctr": (clicks / impressions) if (clicks is not None and impressions is not None and impressions > 0) else None,
        "cvr": (orders / clicks) if (orders is not None and clicks is not None and clicks > 0) else None,
        "acos": (spend / sales) if (spend is not None and sales is not None and sales > 0) else None,
        "cpc": (spend / clicks) if (spend is not None and clicks is not None and clicks > 0) else None,
    }


def _compare(actual: Optional[float], op: str, threshold: float) -> str:
    if actual is None:
        return "unknown"
    try:
        if op == ">":
            ok = actual > threshold
        elif op == ">=":
            ok = actual >= threshold
        elif op == "<":
            ok = actual < threshold
        elif op == "<=":
            ok = actual <= threshold
        elif op == "=":
            ok = actual == threshold
        elif op == "!=":
            ok = actual != threshold
        else:
            return "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"
    return "true" if ok else "false"


def evaluate_conditions(rule: Mapping[str, Any], values: Mapping[str, Any]) -> Tuple[bool, List[Dict[str, Any]]]:
    details: List[Dict[str, Any]] = []
    results: List[str] = []
    for cond in rule.get("conditions") or []:
        actual = values.get(cond["field"])
        result = _compare(actual, cond["op"], float(cond["value"]))
        results.append(result)
        details.append(
            {
                "field": cond["field"],
                "label": cond.get("label") or C.FIELD_LABELS.get(cond["field"], cond["field"]),
                "op": cond["op"],
                "threshold": cond["value"],
                "actual": actual,
                "result": result,
            }
        )
    if not results:
        return False, details
    if rule.get("logic") == "or":
        hit = any(r == "true" for r in results)
    else:
        hit = all(r == "true" for r in results)
    return hit, details


def is_paused_state(state: Any) -> bool:
    text = str(state or "").strip()
    if not text:
        return False
    if text in C.PAUSED_STATE_TEXTS:
        return True
    lower = text.lower()
    return "已暂停" in text or lower.startswith("paused") or text == "暂停"


def _format_why(rule: Mapping[str, Any], details: Sequence[Mapping[str, Any]]) -> str:
    if not details:
        return f"命中规则「{rule.get('name') or rule.get('id')}」"
    parts = []
    for item in details:
        actual = item.get("actual")
        actual_text = "未知" if actual is None else (f"{actual:.6g}" if isinstance(actual, float) else str(actual))
        parts.append(f"{item.get('label')} {item.get('op')} {item.get('threshold'):.6g}（实测 {actual_text}）")
    joiner = " 或 " if rule.get("logic") == "or" else " 且 "
    return f"规则「{rule.get('name') or rule.get('id')}」：{joiner.join(parts)}"


def _apply_action(row: Mapping[str, Any], rule: Mapping[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """计算规则动作建议。返回 (proposal, skip_reason)。skip_reason:
    protected(已暂停保护)、missing_bid(原值缺失)、invalid_bid(价格不合法)、no_change(取整后无变化)。
    """
    action = rule.get("action")
    if action == C.ACTION_OBSERVE:
        return None, "observe"
    if is_paused_state(row.get("state")):
        return None, "protected"
    if action == C.ACTION_PAUSE:
        return {"action": C.ACTION_PAUSE, "field": "state", "value": C.PAUSED_UPLOAD_VALUE, "display": C.PAUSED_UPLOAD_VALUE}, None
    if action in C.BID_ACTIONS:
        bid_u = row.get("bid_u")
        if bid_u is None:
            return None, "missing_bid"
        try:
            current = Decimal(int(bid_u)) / Decimal(MICRO)
        except (TypeError, ValueError):
            return None, "missing_bid"
        if current <= 0:
            return None, "invalid_bid"
        delta = rule.get("bid_delta") or {}
        delta_type = delta.get("type")
        value = Decimal(str(delta.get("value") or 0))
        if delta_type == "percent":
            change = current * value
        else:
            change = value
        if action == C.ACTION_LOWER:
            new_bid = current - change
        else:
            new_bid = current + change
        new_bid = new_bid.quantize(BID_QUANT, rounding=ROUND_HALF_UP)
        if new_bid <= 0:
            return None, "invalid_bid"
        if action == C.ACTION_LOWER and new_bid >= current:
            return None, "invalid_bid"
        if action == C.ACTION_RAISE and new_bid <= current:
            return None, "invalid_bid"
        new_u = int((new_bid * Decimal(MICRO)).to_integral_value(rounding=ROUND_HALF_UP))
        if new_u == int(bid_u):
            return None, "no_change"
        return {
            "action": action,
            "action_label": C.ACTION_LABELS[action],
            "field": "bid_u",
            "value": new_u,
            "display": float(new_bid),
        }, None
    return None, "unsupported_action"


# ---------------------------------------------------------------------------
# 评估
# ---------------------------------------------------------------------------
def _row_dict(row: Any) -> Dict[str, Any]:
    if isinstance(row, Mapping):
        return dict(row)
    try:
        return dict(row)
    except Exception:  # noqa: BLE001
        return {}


def evaluate_rules(
    rules: Sequence[Mapping[str, Any]],
    ad_rows: Iterable[Any],
    *,
    rank_rows: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """在一组 ad_row 上评估规则。

    - 每个 ad_row 最多生成 1 个候选（按优先级取第一个能成功给出动作的规则；
      其他命中记入 other_hits 仅作解释）。
    - 只处理实体为关键词/商品定向/广告活动/广告组的行；商品广告/未知实体忽略。
    - 已暂停行保护：不命中。
    - observe/natural 规则不生成候选，只输出 observations。

    返回：
    {
      "hits": [...primary...], "all_rule_hits": [...], "observations": [...],
      "protected": [...], "skipped": [...]
    }
    """
    active_rules = [r for r in rules if r.get("enabled", True)]
    action_rules = sorted(
        [r for r in active_rules if r.get("action") in C.UPLOAD_ACTIONS],
        key=lambda r: (int(r.get("priority") or 0), int(r.get("source_index") or 0), str(r.get("id"))),
    )
    observe_rules = [r for r in active_rules if r.get("action") == C.ACTION_OBSERVE]

    hits: List[Dict[str, Any]] = []
    all_rule_hits: List[Dict[str, Any]] = []
    protected: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    observations: List[Dict[str, Any]] = []

    rows = [_row_dict(r) for r in ad_rows]
    for row in rows:
        entity = str(row.get("entity") or "").strip()
        if entity not in C.AD_ROW_RULE_ENTITIES:
            continue
        values = row_value(row)
        row_hits: List[Dict[str, Any]] = []
        for rule in action_rules:
            if entity not in (rule.get("entities") or []):
                continue
            hit, details = evaluate_conditions(rule, values)
            if not hit:
                continue
            proposal, skip_reason = _apply_action(row, rule)
            why = _format_why(rule, details)
            hit_record: Dict[str, Any] = {
                "row_id": row.get("id"),
                "src_row": row.get("src_row"),
                "entity": entity,
                "campaign_id": row.get("campaign_id"),
                "group_id": row.get("group_id"),
                "target_id": row.get("target_id"),
                "target_name": row.get("target_name"),
                "raw_term": row.get("raw_term"),
                "term": row.get("term"),
                "match_type": row.get("match_type"),
                "state": row.get("state"),
                "bid_u": row.get("bid_u"),
                "rule_id": rule.get("id"),
                "rule_name": rule.get("name"),
                "rule_key": rule.get("id"),
                "action": rule.get("action"),
                "action_label": C.ACTION_LABELS.get(rule.get("action"), rule.get("action")),
                "bid_delta": rule.get("bid_delta"),
                "why": why,
                "conditions": details,
                "values": values,
            }
            if skip_reason == "protected":
                protected.append({"row_id": row.get("id"), "src_row": row.get("src_row"), "entity": entity, "rule_id": rule.get("id"), "reason": "already_paused"})
                continue
            if skip_reason is not None:
                skipped.append(
                    {
                        "row_id": row.get("id"),
                        "src_row": row.get("src_row"),
                        "entity": entity,
                        "rule_id": rule.get("id"),
                        "rule_name": rule.get("name"),
                        "reason": skip_reason,
                        "why": why,
                        "conditions": details,
                    }
                )
                continue
            hit_record["proposed"] = proposal
            hit_record["proposed_action"] = proposal.get("action")
            hit_record["proposed_value"] = proposal.get("value")
            row_hits.append(hit_record)
            all_rule_hits.append(hit_record)

        if row_hits:
            primary = row_hits[0]
            if len(row_hits) > 1:
                primary = dict(primary)
                primary["other_hits"] = [
                    {
                        "rule_id": h["rule_id"],
                        "rule_name": h["rule_name"],
                        "action": h["action"],
                        "proposed": h["proposed"],
                        "why": h["why"],
                    }
                    for h in row_hits[1:]
                ]
            hits.append(primary)

    # 观察规则（ads scope）：只输出观察提示，不生成上传动作
    for rule in observe_rules:
        if not rule.get("rank_condition"):
            for row in rows:
                entity = str(row.get("entity") or "").strip()
                if entity not in C.AD_ROW_RULE_ENTITIES or entity not in (rule.get("entities") or []):
                    continue
                if is_paused_state(row.get("state")):
                    continue
                values = row_value(row)
                hit, details = evaluate_conditions(rule, values)
                if not hit:
                    continue
                observations.append(
                    {
                        "kind": "ads_observe",
                        "rule_id": rule.get("id"),
                        "rule_name": rule.get("name"),
                        "entity": entity,
                        "row_id": row.get("id"),
                        "term": row.get("term") or row.get("raw_term"),
                        "target_id": row.get("target_id"),
                        "action": C.ACTION_OBSERVE,
                        "why": _format_why(rule, details),
                        "conditions": details,
                        "note": "自然位/观察规则仅作观察提示，不进入广告上传表",
                    }
                )

    # 观察规则（natural scope）：以自然位数据（产品级最优名次）求值
    if rank_rows is not None:
        best_by_term: Dict[str, Dict[str, Any]] = {}
        for rank in rank_rows:
            r = _row_dict(rank)
            if r.get("status") != "ranked" or r.get("position") is None:
                continue
            term = str(r.get("term") or "")
            pos = int(r["position"])
            current = best_by_term.get(term)
            if current is None or pos < current["position"]:
                best_by_term[term] = {"term": term, "label": r.get("label") or term, "position": pos}
        for rule in observe_rules:
            rank_cond = rule.get("rank_condition")
            if not rank_cond:
                continue
            for term, info in sorted(best_by_term.items()):
                result = _compare(float(info["position"]), rank_cond.get("op", "<="), float(rank_cond.get("position")))
                if result != "true":
                    continue
                observations.append(
                    {
                        "kind": "natural_observe",
                        "rule_id": rule.get("id"),
                        "rule_name": rule.get("name"),
                        "term": term,
                        "label": info["label"],
                        "position": info["position"],
                        "rank_condition": rank_cond,
                        "action": C.ACTION_OBSERVE,
                        "why": f"规则「{rule.get('name') or rule.get('id')}」：自然排名第 {info['position']} 名满足 {rank_cond.get('op')} {rank_cond.get('position')}",
                        "note": "自然位告警仅观察，不进入广告上传表",
                    }
                )

    return {
        "hits": hits,
        "all_rule_hits": all_rule_hits,
        "observations": observations,
        "protected": protected,
        "skipped": skipped,
    }


def summarize_hits(hits: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    by_row = {str(h.get("row_id")): h for h in hits}
    by_action: Dict[str, int] = {}
    for h in hits:
        action = str(h.get("action") or "unknown")
        by_action[action] = by_action.get(action, 0) + 1
    return {"count": len(hits), "by_action": by_action, "row_ids": sorted(by_row)}


def diff_evaluations(base_hits: Sequence[Mapping[str, Any]], draft_hits: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """比较原版/草案命中：新增、消失、动作改变（含最终竞价变化）。"""
    base_map = {str(h.get("row_id")): h for h in base_hits}
    draft_map = {str(h.get("row_id")): h for h in draft_hits}
    added_ids = sorted(set(draft_map) - set(base_map))
    removed_ids = sorted(set(base_map) - set(draft_map))

    def _sig(hit: Mapping[str, Any]) -> Tuple[Any, ...]:
        proposed = hit.get("proposed") or {}
        return (hit.get("action"), proposed.get("value"))

    changed_ids = []
    for row_id in sorted(set(base_map) & set(draft_map)):
        if _sig(base_map[row_id]) != _sig(draft_map[row_id]):
            changed_ids.append(row_id)

    def _brief(hit: Mapping[str, Any]) -> Dict[str, Any]:
        return {
            "row_id": hit.get("row_id"),
            "src_row": hit.get("src_row"),
            "entity": hit.get("entity"),
            "campaign_id": hit.get("campaign_id"),
            "group_id": hit.get("group_id"),
            "target_id": hit.get("target_id"),
            "term": hit.get("term") or hit.get("raw_term"),
            "match_type": hit.get("match_type"),
            "rule_id": hit.get("rule_id"),
            "rule_name": hit.get("rule_name"),
            "action": hit.get("action"),
            "action_label": hit.get("action_label"),
            "proposed": hit.get("proposed"),
            "why": hit.get("why"),
            "conditions": hit.get("conditions"),
        }

    return {
        "added": [_brief(draft_map[i]) for i in added_ids],
        "removed": [_brief(base_map[i]) for i in removed_ids],
        "action_changed": [
            {
                "row_id": row_id,
                "src_row": draft_map[row_id].get("src_row"),
                "before": _brief(base_map[row_id]),
                "after": _brief(draft_map[row_id]),
            }
            for row_id in changed_ids
        ],
        "counts": {
            "base_hits": len(base_map),
            "draft_hits": len(draft_map),
            "added": len(added_ids),
            "removed": len(removed_ids),
            "action_changed": len(changed_ids),
        },
    }


__all__ = [
    "RuleValidationError",
    "normalize_rule",
    "normalize_rules",
    "row_value",
    "evaluate_conditions",
    "is_paused_state",
    "evaluate_rules",
    "summarize_hits",
    "diff_evaluations",
    "MICRO",
]
