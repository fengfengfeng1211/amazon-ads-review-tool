# -*- coding: utf-8 -*-
"""人工复核草稿与导出前预览接口（Zhichi / T6）。

路径（契约 03 §8 / 需求说明 §5.2）：
- POST /api/v1/reviews
- GET /api/v1/reviews/{id}
- PATCH /api/v1/reviews/{id}/rows
- POST /api/v1/reviews/{id}/preview
"""

from __future__ import annotations

from ...review import service as review_service


def _params(req):
    return {key: (values[-1] if values else "") for key, values in req.query.items()}


def register(router):
    @router.post("/api/v1/reviews")
    def reviews_create(ctx, req):
        body = req.json_or_empty()
        conn = ctx.open_db()
        try:
            return review_service.create_review(ctx, conn, body)
        finally:
            conn.close()

    @router.get("/api/v1/reviews/{review_id}")
    def reviews_get(ctx, req, review_id: str):
        filters = _params(req)
        conn = ctx.open_db(read_only=True)
        try:
            return review_service.get_review(ctx, conn, review_id, filters)
        finally:
            conn.close()

    @router.patch("/api/v1/reviews/{review_id}/rows")
    def reviews_patch_rows(ctx, req, review_id: str):
        body = req.json_or_empty()
        conn = ctx.open_db()
        try:
            return review_service.patch_review_rows(ctx, conn, review_id, body)
        finally:
            conn.close()

    @router.post("/api/v1/reviews/{review_id}/preview")
    def reviews_preview(ctx, req, review_id: str):
        # preview 只读；兼容空 body 与 JSON body
        _ = req.json_or_empty()
        conn = ctx.open_db(read_only=True)
        try:
            result = review_service.build_preview(conn, review_id, require_exportable=True)
        finally:
            conn.close()
        result.pop("_changes", None)
        result.pop("_rows", None)
        return result
