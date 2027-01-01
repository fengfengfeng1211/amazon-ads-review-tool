# -*- coding: utf-8 -*-
"""总览/日报与范围列表（契约 01 §4/§5、契约 03 §2/§4）。

口径：
- 广告汇总优先使用广告活动层完整数据；缺失时退到广告组/关键词层并标明替代层与覆盖范围，
  不同层级不相加。
- 多日窗口标明起止日与天数；同窗口对比；不同窗口标 window_mismatch。
- 日趋势仅使用单日快照，缺数据点留空，多日窗口不画成单日。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Mapping, Optional

from ..api.errors import ApiError
from ..db.settings import all_settings
from . import common, metrics as metrics_mod, ranks as ranks_mod, tracked as tracked_mod

LAYER_ENTITY = (
    ("campaign", "广告活动"),
    ("group", "广告组"),
    ("keyword_fallback", "关键词"),
)

_LAYER_NOTES = {
    "campaign": "使用广告活动层合计；广告活动层覆盖该快照全部数据。",
    "group": "广告活动层缺失或不完整，使用广告组层替代；覆盖范围以快照内广告组行为准。",
    "keyword_fallback": "广告活动/广告组层缺失，使用关键词层替代（仅手动关键词，不含自动/商品定向）；覆盖范围以关键词行为准。",
    "none": "快照内没有可用的广告汇总行。",
}


def _rows_for_snapshot(conn: sqlite3.Connection, snapshot: Mapping[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    rows = common.to_dict_rows(
        conn.execute(
            "SELECT entity, impressions, clicks, spend_u, sales_u, orders FROM ad_row WHERE snap = ?",
            (snapshot["id"],),
        ).fetchall()
    )
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["entity"], []).append(row)
    return grouped


def _choose_layer(grouped: Mapping[str, List[Dict[str, Any]]]) -> tuple:
    for layer, entity in LAYER_ENTITY:
        candidates = grouped.get(entity) or []
        if not candidates:
            continue
        if any(
            row.get(field) is not None
            for row in candidates
            for field in ("impressions", "clicks", "spend_u", "sales_u", "orders")
        ):
            return layer, candidates
    return "none", []


def _snapshot_totals(conn: sqlite3.Connection, snapshot: Mapping[str, Any]) -> tuple:
    grouped = _rows_for_snapshot(conn, snapshot)
    layer, rows = _choose_layer(grouped)
    return layer, rows, metrics_mod.build_metrics(rows)


def _layer_note(layer: str) -> str:
    return _LAYER_NOTES.get(layer, _LAYER_NOTES["none"])


def _tracked_moves(
    conn: sqlite3.Connection,
    scope_id: str,
    day: str,
    cur_snapshot: Optional[Mapping[str, Any]],
    prev_snapshot: Optional[Mapping[str, Any]],
) -> Dict[str, Any]:
    terms = tracked_mod.tracked_terms(conn, scope_id, enabled_only=True)
    counts = {
        "improved": 0,
        "declined": 0,
        "flat": 0,
        "new_indexed": 0,
        "not_indexed": 0,
        "missing_prev": 0,
        "missing_cur": 0,
        "both_none": 0,
    }
    if cur_snapshot is None:
        result = dict(counts)
        result.update({"total": 0, "day": day, "compare_day": None, "compare_day_available": False})
        return result
    for term in terms:
        cur = ranks_mod.rank_state_for_snapshot(conn, cur_snapshot, term, view="product")
        prev = ranks_mod.rank_state_for_snapshot(conn, prev_snapshot, term, view="product")
        change = ranks_mod.compare_states(cur, prev)
        status = change["change_status"]
        mapping = {
            "up": "improved",
            "down": "declined",
            "flat": "flat",
            "new_indexed": "new_indexed",
            "not_indexed": "not_indexed",
            "missing_prev": "missing_prev",
            "missing_cur": "missing_cur",
            "both_none": "both_none",
        }
        counts[mapping[status]] += 1
    result = dict(counts)
    result.update(
        {
            "total": len(terms),
            "day": day,
            "compare_day": prev_snapshot["start_day"] if prev_snapshot else None,
            "compare_day_available": prev_snapshot is not None,
        }
    )
    return result


def query_overview(conn: sqlite3.Connection, *, scope_id: Any, day: Any = None, window_days: Any = None,
                   compare_day: Any = None, compare_window_days: Any = None) -> Dict[str, Any]:
    scope = common.require_scope(conn, scope_id)
    scope_id_s = scope["id"]
    window = common.parse_int(window_days, name="window_days", default=1, min_value=1, max_value=365) or 1
    day_value = common.validate_day(day, name="day")
    if day_value is None:
        day_value = common.latest_data_day(conn, scope_id_s)
    compare_value = common.validate_day(compare_day, name="compare_day")
    compare_window = common.parse_int(compare_window_days, name="compare_window_days", default=window, min_value=1, max_value=365) or window

    settings = all_settings(conn)
    warnings: List[Dict[str, str]] = []
    windows = common.list_active_ads_windows(conn, scope_id_s)
    available_days = common.list_active_days(conn, scope_id_s)
    sif_days = sorted(
        r["start_day"]
        for r in conn.execute(
            "SELECT DISTINCT start_day FROM snapshot WHERE scope_id = ? AND series = 'sif' AND active = 1",
            (scope_id_s,),
        ).fetchall()
    )

    def empty_response() -> Dict[str, Any]:
        return {
            "scope": {
                "scope_id": scope_id_s,
                "product": scope["product"],
                "store": scope["store"],
                "market": scope["market"],
                "currency": scope["currency"],
                "tz": scope["tz"],
            },
            "day": None,
            "window": None,
            "compare_window": None,
            "window_mismatch": False,
            "layer": "none",
            "layer_note": "当前范围没有任何已生效数据。",
            "ads": {"available": False, "reason": "no_data", "window": None},
            "totals": metrics_mod.empty_metrics("no_data"),
            "compare_totals": None,
            "delta": None,
            "warnings": [{"code": "NO_DATA", "message": "当前范围没有广告或自然位数据。", "hint": "请先导入广告报表或 SIF 数据。"}],
            "tracked_rank_moves": {
                "improved": 0, "declined": 0, "flat": 0, "new_indexed": 0, "not_indexed": 0,
                "missing_prev": 0, "missing_cur": 0, "both_none": 0, "total": 0, "day": None, "compare_day": None,
                "compare_day_available": False,
            },
            "coverage": {
                "ad_days_available": 0, "sif_days_available": 0, "missing_days": [],
                "ads_layer_gap": None, "warnings": [],
            },
            "data_as_of": {"ads_imported_at": None, "sif_imported_at": None, "ads_observed_at": None, "sif_observed_at": None},
            "available": {"days": [], "windows": []},
            "trend": {"x": [], "ad_metrics": {}, "tracked_moves": {}, "gaps": [], "note": "日趋势仅使用单日快照；缺数据点留空不连线，多日窗口不画成单日。"},
        }

    if day_value is None:
        return empty_response()

    ads_snapshot = common.pick_ads_window_snapshot(conn, scope_id_s, day_value, window)
    no_ads = ads_snapshot is None
    if no_ads and windows:
        # 该范围有广告数据，但指定日期/窗口没有对应生效快照 → 422
        raise ApiError(
            422,
            "window_unavailable",
            f"未找到截至 {day_value} 的 {window} 天生效广告窗口快照。",
            "请选择已导入的窗口，或先导入对应日期的广告报表。",
            field="window_days",
            available_windows=windows,
            available_days=available_days,
        )

    if no_ads:
        # 该范围没有任何生效广告数据（如仅导入 SIF）：200 + 广告空态原因，不伪造广告指标；
        # 自然位/重点词/覆盖/可用日期等信息仍照常返回（契约 03 §4）。
        layer = "none"
        layer_rows = []
        totals = metrics_mod.empty_metrics("no_data")
        layer_note = "当前范围没有已生效的广告数据，广告合计为空；自然位/重点词信息仍按 SIF 数据展示。"
        ads_layer_gap = None
        window_meta = None
        warnings.append(
            {
                "code": "NO_ADS_DATA",
                "message": "当前范围没有已生效的广告报表数据，广告合计为空（no_data）。",
                "hint": "如需查看广告指标，请先导入对应日期的广告报表；自然位与重点词数据不受影响。",
            }
        )
    else:
        layer, layer_rows, totals = _snapshot_totals(conn, ads_snapshot)
        layer_note = _layer_note(layer)
        warnings.extend(metrics_mod.metrics_warnings(totals))
        ads_layer_gap = None
        if layer != "campaign":
            ads_layer_gap = {"expected": "campaign", "used": layer}
            warnings.append(
                {
                    "code": "ADS_LAYER_FALLBACK",
                    "message": f"广告活动层缺失/不完整，已使用替代层：{layer}。",
                    "hint": "请核对源报表的广告活动/广告组/关键词层级合计是否一致。",
                }
            )
        window_meta = {
            "start_day": ads_snapshot["start_day"],
            "end_day": ads_snapshot["end_day"],
            "days": int(ads_snapshot["days"]),
            "series": "ads",
            "snapshot_id": ads_snapshot["id"],
            "attribution": ads_snapshot.get("attribution"),
            "coverage": ads_snapshot.get("coverage"),
            "label": "单日" if int(ads_snapshot["days"]) == 1 else f"{int(ads_snapshot['days'])} 日窗口",
        }

    # 对比期（无广告数据时不做广告对比；对比窗口字段保持空）
    compare_meta: Optional[Dict[str, Any]] = None
    compare_totals: Optional[Dict[str, Any]] = None
    delta: Optional[Dict[str, Any]] = None
    compare_snapshot = None
    window_mismatch = False
    if compare_value is not None and not no_ads:
        if compare_window != window:
            window_mismatch = True
            warnings.append(
                {
                    "code": "window_mismatch",
                    "message": f"本期窗口 {window} 天与对比期窗口 {compare_window} 天不一致，对比口径不同。",
                    "hint": "建议使用相同覆盖天数的窗口进行对比。",
                }
            )
        compare_snapshot = common.pick_ads_window_snapshot(conn, scope_id_s, compare_value, compare_window)
        if compare_snapshot is None:
            warnings.append(
                {
                    "code": "compare_window_unavailable",
                    "message": f"未找到截至 {compare_value} 的 {compare_window} 天生效广告窗口快照，无法对比。",
                    "hint": "请选择有数据的对比日，或不填对比日。",
                }
            )
        else:
            c_layer, _c_rows, compare_totals = _snapshot_totals(conn, compare_snapshot)
            compare_meta = {
                "start_day": compare_snapshot["start_day"],
                "end_day": compare_snapshot["end_day"],
                "days": int(compare_snapshot["days"]),
                "series": "ads",
                "snapshot_id": compare_snapshot["id"],
                "attribution": compare_snapshot.get("attribution"),
                "coverage": compare_snapshot.get("coverage"),
                "label": "单日" if int(compare_snapshot["days"]) == 1 else f"{int(compare_snapshot['days'])} 日窗口",
                "layer": c_layer,
            }
            delta = metrics_mod.compute_delta(totals, compare_totals)

    # 自然位：近 7 天快照、重点词变动
    trend_days = common.calendar_window(day_value, 7)
    sif_map = common.sif_snapshots_by_day(conn, scope_id_s, trend_days)
    cur_sif = sif_map.get(day_value)
    baseline_day = compare_value if compare_value is not None else common.previous_sif_day(conn, scope_id_s, day_value)
    baseline_sif = common.pick_sif_snapshot(conn, scope_id_s, baseline_day) if baseline_day else None
    tracked_moves = _tracked_moves(conn, scope_id_s, day_value, cur_sif, baseline_sif)
    if cur_sif is None:
        warnings.append(
            {
                "code": "SIF_DAY_UNAVAILABLE",
                "message": f"{day_value} 没有自然位（SIF）快照，重点词自然位变动无法计算。",
                "hint": "请导入对应日期的 SIF 数据。",
            }
        )

    # 覆盖范围
    ads_day_map = common.ads_single_snapshots_by_day(conn, scope_id_s, trend_days)
    ad_days_available = len(ads_day_map)
    sif_days_available = len(sif_map)
    missing_days = [d for d in trend_days if d not in sif_map]
    coverage_warnings = []
    if missing_days:
        coverage_warnings.append(
            {
                "code": "SIF_DAYS_MISSING",
                "message": f"近 7 个自然日中有 {len(missing_days)} 天没有 SIF 快照：{'、'.join(missing_days)}。",
                "hint": "缺数据日不补零，7 天平均只算有效名次。",
            }
        )
    if ad_days_available < 7:
        coverage_warnings.append(
            {
                "code": "ADS_DAYS_MISSING",
                "message": f"近 7 个自然日中有 {7 - ad_days_available} 天没有单日广告快照。",
                "hint": "日趋势中缺数据点留空；多日窗口不当作单日数据。",
            }
        )
    sif_imported_at = common.snapshot_batch_imported_at(conn, cur_sif) if cur_sif else None
    if sif_imported_at is None and sif_days:
        latest_sif_snap = common.pick_sif_snapshot(conn, scope_id_s, sif_days[-1])
        sif_imported_at = common.snapshot_batch_imported_at(conn, latest_sif_snap)
    data_as_of = {
        "ads_imported_at": common.snapshot_batch_imported_at(conn, ads_snapshot),
        "sif_imported_at": sif_imported_at,
        "ads_observed_at": ads_snapshot.get("observed_at") if ads_snapshot else None,
        "sif_observed_at": cur_sif.get("observed_at") if cur_sif else None,
    }

    # 日趋势（仅单日快照）
    metric_series: Dict[str, Dict[str, List[Any]]] = {key: {"values": []} for key in metrics_mod.METRIC_KEYS}
    move_series = {"improved": {"values": []}, "declined": {"values": []}, "flat": {"values": []}}
    for d in trend_days:
        single = ads_day_map.get(d)
        if single is None:
            for key in metrics_mod.METRIC_KEYS:
                metric_series[key]["values"].append(None)
        else:
            _layer, _rows, day_metrics = _snapshot_totals(conn, single)
            for key in metrics_mod.METRIC_KEYS:
                metric_series[key]["values"].append(day_metrics[key]["value"])
        day_sif = sif_map.get(d)
        if day_sif is None:
            for key in move_series:
                move_series[key]["values"].append(None)
        else:
            prev_day = common.previous_sif_day(conn, scope_id_s, d)
            prev_snap = common.pick_sif_snapshot(conn, scope_id_s, prev_day) if prev_day else None
            moves = _tracked_moves(conn, scope_id_s, d, day_sif, prev_snap)
            move_series["improved"]["values"].append(moves["improved"])
            move_series["declined"]["values"].append(moves["declined"])
            move_series["flat"]["values"].append(moves["flat"])

    return {
        "scope": {
            "scope_id": scope_id_s,
            "product": scope["product"],
            "store": scope["store"],
            "market": scope["market"],
            "currency": scope["currency"],
            "tz": scope["tz"],
        },
        "day": day_value,
        "window": window_meta,
        "compare_window": compare_meta,
        "window_mismatch": window_mismatch,
        "layer": layer,
        "layer_note": layer_note,
        "ads": {"available": not no_ads, "reason": None if not no_ads else "no_data", "window": window_meta},
        "totals": totals,
        "compare_totals": compare_totals,
        "delta": delta,
        "warnings": warnings,
        "tracked_rank_moves": tracked_moves,
        "coverage": {
            "ad_days_available": ad_days_available,
            "sif_days_available": sif_days_available,
            "missing_days": missing_days,
            "ads_layer_gap": ads_layer_gap,
            "warnings": coverage_warnings,
        },
        "data_as_of": data_as_of,
        "available": {"days": available_days, "windows": windows},
        "trend": {
            "x": trend_days,
            "ad_metrics": metric_series,
            "tracked_moves": move_series,
            "gaps": missing_days,
            "note": "日趋势仅使用单日快照；缺数据点留空不连线，多日窗口不画成单日。",
        },
    }


def list_scopes(conn: sqlite3.Connection) -> Dict[str, Any]:
    """GET /api/v1/scopes：范围列表 + 最近数据日期 + 可用窗口/自然位日期。"""
    scopes = common.to_dict_rows(conn.execute("SELECT * FROM scope ORDER BY store, market, product").fetchall())
    items: List[Dict[str, Any]] = []
    for scope in scopes:
        scope_id = scope["id"]
        latest_ad = common.latest_ads_day(conn, scope_id)
        latest_sif = common.latest_sif_day(conn, scope_id)
        windows = common.list_active_ads_windows(conn, scope_id)
        sif_days = sorted(
            r["start_day"]
            for r in conn.execute(
                "SELECT DISTINCT start_day FROM snapshot WHERE scope_id = ? AND series = 'sif' AND active = 1 ORDER BY start_day",
                (scope_id,),
            ).fetchall()
        )
        items.append(
            {
                "scope_id": scope_id,
                "store": scope["store"],
                "market": scope["market"],
                "product": scope["product"],
                "currency": scope["currency"],
                "tz": scope["tz"],
                "latest_ad_day": latest_ad,
                "latest_sif_day": latest_sif,
                "ad_windows": windows,
                "sif_days": sif_days,
            }
        )
    return {"scopes": items}


__all__ = ["query_overview", "list_scopes"]
