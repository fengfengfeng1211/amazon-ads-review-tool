# -*- coding: utf-8 -*-
"""每日在投状态（契约 01 §7、契约 06 §4/§6）。

判定只依据**每日广告报表关键词行**（``ad_row.entity='关键词'``）：
- 当天存在单日生效广告快照，且该词至少一行状态为「已启用」→ ``active``；
- 当天无单日快照 → ``no_daily_report``（若仅有覆盖当日的多日窗口快照 → ``no_daily_report_window_only``）；
- 有单日快照但该词未出现 → ``not_appeared``；
- 出现但全部行为已暂停 → ``paused``；
- 出现但状态为空/未知/其他非已启用 → ``state_unknown``。
不得用 SIF 名次或人工重点词标签替代在投状态；多日窗口不用于推断单日状态。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Optional

from . import common

ENABLED_STATE = "已启用"
PAUSED_STATE = "已暂停"

INSERVICE_REASONS = (
    "active",
    "paused",
    "not_appeared",
    "no_daily_report",
    "no_daily_report_window_only",
    "state_unknown",
)


def _state_text(row: Dict[str, Any]) -> str:
    return str(row.get("state") or "").strip()


def _campaigns(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按广告活动去重；优先活动编号，缺编号时用活动名称并标注待核。"""
    seen: Dict[tuple, Dict[str, Any]] = {}
    for row in rows:
        cid = str(row.get("campaign_id") or "").strip()
        name = str(row.get("campaign_name") or "").strip()
        if cid:
            key = ("id", cid)
            source = "campaign_id"
        elif name:
            key = ("name", name)
            source = "campaign_name"
        else:
            key = ("missing", "")
            source = "missing"
        if key in seen:
            continue
        seen[key] = {
            "campaign_id": cid,
            "campaign_name": name,
            "id_source": source,
            "needs_check": source != "campaign_id",
        }
    return list(seen.values())


class DayInserviceContext:
    """某范围某业务日的在投判定上下文（一次查出当日关键词行，多次复用）。"""

    def __init__(self, day: str, snapshot: Optional[Dict[str, Any]], window_only: bool, rows_by_term: Dict[str, List[Dict[str, Any]]]):
        self.day = day
        self.snapshot = snapshot
        self.window_only = window_only
        self.rows_by_term = rows_by_term

    def for_term(self, term: str) -> Dict[str, Any]:
        if self.snapshot is None:
            reason = "no_daily_report_window_only" if self.window_only else "no_daily_report"
            return _obj(self.day, False, reason, [])
        rows = self.rows_by_term.get(term) or []
        if not rows:
            return _obj(self.day, False, "not_appeared", [])
        enabled = [r for r in rows if _state_text(r) == ENABLED_STATE]
        if enabled:
            return _obj(self.day, True, "active", enabled)
        states = [_state_text(r) for r in rows]
        reason = "paused" if all(s == PAUSED_STATE for s in states) else "state_unknown"
        return _obj(self.day, False, reason, rows)


def _obj(day: str, active: bool, reason: str, campaign_rows: List[Dict[str, Any]], *, include_campaigns: bool = True) -> Dict[str, Any]:
    campaigns = _campaigns(campaign_rows) if include_campaigns else []
    campaign_ids = [c["campaign_id"] or c["campaign_name"] for c in campaigns if (c["campaign_id"] or c["campaign_name"])]
    result: Dict[str, Any] = {
        "day": day,
        "active": bool(active),
        "reason": reason,
        "campaign_ids": campaign_ids,
        "campaign_count": len(campaigns),
        "multi_campaign": len(campaigns) >= 2,
        "hover_note": "在多个广告活动中" if len(campaigns) >= 2 else None,
    }
    if include_campaigns:
        result["campaigns"] = campaigns
    return result


def load_day_context(conn: sqlite3.Connection, scope_id: str, day: str) -> DayInserviceContext:
    snapshot = common.pick_ads_window_snapshot(conn, scope_id, day, 1)
    if snapshot is None:
        # 是否仅有覆盖该日的多日窗口快照（不用于推断单日状态，仅区分原因）
        row = conn.execute(
            "SELECT 1 FROM snapshot WHERE scope_id = ? AND series = 'ads' AND active = 1 AND days > 1 "
            "AND start_day <= ? AND end_day >= ? LIMIT 1",
            (scope_id, day, day),
        ).fetchone()
        return DayInserviceContext(day, None, row is not None, {})
    rows = common.to_dict_rows(
        conn.execute(
            "SELECT term, state, campaign_id, campaign_name FROM ad_row WHERE snap = ? AND entity = '关键词' AND term IS NOT NULL AND term <> ''",
            (snapshot["id"],),
        ).fetchall()
    )
    by_term: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        by_term.setdefault(row["term"], []).append(row)
    return DayInserviceContext(day, snapshot, False, by_term)


def inservice_for_term(conn: sqlite3.Connection, scope_id: str, day: str, term: str) -> Dict[str, Any]:
    return load_day_context(conn, scope_id, day).for_term(term)


__all__ = [
    "ENABLED_STATE",
    "PAUSED_STATE",
    "INSERVICE_REASONS",
    "DayInserviceContext",
    "load_day_context",
    "inservice_for_term",
]
