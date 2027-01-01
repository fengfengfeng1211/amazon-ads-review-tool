# -*- coding: utf-8 -*-
"""规则集服务：CRUD、版本/发布/归档、产品专属与通用回退、试算、旧 config.xlsx 导入导出。

数据存储沿用 ``rule_set`` 表（不新增迁移）：
- ``owner``：``common`` 或产品代码（如 DEMO01）；
- ``ver``：同一 owner 递增版本；
- ``state``：``draft``（可编辑）/ ``published``（当前发布，每 owner 至多一个）/ ``archived``（历史发布）；
- ``rules_json``：规范化规则 + 元数据（name/enabled/source/unsupported/issues/published_at）。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from ..api.errors import ApiError
from ..db.connection import transaction
from ..db.settings import set_setting
from ..imports import common as import_common
from ..queries import common as query_common
from . import config_io, constants as C, engine


# ---------------------------------------------------------------------------
# 序列化 / 读取
# ---------------------------------------------------------------------------
def _load_json(text: Any, default: Any) -> Any:
    try:
        if text is None or str(text).strip() == "":
            return default
        return json.loads(text)
    except (ValueError, TypeError):
        return default


def serialize_ruleset(row: Any) -> Dict[str, Any]:
    data = dict(row)
    payload = _load_json(data.get("rules_json"), {}) or {}
    rules = payload.get("rules") or []
    return {
        "id": data.get("id"),
        "owner": data.get("owner"),
        "ver": int(data.get("ver") or 0),
        "created_at": data.get("created_at"),
        "state": data.get("state"),
        "name": payload.get("name") or "",
        "enabled": bool(payload.get("enabled", False)),
        "schema_version": payload.get("schema_version", C.SCHEMA_VERSION),
        "rules": rules,
        "rule_count": len(rules),
        "enabled_rule_count": len([r for r in rules if r.get("enabled", True)]),
        "unsupported": payload.get("unsupported") or [],
        "issues": payload.get("issues") or [],
        "warnings": payload.get("warnings") or [],
        "source": payload.get("source") or {},
        "legacy_settings": payload.get("legacy_settings") or {},
        "published_at": payload.get("published_at"),
        "archived_at": payload.get("archived_at"),
        "note": payload.get("note") or "",
    }


def get_ruleset_row(conn: sqlite3.Connection, ruleset_id: Any) -> sqlite3.Row:
    rid = str(ruleset_id or "").strip()
    if not rid:
        raise ApiError(400, "RULESET_ID_REQUIRED", "缺少规则集编号。", "请选择规则集。", field="id")
    row = conn.execute("SELECT * FROM rule_set WHERE id = ?", (rid,)).fetchone()
    if row is None:
        raise ApiError(404, "RULESET_NOT_FOUND", "规则集不存在。", "请刷新规则集列表后重试。", field="id", value=rid)
    return row


def get_ruleset(conn: sqlite3.Connection, ruleset_id: Any) -> Dict[str, Any]:
    return serialize_ruleset(get_ruleset_row(conn, ruleset_id))


def list_rulesets(conn: sqlite3.Connection, *, owner: Optional[str] = None, state: Optional[str] = None) -> Dict[str, Any]:
    sql = "SELECT * FROM rule_set WHERE 1=1"
    params: List[Any] = []
    if owner:
        sql += " AND owner = ?"
        params.append(str(owner).strip())
    if state:
        if state not in ("draft", "published", "archived"):
            raise ApiError(400, "INVALID_STATE", "state 只能是 draft / published / archived。", "请检查过滤条件。", field="state")
        sql += " AND state = ?"
        params.append(state)
    sql += " ORDER BY owner ASC, ver DESC, created_at DESC"
    rows = conn.execute(sql, params).fetchall()
    items = [serialize_ruleset(r) for r in rows]
    return {"items": items, "total": len(items), "global_rules_enabled": _settings_rules_enabled(conn)}


def latest_published(conn: sqlite3.Connection, owner: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM rule_set WHERE owner = ? AND state = 'published' ORDER BY ver DESC, created_at DESC LIMIT 1",
        (owner,),
    ).fetchone()
    return serialize_ruleset(row) if row is not None else None


def latest_published_any_version(conn: sqlite3.Connection, owner: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM rule_set WHERE owner = ? AND state IN ('published', 'archived') ORDER BY ver DESC, created_at DESC LIMIT 1",
        (owner,),
    ).fetchone()
    return serialize_ruleset(row) if row is not None else None


def effective_ruleset(conn: sqlite3.Connection, product: Optional[str] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """按产品使用专属已发布版本，缺失时回退通用已发布版本。

    隔离规则（O-02）：
    - ``settings["rules.enabled"]`` 是全局主开关；关闭时所有规则不启用（source=``master_disabled``）；
    - 产品专属已发布版本若为启用 → 使用（``product``）；
    - 产品专属已发布版本若为禁用 → 该产品不回退通用、无命中（``product_disabled``）；
    - 无产品专属已发布版本 → 回退通用；通用已发布启用 → ``common``，通用已发布禁用 → ``common_disabled``。
    返回 ``(ruleset 或 None, source)``，source 取 ``product|common|product_disabled|common_disabled|master_disabled|none``。
    """
    if not _settings_rules_enabled(conn):
        return None, "master_disabled"
    product_code = str(product or "").strip()
    if product_code and product_code != C.OWNER_COMMON:
        found = latest_published(conn, product_code)
        if found is not None:
            if found.get("enabled"):
                return found, "product"
            return None, "product_disabled"
    found = latest_published(conn, C.OWNER_COMMON)
    if found is not None:
        if found.get("enabled"):
            return found, "common"
        return None, "common_disabled"
    return None, "none"


def _settings_rules_enabled(conn: sqlite3.Connection) -> bool:
    from ..db.settings import get_setting

    return bool(get_setting(conn, "rules.enabled", False))


def is_ruleset_active_for_export(conn: sqlite3.Connection, ruleset: Dict[str, Any]) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """导出/复核使用某规则集时检查：全局主开关开启 + 规则集启用 + 已发布。

    ``settings["rules.enabled"]`` 为全局主开关：未启用/显式关闭时全部不启用（O-02）。
    规则集自身 ``enabled`` 表示该 owner 发布版本的启停；发布禁用版本不会拉低主开关。
    """
    if not _settings_rules_enabled(conn):
        return False, {
            "code": "RULES_GLOBALLY_DISABLED",
            "message": "全局规则主开关 rules.enabled 处于关闭状态，所有规则均不启用。",
            "hint": "请启用全局规则开关（POST /api/v1/rulesets/global-switch {\"enabled\":true}），并确认对应 owner 发布版本为启用。",
        }
    if not ruleset.get("enabled"):
        return False, {
            "code": "RULESET_DISABLED",
            "message": f"规则集（owner={ruleset.get('owner')}）发布版本处于禁用状态，不用于该产品命中/导出。",
            "hint": "请在规则配置中明确启用该版本并重新发布后再导出。",
        }
    if ruleset.get("state") not in ("published", "archived"):
        return False, {
            "code": "RULESET_NOT_PUBLISHED",
            "message": "规则集尚未发布，不能用于复核导出。",
            "hint": "请先发布（publish）该规则版本。",
        }
    return True, None


# ---------------------------------------------------------------------------
# 创建 / 编辑 / 发布
# ---------------------------------------------------------------------------
def _next_ver(conn: sqlite3.Connection, owner: str) -> int:
    row = conn.execute("SELECT COALESCE(MAX(ver), 0) AS v FROM rule_set WHERE owner = ?", (owner,)).fetchone()
    return int(row["v"] or 0) + 1


def _normalize_input_rules(raw_rules: Any, *, strict: bool, legacy_percent: bool) -> Dict[str, Any]:
    try:
        result = engine.normalize_rules(raw_rules, legacy_percent=legacy_percent, strict=strict)
    except engine.RuleValidationError as exc:
        raise ApiError(
            422,
            "RULES_INVALID",
            exc.message,
            "请按首期动作/实体/指标白名单修正规则配置。",
            issues=exc.issues,
        ) from exc
    if strict and result.get("unsupported"):
        unsupported = result["unsupported"]
        issues = [
            {
                "code": "RULE_UNSUPPORTED",
                "message": f"规则「{item.get('name') or item.get('rule_id')}」首期不支持：{item.get('reason')}",
                "hint": "首期仅支持暂停/降低竞价/提高竞价，以及已确认的实体与指标白名单。",
                "rule_id": item.get("rule_id"),
            }
            for item in unsupported
        ]
        raise ApiError(
            422,
            "RULES_UNSUPPORTED",
            issues[0]["message"],
            "请移除或改写不支持的动作/层级/字段后再保存。",
            issues=issues,
        )
    return result


def _build_rules_payload(
    *,
    name: str,
    enabled: bool,
    normalized: Dict[str, Any],
    source: Optional[Dict[str, Any]] = None,
    legacy_settings: Optional[Dict[str, Any]] = None,
    extra_issues: Optional[List[Dict[str, Any]]] = None,
    note: str = "",
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "schema_version": C.SCHEMA_VERSION,
        "name": name,
        "enabled": bool(enabled),
        "rules": normalized.get("rules") or [],
        "unsupported": normalized.get("unsupported") or [],
        "issues": (extra_issues or []) + (normalized.get("issues") or []),
        "warnings": normalized.get("warnings") or [],
        "source": source or {},
        "legacy_settings": legacy_settings or {},
        "note": note,
    }
    return payload


def _write_event(conn: sqlite3.Connection, *, at: str, kind: str, detail: Dict[str, Any]) -> None:
    event_id = import_common.new_id("E")
    conn.execute(
        "INSERT INTO event (id, scope_id, at, kind, action_id, term, evidence_snap, detail_json) VALUES (?, NULL, ?, ?, NULL, NULL, NULL, ?)",
        (event_id, at, kind, json.dumps(detail, ensure_ascii=False)),
    )


def create_ruleset(ctx, conn: sqlite3.Connection, body: Dict[str, Any]) -> Dict[str, Any]:
    owner = str(body.get("owner") or C.OWNER_COMMON).strip() or C.OWNER_COMMON
    if len(owner) > 120:
        raise ApiError(400, "BAD_REQUEST", "owner 过长。", "请使用产品代码或 common。", field="owner")
    name = str(body.get("name") or "").strip()
    enabled = bool(body.get("enabled", False))
    source_meta: Dict[str, Any] = {}
    remaining: Dict[str, Any] = {}

    if body.get("copy_from"):
        source = get_ruleset(conn, body.get("copy_from"))
        raw_rules = source.get("rules") or []
        if not name:
            name = source.get("name") or f"{owner} 规则"
        source_meta = {"copy_from": source.get("id"), "copy_from_ver": source.get("ver")}
        enabled = bool(body.get("enabled", False))
        extra_issues: List[Dict[str, Any]] = []
        legacy_settings: Dict[str, Any] = {}
        normalized = _normalize_input_rules(raw_rules, strict=True, legacy_percent=False)
    elif body.get("template") in ("default", "default_template") or body.get("use_default_template"):
        parsed = config_io.parse_legacy_config(config_io.default_template_xlsx())
        raw_rules = parsed["rules"]
        normalized = _normalize_input_rules(raw_rules, strict=False, legacy_percent=True)
        extra_issues = parsed["issues"]
        legacy_settings = parsed["legacy_settings"]
        if not name:
            name = "默认规则模板（首期支持版）"
        source_meta = {"template": "default", "removed_rules": C.DEFAULT_TEMPLATE_REMOVED_NOTES}
        enabled = bool(body.get("enabled", False))
    else:
        raw_rules = body.get("rules")
        if raw_rules is None:
            raw_rules = []
        if not isinstance(raw_rules, list):
            raise ApiError(400, "BAD_REQUEST", "rules 必须是规则数组。", "请提供 rules: [...]。", field="rules")
        normalized = _normalize_input_rules(raw_rules, strict=True, legacy_percent=False)
        extra_issues = []
        legacy_settings = {}
        if not name:
            name = f"{owner} 规则 v{_next_ver(conn, owner)}"

    now = ctx.clock()
    with transaction(conn):
        ver = _next_ver(conn, owner)
        ruleset_id = import_common.new_id("RS")
        payload = _build_rules_payload(
            name=name,
            enabled=enabled,
            normalized=normalized,
            source=source_meta,
            legacy_settings=legacy_settings,
            extra_issues=extra_issues,
            note=str(body.get("note") or ""),
        )
        conn.execute(
            "INSERT INTO rule_set (id, owner, ver, created_at, state, rules_json) VALUES (?, ?, ?, ?, 'draft', ?)",
            (ruleset_id, owner, ver, now, json.dumps(payload, ensure_ascii=False)),
        )
        _write_event(conn, at=now, kind="ruleset_create", detail={"ruleset_id": ruleset_id, "owner": owner, "ver": ver, "source": source_meta})
    return get_ruleset(conn, ruleset_id)


def patch_ruleset(ctx, conn: sqlite3.Connection, ruleset_id: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    row = get_ruleset_row(conn, ruleset_id)
    current = serialize_ruleset(row)
    if current["state"] != "draft":
        raise ApiError(
            409,
            "RULESET_NOT_DRAFT",
            f"规则集当前状态为 {current['state']}，已发布/归档版本不可直接编辑。",
            "请复制为新的草稿版本后再修改。",
            field="id",
        )
    payload = _load_json(row["rules_json"], {}) or {}
    rules_source = body.get("rules")
    if rules_source is not None:
        normalized = _normalize_input_rules(rules_source, strict=True, legacy_percent=False)
        payload["rules"] = normalized["rules"]
        payload["unsupported_previous"] = payload.get("unsupported") or []
        payload["unsupported"] = normalized.get("unsupported") or []
        payload["issues"] = (payload.get("issues") or []) + (normalized.get("issues") or [])
    if "name" in body and body.get("name") is not None:
        payload["name"] = str(body.get("name")).strip() or payload.get("name")
    if "enabled" in body and body.get("enabled") is not None:
        if not isinstance(body.get("enabled"), bool):
            raise ApiError(400, "BAD_REQUEST", "enabled 必须是布尔值。", "请传入 true 或 false。", field="enabled")
        payload["enabled"] = bool(body.get("enabled"))
    if "note" in body and body.get("note") is not None:
        payload["note"] = str(body.get("note"))
    now = ctx.clock()
    with transaction(conn):
        conn.execute("UPDATE rule_set SET rules_json = ? WHERE id = ?", (json.dumps(payload, ensure_ascii=False), current["id"]))
        _write_event(
            conn,
            at=now,
            kind="ruleset_update",
            detail={"ruleset_id": current["id"], "ver": current["ver"], "enabled": payload.get("enabled", False), "rule_count": len(payload.get("rules") or [])},
        )
    return get_ruleset(conn, current["id"])


def publish_ruleset(ctx, conn: sqlite3.Connection, ruleset_id: Any, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    body = body or {}
    row = get_ruleset_row(conn, ruleset_id)
    current = serialize_ruleset(row)
    if current["state"] == "published":
        raise ApiError(
            409,
            "RULESET_ALREADY_PUBLISHED",
            "该规则集已经是当前发布版本。",
            "如需修改请复制为草稿后重新发布。",
            field="id",
        )
    if current["state"] != "draft":
        raise ApiError(409, "RULESET_STATE_CONFLICT", "仅草稿版本可以发布。", "请复制该版本为新草稿再发布。", field="id")
    payload = _load_json(row["rules_json"], {}) or {}
    if body.get("enabled") is not None:
        if not isinstance(body.get("enabled"), bool):
            raise ApiError(400, "BAD_REQUEST", "enabled 必须是布尔值。", "请传入 true 或 false。", field="enabled")
        payload["enabled"] = bool(body["enabled"])
    now = ctx.clock()
    # 发布前再校验一次（防止存储被外部修改后不合法）
    normalized = _normalize_input_rules(payload.get("rules") or [], strict=True, legacy_percent=False)
    payload["rules"] = normalized["rules"]
    payload["published_at"] = now
    with transaction(conn):
        conn.execute(
            "UPDATE rule_set SET state = 'archived' WHERE owner = ? AND state = 'published' AND id != ?",
            (current["owner"], current["id"]),
        )
        conn.execute(
            "UPDATE rule_set SET state = 'published', rules_json = ? WHERE id = ?",
            (json.dumps(payload, ensure_ascii=False), current["id"]),
        )
        # O-02：主开关仅由“发布启用版本”打开或显式关闭接口控制；
        # 发布禁用版本不得无条件把全局 rules.enabled 写 false（避免影响其他 owner/common）。
        master_before = _settings_rules_enabled(conn)
        if payload.get("enabled"):
            set_setting(conn, "rules.enabled", True, ctx.clock)
        master_after = _settings_rules_enabled(conn)
        _write_event(
            conn,
            at=now,
            kind="ruleset_publish",
            detail={
                "ruleset_id": current["id"],
                "owner": current["owner"],
                "ver": current["ver"],
                "enabled": bool(payload.get("enabled", False)),
                "rules_enabled_setting": master_after,
                "master_switch_changed": master_before != master_after,
                "rule_count": len(payload.get("rules") or []),
            },
        )
    return get_ruleset(conn, current["id"])


def set_global_rules_enabled(ctx, conn: sqlite3.Connection, body: Dict[str, Any]) -> Dict[str, Any]:
    """显式设置全局规则主开关 ``settings["rules.enabled"]``（O-02）。

    语义：
    - 主开关为总闸：关闭（false）时所有产品/通用规则均不启用（即使某 owner 发布版本 enabled=true）；
    - 主开关开启（true）时仍需各 owner 已发布版本自身 enabled=true 才参与命中/导出；
    - 发布某 owner 的禁用版本不会改变主开关，避免拉低其他 owner/common 的命中。
    """
    raw = body.get("enabled", body.get("rules_enabled"))
    if not isinstance(raw, bool):
        raise ApiError(400, "BAD_REQUEST", "enabled 必须是布尔值。", "请传入 {\"enabled\": true|false}。", field="enabled")
    now = ctx.clock()
    with transaction(conn):
        previous = _settings_rules_enabled(conn)
        set_setting(conn, "rules.enabled", bool(raw), ctx.clock)
        _write_event(
            conn,
            at=now,
            kind="rules_global_switch",
            detail={"key": "rules.enabled", "from": previous, "to": bool(raw)},
        )
    return {
        "rules_enabled": bool(raw),
        "previous": previous,
        "setting_key": "rules.enabled",
        "semantics": (
            "全局主开关：false 时所有 owner/产品规则均不启用；true 时按产品专属已发布版本（缺失时回退 common）"
            "且该版本自身 enabled=true 才参与命中/导出；发布禁用版本不改变主开关。"
        ),
    }


# ---------------------------------------------------------------------------
# 导入旧 config.xlsx / 默认模板
# ---------------------------------------------------------------------------
def import_config(
    ctx,
    conn: sqlite3.Connection,
    data: bytes,
    *,
    owner: str = C.OWNER_COMMON,
    name: Optional[str] = None,
    enabled: bool = False,
    filename: str = "config.xlsx",
    extra_source: Optional[Dict[str, Any]] = None,
    default_template: bool = False,
) -> Dict[str, Any]:
    if not data:
        raise ApiError(400, "EMPTY_FILE", "上传的文件内容为空。", "请选择 config.xlsx 后重试。", field="file")
    try:
        parsed = config_io.parse_legacy_config(data)
    except config_io.ConfigFileError as exc:
        raise ApiError(422, exc.code, exc.message, exc.hint, **exc.extra) from exc
    normalized = _normalize_input_rules(parsed["rules"], strict=False, legacy_percent=True)
    payload_rules = normalized.get("rules") or []
    unsupported = normalized.get("unsupported") or []
    issues = list(parsed.get("issues") or []) + list(normalized.get("issues") or [])
    warnings = normalized.get("warnings") or []
    owner_value = str(owner or C.OWNER_COMMON).strip() or C.OWNER_COMMON
    ruleset_name = str(name or "").strip() or (f"{owner_value} 规则导入" if not default_template else "默认规则模板（首期支持版）")
    source_meta: Dict[str, Any] = {
        "file_name": import_common.sanitize_filename(filename),
        "file_sha256": import_common.sha256_bytes(data),
        "sheet_name": parsed.get("sheet_name"),
        "row_count": parsed.get("row_count"),
        "imported_at": ctx.clock(),
    }
    if default_template:
        source_meta["template"] = "default"
        source_meta["removed_rules"] = C.DEFAULT_TEMPLATE_REMOVED_NOTES
    if extra_source:
        source_meta.update(extra_source)
    now = ctx.clock()
    with transaction(conn):
        ver = _next_ver(conn, owner_value)
        ruleset_id = import_common.new_id("RS")
        payload = {
            "schema_version": C.SCHEMA_VERSION,
            "name": ruleset_name,
            "enabled": bool(enabled),
            "rules": payload_rules,
            "unsupported": unsupported,
            "issues": issues,
            "warnings": warnings,
            "source": source_meta,
            "legacy_settings": parsed.get("legacy_settings") or {},
            "note": "导入旧 config.xlsx；规则启用需用户明确开启并发布",
        }
        conn.execute(
            "INSERT INTO rule_set (id, owner, ver, created_at, state, rules_json) VALUES (?, ?, ?, ?, 'draft', ?)",
            (ruleset_id, owner_value, ver, now, json.dumps(payload, ensure_ascii=False)),
        )
        _write_event(
            conn,
            at=now,
            kind="config_import",
            detail={
                "ruleset_id": ruleset_id,
                "owner": owner_value,
                "ver": ver,
                "supported_rules": len(payload_rules),
                "unsupported_count": len(unsupported),
                "issue_count": len(issues),
                "file_hash": source_meta.get("file_sha256"),
            },
        )
    result = get_ruleset(conn, ruleset_id)
    result["import_summary"] = {
        "supported_rules": len(payload_rules),
        "unsupported": unsupported,
        "issues": issues,
        "warnings": warnings,
        "legacy_settings": parsed.get("legacy_settings") or {},
        "source": source_meta,
    }
    return result


def import_default_template(ctx, conn: sqlite3.Connection, *, owner: str = C.OWNER_COMMON, name: Optional[str] = None, enabled: bool = False) -> Dict[str, Any]:
    data = config_io.default_template_xlsx()
    result = import_config(
        ctx,
        conn,
        data,
        owner=owner,
        name=name,
        enabled=enabled,
        filename="default_template_phase2.xlsx",
        default_template=True,
    )
    # 默认模板中明确移除的旧规则（不进入 unsupported 由文件体现），在响应中列明
    result.setdefault("import_summary", {})["removed_rules"] = C.DEFAULT_TEMPLATE_REMOVED_NOTES
    return result


def export_config(conn: sqlite3.Connection, *, ruleset_id: Optional[str] = None, owner: Optional[str] = None) -> Tuple[Dict[str, Any], bytes]:
    if ruleset_id:
        ruleset = get_ruleset(conn, ruleset_id)
    else:
        owner_value = str(owner or C.OWNER_COMMON).strip() or C.OWNER_COMMON
        ruleset = latest_published(conn, owner_value) or latest_published_any_version(conn, owner_value)
        if ruleset is None:
            # 没有任何已发布版本时，export 仍可导出最近草稿？没有则 404
            row = conn.execute(
                "SELECT * FROM rule_set WHERE owner = ? ORDER BY ver DESC, created_at DESC LIMIT 1",
                (owner_value,),
            ).fetchone()
            if row is None:
                raise ApiError(404, "RULESET_NOT_FOUND", "该 owner 下没有可导出的规则集。", "请先创建或导入规则集。", field="owner", value=owner_value)
            ruleset = serialize_ruleset(row)
    data = config_io.export_config_xlsx(ruleset, owner=ruleset.get("owner"))
    return ruleset, data


# ---------------------------------------------------------------------------
# 试算
# ---------------------------------------------------------------------------
def _resolve_snapshot_for_simulate(conn: sqlite3.Connection, body: Dict[str, Any]) -> Dict[str, Any]:
    snapshot_id = str(body.get("snapshot_id") or "").strip()
    if snapshot_id:
        row = conn.execute("SELECT * FROM snapshot WHERE id = ?", (snapshot_id,)).fetchone()
        if row is None:
            raise ApiError(404, "SNAPSHOT_NOT_FOUND", "指定的快照不存在。", "请刷新数据后重新选择。", field="snapshot_id")
        snapshot = dict(row)
        if snapshot["series"] != "ads":
            raise ApiError(422, "SNAPSHOT_NOT_ADS", "规则试算只能基于广告报表快照。", "请选择广告快照。", field="snapshot_id")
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


def _load_ad_rows(conn: sqlite3.Connection, snap_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute("SELECT * FROM ad_row WHERE snap = ? ORDER BY src_row ASC, id ASC", (snap_id,)).fetchall()
    return [dict(r) for r in rows]


def _load_rank_rows_for_observe(conn: sqlite3.Connection, scope_id: str, ads_day: str) -> List[Dict[str, Any]]:
    row = conn.execute(
        "SELECT id FROM snapshot WHERE scope_id = ? AND series = 'sif' AND active = 1 AND start_day <= ? ORDER BY start_day DESC, revision DESC LIMIT 1",
        (scope_id, ads_day),
    ).fetchone()
    if row is None:
        return []
    return [dict(r) for r in conn.execute("SELECT * FROM rank_day WHERE snap = ?", (row["id"],)).fetchall()]


def _base_ruleset_for(conn: sqlite3.Connection, current: Dict[str, Any], body: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    base_id = str(body.get("base_ruleset_id") or "").strip()
    if base_id:
        return get_ruleset(conn, base_id)
    owner = current.get("owner")
    if not owner:
        return None
    if current.get("state") == "published":
        row = conn.execute(
            "SELECT * FROM rule_set WHERE owner = ? AND state IN ('published','archived') AND ver < ? ORDER BY ver DESC LIMIT 1",
            (owner, current.get("ver")),
        ).fetchone()
        return serialize_ruleset(row) if row is not None else None
    # 当前是草稿：与当前已发布版本对比（若就是同一版本则无）
    return latest_published(conn, owner)


def _snapshot_public(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    scope = snapshot.get("scope_id")
    return {
        "snapshot_id": snapshot.get("id"),
        "scope_id": scope,
        "start_day": snapshot.get("start_day"),
        "end_day": snapshot.get("end_day"),
        "days": int(snapshot.get("days") or 1),
        "revision": snapshot.get("revision"),
        "attribution": snapshot.get("attribution"),
        "coverage": snapshot.get("coverage"),
        "active": bool(snapshot.get("active")),
    }


def simulate_ruleset(conn: sqlite3.Connection, ruleset_id: Any, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    body = body or {}
    current = get_ruleset(conn, ruleset_id)
    snapshot = _resolve_snapshot_for_simulate(conn, body)
    ad_rows = _load_ad_rows(conn, snapshot["id"])
    rank_rows = _load_rank_rows_for_observe(conn, snapshot["scope_id"], snapshot["end_day"])

    draft_eval = engine.evaluate_rules(current.get("rules") or [], ad_rows, rank_rows=rank_rows)
    base = _base_ruleset_for(conn, current, body)
    base_rules = base.get("rules") if base else []
    base_eval = engine.evaluate_rules(base_rules or [], ad_rows, rank_rows=rank_rows)
    diff = engine.diff_evaluations(base_eval.get("hits") or [], draft_eval.get("hits") or [])

    scope_row = conn.execute("SELECT * FROM scope WHERE id = ?", (snapshot.get("scope_id"),)).fetchone()
    scope_info = dict(scope_row) if scope_row is not None else {"id": snapshot.get("scope_id")}

    def _hit_public(hit: Dict[str, Any]) -> Dict[str, Any]:
        values = hit.get("values") or {}
        return {
            "row_id": hit.get("row_id"),
            "src_row": hit.get("src_row"),
            "entity": hit.get("entity"),
            "campaign_id": hit.get("campaign_id"),
            "group_id": hit.get("group_id"),
            "target_id": hit.get("target_id"),
            "term": hit.get("term") or hit.get("raw_term"),
            "raw_term": hit.get("raw_term"),
            "match_type": hit.get("match_type"),
            "state": hit.get("state"),
            "bid_u": hit.get("bid_u"),
            "rule_id": hit.get("rule_id"),
            "rule_name": hit.get("rule_name"),
            "action": hit.get("action"),
            "action_label": hit.get("action_label"),
            "proposed": hit.get("proposed"),
            "why": hit.get("why"),
            "conditions": hit.get("conditions") or [],
            "other_hits": hit.get("other_hits") or [],
            "metrics": {
                key: values.get(key)
                for key in ("impressions", "clicks", "orders", "spend", "sales", "ctr", "cvr", "acos", "cpc")
            },
        }

    draft_hits = [_hit_public(h) for h in (draft_eval.get("hits") or [])]
    base_hits = [_hit_public(h) for h in (base_eval.get("hits") or [])]
    return {
        "ruleset": {
            "id": current.get("id"),
            "owner": current.get("owner"),
            "ver": current.get("ver"),
            "state": current.get("state"),
            "name": current.get("name"),
            "enabled": current.get("enabled"),
            "rules_enabled": current.get("enabled"),
        },
        "base_ruleset": (
            {
                "id": base.get("id"),
                "owner": base.get("owner"),
                "ver": base.get("ver"),
                "state": base.get("state"),
                "name": base.get("name"),
                "enabled": base.get("enabled"),
            }
            if base
            else None
        ),
        "scope": {"scope_id": scope_info.get("id"), "product": scope_info.get("product"), "store": scope_info.get("store"), "market": scope_info.get("market")},
        "snapshot": _snapshot_public(snapshot),
        "rules_enabled": bool(current.get("enabled")),
        "summary": {
            **diff["counts"],
            "protected_rows": len(draft_eval.get("protected") or []),
            "skipped_rows": len(draft_eval.get("skipped") or []),
            "observation_count": len(draft_eval.get("observations") or []),
            "base_observation_count": len(base_eval.get("observations") or []),
        },
        "base": {"hits": base_hits, "observations": base_eval.get("observations") or []},
        "draft": {"hits": draft_hits, "observations": draft_eval.get("observations") or []},
        "rows": draft_hits,
        "added": diff["added"],
        "removed": diff["removed"],
        "action_changed": diff["action_changed"],
        "protected": draft_eval.get("protected") or [],
        "skipped": draft_eval.get("skipped") or [],
        "observations": draft_eval.get("observations") or [],
        "base_observations": base_eval.get("observations") or [],
        "published": current.get("state") == "published",
        "note": "试算只读：不发布版本、不覆盖草稿、不写导出记录。",
    }


__all__ = [
    "serialize_ruleset",
    "get_ruleset",
    "list_rulesets",
    "latest_published",
    "effective_ruleset",
    "is_ruleset_active_for_export",
    "create_ruleset",
    "patch_ruleset",
    "publish_ruleset",
    "set_global_rules_enabled",
    "import_config",
    "import_default_template",
    "export_config",
    "simulate_ruleset",
]
