# -*- coding: utf-8 -*-
"""人工复核草稿服务：创建（绑定生效快照与规则版本）、按 revision 更新选择/最终动作/备注、
分页筛选、找回草稿、导出前预览清单与摘要（digest）。

数据存储沿用 ``review`` / ``candidate`` 表（不新增迁移）：
- ``review.status``：``open``（草稿可继续编辑/导出）；``revision`` 乐观并发版本；
- ``candidate.selected`` 默认 0（全部不选）；``final_json`` 存人工最终动作/竞价；``note`` 存备注；
- ``proposed_json`` 保存规则建议动作、实测条件与命中原因；
- 复核创建时冻结所绑定的规则集 ID 与快照 ID；后续规则发布不影响旧草稿（需新建复核）。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..api.errors import ApiError
from ..db.connection import transaction
from ..db.settings import get_setting
from ..imports import common as import_common
from ..queries import common as query_common
from ..rules import constants as RC
from ..rules import engine as rule_engine
from ..rules import service as rules_service

CANDIDATE_ACTIONS = (RC.ACTION_PAUSE, RC.ACTION_LOWER, RC.ACTION_RAISE)
MANUAL_ACTION_ALIASES = {
    RC.ACTION_PAUSE: RC.ACTION_PAUSE,
    "暂停": RC.ACTION_PAUSE,
    "pause": RC.ACTION_PAUSE,
    RC.ACTION_LOWER: RC.ACTION_LOWER,
    "降低竞价": RC.ACTION_LOWER,
    "lower_bid": RC.ACTION_LOWER,
    "降低": RC.ACTION_LOWER,
    RC.ACTION_RAISE: RC.ACTION_RAISE,
    "提高竞价": RC.ACTION_RAISE,
    "raise_bid": RC.ACTION_RAISE,
    "提高": RC.ACTION_RAISE,
}
EXCLUDE_REASONS = {
    "unselected": "未勾选",
    "observe_only": "仅观察（自然位/观察规则不进入上传表）",
    "no_change": "原值已等于目标值",
    "protected_paused": "已暂停保护",
}
BLOCK_REASONS = {
    "ACTION_ENTITY_NOT_ALLOWED": "动作与实体层级不匹配",
    "MISSING_TARGET_ID": "缺少必要的实体 ID",
    "MISSING_BEFORE_BID": "原竞价缺失",
    "MISSING_AFTER_BID": "缺少最终竞价",
    "INVALID_BID": "最终竞价不合法",
    "INVALID_DIRECTION": "调价方向与原值不一致",
    "DUPLICATE_ENTITY_CONFLICT": "同实体重复或动作冲突",
    "MISSING_KEYWORD_TEXT": "缺少关键词文本",
}
UUID_PREFIX_REVIEW = "RV"
UUID_PREFIX_CAND = "CA"


# ---------------------------------------------------------------------------
# 读取辅助
# ---------------------------------------------------------------------------
def _load_json(text: Any, default: Any = None) -> Any:
    if text is None or str(text).strip() == "":
        return default
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return default


def _review_row(conn: sqlite3.Connection, review_id: Any) -> sqlite3.Row:
    rid = str(review_id or "").strip()
    if not rid:
        raise ApiError(400, "REVIEW_ID_REQUIRED", "缺少复核编号。", "请选择复核草稿。", field="id")
    row = conn.execute("SELECT * FROM review WHERE id = ?", (rid,)).fetchone()
    if row is None:
        raise ApiError(404, "REVIEW_NOT_FOUND", "复核草稿不存在。", "请重新选择或创建复核。", field="id", value=rid)
    return row


def _snapshot_row(conn: sqlite3.Connection, snap_id: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM snapshot WHERE id = ?", (snap_id,)).fetchone()


def _scope_row(conn: sqlite3.Connection, scope_id: Optional[str]) -> Dict[str, Any]:
    if not scope_id:
        return {}
    row = conn.execute("SELECT * FROM scope WHERE id = ?", (scope_id,)).fetchone()
    return dict(row) if row is not None else {"id": scope_id}


def _batch_row(conn: sqlite3.Connection, batch_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if not batch_id:
        return None
    row = conn.execute("SELECT * FROM batch WHERE id = ?", (batch_id,)).fetchone()
    return dict(row) if row is not None else None


def _ruleset_row(conn: sqlite3.Connection, ruleset_id: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM rule_set WHERE id = ?", (ruleset_id,)).fetchone()


def _candidate_rows(conn: sqlite3.Connection, review_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT c.*, r.snap AS ad_snap, r.src_row AS ad_src_row, r.entity AS ad_entity, "
        "r.campaign_id AS ad_campaign_id, r.campaign_name AS ad_campaign_name, "
        "r.group_id AS ad_group_id, r.group_name AS ad_group_name, r.target_id AS ad_target_id, "
        "r.target_name AS ad_target_name, r.sku AS ad_sku, r.asin AS ad_asin, r.raw_term AS ad_raw_term, "
        "r.term AS ad_term, r.match_type AS ad_match_type, r.target_kind AS ad_target_kind, "
        "r.state AS ad_state, r.bid_u AS ad_bid_u, r.impressions AS ad_impressions, "
        "r.clicks AS ad_clicks, r.spend_u AS ad_spend_u, r.sales_u AS ad_sales_u, r.orders AS ad_orders, "
        "r.raw_json AS ad_raw_json "
        "FROM candidate c JOIN ad_row r ON r.id = c.row_id WHERE c.review_id = ?",
        (review_id,),
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        proposed = _load_json(item.get("proposed_json"), {}) or {}
        final = _load_json(item.get("final_json"), None) or {}
        item["proposed"] = proposed
        item["final"] = final
        result.append(item)
    return result


def _normalize_manual_action(value: Any) -> Optional[str]:
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    if text in MANUAL_ACTION_ALIASES:
        return MANUAL_ACTION_ALIASES[text]
    lower = text.lower()
    if lower in MANUAL_ACTION_ALIASES:
        return MANUAL_ACTION_ALIASES[lower]
    if text in (RC.ACTION_OBSERVE, "观察", "observe"):
        raise ApiError(
            422,
            "ACTION_NOT_ALLOWED",
            "人工最终动作只支持暂停、降低竞价、提高竞价；观察不进入上传表。",
            "请选择暂停、降低竞价或提高竞价。",
            field="action",
            value=text,
        )
    raise ApiError(
        422,
        "ACTION_NOT_ALLOWED",
        f"不支持的动作：{text}（首期只支持暂停、降低竞价、提高竞价）。",
        "请选择暂停、降低竞价或提高竞价。",
        field="action",
        value=text,
    )


def _check_action_entity(action: str, entity: str) -> Optional[str]:
    if action == RC.ACTION_PAUSE:
        return None if entity in RC.PAUSE_ENTITIES else "ACTION_ENTITY_NOT_ALLOWED"
    if action in RC.BID_ACTIONS:
        return None if entity in RC.BID_ENTITIES else "ACTION_ENTITY_NOT_ALLOWED"
    return "ACTION_ENTITY_NOT_ALLOWED"


# ---------------------------------------------------------------------------
# 有效值/字段计算（复核预览与导出共用）
# ---------------------------------------------------------------------------
def effective_row(cand: Dict[str, Any]) -> Dict[str, Any]:
    """计算单条候选的最终动作/竞价/字段变化（不含跨行重复检测）。"""
    row_id = cand.get("row_id")
    entity = (cand.get("ad_entity") or "").strip()
    proposed = cand.get("proposed") or {}
    final = cand.get("final") or {}
    selected = bool(cand.get("selected"))
    note = cand.get("note") or ""

    proposed_action = proposed.get("action") or ""
    final_action_raw = final.get("action") if isinstance(final, dict) else None
    action = final_action_raw or proposed_action
    action_label = RC.ACTION_LABELS.get(action, action)

    bid_before_u = cand.get("ad_bid_u")
    state_before = cand.get("ad_state")

    out: Dict[str, Any] = {
        "row_id": row_id,
        "src_row": cand.get("ad_src_row"),
        "entity": entity,
        "campaign_id": cand.get("ad_campaign_id"),
        "campaign_name": cand.get("ad_campaign_name"),
        "group_id": cand.get("ad_group_id"),
        "group_name": cand.get("ad_group_name"),
        "target_id": cand.get("ad_target_id"),
        "target_name": cand.get("ad_target_name"),
        "sku": cand.get("ad_sku"),
        "asin": cand.get("ad_asin"),
        "raw_term": cand.get("ad_raw_term"),
        "term": cand.get("ad_term"),
        "match_type": cand.get("ad_match_type"),
        "target_kind": cand.get("ad_target_kind"),
        "state_before": state_before,
        "bid_before_u": bid_before_u,
        "rule_id": proposed.get("rule_id") or cand.get("rule_key"),
        "rule_key": cand.get("rule_key"),
        "rule_name": proposed.get("rule_name"),
        "why": cand.get("why") or proposed.get("why") or "",
        "conditions": proposed.get("conditions") or [],
        "other_hits": proposed.get("other_hits") or [],
        "selected": selected,
        "note": note,
        "proposed_action": proposed_action,
        "proposed_action_label": RC.ACTION_LABELS.get(proposed_action, proposed_action),
        "proposed_bid_u": proposed.get("value") if proposed.get("field") == "bid_u" else None,
        "final_override": {
            "action": final_action_raw if isinstance(final, dict) else None,
            "bid_u": final.get("bid_u") if isinstance(final, dict) else None,
        },
        "action": action,
        "action_label": action_label,
        "effective_action": action,
        "effective_bid_u": None,
        "field": None,
        "before": None,
        "after": None,
        "before_u": None,
        "after_u": None,
        "status": "pending",
        "excluded_reason": None,
        "blocked_code": None,
        "blocked_message": None,
        "change": None,
    }

    if not selected:
        out["status"] = "excluded"
        out["excluded_reason"] = "unselected"
        return out
    if action == RC.ACTION_OBSERVE or not action:
        out["status"] = "excluded"
        out["excluded_reason"] = "observe_only" if action == RC.ACTION_OBSERVE else "unselected"
        return out
    if _check_action_entity(action, entity) is not None:
        out["status"] = "blocked"
        out["blocked_code"] = "ACTION_ENTITY_NOT_ALLOWED"
        out["blocked_message"] = f"{action_label}不适用于实体层级「{entity}」（暂停适用关键词/商品定向/广告活动/广告组；调价仅适用关键词/商品定向）"
        return out

    if action == RC.ACTION_PAUSE:
        out["field"] = "state"
        out["before"] = state_before
        out["after"] = RC.PAUSED_UPLOAD_VALUE
        if rule_engine.is_paused_state(state_before):
            out["status"] = "excluded"
            out["excluded_reason"] = "no_change"
            return out
        # 必要 ID
        if entity == RC.ENTITY_CAMPAIGN and not _has_text(out.get("campaign_id")):
            out["status"] = "blocked"
            out["blocked_code"] = "MISSING_TARGET_ID"
            out["blocked_message"] = "广告活动暂停缺少广告活动编号。"
            return out
        if entity == RC.ENTITY_GROUP and (not _has_text(out.get("campaign_id")) or not _has_text(out.get("group_id"))):
            out["status"] = "blocked"
            out["blocked_code"] = "MISSING_TARGET_ID"
            out["blocked_message"] = "广告组暂停缺少广告活动编号或广告组编号。"
            return out
        if entity in (RC.ENTITY_KEYWORD, RC.ENTITY_TARGETING) and not _has_text(out.get("target_id")):
            out["status"] = "blocked"
            out["blocked_code"] = "MISSING_TARGET_ID"
            out["blocked_message"] = f"{entity}暂停缺少{'关键词编号' if entity == RC.ENTITY_KEYWORD else '商品投放 ID'}。"
            return out
        out["status"] = "change"
        out["change"] = {
            "field": "state",
            "action": RC.ACTION_PAUSE,
            "action_label": RC.ACTION_LABELS[RC.ACTION_PAUSE],
            "before": state_before,
            "after": RC.PAUSED_UPLOAD_VALUE,
        }
        return out

    # 调价
    after_u = None
    if isinstance(final, dict) and final.get("bid_u") is not None:
        try:
            after_u = int(final["bid_u"])
        except (TypeError, ValueError):
            out["status"] = "blocked"
            out["blocked_code"] = "INVALID_BID"
            out["blocked_message"] = "最终竞价格式不正确（应为微单位整数）。"
            return out
    else:
        proposed_value = proposed.get("value")
        if proposed.get("field") == "bid_u" and proposed_value is not None:
            try:
                after_u = int(proposed_value)
            except (TypeError, ValueError):
                after_u = None
    out["effective_bid_u"] = after_u
    out["field"] = "bid_u"
    out["after_u"] = after_u
    out["before_u"] = bid_before_u
    out["before"] = (int(bid_before_u) / 1_000_000) if bid_before_u is not None else None
    out["after"] = (int(after_u) / 1_000_000) if after_u is not None else None
    if bid_before_u is None:
        out["status"] = "blocked"
        out["blocked_code"] = "MISSING_BEFORE_BID"
        out["blocked_message"] = "原竞价缺失，不能生成调价动作。"
        return out
    if after_u is None:
        out["status"] = "blocked"
        out["blocked_code"] = "MISSING_AFTER_BID"
        out["blocked_message"] = "缺少最终竞价。"
        return out
    if after_u <= 0:
        out["status"] = "blocked"
        out["blocked_code"] = "INVALID_BID"
        out["blocked_message"] = "最终竞价必须大于 0。"
        return out
    if action == RC.ACTION_LOWER and after_u >= int(bid_before_u):
        out["status"] = "blocked"
        out["blocked_code"] = "INVALID_DIRECTION"
        out["blocked_message"] = "降低竞价的新值必须低于原竞价。"
        return out
    if action == RC.ACTION_RAISE and after_u <= int(bid_before_u):
        out["status"] = "blocked"
        out["blocked_code"] = "INVALID_DIRECTION"
        out["blocked_message"] = "提高竞价的新值必须高于原竞价。"
        return out
    if after_u == int(bid_before_u):
        out["status"] = "excluded"
        out["excluded_reason"] = "no_change"
        return out
    if entity == RC.ENTITY_KEYWORD and not (_has_text(out.get("raw_term")) or _has_text(out.get("term"))):
        out["status"] = "blocked"
        out["blocked_code"] = "MISSING_KEYWORD_TEXT"
        out["blocked_message"] = "关键词调价缺少关键词文本。"
        return out
    if not _has_text(out.get("target_id")):
        out["status"] = "blocked"
        out["blocked_code"] = "MISSING_TARGET_ID"
        out["blocked_message"] = f"{entity}{'调价' if action in RC.BID_ACTIONS else '暂停'}缺少实体编号。"
        return out
    out["status"] = "change"
    out["change"] = {
        "field": "bid_u",
        "action": action,
        "action_label": RC.ACTION_LABELS.get(action, action),
        "before": int(bid_before_u),
        "after": int(after_u),
    }
    return out


def _has_text(value: Any) -> bool:
    return value is not None and str(value).strip() != ""


def _entity_key(row: Dict[str, Any]) -> Tuple[Any, ...]:
    return (
        str(row.get("campaign_id") or ""),
        str(row.get("group_id") or ""),
        str(row.get("entity") or ""),
        str(row.get("target_id") or ""),
    )


def compute_effective_rows(conn: sqlite3.Connection, review_id: str) -> List[Dict[str, Any]]:
    candidates = _candidate_rows(conn, review_id)
    rows = [effective_row(c) for c in candidates]
    # 跨行重复实体冲突检测：已选且能产生变化的行按实体键去重
    seen: Dict[Tuple[Any, ...], List[Dict[str, Any]]] = {}
    for row in rows:
        if row["status"] != "change":
            continue
        seen.setdefault(_entity_key(row), []).append(row)
    for key, group in seen.items():
        if len(group) > 1:
            for row in group:
                row["status"] = "blocked"
                row["blocked_code"] = "DUPLICATE_ENTITY_CONFLICT"
                row["blocked_message"] = "同一实体存在多条选中修改行（重复实体或动作冲突），已阻止整次导出。"
                row["change"] = None
    rows.sort(key=lambda r: (int(r.get("src_row") or 0), str(r.get("row_id"))))
    return rows


# ---------------------------------------------------------------------------
# 复核冲突与元信息
# ---------------------------------------------------------------------------
def review_conflicts(conn: sqlite3.Connection, review_row: sqlite3.Row) -> List[Dict[str, Any]]:
    conflicts: List[Dict[str, Any]] = []
    snapshot = _snapshot_row(conn, review_row["snap"])
    if snapshot is None:
        conflicts.append({"code": "SNAPSHOT_MISSING", "message": "复核绑定的广告快照已不存在。", "hint": "请重新创建复核。"})
        return conflicts
    batch = _batch_row(conn, snapshot["batch_id"])
    if batch is not None and batch.get("state") == "revoked":
        conflicts.append(
            {
                "code": "SOURCE_BATCH_REVOKED",
                "severity": "blocking",
                "message": "复核绑定快照的导入批次已被撤销。",
                "hint": "请基于当前生效快照重新创建复核。",
                "batch_id": batch.get("id"),
                "snapshot_id": snapshot["id"],
            }
        )
    if not bool(snapshot["active"]):
        newer = conn.execute(
            "SELECT * FROM snapshot WHERE scope_id = ? AND series = ? AND start_day = ? AND end_day = ? AND attribution = ? AND coverage = ? "
            "ORDER BY revision DESC LIMIT 1",
            (
                snapshot["scope_id"],
                snapshot["series"],
                snapshot["start_day"],
                snapshot["end_day"],
                snapshot["attribution"],
                snapshot["coverage"],
            ),
        ).fetchone()
        conflicts.append(
            {
                "code": "SNAPSHOT_SUPERSEDED",
                "severity": "blocking",
                "message": "已有更新的广告快照版本，旧草稿不能静默沿用旧价格。",
                "hint": "请在新基准快照上重新创建复核并确认最终动作/竞价。",
                "snapshot_id": snapshot["id"],
                "newer_snapshot_id": newer["id"] if newer is not None else None,
                "newer_revision": int(newer["revision"]) if newer is not None else None,
                "scope_id": snapshot["scope_id"],
                "start_day": snapshot["start_day"],
                "end_day": snapshot["end_day"],
            }
        )
    # 规则版本：草稿冻结原版本；若 owner 下已有更新发布版本，仅提示不自动切换
    ruleset = _ruleset_row(conn, review_row["rules"])
    if ruleset is not None:
        latest = rules_service.latest_published(conn, ruleset["owner"])
        if latest is not None and latest.get("id") != ruleset["id"]:
            conflicts.append(
                {
                    "code": "RULESET_OUTDATED",
                    "severity": "info",
                    "message": "规则集已有更新发布版本；本复核仍冻结创建时的规则版本。",
                    "hint": "如需使用新规则，请新建复核并重新确认。",
                    "bound_ruleset_id": ruleset["id"],
                    "bound_ver": int(ruleset["ver"]),
                    "latest_ruleset_id": latest.get("id"),
                    "latest_ver": latest.get("ver"),
                    "frozen": True,
                }
            )
    return conflicts


def _blocking_conflicts(conn: sqlite3.Connection, review_row: sqlite3.Row) -> List[Dict[str, Any]]:
    return [c for c in review_conflicts(conn, review_row) if c.get("severity") == "blocking"]


def _review_meta(conn: sqlite3.Connection, review_row: sqlite3.Row, *, include_rows: bool = True, filters: Optional[Dict[str, Any]] = None, paginate: bool = True) -> Dict[str, Any]:
    snapshot = _snapshot_row(conn, review_row["snap"])
    scope = _scope_row(conn, snapshot["scope_id"] if snapshot is not None else None)
    batch = _batch_row(conn, snapshot["batch_id"] if snapshot is not None else None)
    ruleset_row = _ruleset_row(conn, review_row["rules"])
    ruleset = rules_service.serialize_ruleset(ruleset_row) if ruleset_row is not None else None
    ruleset_gate, gate_reason = rules_service.is_ruleset_active_for_export(conn, ruleset) if ruleset is not None else (False, {"code": "RULESET_MISSING", "message": "复核绑定的规则集已不存在。", "hint": "请重新创建复核。"})
    rows = compute_effective_rows(conn, review_row["id"]) if include_rows else []
    all_count = len(rows)
    selected_all = sum(1 for r in rows if r["selected"])
    changes_count = sum(1 for r in rows if r["status"] == "change")
    filtered = _apply_filters(rows, filters or {}) if include_rows else []
    filtered_selected = sum(1 for r in filtered if r["selected"])
    selected_hidden = max(0, selected_all - filtered_selected)
    result: Dict[str, Any] = {
        "review_id": review_row["id"],
        "status": review_row["status"],
        "revision": int(review_row["revision"]),
        "created_at": review_row["created_at"],
        "snapshot": (
            {
                "snapshot_id": snapshot["id"],
                "scope_id": snapshot["scope_id"],
                "product": scope.get("product"),
                "store": scope.get("store"),
                "market": scope.get("market"),
                "currency": scope.get("currency"),
                "series": snapshot["series"],
                "start_day": snapshot["start_day"],
                "end_day": snapshot["end_day"],
                "days": int(snapshot["days"]),
                "attribution": snapshot["attribution"],
                "coverage": snapshot["coverage"],
                "revision": int(snapshot["revision"]),
                "active": bool(snapshot["active"]),
                "batch_id": snapshot["batch_id"],
                "source_file": (
                    {"file_name": batch.get("logical_name"), "file_hash": batch.get("file_hash"), "blob_key": batch.get("blob_key"), "state": batch.get("state")}
                    if batch
                    else None
                ),
            }
            if snapshot is not None
            else None
        ),
        "ruleset": (
            {
                "id": ruleset.get("id"),
                "owner": ruleset.get("owner"),
                "ver": ruleset.get("ver"),
                "state": ruleset.get("state"),
                "name": ruleset.get("name"),
                "enabled": ruleset.get("enabled"),
            }
            if ruleset is not None
            else None
        ),
        "rules_enabled": bool(ruleset_gate),
        "rules_gate_reason": gate_reason,
        "conflicts": review_conflicts(conn, review_row),
        "summary": {
            "total_candidates": all_count,
            "selected": selected_all,
            "changes": changes_count,
            "filtered_total": len(filtered),
            "filtered_selected": filtered_selected,
            "selected_hidden_by_filter": selected_hidden,
            "excluded": sum(1 for r in rows if r["status"] == "excluded"),
            "blocked": sum(1 for r in rows if r["status"] == "blocked"),
        },
        "counts": _counts(rows),
    }
    if include_rows:
        if paginate:
            page, page_size = query_common.parse_pagination((filters or {}).get("page"), (filters or {}).get("page_size"))
            filtered = _sort_rows(filtered, (filters or {}).get("sort"), (filters or {}).get("order"))
            paged = query_common.paginate(filtered, page, page_size)
            result["rows"] = [_public_row(r) for r in paged]
            result["page"] = page
            result["page_size"] = page_size
            result["total"] = len(filtered)
            result["sort"] = (filters or {}).get("sort") or "src_row"
            result["order"] = ((filters or {}).get("order") or "asc").lower()
        else:
            result["rows"] = [_public_row(r) for r in filtered]
            result["total"] = len(filtered)
    return result


def _counts(rows: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    by_action: Dict[str, int] = {}
    by_entity: Dict[str, int] = {}
    by_rule: Dict[str, int] = {}
    by_status: Dict[str, int] = {}
    reason_counts: Dict[str, int] = {}
    for row in rows:
        by_action[row["action"] or ""] = by_action.get(row["action"] or "", 0) + 1
        by_entity[row["entity"] or ""] = by_entity.get(row["entity"] or "", 0) + 1
        rid = row.get("rule_id") or ""
        by_rule[rid] = by_rule.get(rid, 0) + 1
        by_status[row["status"]] = by_status.get(row["status"], 0) + 1
        reason = row.get("excluded_reason") or row.get("blocked_code")
        if reason:
            reason_counts[reason] = reason_counts.get(reason, 0) + 1
    return {"by_action": by_action, "by_entity": by_entity, "by_rule": by_rule, "by_status": by_status, "reasons": reason_counts}


def _public_row(row: Dict[str, Any]) -> Dict[str, Any]:
    keys = (
        "row_id", "src_row", "entity", "campaign_id", "campaign_name", "group_id", "group_name",
        "target_id", "target_name", "sku", "asin", "raw_term", "term", "match_type", "target_kind",
        "state_before", "bid_before_u", "rule_id", "rule_key", "rule_name", "why", "conditions",
        "other_hits", "selected", "note", "proposed_action", "proposed_action_label", "proposed_bid_u",
        "action", "action_label", "effective_action", "effective_bid_u", "final_override",
        "field", "before", "after", "before_u", "after_u", "status", "excluded_reason",
        "blocked_code", "blocked_message", "change",
    )
    public = {k: row.get(k) for k in keys}
    public["metrics"] = _row_metrics(row)
    return public


def _row_metrics(row: Dict[str, Any]) -> Dict[str, Any]:
    # 从候选原始 ad_row 字段计算（在 _candidate_rows 中已保存）
    return {
        "spend_u": row.get("_spend_u"),
        "sales_u": row.get("_sales_u"),
        "clicks": row.get("_clicks"),
        "orders": row.get("_orders"),
        "impressions": row.get("_impressions"),
    }


# 把 ad_row 指标挂到 effective row 上（供列表显示）；在 compute_effective_rows 中填充
# 为避免到处传递原始候选，这里在 effective_row 输出中补充原始指标字段：
_ORIG_EFFECTIVE_ROW = effective_row


def effective_row_with_metrics(cand: Dict[str, Any]) -> Dict[str, Any]:
    row = _ORIG_EFFECTIVE_ROW(cand)
    row["_spend_u"] = cand.get("ad_spend_u")
    row["_sales_u"] = cand.get("ad_sales_u")
    row["_clicks"] = cand.get("ad_clicks")
    row["_orders"] = cand.get("ad_orders")
    row["_impressions"] = cand.get("ad_impressions")
    return row


# 用带指标的版本替换
effective_row = effective_row_with_metrics  # type: ignore[assignment]
# compute_effective_rows 内已引用 effective_row 变量（运行时解析），无需重写


def _apply_filters(rows: List[Dict[str, Any]], filters: Dict[str, Any]) -> List[Dict[str, Any]]:
    def _text(value: Any) -> str:
        return "" if value is None else str(value).strip()

    rule_id = _text(filters.get("rule") or filters.get("rule_id"))
    action = _text(filters.get("action"))
    entity = _text(filters.get("entity"))
    campaign_id = _text(filters.get("campaign_id") or filters.get("campaign"))
    match_type = _text(filters.get("match_type"))
    selected_raw = filters.get("selected")
    q = _text(filters.get("q") or filters.get("term")).lower()
    status = _text(filters.get("status"))

    action_codes = set()
    if action:
        action_codes.add(action)
        if action in MANUAL_ACTION_ALIASES:
            action_codes.add(MANUAL_ACTION_ALIASES[action])
        for code, label in RC.ACTION_LABELS.items():
            if action == label:
                action_codes.add(code)

    selected_filter: Optional[bool] = None
    if selected_raw is not None and str(selected_raw).strip() != "":
        selected_filter = str(selected_raw).strip().lower() in ("true", "1", "yes", "是")

    result = []
    for row in rows:
        if rule_id and str(row.get("rule_id") or "") != rule_id:
            continue
        if action_codes and (row.get("effective_action") not in action_codes and row.get("proposed_action") not in action_codes):
            continue
        if entity and str(row.get("entity") or "") != entity:
            continue
        if campaign_id and str(row.get("campaign_id") or "") != campaign_id:
            continue
        if match_type and str(row.get("match_type") or "") != match_type:
            continue
        if selected_filter is not None and bool(row.get("selected")) != selected_filter:
            continue
        if status and str(row.get("status") or "") != status:
            continue
        if q:
            hay = " ".join(
                str(row.get(k) or "")
                for k in ("term", "raw_term", "target_id", "target_name", "campaign_name", "group_name", "campaign_id", "group_id")
            ).lower()
            if q not in hay:
                continue
        result.append(row)
    return result


def _sort_rows(rows: List[Dict[str, Any]], sort: Optional[str], order: Optional[str]) -> List[Dict[str, Any]]:
    sorters = {
        "src_row": lambda r: int(r.get("src_row") or 0),
        "term": lambda r: str(r.get("term") or r.get("raw_term") or ""),
        "entity": lambda r: str(r.get("entity") or ""),
        "campaign_id": lambda r: str(r.get("campaign_id") or ""),
        "action": lambda r: str(r.get("effective_action") or ""),
        "selected": lambda r: 1 if r.get("selected") else 0,
        "bid_u": lambda r: r.get("bid_before_u"),
        "status": lambda r: str(r.get("status") or ""),
    }
    key = (sort or "").strip() or "src_row"
    if key not in sorters:
        raise ApiError(400, "INVALID_SORT", "不支持的排序字段。", f"允许值：{'、'.join(sorted(sorters))}。", field="sort", value=key)
    direction = (order or "").strip().lower() or "asc"
    if direction not in ("asc", "desc"):
        raise ApiError(400, "INVALID_ORDER", "order 只能是 asc 或 desc。", "请检查 order 参数。", field="order", value=direction)
    value_of = sorters[key]
    ordered = sorted(rows, key=lambda r: str(r.get("row_id") or ""))
    non_null = [r for r in ordered if value_of(r) is not None]
    nulls = [r for r in ordered if value_of(r) is None]
    non_null.sort(key=value_of, reverse=(direction == "desc"))
    return non_null + nulls


# ---------------------------------------------------------------------------
# 创建复核
# ---------------------------------------------------------------------------
def _resolve_snapshot_for_review(conn: sqlite3.Connection, body: Dict[str, Any]) -> Dict[str, Any]:
    snapshot_id = str(body.get("snapshot_id") or "").strip()
    if snapshot_id:
        row = conn.execute("SELECT * FROM snapshot WHERE id = ?", (snapshot_id,)).fetchone()
        if row is None:
            raise ApiError(404, "SNAPSHOT_NOT_FOUND", "指定的快照不存在。", "请刷新数据后重新选择。", field="snapshot_id")
        snapshot = dict(row)
        if snapshot["series"] != "ads":
            raise ApiError(422, "SNAPSHOT_NOT_ADS", "复核只能绑定广告报表快照。", "请选择广告快照。", field="snapshot_id")
        if not bool(snapshot["active"]):
            raise ApiError(409, "SNAPSHOT_NOT_ACTIVE", "只能绑定当前生效的广告快照。", "请选择当前生效版本。", field="snapshot_id")
        return snapshot
    scope_id = str(body.get("scope_id") or "").strip()
    if not scope_id:
        raise ApiError(400, "SCOPE_REQUIRED", "缺少 scope_id 或 snapshot_id。", "请选择产品范围或广告快照。", field="scope_id")
    query_common.require_scope(conn, scope_id)
    window_days = query_common.parse_int(body.get("window_days"), name="window_days", default=1, min_value=1, max_value=365) or 1
    day = query_common.validate_day(body.get("day")) or query_common.latest_ads_day(conn, scope_id)
    if not day:
        raise ApiError(404, "SNAPSHOT_NOT_FOUND", "该范围没有可用的广告快照。", "请先导入广告报表。", field="scope_id")
    snapshot = query_common.pick_ads_window_snapshot(conn, scope_id, day, window_days)
    if snapshot is None:
        raise ApiError(
            404,
            "SNAPSHOT_NOT_FOUND",
            f"未找到 {day} 起 {window_days} 天的生效广告快照。",
            "请先导入对应日期的广告报表，或选择其他日期/窗口。",
            field="day",
        )
    return snapshot


def _resolve_ruleset_for_review(conn: sqlite3.Connection, snapshot: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    ruleset_id = str(body.get("ruleset_id") or "").strip()
    if ruleset_id:
        ruleset = rules_service.get_ruleset(conn, ruleset_id)
        if ruleset.get("state") == "draft":
            raise ApiError(
                422,
                "RULESET_NOT_PUBLISHED",
                "草稿规则集不能用于复核；请先发布（publish）。",
                "请使用已发布版本，或先发布该草稿。",
                field="ruleset_id",
            )
        if not ruleset.get("enabled"):
            raise ApiError(
                422,
                "RULESET_DISABLED",
                f"规则集（owner={ruleset.get('owner')}）已禁用，不参与命中/导出。",
                "请启用并重新发布该规则版本，或选择其他已启用版本。",
                field="ruleset_id",
            )
        return ruleset
    scope = _scope_row(conn, snapshot.get("scope_id"))
    owner = str(body.get("owner") or "").strip()
    if owner:
        found = rules_service.latest_published(conn, owner)
        if found is None:
            raise ApiError(422, "RULESET_NOT_FOUND", f"owner={owner} 没有已发布的规则版本。", "请先创建并发布规则集。", field="owner")
        if not found.get("enabled"):
            raise ApiError(
                422,
                "RULESET_DISABLED",
                f"owner={owner} 的已发布规则版本处于禁用状态。",
                "请启用并重新发布该规则版本，或使用其他 owner。",
                field="owner",
            )
        return found
    found, source = rules_service.effective_ruleset(conn, scope.get("product"))
    if found is None:
        if source == "master_disabled":
            raise ApiError(
                422,
                "RULES_GLOBALLY_DISABLED",
                "全局规则主开关 rules.enabled 已关闭，所有规则不启用。",
                "请启用全局规则开关（POST /api/v1/rulesets/global-switch {\"enabled\":true}）后再复核。",
            )
        if source == "product_disabled":
            raise ApiError(
                422,
                "RULESET_DISABLED",
                "该产品专属已发布规则集处于禁用状态，不回退通用规则、不产生命中。",
                "请启用该产品专属规则版本并重新发布，或删除/停用专属版本后回退通用规则（当前不回退）。",
            )
        if source == "common_disabled":
            raise ApiError(
                422,
                "RULESET_DISABLED",
                "通用规则（common）已发布版本处于禁用状态，当前无可用命中规则。",
                "请启用 common 规则版本并重新发布后再复核。",
            )
        raise ApiError(
            422,
            "RULESET_REQUIRED",
            "尚未发布任何可用规则集（产品专属与通用规则均缺失）。",
            "请导入/创建规则并发布，或启用默认规则模板后再创建复核。",
        )
    return found


def create_review(ctx, conn: sqlite3.Connection, body: Dict[str, Any]) -> Dict[str, Any]:
    snapshot = _resolve_snapshot_for_review(conn, body)
    ruleset = _resolve_ruleset_for_review(conn, snapshot, body)
    ad_rows = [dict(r) for r in conn.execute("SELECT * FROM ad_row WHERE snap = ? ORDER BY src_row ASC, id ASC", (snapshot["id"],)).fetchall()]
    evaluation = rule_engine.evaluate_rules(ruleset.get("rules") or [], ad_rows)
    hits = evaluation.get("hits") or []
    now = ctx.clock()
    review_id = import_common.new_id(UUID_PREFIX_REVIEW)
    with transaction(conn):
        conn.execute(
            "INSERT INTO review (id, snap, rules, created_at, status, revision) VALUES (?, ?, ?, ?, 'open', 1)",
            (review_id, snapshot["id"], ruleset["id"], now),
        )
        for hit in hits:
            proposal = hit.get("proposed") or {}
            proposed_json = {
                "action": hit.get("action"),
                "action_label": hit.get("action_label"),
                "field": proposal.get("field"),
                "value": proposal.get("value"),
                "display": proposal.get("display"),
                "rule_id": hit.get("rule_id"),
                "rule_name": hit.get("rule_name"),
                "why": hit.get("why"),
                "conditions": hit.get("conditions") or [],
                "bid_delta": hit.get("bid_delta"),
                "other_hits": hit.get("other_hits") or [],
                "state_before": hit.get("state"),
                "bid_before_u": hit.get("bid_u"),
            }
            conn.execute(
                "INSERT INTO candidate (review_id, row_id, rule_key, why, proposed_json, selected, final_json, note) "
                "VALUES (?, ?, ?, ?, ?, 0, NULL, NULL)",
                (
                    review_id,
                    hit.get("row_id"),
                    str(hit.get("rule_key") or hit.get("rule_id") or ""),
                    str(hit.get("why") or ""),
                    json.dumps(proposed_json, ensure_ascii=False),
                ),
            )
        event_id = import_common.new_id("E")
        conn.execute(
            "INSERT INTO event (id, scope_id, at, kind, action_id, term, evidence_snap, detail_json) VALUES (?, ?, ?, ?, NULL, NULL, ?, ?)",
            (
                event_id,
                snapshot["scope_id"],
                now,
                "review_create",
                snapshot["id"],
                json.dumps(
                    {
                        "review_id": review_id,
                        "snapshot_id": snapshot["id"],
                        "ruleset_id": ruleset["id"],
                        "ruleset_ver": ruleset["ver"],
                        "candidate_count": len(hits),
                        "protected_rows": len(evaluation.get("protected") or []),
                        "skipped_rows": len(evaluation.get("skipped") or []),
                        "observations": len(evaluation.get("observations") or []),
                    },
                    ensure_ascii=False,
                ),
            ),
        )
    result = get_review(ctx, conn, review_id, {})
    result["observations"] = evaluation.get("observations") or []
    result["protected_rows"] = evaluation.get("protected") or []
    result["skipped_rows"] = evaluation.get("skipped") or []
    return result


def get_review(ctx, conn: sqlite3.Connection, review_id: Any, filters: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    row = _review_row(conn, review_id)
    filters = filters or {}
    meta = _review_meta(conn, row, include_rows=True, filters=filters, paginate=True)
    meta["observations"] = _observations_for_review(conn, row)
    return meta


def _observations_for_review(conn: sqlite3.Connection, review_row: sqlite3.Row) -> List[Dict[str, Any]]:
    snapshot = _snapshot_row(conn, review_row["snap"])
    ruleset_row = _ruleset_row(conn, review_row["rules"])
    if snapshot is None or ruleset_row is None:
        return []
    ruleset = rules_service.serialize_ruleset(ruleset_row)
    observe_rules = [r for r in (ruleset.get("rules") or []) if r.get("enabled", True) and r.get("action") == RC.ACTION_OBSERVE]
    if not observe_rules:
        return []
    ad_rows = [dict(r) for r in conn.execute("SELECT * FROM ad_row WHERE snap = ? ORDER BY src_row ASC", (snapshot["id"],)).fetchall()]
    rank_rows = _sif_rank_rows(conn, snapshot["scope_id"], snapshot["end_day"])
    eval_result = rule_engine.evaluate_rules(observe_rules, ad_rows, rank_rows=rank_rows)
    return eval_result.get("observations") or []


def _sif_rank_rows(conn: sqlite3.Connection, scope_id: str, ads_day: str) -> List[Dict[str, Any]]:
    row = conn.execute(
        "SELECT id FROM snapshot WHERE scope_id = ? AND series = 'sif' AND active = 1 AND start_day <= ? ORDER BY start_day DESC, revision DESC LIMIT 1",
        (scope_id, ads_day),
    ).fetchone()
    if row is None:
        return []
    return [dict(r) for r in conn.execute("SELECT * FROM rank_day WHERE snap = ?", (row["id"],)).fetchall()]


# ---------------------------------------------------------------------------
# PATCH rows（revision 乐观并发）
# ---------------------------------------------------------------------------
def _parse_revision(body: Dict[str, Any]) -> int:
    if "revision" not in body or body.get("revision") is None:
        raise ApiError(400, "REVISION_REQUIRED", "更新复核草稿必须携带当前 revision。", "请先 GET /reviews/{id} 获取 revision 后重试。", field="revision")
    try:
        value = int(body.get("revision"))
    except (TypeError, ValueError):
        raise ApiError(400, "BAD_REQUEST", "revision 必须是整数。", "请传入当前 revision。", field="revision")
    if value <= 0:
        raise ApiError(400, "BAD_REQUEST", "revision 必须是正整数。", "请传入当前 revision。", field="revision")
    return value


def _candidate_map(conn: sqlite3.Connection, review_id: str) -> Dict[str, Dict[str, Any]]:
    return {str(c["row_id"]): c for c in _candidate_rows(conn, review_id)}


def patch_review_rows(ctx, conn: sqlite3.Connection, review_id: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    requested_revision = _parse_revision(body)
    rows_body = body.get("rows")
    if rows_body is None:
        rows_body = []
    if not isinstance(rows_body, list):
        raise ApiError(400, "BAD_REQUEST", "rows 必须是数组。", "请传入 rows: [...]。", field="rows")
    if len(rows_body) > 5000:
        raise ApiError(400, "BAD_REQUEST", "单次更新行数过多（上限 5000）。", "请分页或使用全选当前筛选。", field="rows")
    select_filter = body.get("select_filter")
    select_filter_selected = body.get("select_filter_selected", True)
    if select_filter is not None and not isinstance(select_filter, dict):
        raise ApiError(400, "BAD_REQUEST", "select_filter 必须是对象。", "请传入当前筛选条件。", field="select_filter")

    now = ctx.clock()
    with transaction(conn):
        review_row = _review_row(conn, review_id)
        current_revision = int(review_row["revision"])
        if requested_revision != current_revision:
            raise ApiError(
                409,
                "REVISION_CONFLICT",
                f"复核草稿已被其他窗口修改（当前 revision={current_revision}，请求 {requested_revision}）。",
                "请重新获取草稿后再保存；不要用旧版本覆盖新修改。",
                current_revision=current_revision,
                requested_revision=requested_revision,
            )
        candidate_map = _candidate_map(conn, review_row["id"])
        updates: Dict[str, Dict[str, Any]] = {}

        # 逐行更新
        for index, item in enumerate(rows_body):
            if not isinstance(item, dict):
                raise ApiError(400, "BAD_REQUEST", f"rows[{index}] 必须是对象。", "请提供 {row_id, selected, action, bid_u, note}。", field="rows")
            row_id = str(item.get("row_id") or "").strip()
            if not row_id:
                raise ApiError(400, "BAD_REQUEST", f"rows[{index}] 缺少 row_id。", "请提供 row_id。", field="rows")
            if row_id not in candidate_map:
                raise ApiError(
                    422,
                    "ROW_NOT_IN_REVIEW",
                    f"行 {row_id} 不在本复核草稿中。",
                    "只能修改本复核候选清单内的行。",
                    field="row_id",
                    value=row_id,
                )
            update = updates.setdefault(row_id, {})
            if "selected" in item:
                if not isinstance(item.get("selected"), bool):
                    raise ApiError(400, "BAD_REQUEST", "selected 必须是布尔值。", "请传入 true/false。", field="selected", value=str(item.get("selected")))
                update["selected"] = item.get("selected")
            if "action" in item:
                if item.get("action") is None or str(item.get("action")).strip() == "":
                    update["action"] = None
                else:
                    action = _normalize_manual_action(item.get("action"))
                    entity = str(candidate_map[row_id].get("ad_entity") or "").strip()
                    if action is None:
                        update["action"] = None
                    else:
                        reason = _check_action_entity(action, entity)
                        if reason is not None:
                            raise ApiError(
                                422,
                                "ACTION_ENTITY_NOT_ALLOWED",
                                f"动作「{RC.ACTION_LABELS.get(action, action)}」不适用于实体层级「{entity}」。",
                                "暂停适用关键词/商品定向/广告活动/广告组；调价仅适用关键词/商品定向。",
                                field="action",
                                value=str(item.get("action")),
                            )
                        update["action"] = action
            if "bid_u" in item:
                value = item.get("bid_u")
                if value is None or str(value).strip() == "":
                    update["bid_u"] = None
                else:
                    if isinstance(value, bool):
                        raise ApiError(400, "BAD_REQUEST", "bid_u 必须是整数（微单位）。", "如 0.90 美元 = 900000。", field="bid_u")
                    try:
                        bid_u = int(value)
                    except (TypeError, ValueError):
                        raise ApiError(400, "BAD_REQUEST", "bid_u 必须是整数（微单位）。", "如 0.90 美元 = 900000。", field="bid_u", value=str(value))
                    if bid_u < 0:
                        raise ApiError(422, "INVALID_BID", "bid_u 不能为负数。", "请填写正的最终竞价。", field="bid_u", value=str(value))
                    if bid_u > 100 * 1_000_000:
                        raise ApiError(422, "INVALID_BID", "bid_u 超出合理范围（>100 主币种单位）。", "请核对竞价金额。", field="bid_u", value=str(value))
                    update["bid_u"] = bid_u
            if "note" in item:
                note_value = item.get("note")
                if note_value is not None and len(str(note_value)) > 500:
                    raise ApiError(400, "BAD_REQUEST", "备注过长（上限 500 字符）。", "请精简备注。", field="note")
                update["note"] = "" if note_value is None else str(note_value)
            if "clear_final" in item and item.get("clear_final"):
                update["clear_final"] = True

        if select_filter is not None:
            all_rows = compute_effective_rows(conn, review_row["id"])
            matched = _apply_filters(all_rows, select_filter)
            selected_value = bool(select_filter_selected)
            for row in matched:
                update = updates.setdefault(str(row["row_id"]), {})
                update["selected"] = selected_value

        if not updates:
            raise ApiError(400, "BAD_REQUEST", "没有提供需要更新的行或选择。", "请传入 rows 或 select_filter。", field="rows")

        # 写入 candidate
        for row_id, update in updates.items():
            cand = candidate_map[row_id]
            selected = int(update["selected"]) if "selected" in update else int(cand.get("selected") or 0)
            final = dict(cand.get("final") or {})
            if update.get("clear_final"):
                final = {}
            else:
                if "action" in update:
                    if update["action"] is None:
                        final.pop("action", None)
                    else:
                        final["action"] = update["action"]
                if "bid_u" in update:
                    if update["bid_u"] is None:
                        final.pop("bid_u", None)
                    else:
                        final["bid_u"] = int(update["bid_u"])
            note = update.get("note", cand.get("note"))
            conn.execute(
                "UPDATE candidate SET selected = ?, final_json = ?, note = ? WHERE review_id = ? AND row_id = ?",
                (
                    selected,
                    json.dumps(final, ensure_ascii=False) if final else None,
                    note,
                    review_row["id"],
                    row_id,
                ),
            )
        new_revision = current_revision + 1
        conn.execute("UPDATE review SET revision = ? WHERE id = ?", (new_revision, review_row["id"]))
        event_id = import_common.new_id("E")
        snapshot = _snapshot_row(conn, review_row["snap"])
        conn.execute(
            "INSERT INTO event (id, scope_id, at, kind, action_id, term, evidence_snap, detail_json) VALUES (?, ?, ?, 'review_update', NULL, NULL, ?, ?)",
            (
                event_id,
                snapshot["scope_id"] if snapshot is not None else None,
                now,
                review_row["snap"],
                json.dumps(
                    {
                        "review_id": review_row["id"],
                        "from_revision": current_revision,
                        "to_revision": new_revision,
                        "updated_rows": sorted(updates.keys()),
                        "select_filter": select_filter,
                    },
                    ensure_ascii=False,
                ),
            ),
        )
    result = get_review(ctx, conn, review_row["id"], {})
    result["updated_rows"] = sorted(updates.keys())
    return result


# ---------------------------------------------------------------------------
# 导出前预览 + digest
# ---------------------------------------------------------------------------
def _canonical_digest(review_row: Dict[str, Any], changes: Sequence[Dict[str, Any]]) -> str:
    payload = {
        "review_id": review_row["id"],
        "revision": int(review_row["revision"]),
        "snapshot_id": review_row["snap"],
        "rules_id": review_row["rules"],
        "changes": [
            {
                "row_id": row["row_id"],
                "src_row": row["src_row"],
                "entity": row["entity"],
                "campaign_id": row["campaign_id"],
                "group_id": row["group_id"],
                "target_id": row["target_id"],
                "action": row["action"],
                "field": row["field"],
                "before": row["before"],
                "after": row["after"],
            }
            for row in changes
        ],
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def _change_public(row: Dict[str, Any]) -> Dict[str, Any]:
    item = {
        "row_id": row["row_id"],
        "src_row": row["src_row"],
        "entity": row["entity"],
        "campaign_id": row["campaign_id"],
        "campaign_name": row["campaign_name"],
        "group_id": row["group_id"],
        "group_name": row["group_name"],
        "target_id": row["target_id"],
        "target_name": row["target_name"],
        "raw_term": row["raw_term"],
        "term": row["term"],
        "match_type": row["match_type"],
        "target_kind": row["target_kind"],
        "sku": row["sku"],
        "asin": row["asin"],
        "rule_id": row["rule_id"],
        "rule_name": row["rule_name"],
        "why": row["why"],
        "note": row["note"],
        "selected": row["selected"],
        "action": row["action"],
        "action_label": row["action_label"],
        "field": row["field"],
        "before": row["before"],
        "after": row["after"],
        "before_u": row["before_u"],
        "after_u": row["after_u"],
        "state_before": row["state_before"],
        "bid_before_u": row["bid_before_u"],
    }
    return item


def build_preview(conn: sqlite3.Connection, review_id: Any, *, require_exportable: bool = True) -> Dict[str, Any]:
    """构建导出前预览清单；``require_exportable=True`` 时对阻塞前置条件抛 409/422。"""
    review_row_obj = _review_row(conn, review_id)
    review_row = dict(review_row_obj)
    if require_exportable:
        conflicts = _blocking_conflicts(conn, review_row_obj)
        if conflicts:
            first = conflicts[0]
            raise ApiError(
                409,
                first["code"],
                first["message"],
                first.get("hint") or "请重新创建复核。",
                conflicts=conflicts,
            )
    snapshot_row = _snapshot_row(conn, review_row["snap"])
    if snapshot_row is None:
        raise ApiError(409, "SNAPSHOT_MISSING", "复核绑定的快照已不存在。", "请重新创建复核。")
    snapshot = dict(snapshot_row)
    ruleset_row = _ruleset_row(conn, review_row["rules"])
    ruleset = rules_service.serialize_ruleset(ruleset_row) if ruleset_row is not None else None
    if require_exportable:
        if ruleset is None:
            raise ApiError(422, "RULESET_MISSING", "复核绑定的规则集不存在。", "请重新创建复核。")
        gate, reason = rules_service.is_ruleset_active_for_export(conn, ruleset)
        if not gate:
            raise ApiError(
                422,
                (reason or {}).get("code") or "RULESET_DISABLED",
                (reason or {}).get("message") or "规则集未启用。",
                (reason or {}).get("hint") or "请启用并发布规则版本后重试。",
            )

    rows = compute_effective_rows(conn, review_row["id"])
    changes = [r for r in rows if r["status"] == "change"]
    blocked = [
        {
            "row_id": r["row_id"],
            "src_row": r["src_row"],
            "entity": r["entity"],
            "code": r["blocked_code"],
            "message": r["blocked_message"],
        }
        for r in rows
        if r["status"] == "blocked"
    ]
    excluded = [
        {
            "row_id": r["row_id"],
            "src_row": r["src_row"],
            "entity": r["entity"],
            "reason": r["excluded_reason"],
            "label": EXCLUDE_REASONS.get(r["excluded_reason"], r["excluded_reason"]),
        }
        for r in rows
        if r["status"] == "excluded"
    ]
    selected_count = sum(1 for r in rows if r["selected"])
    digest = _canonical_digest(review_row, changes)
    can_export = bool(changes) and not blocked
    blocking_reasons: List[Dict[str, Any]] = []
    if blocked:
        blocking_reasons.append({"code": "EXPORT_BLOCKED_ROWS", "message": f"存在 {len(blocked)} 条被阻止的选中行（异常 ID/动作冲突/方向错误）。", "hint": "请修正或取消这些行后重新预览。"})
    if not changes:
        blocking_reasons.append({"code": "EXPORT_NO_ROWS", "message": "没有可导出的确认修改行（0 行）。", "hint": "请至少勾选一条确有变化的行。"})
    source_info = None
    batch = _batch_row(conn, snapshot["batch_id"])
    if batch:
        source_info = {
            "batch_id": batch.get("id"),
            "file_name": batch.get("logical_name"),
            "file_hash": batch.get("file_hash"),
            "blob_key": batch.get("blob_key"),
            "state": batch.get("state"),
            "imported_at": batch.get("imported_at"),
        }

    return {
        "review_id": review_row["id"],
        "revision": int(review_row["revision"]),
        "snapshot_id": review_row["snap"],
        "rules_id": review_row["rules"],
        "rules_ver": ruleset.get("ver") if ruleset else None,
        "rules_owner": ruleset.get("owner") if ruleset else None,
        "rules_name": ruleset.get("name") if ruleset else None,
        "rules_enabled": bool(ruleset.get("enabled")) if ruleset else False,
        "scope": _scope_row(conn, snapshot["scope_id"]),
        "snapshot": {
            "snapshot_id": snapshot["id"],
            "start_day": snapshot["start_day"],
            "end_day": snapshot["end_day"],
            "days": int(snapshot["days"]),
            "attribution": snapshot["attribution"],
            "coverage": snapshot["coverage"],
            "revision": int(snapshot["revision"]),
            "active": bool(snapshot["active"]),
        },
        "source": source_info,
        "digest": digest,
        "can_export": can_export,
        "blocked": len(blocked),
        "selected": selected_count,
        "total_candidates": len(rows),
        "total_changes": len(changes),
        "rows": [_change_public(r) for r in changes],
        "blocked_rows": blocked,
        "excluded_rows": excluded,
        "excluded_summary": _excluded_summary(excluded),
        "blocking_reasons": blocking_reasons,
        "warnings": _preview_warnings(conn, snapshot, ruleset),
        "observations": _observations_for_review(conn, review_row_obj),
        "note": "预览只读；确认导出时必须携带同一 digest 与幂等键。",
        "_changes": changes,
        "_rows": rows,
    }


def _excluded_summary(excluded: Sequence[Dict[str, Any]]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for item in excluded:
        key = str(item.get("reason") or "unknown")
        counts[key] = counts.get(key, 0) + 1
    return counts


def _preview_warnings(conn: sqlite3.Connection, snapshot: Dict[str, Any], ruleset: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    warnings: List[Dict[str, Any]] = []
    if not bool(snapshot.get("active")):
        warnings.append({"code": "SNAPSHOT_NOT_ACTIVE", "message": "绑定快照已不是当前生效版本。", "hint": "请重新创建复核。"})
    if ruleset is not None and not ruleset.get("enabled"):
        warnings.append({"code": "RULESET_DISABLED", "message": "规则集未启用，默认不用于导出。", "hint": "请启用并重新发布。"})
    return warnings


__all__ = [
    "CANDIDATE_ACTIONS",
    "EXCLUDE_REASONS",
    "BLOCK_REASONS",
    "effective_row",
    "compute_effective_rows",
    "create_review",
    "get_review",
    "patch_review_rows",
    "build_preview",
    "review_conflicts",
    "MANUAL_ACTION_ALIASES",
]
