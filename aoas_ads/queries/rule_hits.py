# -*- coding: utf-8 -*-
"""看板内规则命中展示（FR-37，第二阶段对接）。

- 复用 ``aoas_ads.rules.engine.evaluate_rules`` 计算命中（不复制规则算法）。
- 规则集选择：``settings["rules.enabled"]`` 为 true 且存在「最新已发布且 enabled」的规则集；
  产品专属 owner 优先，缺失回退 ``common``（由 ``rules.service.effective_ruleset`` 决定）。
- 不满足时 ``rules_enabled=false``、``rule_hits=[]``（保持第一阶段行为）。
- 命中映射到关键词 360（关键词/自动广告/商品定向实体行）、关键词详情与自然位追踪行；
  自然位/观察规则只作为观察信息（``action=observe``、``observation_only=true``），不产生上传动作。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import common

ACTION_LABELS = {
    "pause": "暂停",
    "lower_bid": "降低竞价",
    "raise_bid": "提高竞价",
    "observe": "观察",
}
OBSERVE_ACTION = "observe"


def load_active_ruleset(conn: sqlite3.Connection, scope: Mapping[str, Any]) -> Tuple[Optional[Dict[str, Any]], bool, Optional[str]]:
    """返回 (ruleset, rules_enabled, source)。不满足启用条件时 (None, False, None)。"""
    from ..db.settings import get_setting
    from ..rules import service as rules_service

    if not bool(get_setting(conn, "rules.enabled", False)):
        return None, False, None
    ruleset, source = rules_service.effective_ruleset(conn, scope.get("product"))
    if ruleset is None:
        return None, False, None
    if ruleset.get("state") != "published" or not ruleset.get("enabled"):
        return None, False, None
    return ruleset, True, source


def _action_hit_item(hit: Mapping[str, Any]) -> Dict[str, Any]:
    rule_id = hit.get("rule_id") or hit.get("rule_key")
    action = hit.get("action")
    return {
        "rule_id": rule_id,
        "rule_key": hit.get("rule_key") or rule_id,
        "rule_name": hit.get("rule_name") or hit.get("rule_key") or rule_id,
        "action": action,
        "action_label": hit.get("action_label") or ACTION_LABELS.get(str(action or ""), action),
        "why": hit.get("why"),
        "entity": hit.get("entity"),
        "row_id": hit.get("row_id"),
        "src_row": hit.get("src_row"),
        "campaign_id": hit.get("campaign_id"),
        "group_id": hit.get("group_id"),
        "target_id": hit.get("target_id"),
        "term": hit.get("term") or hit.get("raw_term"),
        "match_type": hit.get("match_type"),
        "proposed": hit.get("proposed"),
        "bid_delta": hit.get("bid_delta"),
        "conditions": hit.get("conditions") or [],
        "observation_only": False,
    }


def _observation_item(obs: Mapping[str, Any]) -> Dict[str, Any]:
    rule_id = obs.get("rule_id")
    kind = obs.get("kind")
    item: Dict[str, Any] = {
        "rule_id": rule_id,
        "rule_key": rule_id,
        "rule_name": obs.get("rule_name") or rule_id,
        "action": OBSERVE_ACTION,
        "action_label": ACTION_LABELS[OBSERVE_ACTION],
        "why": obs.get("why"),
        "kind": kind,
        "entity": obs.get("entity"),
        "row_id": obs.get("row_id"),
        "campaign_id": obs.get("campaign_id"),
        "group_id": obs.get("group_id"),
        "target_id": obs.get("target_id"),
        "term": obs.get("term"),
        "position": obs.get("position"),
        "note": obs.get("note"),
        "conditions": obs.get("conditions") or [],
        "observation_only": True,
    }
    if obs.get("rank_condition") is not None:
        item["rank_condition"] = obs.get("rank_condition")
    if obs.get("label") is not None:
        item["label"] = obs.get("label")
    return item


def _dedupe(items: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: set = set()
    result: List[Dict[str, Any]] = []
    for item in items:
        key = (
            item.get("rule_id"),
            item.get("action"),
            item.get("entity"),
            item.get("row_id"),
            item.get("campaign_id"),
            item.get("group_id"),
            item.get("target_id"),
            item.get("term"),
            bool(item.get("observation_only")),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    result.sort(
        key=lambda it: (
            str(it.get("rule_id") or ""),
            str(it.get("entry_sort") or ""),
            str(it.get("row_id") or ""),
            str(it.get("term") or ""),
            1 if it.get("observation_only") else 0,
        )
    )
    return result


class RuleHitContext:
    """一次查询内的规则计算结果与索引（只读、可安全复用）。"""

    def __init__(self, *, enabled: bool = False, ruleset: Optional[Dict[str, Any]] = None, source: Optional[str] = None):
        self.enabled = bool(enabled)
        self.ruleset = ruleset if self.enabled else None
        self.source = source if self.enabled else None
        self._by_row: Dict[str, List[Dict[str, Any]]] = {}
        self._by_term_keyword: Dict[str, List[Dict[str, Any]]] = {}
        self._natural_by_term: Dict[str, List[Dict[str, Any]]] = {}

    def ruleset_meta(self) -> Optional[Dict[str, Any]]:
        if not self.enabled or not self.ruleset:
            return None
        rs = self.ruleset
        return {
            "id": rs.get("id"),
            "owner": rs.get("owner"),
            "ver": rs.get("ver"),
            "name": rs.get("name"),
            "state": rs.get("state"),
            "source": self.source,
        }

    def hits_for_row_ids(self, row_ids: Sequence[Any]) -> List[Dict[str, Any]]:
        if not self.enabled:
            return []
        items: List[Dict[str, Any]] = []
        for row_id in row_ids:
            if row_id is None:
                continue
            items.extend(self._by_row.get(str(row_id), []))
        return _dedupe(items)

    def hits_for_term(self, term: str, *, include_natural: bool = True) -> List[Dict[str, Any]]:
        """同词命中：关键词实体行命中 + 观察信息；``include_natural=False`` 时不合并自然位观察（仅自然位页展示）。"""
        if not self.enabled:
            return []
        items: List[Dict[str, Any]] = []
        items.extend(self._by_term_keyword.get(term, []))
        if include_natural:
            items.extend(self._natural_by_term.get(term, []))
        return _dedupe(items)


def _load_rank_rows(conn: sqlite3.Connection, snapshot: Optional[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    if not snapshot:
        return []
    return common.to_dict_rows(
        conn.execute("SELECT * FROM rank_day WHERE snap = ? ORDER BY term, variant", (snapshot["id"],)).fetchall()
    )


def build_context(
    conn: sqlite3.Connection,
    scope: Mapping[str, Any],
    ads_snapshot: Optional[Mapping[str, Any]],
    *,
    sif_snapshot: Optional[Mapping[str, Any]] = None,
    rank_rows: Optional[Sequence[Mapping[str, Any]]] = None,
) -> RuleHitContext:
    """读取启用规则集并在指定广告快照行上评估；无启用规则集时返回空上下文。"""
    ruleset, enabled, source = load_active_ruleset(conn, scope)
    if not enabled or ruleset is None:
        return RuleHitContext(enabled=False)
    from ..rules import engine

    ad_rows: List[Dict[str, Any]] = []
    if ads_snapshot is not None:
        ad_rows = common.to_dict_rows(
            conn.execute("SELECT * FROM ad_row WHERE snap = ? ORDER BY src_row ASC, id ASC", (ads_snapshot["id"],)).fetchall()
        )
    if rank_rows is None:
        rank_rows = _load_rank_rows(conn, sif_snapshot)
    rank_list = [dict(r) for r in (rank_rows or [])]
    result = engine.evaluate_rules(ruleset.get("rules") or [], ad_rows, rank_rows=rank_list)

    ctx = RuleHitContext(enabled=True, ruleset=ruleset, source=source)
    for hit in result.get("all_rule_hits") or []:
        item = _action_hit_item(hit)
        row_id = hit.get("row_id")
        if row_id is not None:
            ctx._by_row.setdefault(str(row_id), []).append(item)
        if hit.get("entity") == "关键词" and hit.get("term"):
            ctx._by_term_keyword.setdefault(str(hit.get("term")), []).append(item)
    for obs in result.get("observations") or []:
        item = _observation_item(obs)
        if obs.get("kind") == "natural_observe":
            if obs.get("term"):
                ctx._natural_by_term.setdefault(str(obs.get("term")), []).append(item)
            continue
        row_id = obs.get("row_id")
        if row_id is not None:
            ctx._by_row.setdefault(str(row_id), []).append(item)
        if obs.get("entity") == "关键词" and obs.get("term"):
            ctx._by_term_keyword.setdefault(str(obs.get("term")), []).append(item)
    return ctx


__all__ = ["load_active_ruleset", "build_context", "RuleHitContext", "ACTION_LABELS", "OBSERVE_ACTION"]
