# -*- coding: utf-8 -*-
"""自然位追踪（契约 01 §6、契约 03 §6）。

口径：
- 任意两期：本期 D 与上期 P 可任选有效采样日；两期均有效名次时 ``change = 上期名次 - 本期名次``。
- 7 天统计：以 D 为终点 ``[D-6, D]`` 共 7 个自然日；缺数据不补零，平均只算有效名次；
  ``collected_days``=窗口内有 SIF 快照的天数，``missing_days``=无快照天数。
- 粒度：默认产品级（来源有 variant="" 行优先使用；否则取同词有效子体最优最小名次），
  可切换指定子体；产品级不是父体排名。
- 价值分层：自然排名系数 + 周 ABA 系数，默认分段读设置，可配置；任一系数缺失层级为空并给原因。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from ..api.errors import ApiError
from ..db.settings import all_settings
from . import common
from . import inservice as inservice_mod
from . import rule_hits as rule_hits_mod
from . import tracked as tracked_mod

CHANGE_STATUSES = (
    "up",
    "down",
    "flat",
    "new_indexed",
    "not_indexed",
    "missing_prev",
    "missing_cur",
    "both_none",
)

STATUS_LABELS = {
    "up": "上升",
    "down": "下降",
    "flat": "持平",
    "new_indexed": "新增",
    "not_indexed": "本期未收录",
    "missing_prev": "上期缺采集",
    "missing_cur": "本期缺采集",
    "both_none": "两期均无有效名次",
}

_STATUS_PRIORITY = {
    "ranked": 0,
    "not_indexed": 1,
    "zero": 2,
    "blank": 3,
    "dash": 4,
    "invalid": 5,
}

VALUE_TIERS = ("高", "中", "低")


# ---------------------------------------------------------------------------
# 单日名次状态
# ---------------------------------------------------------------------------


def rank_state_for_snapshot(
    conn: sqlite3.Connection,
    snapshot: Optional[Dict[str, Any]],
    term: str,
    *,
    view: str = "product",
    variant: Optional[str] = None,
) -> Dict[str, Any]:
    """某日某词的名次状态（产品级或指定子体）。"""
    state: Dict[str, Any] = {
        "snapshot_id": snapshot["id"] if snapshot else None,
        "day": snapshot["start_day"] if snapshot else None,
        "position": None,
        "status": "no_daily_sif",
        "detail": None,
        "label": term,
        "variant": None,
        "variant_count": 0,
        "variants": [],
        "row": None,
    }
    if snapshot is None:
        return state
    rows = common.to_dict_rows(
        conn.execute(
            "SELECT * FROM rank_day WHERE snap = ? AND term = ? ORDER BY variant",
            (snapshot["id"], term),
        ).fetchall()
    )
    if not rows:
        state["status"] = "no_data"
        return state
    state["variants"] = [
        {
            "variant": r["variant"] or "",
            "label": r.get("label") or "",
            "position": r["position"],
            "status": r["status"],
            "detail": r.get("detail"),
        }
        for r in rows
    ]
    if view == "variant":
        selected = variant or ""
        selected_rows = [r for r in rows if (r.get("variant") or "") == selected]
        state["variant"] = selected
        if not selected_rows:
            state["status"] = "no_data"
            state["variant_count"] = len({(r.get("variant") or "") for r in rows})
            return state
        chosen = selected_rows[0]
        state["variant_count"] = 1
    else:
        state["variant_count"] = len({(r.get("variant") or "") for r in rows})
        product_rows = [r for r in rows if (r.get("variant") or "") == ""]
        ranked = [r for r in rows if r.get("status") == "ranked" and r.get("position") is not None]
        if product_rows:
            # 来源明示的产品级行优先（variant 为空）
            chosen = product_rows[0]
        elif ranked:
            # 子体最优最小正整数名次
            chosen = min(ranked, key=lambda r: (int(r["position"]), r.get("variant") or ""))
        else:
            chosen = min(rows, key=lambda r: (_STATUS_PRIORITY.get(r["status"], 9), r.get("variant") or ""))
    state["row"] = chosen
    state["label"] = chosen.get("label") or term
    state["position"] = chosen.get("position")
    state["status"] = chosen.get("status")
    state["detail"] = chosen.get("detail")
    return state


def compare_states(cur_state: Mapping[str, Any], prev_state: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """计算两期变化状态（枚举码与契约 03 §6 一致）。"""
    prev = prev_state or {
        "snapshot_id": None,
        "position": None,
        "status": "no_daily_sif",
        "detail": None,
    }
    cur_status = cur_state.get("status")
    prev_status = prev.get("status")
    cur_has_snap = cur_state.get("snapshot_id") is not None
    prev_has_snap = prev.get("snapshot_id") is not None
    cur_ranked = cur_status == "ranked" and cur_state.get("position") is not None
    prev_ranked = prev_status == "ranked" and prev.get("position") is not None

    change: Optional[int] = None
    change_status: str
    if not cur_has_snap or cur_status in ("no_daily_sif", "no_data"):
        change_status = "missing_cur"
    elif cur_ranked:
        if not prev_has_snap or prev_status in ("no_daily_sif", "no_data"):
            change_status = "missing_prev"
        elif prev_ranked:
            change = int(prev["position"]) - int(cur_state["position"])
            change_status = "up" if change > 0 else ("down" if change < 0 else "flat")
        else:
            change_status = "new_indexed"
    else:
        # 本期有来源行但无有效名次（未收录/空白/短横/0/非法）
        if not prev_has_snap or prev_status in ("no_daily_sif", "no_data"):
            change_status = "missing_prev"
        elif prev_ranked:
            change_status = "not_indexed"
        else:
            change_status = "both_none"

    return {
        "change": change,
        "change_status": change_status,
        "compare_position": int(prev["position"]) if prev_ranked else None,
        "compare_status": prev_status,
    }


def change_label(status: Optional[str]) -> Optional[str]:
    return STATUS_LABELS.get(status or "")


# ---------------------------------------------------------------------------
# 7 天统计
# ---------------------------------------------------------------------------


def seven_day_stats(
    conn: sqlite3.Connection,
    scope_id: str,
    day: str,
    term: str,
    *,
    view: str = "product",
    variant: Optional[str] = None,
    snapshot_map: Optional[Mapping[str, Optional[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    days = common.calendar_window(day, 7)
    snapshots = snapshot_map if snapshot_map is not None else common.sif_snapshots_by_day(conn, scope_id, days)
    positions: List[int] = []
    day_positions: Dict[str, Optional[int]] = {}
    collected = 0
    missing = 0
    for d in days:
        snap = snapshots.get(d)
        if snap is None:
            missing += 1
            day_positions[d] = None
            continue
        collected += 1
        state = rank_state_for_snapshot(conn, snap, term, view=view, variant=variant)
        position = state["position"] if state["status"] == "ranked" and state["position"] is not None else None
        day_positions[d] = position
        if position is not None:
            positions.append(int(position))
    ranked_days = len(positions)
    best = min(positions) if positions else None
    worst = max(positions) if positions else None
    avg = round(sum(positions) / len(positions), 4) if positions else None
    start_pos = day_positions.get(days[0])
    end_pos = day_positions.get(days[-1])
    change = (start_pos - end_pos) if start_pos is not None and end_pos is not None else None
    if collected == 0:
        na_reason = "no_data"
    elif ranked_days == 0:
        na_reason = "no_rank"
    else:
        na_reason = None
    return {
        "best": best,
        "worst": worst,
        "change": change,
        "avg": avg,
        "ranked_days": ranked_days,
        "collected_days": collected,
        "missing_days": missing,
        "window_days": 7,
        "start_day": days[0],
        "end_day": days[-1],
        "na_reason": na_reason,
    }


# ---------------------------------------------------------------------------
# 价值分层
# ---------------------------------------------------------------------------


def _band_coef(value: Optional[int], bands: Sequence[Mapping[str, Any]], key: str) -> Optional[int]:
    if value is None:
        return None
    for band in bands or []:
        limit = band.get(key)
        if limit is None or value <= int(limit):
            return band.get("coef")
    return None


def compute_value(position: Optional[int], aba_rank: Optional[int], settings: Mapping[str, Any]) -> Dict[str, Any]:
    """自然排名系数 + 周 ABA 系数 → 合计得分与层级。任一系数缺失则空并给原因。"""
    rank_bands = settings.get("value_tier.rank_bands") or []
    aba_bands = settings.get("value_tier.aba_bands") or []
    total_bands = settings.get("value_tier.total_bands") or []
    rank_coef = _band_coef(position, rank_bands, "max_position")
    aba_coef = _band_coef(aba_rank, aba_bands, "max_rank")
    if position is None and aba_rank is None:
        return {"score": None, "tier": None, "rank_coef": None, "aba_coef": None, "na_reason": "no_data"}
    if rank_coef is None or aba_coef is None:
        return {
            "score": None,
            "tier": None,
            "rank_coef": rank_coef,
            "aba_coef": aba_coef,
            "na_reason": "missing_field",
        }
    score = int(rank_coef) + int(aba_coef)
    tier = None
    for band in total_bands:
        minimum = band.get("min")
        maximum = band.get("max")
        if (minimum is None or score >= int(minimum)) and (maximum is None or score <= int(maximum)):
            tier = band.get("label")
            break
    return {"score": score, "tier": tier, "rank_coef": rank_coef, "aba_coef": aba_coef, "na_reason": None}


# ---------------------------------------------------------------------------
# 自然位追踪列表
# ---------------------------------------------------------------------------


def _row_metric(row: Optional[Mapping[str, Any]], key: str) -> Any:
    if not row:
        return None
    return row.get(key)


def query_ranks(
    conn: sqlite3.Connection,
    *,
    scope_id: Any,
    day: Any = None,
    compare_day: Any = None,
    view: Any = None,
    variant: Any = None,
    q: Any = None,
    tracked: Any = None,
    inservice: Any = None,
    rank_change: Any = None,
    aba_max: Any = None,
    value_tier: Any = None,
    sort: Any = None,
    order: Any = None,
    page: Any = None,
    page_size: Any = None,
) -> Dict[str, Any]:
    scope = common.require_scope(conn, scope_id)
    scope_id_s = scope["id"]
    view_value = common.parse_enum(view, name="view", allowed=("product", "variant"), default="product")
    variant_value = str(variant).strip() if variant is not None and str(variant).strip() != "" else None
    if view_value == "variant" and not variant_value:
        raise ApiError(400, "VARIANT_REQUIRED", "按子体查看时必须指定 variant。", "请先选择具体子体/ASIN。", field="variant")

    day_value = common.validate_day(day, name="day")
    if day_value is None:
        day_value = common.latest_sif_day(conn, scope_id_s)

    compare_param = common.validate_day(compare_day, name="compare_day")
    if compare_param is None and day_value:
        compare_param = common.previous_sif_day(conn, scope_id_s, day_value)

    q_text = str(q).strip().lower() if q is not None and str(q).strip() != "" else None
    tracked_filter = common.parse_bool(tracked, name="tracked")
    inservice_filter = common.parse_enum(inservice, name="inservice", allowed=("active", "inactive"))
    rank_change_filter = common.parse_enum(rank_change, name="rank_change", allowed=CHANGE_STATUSES)
    tier_filter = common.parse_enum(value_tier, name="value_tier", allowed=VALUE_TIERS)
    page_no, size = common.parse_pagination(page, page_size)

    settings = all_settings(conn)

    # ABA 阈值：未传用配置默认；显式传空表示关闭
    if aba_max is None:
        default_aba_max = settings.get("value_tier.aba_main_max")
        aba_limit: Optional[int] = int(default_aba_max) if default_aba_max is not None else None
    elif str(aba_max).strip() == "":
        aba_limit = None
    else:
        aba_limit = common.parse_int(aba_max, name="aba_max", min_value=0)

    # 行集：当日 SIF 词 ∪ 重点词（避免只有重点词无 SIF 时看不到）
    sif_snapshot = common.pick_sif_snapshot(conn, scope_id_s, day_value) if day_value else None
    sif_terms: List[str] = []
    if sif_snapshot is not None:
        sif_terms = [
            r["term"]
            for r in conn.execute("SELECT DISTINCT term FROM rank_day WHERE snap = ? ORDER BY term COLLATE NOCASE", (sif_snapshot["id"],)).fetchall()
        ]
    tracked_terms = tracked_mod.tracked_terms(conn, scope_id_s, enabled_only=False)
    terms = sorted(set(sif_terms) | set(tracked_terms), key=lambda t: t.lower())

    seven_days = common.calendar_window(day_value, 7) if day_value else []
    # 7 天快照 + 对比日快照
    snapshot_days = list(seven_days)
    if compare_param:
        snapshot_days.append(compare_param)
    snapshot_map = common.sif_snapshots_by_day(conn, scope_id_s, snapshot_days)
    compare_snapshot = snapshot_map.get(compare_param) if compare_param else None
    inservice_ctx = inservice_mod.load_day_context(conn, scope_id_s, day_value) if day_value else None
    # 规则命中：同词关键词广告行（取当日单日广告快照）；自然位观察规则仅作观察信息
    rule_ad_snapshot = common.pick_ads_window_snapshot(conn, scope_id_s, day_value, 1) if day_value else None
    rule_ctx = rule_hits_mod.build_context(conn, scope, rule_ad_snapshot, sif_snapshot=sif_snapshot)

    rows: List[Dict[str, Any]] = []
    for term in terms:
        cur_state = rank_state_for_snapshot(conn, sif_snapshot, term, view=view_value, variant=variant_value)
        prev_state = rank_state_for_snapshot(conn, compare_snapshot, term, view=view_value, variant=variant_value)
        change = compare_states(cur_state, prev_state)
        seven = seven_day_stats(
            conn,
            scope_id_s,
            day_value,
            term,
            view=view_value,
            variant=variant_value,
            snapshot_map=snapshot_map,
        )
        cur_row = cur_state.get("row") or {}
        aba_rank = _row_metric(cur_row, "aba_rank")
        value = compute_value(cur_state["position"] if cur_state["status"] == "ranked" else None, aba_rank, settings)
        tracked_obj = tracked_mod.tracked_object_for_term(conn, scope_id_s, term)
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
        label = cur_state.get("label") or term
        rows.append(
            {
                "term": term,
                "label": label,
                "variant": variant_value if view_value == "variant" else None,
                "position": cur_state["position"] if cur_state["status"] == "ranked" else None,
                "position_status": cur_state["status"],
                "compare_position": change["compare_position"],
                "compare_status": change["compare_status"],
                "change": change["change"],
                "change_status": change["change_status"],
                "change_label": change_label(change["change_status"]),
                "detail": cur_state.get("detail"),
                "organic_share": _row_metric(cur_row, "organic_share"),
                "total_share": _row_metric(cur_row, "total_share"),
                "weekly_volume": _row_metric(cur_row, "weekly_volume"),
                "aba_rank": aba_rank,
                "sp_rank": _row_metric(cur_row, "sp_rank"),
                "sp_campaign": _row_metric(cur_row, "sp_campaign"),
                "suggested_bid_u": _row_metric(cur_row, "suggested_bid_u"),
                "click_cvr": _row_metric(cur_row, "click_cvr"),
                "competition": _row_metric(cur_row, "competition"),
                "variants": cur_state.get("variants") or [],
                "variant_count": cur_state.get("variant_count") or 0,
                "seven_day": seven,
                "value": value,
                "value_tier": value["tier"],
                "tracked": tracked_obj,
                "inservice": inservice_obj,
                "rule_hits": rule_ctx.hits_for_term(term),
                "rules_enabled": rule_ctx.enabled,
                "sif_day": day_value,
                "no_data_reason": (
                    None
                    if cur_state["status"] not in ("no_daily_sif", "no_data")
                    else ("no_daily_sif" if sif_snapshot is None else "not_in_sif")
                ),
            }
        )

    # 过滤（rank_change 用于最后过滤；counts 基于过滤后、rank_change 前的行集）
    filtered: List[Dict[str, Any]] = []
    for row in rows:
        if q_text and q_text not in row["term"].lower() and q_text not in str(row["label"]).lower():
            continue
        if tracked_filter is not None and bool(row["tracked"]["is_tracked"]) != tracked_filter:
            continue
        if inservice_filter is not None and bool(row["inservice"]["active"]) != (inservice_filter == "active"):
            continue
        if aba_limit is not None:
            aba_value = row["aba_rank"]
            if aba_value is not None and int(aba_value) > int(aba_limit):
                continue
        if tier_filter is not None and row["value"]["tier"] != tier_filter:
            continue
        filtered.append(row)

    counts = {code: 0 for code in CHANGE_STATUSES}
    for row in filtered:
        status = row["change_status"]
        if status in counts:
            counts[status] += 1

    if rank_change_filter:
        filtered = [row for row in filtered if row["change_status"] == rank_change_filter]

    sorters = {
        "term": lambda r: r["term"].lower(),
        "position": lambda r: r["position"],
        "compare_position": lambda r: r["compare_position"],
        "change": lambda r: r["change"],
        "change_status": lambda r: r["change_status"],
        "aba_rank": lambda r: r["aba_rank"],
        "weekly_volume": lambda r: r["weekly_volume"],
        "organic_share": lambda r: r["organic_share"],
        "total_share": lambda r: r["total_share"],
        "sp_rank": lambda r: r["sp_rank"],
        "suggested_bid_u": lambda r: r["suggested_bid_u"],
        "click_cvr": lambda r: r["click_cvr"],
        "value_score": lambda r: r["value"]["score"],
        "value_tier": lambda r: r["value"]["tier"],
    }
    sorted_rows, sort_key, direction = common.sort_rows(
        filtered,
        sort=sort,
        order=order,
        sorters=sorters,
        default_sort="position",
        default_order="asc",
        tiebreak=lambda r: r["term"].lower(),
    )
    total = len(sorted_rows)
    page_rows = common.paginate(sorted_rows, page_no, size)

    if day_value is None:
        missing_days: List[str] = []
        seven_window = None
    else:
        seven_window = {"start_day": seven_days[0], "end_day": seven_days[-1], "days": 7}
        missing_days = [d for d in seven_days if d not in snapshot_map]

    if view_value == "product":
        view_note = "产品级：同一关键词下有效子体按最优（最小）名次汇总，或使用来源产品级行；不是父体排名。"
    else:
        view_note = f"子体口径：仅显示所选子体 {variant_value} 的单独名次；不是产品级排名。"

    return {
        "scope": {"scope_id": scope_id_s, "product": scope["product"], "store": scope["store"], "market": scope["market"]},
        "day": day_value,
        "compare_day": compare_param,
        "view": view_value,
        "variant": variant_value,
        "view_note": view_note,
        "coverage": {
            "sif_day_available": sif_snapshot is not None,
            "compare_day_available": compare_snapshot is not None,
            "missing_days": missing_days,
            "seven_day_window": seven_window,
        },
        "counts": counts,
        "rows": page_rows,
        "page": page_no,
        "page_size": size,
        "total": total,
        "sort": sort_key,
        "order": direction,
        "rules_enabled": rule_ctx.enabled,
        "ruleset": rule_ctx.ruleset_meta(),
    }


__all__ = [
    "CHANGE_STATUSES",
    "STATUS_LABELS",
    "VALUE_TIERS",
    "rank_state_for_snapshot",
    "compare_states",
    "change_label",
    "seven_day_stats",
    "compute_value",
    "query_ranks",
]
