# -*- coding: utf-8 -*-
"""批次列表、撤销影响预览与撤销接口（Caiwei）。"""

from __future__ import annotations

from ...imports import batches as batches_service
from ..errors import ApiError


def register(router):
    @router.get("/api/v1/batches")
    def batches_list(ctx, req):
        kind = (req.query_one("kind") or "").strip() or None
        state = (req.query_one("state") or "").strip() or None
        product = (req.query_one("product") or "").strip() or None
        if kind and kind not in ("ads", "sif"):
            raise ApiError(400, "BAD_REQUEST", "kind 只能是 ads 或 sif。", "请检查查询参数 kind。", field="kind")
        if state and state not in ("active", "inactive", "revoked"):
            raise ApiError(
                400, "BAD_REQUEST", "state 只能是 active、inactive 或 revoked。", "请检查查询参数 state。", field="state"
            )
        conn = ctx.open_db(read_only=True)
        try:
            items = batches_service.list_batches(conn, kind=kind, product=product, state=state)
        finally:
            conn.close()
        return {"items": items, "total": len(items)}

    @router.get("/api/v1/batches/{batch_id}/impact")
    def batches_impact(ctx, req, batch_id: str):
        conn = ctx.open_db(read_only=True)
        try:
            return batches_service.compute_impact(conn, batch_id)
        finally:
            conn.close()

    @router.post("/api/v1/batches/{batch_id}/revoke")
    def batches_revoke(ctx, req, batch_id: str):
        body = req.json_or_empty()
        return batches_service.revoke_batch(ctx, batch_id, body)
