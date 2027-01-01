# -*- coding: utf-8 -*-
"""关键词 360 列表与关键词详情（契约 01 §5/§6/§7、契约 03 §5）。

- ``entity=keyword``：手动关键词行按归一化词聚合，与 SIF 自然位按「范围 + 归一化关键词」关联；
  只在一侧出现的词也保留（只有广告/只有 SIF）。
- ``entity=auto``：自动广告四类（close-match/loose-match/substitutes/complements）独立汇总。
- ``entity=targeting``：商品定向（ASIN/类目/其他）独立汇总；自动广告与商品定向不归因到同名词。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set

from ..api.errors import ApiError
from ..db.settings import all_settings
from . import common, inservice as inservice_mod, metrics as metrics_mod, ranks as ranks_mod, rule_hits as rule_hits_mod, tracked as tracked_mod

METRIC_SORT_KEYS = tuple(metrics_mod.METRIC_KEYS)

AUTO_TARGET_KINDS = {"close-match", "loose-match", "substitutes", "complements"}

RANK_CHANGE_CODES = ranks_mod.CHANGE_STATUSES


def _window_meta(snapshot: Optional[Mapping[str, Any]], day: str, days: int, *, start_day: Optional[str] = None) -> Dict[str, Any]:
    computed_start = start_day or common.add_days(day, -(int(days) - 1))
    return {
        "start_day": snapshot["start_day"] if snapshot else computed_start,
        "end_day": snapshot["end_day"] if snapshot else day,
        "days": int(days),
        "series": "ads",
        "snapshot_id": snapshot["id"] if snapshot else None,
        "attribution": snapshot.get("attribution") if snapshot else None,
        "coverage": snapshot.get("coverage") if snapshot else None,
        "label": "单日" if int(days) == 1 else f"{int(days)} 日窗口",
    }


def _rank_block(
    conn: sqlite3.Connection,
    *,
    scope_id: str,
    day: Optional[str],
    term: str,
    sif_snapshot: Optional[Dict[str, Any]],
    compare_snapshot: Optional[Dict[str, Any]],
    day_snapshots: Mapping[str, Optional[Dict[str, Any]]],
    settings: Mapping[str, Any],
) -> Dict[str, Any]:
    cur = ranks_mod.rank_state_for_snapshot(conn, sif_snapshot, term, view="product")
    prev = ranks_mod.rank_state_for_snapshot(conn, compare_snapshot, term, view="product")
    change = ranks_mod.compare_states(cur, prev)
    try:
        seven = ranks_mod.seven_day_stats(conn, scope_id, day, term, snapshot_map=day_snapshots) if day else None
    except (TypeError, ValueError):
        seven = None
    cur_row = cur.get("row") or {}
    position = cur["position"] if cur["status"] == "ranked" else None
    value = ranks_mod.compute_value(position, cur_row.get("aba_rank"), settings)
    no_data_reason = None
    if sif_snapshot is None:
        no_data_reason = "no_daily_sif"
    elif cur["status"] == "no_data":
        no_data_reason = "not_in_sif"
    return {
        "view": "product",
        "position": position,
        "compare_position": change["compare_position"],
        "change": change["change"],
        "change_status": change["change_status"],
        "status": cur["status"],
        "variant": None,
        "variant_count": cur.get("variant_count", 0),
        "seven_day": seven,
        "sif_day": day if sif_snapshot is not None else None,
        "no_data_reason": no_data_reason,
        "value": value,
    }


def _keyword_entities(conn: sqlite3.Connection, ads_snapshot: Optional[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    if ads_snapshot is None:
        return {}
    rows = common.to_dict_rows(
        conn.execute(
            "SELECT * FROM ad_row WHERE snap = ? AND entity = '关键词' AND term IS NOT NULL AND term <> ''",
            (ads_snapshot["id"],),
        ).fetchall()
    )
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["term"], []).append(row)
    return grouped


def _sif_terms(conn: sqlite3.Connection, sif_snapshot: Optional[Dict[str, Any]]) -> Dict[str, str]:
    if sif_snapshot is None:
        return {}
    labels: Dict[str, str] = {}
    for row in conn.execute(
        "SELECT term, label FROM rank_day WHERE snap = ? ORDER BY CASE WHEN variant = '' THEN 0 ELSE 1 END, variant",
        (sif_snapshot["id"],),
    ).fetchall():
        if row["term"] and row["term"] not in labels:
            labels[row["term"]] = row["label"] or row["term"]
    return labels


def _distinct(values: Sequence[Any]) -> List[str]:
    result: List[str] = []
    seen: Set[str] = set()
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _has_metric_value(rows: Sequence[Mapping[str, Any]]) -> bool:
    for row in rows:
        for field in ("impressions", "clicks", "spend_u", "sales_u", "orders"):
            if row.get(field) is not None:
                return True
    return False


def _resolve_day(conn: sqlite3.Connection, scope_id: str, day: Any) -> Optional[str]:
    value = common.validate_day(day, name="day")
    if value is None:
        value = common.latest_data_day(conn, scope_id)
    return value


def query_keywords(
    conn: sqlite3.Connection,
    *,
    scope_id: Any,
    day: Any = None,
    window_days: Any = None,
    compare_day: Any = None,
    entity: Any = None,
    q: Any = None,
    match_type: Any = None,
    tracked: Any = None,
    inservice: Any = None,
    rank_change: Any = None,
    sort: Any = None,
    order: Any = None,
    page: Any = None,
    page_size: Any = None,
    page_size_max: int = 500,
) -> Dict[str, Any]:
    scope = common.require_scope(conn, scope_id)
    scope_id_s = scope["id"]
    entity_value = common.parse_enum(entity, name="entity", allowed=("keyword", "auto", "targeting"), default="keyword")
    window = common.parse_int(window_days, name="window_days", default=1, min_value=1, max_value=365) or 1
    day_value = _resolve_day(conn, scope_id_s, day)
    compare_value = common.validate_day(compare_day, name="compare_day")
    if compare_value is None and day_value:
        compare_value = common.previous_sif_day(conn, scope_id_s, day_value)
    q_text = str(q).strip().lower() if q is not None and str(q).strip() != "" else None
    match_type_filter = str(match_type).strip() if match_type is not None and str(match_type).strip() != "" else None
    tracked_filter = common.parse_bool(tracked, name="tracked")
    inservice_filter = common.parse_enum(inservice, name="inservice", allowed=("active", "inactive"))
    rank_change_filter = common.parse_enum(rank_change, name="rank_change", allowed=RANK_CHANGE_CODES)
    page_no, size = common.parse_pagination(page, page_size, max_page_size=page_size_max)

    settings = all_settings(conn)
    warnings: List[Dict[str, str]] = []

    ads_snapshot = common.pick_ads_window_snapshot(conn, scope_id_s, day_value, window) if day_value else None
    if day_value and ads_snapshot is None:
        warnings.append(
            {
                "code": "ADS_WINDOW_UNAVAILABLE",
                "message": f"未找到截至 {day_value} 的 {window} 天生效广告窗口快照，广告指标显示为空。",
                "hint": "请导入对应日期的广告报表，或调整日期/窗口天数。",
            }
        )
    sif_snapshot = common.pick_sif_snapshot(conn, scope_id_s, day_value) if (entity_value == "keyword" and day_value) else None
    if entity_value == "keyword" and day_value and sif_snapshot is None:
        warnings.append(
            {
                "code": "SIF_DAY_UNAVAILABLE",
                "message": f"未找到 {day_value} 的自然位（SIF）快照，自然位字段显示为空。",
                "hint": "请导入对应日期的 SIF 数据，或切换日期。",
            }
        )
    compare_snapshot = common.pick_sif_snapshot(conn, scope_id_s, compare_value) if (entity_value == "keyword" and compare_value) else None
    seven_days = common.calendar_window(day_value, 7) if day_value else []
    day_snapshots = common.sif_snapshots_by_day(conn, scope_id_s, seven_days) if entity_value == "keyword" else {}
    rule_ctx = rule_hits_mod.build_context(
        conn,
        scope,
        ads_snapshot,
        sif_snapshot=sif_snapshot if entity_value == "keyword" else None,
    )

    rows: List[Dict[str, Any]] = []
    if entity_value == "keyword":
        ads_entities = _keyword_entities(conn, ads_snapshot)
        sif_labels = _sif_terms(conn, sif_snapshot)
        terms = sorted(set(ads_entities) | set(sif_labels), key=lambda t: t.lower())
        inservice_ctx = inservice_mod.load_day_context(conn, scope_id_s, day_value) if day_value else None
        for term in terms:
            ad_rows = ads_entities.get(term, [])
            ads_metrics = metrics_mod.build_metrics(ad_rows)
            label = sif_labels.get(term) or (ad_rows[0].get("raw_term") if ad_rows else None) or term
            match_types = _distinct([r.get("match_type") for r in ad_rows])
            rank_block = _rank_block(
                conn,
                scope_id=scope_id_s,
                day=day_value,
                term=term,
                sif_snapshot=sif_snapshot,
                compare_snapshot=compare_snapshot,
                day_snapshots=day_snapshots,
                settings=settings,
            )
            inservice_obj = (
                inservice_ctx.for_term(term)
                if inservice_ctx is not None
                else {
                    "day": day_value,
                    "active": False,
                    "reason": "no_daily_report",
                    "campaign_ids": [],
                    "campaign_count": 0,
                    "multi_campaign": False,
                    "campaigns": [],
                    "hover_note": None,
                }
            )
            tracked_obj = tracked_mod.tracked_object_for_term(conn, scope_id_s, term)
            rows.append(
                {
                    "term": term,
                    "label": label,
                    "match_types": match_types,
                    "ads": ads_metrics,
                    "rank": rank_block,
                    "tracked": tracked_obj,
                    "inservice": inservice_obj,
                    "rule_hits": rule_ctx.hits_for_term(term, include_natural=False),
                    "rules_enabled": rule_ctx.enabled,
                    "value_tier": rank_block["value"]["tier"],
                    "value": rank_block["value"],
                }
            )
    else:
        # 自动广告 / 商品定向独立汇总
        target_rows = []
        if ads_snapshot is not None:
            target_rows = common.to_dict_rows(
                conn.execute(
                    "SELECT * FROM ad_row WHERE snap = ? AND entity = '商品定向'",
                    (ads_snapshot["id"],),
                ).fetchall()
            )
            if entity_value == "auto":
                target_rows = [r for r in target_rows if (r.get("target_kind") or "").lower() in AUTO_TARGET_KINDS]
            else:
                target_rows = [r for r in target_rows if (r.get("target_kind") or "").lower() not in AUTO_TARGET_KINDS]
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for row in target_rows:
            key = str(row.get("raw_term") or row.get("target_kind") or row.get("target_name") or "（未知定向）").strip()
            grouped.setdefault(key, []).append(row)
        for key in sorted(grouped, key=lambda t: t.lower()):
            group_rows = grouped[key]
            kinds = _distinct([r.get("target_kind") for r in group_rows])
            label = next((str(r.get("target_name")) for r in group_rows if r.get("target_name")), key)
            group_row_ids = [r.get("id") for r in group_rows]
            rows.append(
                {
                    "term": key,
                    "label": label,
                    "target_kind": kinds[0] if kinds else None,
                    "target_kinds": kinds,
                    "match_types": _distinct([r.get("match_type") for r in group_rows]),
                    "ads": metrics_mod.build_metrics(group_rows),
                    "rank": None,
                    "tracked": None,
                    "inservice": None,
                    "rule_hits": rule_ctx.hits_for_row_ids(group_row_ids),
                    "rules_enabled": rule_ctx.enabled,
                    "value_tier": None,
                    "value": None,
                }
            )

    # 过滤
    filtered: List[Dict[str, Any]] = []
    for row in rows:
        if q_text and q_text not in row["term"].lower() and q_text not in str(row["label"]).lower():
            continue
        if match_type_filter and match_type_filter not in row.get("match_types", []):
            continue
        if tracked_filter is not None:
            is_tracked = bool(row["tracked"]["is_tracked"]) if row.get("tracked") else False
            if is_tracked != tracked_filter:
                continue
        if inservice_filter is not None:
            active = bool(row["inservice"]["active"]) if row.get("inservice") else False
            if active != (inservice_filter == "active"):
                continue
        if rank_change_filter:
            status = row["rank"]["change_status"] if row.get("rank") else None
            if status != rank_change_filter:
                continue
        filtered.append(row)

    def metric_value(row: Dict[str, Any], key: str) -> Any:
        return row["ads"][key]["value"]

    def rank_field(row: Dict[str, Any], key: str) -> Any:
        rank = row.get("rank")
        return rank.get(key) if rank else None

    sorters = {
        "term": lambda r: r["term"].lower(),
        "label": lambda r: str(r["label"]).lower(),
        "position": lambda r: rank_field(r, "position"),
        "change": lambda r: rank_field(r, "change"),
        "seven_day_avg": lambda r: (r.get("rank") or {}).get("seven_day", {}).get("avg") if r.get("rank") else None,
        "tracked": lambda r: bool(r["tracked"]["is_tracked"]) if r.get("tracked") else None,
        "inservice": lambda r: bool(r["inservice"]["active"]) if r.get("inservice") else None,
    }
    for key in METRIC_SORT_KEYS:
        sorters[key] = (lambda k: lambda r: metric_value(r, k))(key)

    sorted_rows, sort_key, direction = common.sort_rows(
        filtered,
        sort=sort,
        order=order,
        sorters=sorters,
        default_sort="spend_u",
        default_order="desc",
        tiebreak=lambda r: r["term"].lower(),
    )
    total = len(sorted_rows)
    page_rows = common.paginate(sorted_rows, page_no, size)

    window_meta = (
        _window_meta(ads_snapshot, day_value, window)
        if day_value
        else {"start_day": None, "end_day": None, "days": int(window), "series": "ads", "snapshot_id": None,
              "attribution": None, "coverage": None, "label": "单日" if int(window) == 1 else f"{int(window)} 日窗口"}
    )
    return {
        "meta": {
            "scope_id": scope_id_s,
            "day": day_value,
            "window": window_meta,
            "compare_day": compare_value if entity_value == "keyword" else None,
            "entity": entity_value,
            "rules_enabled": rule_ctx.enabled,
            "ruleset": rule_ctx.ruleset_meta(),
            "coverage": {
                "ads_window_available": ads_snapshot is not None,
                "sif_day_available": sif_snapshot is not None if entity_value == "keyword" else None,
                "compare_day_available": compare_snapshot is not None if entity_value == "keyword" else None,
            },
            "warnings": warnings,
        },
        "rows": page_rows,
        "page": page_no,
        "page_size": size,
        "total": total,
        "sort": sort_key,
        "order": direction,
    }


# ---------------------------------------------------------------------------
# 关键词详情
# ---------------------------------------------------------------------------


def query_keyword_detail(
    conn: sqlite3.Connection,
    *,
    scope_id: Any,
    term: Any,
    day: Any = None,
    window_days: Any = None,
    view: Any = None,
    variant: Any = None,
    compare_day: Any = None,
) -> Dict[str, Any]:
    scope = common.require_scope(conn, scope_id)
    scope_id_s = scope["id"]
    if term is None or str(term).strip() == "":
        raise ApiError(400, "TERM_REQUIRED", "缺少关键词 term。", "请指定要查看的关键词。", field="term")
    from ..imports.common import normalize_term

    term_value = normalize_term(str(term).strip())
    if not term_value:
        raise ApiError(400, "TERM_REQUIRED", "关键词归一化后为空。", "请检查 term 参数。", field="term", value=str(term))
    view_value = common.parse_enum(view, name="view", allowed=("product", "variant"), default="product")
    variant_value = str(variant).strip() if variant is not None and str(variant).strip() != "" else None
    if view_value == "variant" and not variant_value:
        raise ApiError(400, "VARIANT_REQUIRED", "按子体查看时必须指定 variant。", "请先选择具体子体/ASIN。", field="variant")
    window = common.parse_int(window_days, name="window_days", default=1, min_value=1, max_value=365) or 1
    day_value = _resolve_day(conn, scope_id_s, day)
    if day_value is None:
        raise ApiError(404, "TERM_NOT_FOUND", "该范围暂无数据。", "请先导入广告报表或 SIF 数据。")
    compare_value = common.validate_day(compare_day, name="compare_day")
    if compare_value is None:
        compare_value = common.previous_sif_day(conn, scope_id_s, day_value)

    settings = all_settings(conn)
    ads_snapshot = common.pick_ads_window_snapshot(conn, scope_id_s, day_value, window)
    sif_snapshot = common.pick_sif_snapshot(conn, scope_id_s, day_value)
    days = common.calendar_window(day_value, 7)
    sif_map = common.sif_snapshots_by_day(conn, scope_id_s, days)
    ads_day_map = common.ads_single_snapshots_by_day(conn, scope_id_s, days)
    rule_ctx = rule_hits_mod.build_context(conn, scope, ads_snapshot, sif_snapshot=sif_snapshot)

    # 广告指标（窗口合计）与明细
    window_rows: List[Dict[str, Any]] = []
    if ads_snapshot is not None:
        window_rows = common.to_dict_rows(
            conn.execute(
                "SELECT * FROM ad_row WHERE snap = ? AND entity = '关键词' AND term = ?",
                (ads_snapshot["id"], term_value),
            ).fetchall()
        )

    # 日期轴（近 7 自然日）：
    by_day: List[Dict[str, Any]] = []
    for d in days:
        snap = ads_day_map.get(d)
        day_rows: List[Dict[str, Any]] = []
        if snap is not None:
            day_rows = common.to_dict_rows(
                conn.execute(
                    "SELECT * FROM ad_row WHERE snap = ? AND entity = '关键词' AND term = ?",
                    (snap["id"], term_value),
                ).fetchall()
            )
        by_day.append(
            {
                "day": d,
                "metrics": metrics_mod.build_metrics(day_rows),
                "is_single_day": True,
                "has_snapshot": snap is not None,
                "snapshot_id": snap["id"] if snap else None,
            }
        )

    breakdown: List[Dict[str, Any]] = []
    for row in window_rows:
        breakdown.append(
            {
                "campaign_id": row.get("campaign_id"),
                "campaign_name": row.get("campaign_name"),
                "group_id": row.get("group_id"),
                "group_name": row.get("group_name"),
                "target_id": row.get("target_id"),
                "target_name": row.get("target_name"),
                "raw_term": row.get("raw_term"),
                "match_type": row.get("match_type"),
                "state": row.get("state"),
                "bid_u": row.get("bid_u"),
                "src_row": row.get("src_row"),
                "metrics": metrics_mod.build_metrics([row]),
            }
        )
    breakdown.sort(key=lambda r: (str(r.get("campaign_id") or ""), str(r.get("group_id") or ""), str(r.get("target_id") or ""), str(r.get("match_type") or "")))

    # 自然位日期轴与 7 天统计
    rank_by_day: List[Dict[str, Any]] = []
    variants: List[Dict[str, Any]] = []
    for d in days:
        snap = sif_map.get(d)
        state = ranks_mod.rank_state_for_snapshot(conn, snap, term_value, view=view_value, variant=variant_value)
        has_data = snap is not None and state["status"] not in ("no_daily_sif", "no_data")
        rank_by_day.append(
            {
                "day": d,
                "position": state["position"] if state["status"] == "ranked" else None,
                "status": state["status"],
                "detail": state.get("detail"),
                "has_data": has_data,
                "variant": variant_value if view_value == "variant" else None,
            }
        )
        if variants == [] and state.get("variants"):
            variants = [
                {"variant": v["variant"], "label": v.get("label") or v["variant"], "position": v["position"], "status": v["status"]}
                for v in state["variants"]
            ]
    if not variants and sif_snapshot is not None:
        state_d = ranks_mod.rank_state_for_snapshot(conn, sif_snapshot, term_value)
        variants = [
            {"variant": v["variant"], "label": v.get("label") or v["variant"], "position": v["position"], "status": v["status"]}
            for v in (state_d.get("variants") or [])
        ]

    seven = ranks_mod.seven_day_stats(
        conn,
        scope_id_s,
        day_value,
        term_value,
        view=view_value,
        variant=variant_value,
        snapshot_map=sif_map,
    ) if sif_map else ranks_mod.seven_day_stats(
        conn, scope_id_s, day_value, term_value, view=view_value, variant=variant_value, snapshot_map={}
    )

    # 在投状态与近 7 日历史
    inservice_day = inservice_mod.load_day_context(conn, scope_id_s, day_value)
    inservice_obj = inservice_day.for_term(term_value)
    history = []
    for d in days:
        ctx_d = inservice_mod.load_day_context(conn, scope_id_s, d)
        obj_d = ctx_d.for_term(term_value)
        history.append(
            {
                "day": d,
                "active": obj_d["active"],
                "reason": obj_d["reason"],
                "campaign_ids": obj_d["campaign_ids"],
                "campaign_count": obj_d["campaign_count"],
                "multi_campaign": obj_d["multi_campaign"],
            }
        )
    inservice_obj = dict(inservice_obj)
    inservice_obj["history"] = history

    tracked_obj = tracked_mod.tracked_object_for_term(conn, scope_id_s, term_value)

    # 是否完全无数据（无广告行、无 SIF 行、无重点词）
    has_sif_rows = any(bool(sif_map.get(d)) and ranks_mod.rank_state_for_snapshot(conn, sif_map.get(d), term_value)["status"] not in ("no_daily_sif", "no_data") for d in days)
    if not window_rows and not has_sif_rows and not tracked_obj["is_tracked"] and inservice_obj["reason"] in ("not_appeared", "no_daily_report", "no_daily_report_window_only"):
        raise ApiError(
            404,
            "TERM_NOT_FOUND",
            "未找到该关键词在指定范围/日期内的数据。",
            "请核对关键词拼写，或先导入对应日期的广告报表/SIF 数据。",
            field="term",
            value=term_value,
        )

    label = None
    if sif_snapshot is not None:
        state_d = ranks_mod.rank_state_for_snapshot(conn, sif_snapshot, term_value)
        if state_d["status"] not in ("no_data", "no_daily_sif"):
            label = state_d.get("label")
    if not label and window_rows:
        label = window_rows[0].get("raw_term")
    if not label:
        label = term_value

    return {
        "term": term_value,
        "label": label,
        "scope_id": scope_id_s,
        "day": day_value,
        "compare_day": compare_value,
        "ads": {
            "window": _window_meta(ads_snapshot, day_value, window),
            "by_day": by_day,
            "breakdown": breakdown,
        },
        "ranks": {
            "view": view_value,
            "variant": variant_value,
            "by_day": rank_by_day,
            "seven_day": seven,
            "variants": variants,
        },
        "inservice": inservice_obj,
        "tracked": tracked_obj,
        "rules_enabled": rule_ctx.enabled,
        "ruleset": rule_ctx.ruleset_meta(),
        "rule_hits": rule_ctx.hits_for_term(term_value, include_natural=False),
        "warnings": metrics_mod.metrics_warnings(metrics_mod.build_metrics(window_rows)),
    }


__all__ = [
    "AUTO_TARGET_KINDS",
    "query_keywords",
    "query_keyword_detail",
]
