# -*- coding: utf-8 -*-
"""批次列表、撤销影响预览与撤销（含旧版本恢复、幂等与状态机）。

规则（契约 01 §3、契约 02 §5）：
- 撤销仅能撤销已确认批次；批次置 revoked，其快照全部 active=0。
- 若撤销的是当前生效版本，自动恢复同键下“最近未撤销已确认且曾生效过”的旧版本为 active=1；
  “另存为非生效”的批次从未生效过，永远不会被自动启用。
- 撤销历史/非生效批次不影响更晚有效批次。
- 同一批次第二次撤销（不同幂等键）返回 409 batch_already_revoked，不再回退。
- 撤销不改原件 blob；事件写入 event 表记录类型/时间/批次/范围/结果。
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from ..api.errors import ApiError
from ..db.connection import transaction
from . import commit, common


def _parse_mapping(batch_row) -> Dict[str, Any]:
    try:
        return json.loads(batch_row["mapping_json"] or "{}")
    except (ValueError, TypeError):
        return {}


def _snapshot_dict(row, *, product: Optional[str] = None, scope_extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    item = {
        "id": row["id"],
        "batch_id": row["batch_id"],
        "scope_id": row["scope_id"],
        "series": row["series"],
        "start_day": row["start_day"],
        "end_day": row["end_day"],
        "days": row["days"],
        "attribution": row["attribution"],
        "coverage": row["coverage"],
        "revision": row["revision"],
        "active": bool(row["active"]),
        "created_at": row["created_at"] if "created_at" in row.keys() else "",
    }
    if product is not None:
        item["product"] = product
    if scope_extra:
        item.update(scope_extra)
    return item


def _batch_snapshots(conn, batch_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT s.*, sc.product AS product, sc.store AS store, sc.market AS market "
        "FROM snapshot s JOIN scope sc ON sc.id = s.scope_id WHERE s.batch_id = ? "
        "ORDER BY s.scope_id, s.start_day, s.id",
        (batch_id,),
    ).fetchall()
    return [
        _snapshot_dict(
            row,
            product=row["product"],
            scope_extra={"store": row["store"], "market": row["market"]},
        )
        for row in rows
    ]


def serialize_batch(conn, row) -> Dict[str, Any]:
    batch_id = row["id"]
    snapshots = _batch_snapshots(conn, batch_id)
    affected_scopes: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for snap in snapshots:
        sid = snap["scope_id"]
        if sid in seen:
            continue
        seen.add(sid)
        affected_scopes.append(
            {
                "scope_id": sid,
                "product": snap.get("product"),
                "store": snap.get("store"),
                "market": snap.get("market"),
            }
        )
    mapping = _parse_mapping(row)
    return {
        "id": batch_id,
        "kind": row["kind"],
        "file_name": row["logical_name"],
        "file_hash": row["file_hash"],
        "blob_key": row["blob_key"],
        "imported_at": row["imported_at"],
        "state": row["state"],
        "row_count": row["row_count"],
        "parser_ver": row["parser_ver"],
        "mapping_version": mapping.get("mapping_version") or common.MAPPING_VERSION,
        "mapping": {
            "mapping_version": mapping.get("mapping_version") or common.MAPPING_VERSION,
            "sheet_name": mapping.get("sheet_name"),
            "header_fingerprint": mapping.get("header_fingerprint"),
            "date_source": mapping.get("date_source"),
            "day_range": mapping.get("day_range"),
            "target": mapping.get("target"),
            "coverage": mapping.get("coverage"),
            "product_mapping": mapping.get("product_mapping") or {},
            "corrections": mapping.get("corrections") or [],
            "product_conflicts": mapping.get("product_conflicts") or [],
            "commit_choice": mapping.get("commit_choice"),
        },
        "affected_scopes": affected_scopes,
        "snapshots": snapshots,
        "duplicate_of": row["duplicate_of"],
        "revoked_at": row["revoked_at"],
        "idempotency_key": row["idempotency_key"],
    }


def list_batches(conn, *, kind: Optional[str] = None, product: Optional[str] = None, state: Optional[str] = None) -> List[Dict[str, Any]]:
    sql = "SELECT b.* FROM batch b WHERE 1=1"
    params: List[Any] = []
    if kind:
        sql += " AND b.kind = ?"
        params.append(kind)
    if state:
        sql += " AND b.state = ?"
        params.append(state)
    if product:
        sql += (
            " AND EXISTS (SELECT 1 FROM snapshot s JOIN scope sc ON sc.id = s.scope_id "
            "WHERE s.batch_id = b.id AND sc.product = ?)"
        )
        params.append(product)
    sql += " ORDER BY b.imported_at DESC, b.id DESC"
    rows = conn.execute(sql, params).fetchall()
    return [serialize_batch(conn, row) for row in rows]


def get_batch(conn, batch_id: str):
    row = conn.execute("SELECT * FROM batch WHERE id = ?", (batch_id,)).fetchone()
    if row is None:
        raise ApiError(404, "BATCH_NOT_FOUND", "批次不存在。", "请刷新批次列表后重试。")
    return row


def _ever_active_ids(conn) -> Set[str]:
    """从事件记录中收集曾经生效过的快照 ID（用于恢复最近旧版本，不启用从未生效的另存版本）。"""
    ids: Set[str] = set()
    rows = conn.execute("SELECT kind, detail_json FROM event WHERE kind IN ('import_confirm', 'batch_revoke')").fetchall()
    for row in rows:
        try:
            detail = json.loads(row["detail_json"] or "{}")
        except (ValueError, TypeError):
            continue
        for key in ("active_snapshots", "restored_snapshots"):
            for sid in detail.get(key) or []:
                if sid:
                    ids.add(str(sid))
    for row in conn.execute("SELECT id FROM snapshot WHERE active = 1").fetchall():
        ids.add(str(row["id"]))
    return ids


def _snapshots_by_key(conn, snap_row) -> List[Any]:
    return conn.execute(
        "SELECT s.*, b.state AS batch_state, b.imported_at AS batch_imported_at, sc.product AS product "
        "FROM snapshot s JOIN batch b ON b.id = s.batch_id JOIN scope sc ON sc.id = s.scope_id "
        "WHERE s.scope_id = ? AND s.series = ? AND s.start_day = ? AND s.end_day = ? AND s.attribution = ? "
        "AND s.coverage = ? AND b.state != 'revoked' AND s.id != ? "
        "ORDER BY s.revision DESC, s.created_at DESC, s.id DESC",
        (
            snap_row["scope_id"],
            snap_row["series"],
            snap_row["start_day"],
            snap_row["end_day"],
            snap_row["attribution"],
            snap_row["coverage"],
            snap_row["id"],
        ),
    ).fetchall()


def compute_impact(conn, batch_id: str) -> Dict[str, Any]:
    row = get_batch(conn, batch_id)
    snapshot_rows = conn.execute(
        "SELECT s.*, sc.product AS product FROM snapshot s JOIN scope sc ON sc.id = s.scope_id "
        "WHERE s.batch_id = ? ORDER BY s.scope_id, s.start_day, s.id",
        (batch_id,),
    ).fetchall()
    warnings: List[Dict[str, Any]] = []
    products: Set[str] = set()
    days: Set[str] = set()
    if row["state"] == "revoked":
        warnings.append(
            common.make_issue("BATCH_ALREADY_REVOKED", "该批次已撤销，不会再次影响当前数据。", "如需重新导入，请重新上传文件预览确认。")
        )
        return {
            "batch_id": batch_id,
            "state": row["state"],
            "will_revoke": [],
            "restores": [],
            "affected": {"products": [], "days": [], "exports": []},
            "warnings": warnings,
        }
    will_revoke: List[Dict[str, Any]] = []
    restores: List[Dict[str, Any]] = []
    ever_active = _ever_active_ids(conn) if row["state"] == "active" else set()
    for snap in snapshot_rows:
        products.add(snap["product"])
        days.update(_expand_days(snap["start_day"], snap["end_day"]))
        if snap["active"] == 1:
            will_revoke.append(_snapshot_dict(snap, product=snap["product"]))
            candidates = _snapshots_by_key(conn, snap)
            chosen = None
            for cand in candidates:
                if cand["batch_state"] == "revoked":
                    continue
                if cand["id"] in ever_active:
                    chosen = cand
                    break
            if chosen is not None:
                restores.append(
                    {
                        "snapshot_id": chosen["id"],
                        "batch_id": chosen["batch_id"],
                        "scope_id": chosen["scope_id"],
                        "series": chosen["series"],
                        "start_day": chosen["start_day"],
                        "end_day": chosen["end_day"],
                        "days": chosen["days"],
                        "revision": chosen["revision"],
                        "product": chosen["product"],
                        "coverage": chosen["coverage"],
                        "attribution": chosen["attribution"],
                    }
                )
            else:
                warnings.append(
                    common.make_issue(
                        "NO_PREVIOUS_VERSION",
                        f"窗口 {snap['start_day']}~{snap['end_day']}（产品 {snap['product']}）没有可恢复的未撤销旧版本，撤销后该窗口暂无生效数据。",
                        "如需恢复数据，请重新导入对应报表并确认。",
                        scope_id=snap["scope_id"],
                        product=snap["product"],
                    )
                )
    if len(products) > 1:
        warnings.append(
            common.make_issue(
                "MULTI_PRODUCT_REVOKE",
                "该批次影响多个产品/范围，请确认影响列表后再撤销。",
                "请核对将失活与将恢复的快照列表。",
                products=sorted(products),
            )
        )
    return {
        "batch_id": batch_id,
        "state": row["state"],
        "will_revoke": will_revoke,
        "restores": restores,
        "affected": {"products": sorted(products), "days": sorted(days), "exports": []},
        "warnings": warnings,
    }


def _expand_days(start_day: str, end_day: str) -> List[str]:
    try:
        start = date.fromisoformat(start_day)
        end = date.fromisoformat(end_day)
    except ValueError:
        return [start_day, end_day]
    out: List[str] = []
    cur = start
    while cur <= end and len(out) < 400:
        out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def revoke_batch(ctx, batch_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    confirm_flag = body.get("confirm")
    if confirm_flag is not True:
        raise ApiError(
            409,
            "CONFIRM_REQUIRED",
            "撤销批次前需先查看影响预览并明确确认。",
            "请先调用影响预览接口，确认后在请求体中携带 confirm=true。",
            field="confirm",
        )
    idempotency_key = body.get("idempotency_key")
    if idempotency_key is not None:
        idempotency_key = str(idempotency_key).strip() or None
        if idempotency_key and len(idempotency_key) > 200:
            raise ApiError(400, "BAD_REQUEST", "idempotency_key 过长。", "请使用不超过 200 字符的幂等键。", field="idempotency_key")
    conn = ctx.open_db()
    try:
        with transaction(conn):
            row = get_batch(conn, batch_id)
            if row["state"] == "revoked":
                # 幂等重放：同一幂等键返回首次撤销结果；其他情况 409
                if idempotency_key:
                    replay = _find_revoke_event(conn, batch_id, idempotency_key)
                    if replay is not None:
                        return {
                            "batch": serialize_batch(conn, row),
                            "impact": replay.get("impact") or compute_impact(conn, batch_id),
                            "revoked": True,
                            "idempotent": True,
                        }
                raise ApiError(
                    409,
                    "batch_already_revoked",
                    "该批次已撤销，不能重复撤销，数据不会再次回退。",
                    "请刷新批次列表查看当前生效版本。",
                )
            now = ctx.clock()
            impact = compute_impact(conn, batch_id)
            revoke_snapshots = conn.execute(
                "SELECT s.*, sc.product AS product FROM snapshot s JOIN scope sc ON sc.id = s.scope_id WHERE s.batch_id = ?",
                (batch_id,),
            ).fetchall()
            revoked_ids: List[str] = []
            restored_ids: List[str] = []
            affected_scopes: Dict[str, str] = {}
            for snap in revoke_snapshots:
                affected_scopes[snap["scope_id"]] = snap["product"]
                if snap["active"] == 1:
                    revoked_ids.append(snap["id"])
                conn.execute("UPDATE snapshot SET active = 0 WHERE id = ?", (snap["id"],))
            for restore in impact.get("restores") or []:
                conn.execute("UPDATE snapshot SET active = 1 WHERE id = ?", (restore["snapshot_id"],))
                restored_ids.append(restore["snapshot_id"])
                old_batch = conn.execute("SELECT id, state FROM batch WHERE id = ?", (restore["batch_id"],)).fetchone()
                if old_batch is not None and old_batch["state"] != "revoked" and old_batch["state"] != "active":
                    conn.execute("UPDATE batch SET state = 'active' WHERE id = ?", (old_batch["id"],))
            conn.execute("UPDATE batch SET state = 'revoked', revoked_at = ? WHERE id = ?", (now, batch_id))
            # 批次自身 snapshots 已全部 inactive，batch.state=revoked；其它批次状态不变
            event_detail = {
                "batch_id": batch_id,
                "idempotency_key": idempotency_key,
                "revoked_snapshots": revoked_ids,
                "restored_snapshots": restored_ids,
                "impact": impact,
                "file_hash": row["file_hash"],
                "kind": row["kind"],
                "file_name": row["logical_name"],
            }
            if affected_scopes:
                for scope_id, product in affected_scopes.items():
                    detail = dict(event_detail)
                    detail["product"] = product
                    commit._write_event(conn, scope_id=scope_id, at=now, kind="batch_revoke", detail=detail)
            else:
                commit._write_event(conn, scope_id=None, at=now, kind="batch_revoke", detail=event_detail)
        updated = get_batch(conn, batch_id)
        return {
            "batch": serialize_batch(conn, updated),
            "impact": impact,
            "revoked": True,
            "idempotent": False,
        }
    finally:
        conn.close()


def _find_revoke_event(conn, batch_id: str, idempotency_key: str) -> Optional[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT detail_json FROM event WHERE kind = 'batch_revoke' ORDER BY at DESC, id DESC"
    ).fetchall()
    for row in rows:
        try:
            detail = json.loads(row["detail_json"] or "{}")
        except (ValueError, TypeError):
            continue
        if detail.get("batch_id") == batch_id and detail.get("idempotency_key") == idempotency_key:
            return detail
    return None


__all__ = [
    "serialize_batch",
    "list_batches",
    "get_batch",
    "compute_impact",
    "revoke_batch",
]
