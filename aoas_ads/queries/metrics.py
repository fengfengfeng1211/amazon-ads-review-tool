# -*- coding: utf-8 -*-
"""指标口径（契约 01 §5、契约 03 §1）。

- 一律先汇总分子分母，再计算比率（不先算每行比率再加权）。
- 缺失字段或分母为 0：返回 ``{"value": null, "na_reason": "..."}``，不得用 0 代替未知。
- 金额使用整型微单位 ``*_u``；比率存小数（0.02 = 2%）。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

# 基础可加指标（ad_row 字段名）
BASE_FIELDS: Tuple[str, ...] = ("impressions", "clicks", "orders", "spend_u", "sales_u")
# 比率/派生指标
RATIO_FIELDS: Tuple[str, ...] = ("ctr", "cvr", "acos", "cpc_u", "roas")
# 输出顺序（契约 03 §4 示例顺序）
METRIC_KEYS: Tuple[str, ...] = (
    "impressions",
    "clicks",
    "orders",
    "spend_u",
    "sales_u",
    "ctr",
    "cvr",
    "acos",
    "cpc_u",
    "roas",
)

NA_REASONS = (
    "missing_field",
    "zero_denominator",
    "no_data",
    "currency_unverified",
    "window_unavailable",
)


def ok(value: Any) -> Dict[str, Any]:
    """有值指标对象。"""
    return {"value": value, "na_reason": None}


def na(reason: str) -> Dict[str, Any]:
    """空值指标对象，附原因。"""
    return {"value": None, "na_reason": reason}


def _get(row: Any, key: str) -> Any:
    if isinstance(row, Mapping):
        return row.get(key)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return getattr(row, key, None)


def _sum_field(rows: Sequence[Any], field: str) -> Tuple[Optional[int], Optional[str]]:
    """汇总单字段。空行集 → no_data；任一行缺失 → missing_field（保守，不用 0 顶替）。"""
    if not rows:
        return None, "no_data"
    total = 0
    missing = False
    for row in rows:
        value = _get(row, field)
        if value is None:
            missing = True
            continue
        total += int(value)
    if missing:
        return None, "missing_field"
    return total, None


def _ratio(
    bases: Mapping[str, Tuple[Optional[int], Optional[str]]],
    numerator: str,
    denominator: str,
) -> Dict[str, Any]:
    num_value, num_reason = bases[numerator]
    den_value, den_reason = bases[denominator]
    if num_reason == "no_data" or den_reason == "no_data":
        return na("no_data")
    # 分子、分母任一缺失字段：按缺失字段处理（未知不能当 0）
    if num_reason is not None:
        return na(num_reason)
    if den_reason is not None:
        return na(den_reason)
    if den_value == 0:
        return na("zero_denominator")
    return ok(round(num_value / den_value, 10))


def build_metrics(rows: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
    """按行集汇总并计算全部指标对象。

    ``rows`` 可为 sqlite3.Row 或 dict 序列；仅取 impressions/clicks/spend_u/sales_u/orders。
    """
    row_list = list(rows)
    bases: Dict[str, Tuple[Optional[int], Optional[str]]] = {}
    for field in BASE_FIELDS:
        bases[field] = _sum_field(row_list, field)
    result: Dict[str, Dict[str, Any]] = {}
    for field in ("impressions", "clicks", "orders", "spend_u", "sales_u"):
        value, reason = bases[field]
        result[field] = ok(value) if reason is None else na(reason)
    result["ctr"] = _ratio(bases, "clicks", "impressions")
    result["cvr"] = _ratio(bases, "orders", "clicks")
    result["acos"] = _ratio(bases, "spend_u", "sales_u")
    result["cpc_u"] = _ratio(bases, "spend_u", "clicks")
    result["roas"] = _ratio(bases, "sales_u", "spend_u")
    return result


def empty_metrics(no_data_reason: str = "no_data") -> Dict[str, Dict[str, Any]]:
    """全部指标为空且附指定原因（如 no_data / window_unavailable）。"""
    return {key: na(no_data_reason) for key in METRIC_KEYS}


def metrics_warnings(metrics: Mapping[str, Mapping[str, Any]]) -> List[Dict[str, str]]:
    """根据合计指标给出中文提示（花费>0 且 0 单等）。"""
    warnings: List[Dict[str, str]] = []
    spend = metrics.get("spend_u", {}).get("value")
    sales = metrics.get("sales_u", {}).get("value")
    acos_reason = metrics.get("acos", {}).get("na_reason")
    if spend is not None and sales == 0:
        warnings.append(
            {
                "code": "ZERO_SALES_WITH_SPEND",
                "message": "花费大于 0 但销售额为 0，ACOS 无法计算（不显示为 0%）。",
                "hint": "请核对销售额字段或广告订单归因；如需评估效率请结合订单/点击判断。",
            }
        )
    elif acos_reason == "zero_denominator":
        warnings.append(
            {
                "code": "ACOS_ZERO_DENOMINATOR",
                "message": "销售额为 0，ACOS 无法计算。",
                "hint": "请核对销售额字段。",
            }
        )
    return warnings


def compute_delta(current: Mapping[str, Mapping[str, Any]], compare: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
    """本期与对比期指标差值（逐指标）。任一侧为空则值为空并附原因。"""
    delta: Dict[str, Any] = {}
    for key in METRIC_KEYS:
        cur = current.get(key) or {}
        prev = compare.get(key) or {}
        cv, pv = cur.get("value"), prev.get("value")
        if cv is None or pv is None:
            reason = cur.get("na_reason") or prev.get("na_reason") or "missing_field"
            delta[key] = {"value": None, "pct": None, "na_reason": reason}
            continue
        diff = round(cv - pv, 10)
        pct = round((cv - pv) / pv, 10) if pv != 0 else None
        delta[key] = {"value": diff, "pct": pct, "na_reason": None}
    return delta


__all__ = [
    "BASE_FIELDS",
    "RATIO_FIELDS",
    "METRIC_KEYS",
    "NA_REASONS",
    "ok",
    "na",
    "build_metrics",
    "empty_metrics",
    "metrics_warnings",
    "compute_delta",
]
