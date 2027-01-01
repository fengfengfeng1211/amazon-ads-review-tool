# -*- coding: utf-8 -*-
"""导出、导出历史、下载与执行回检接口（Zhichi / T6）。

路径（契约 03 §8 / 需求说明 §5.2）：
- POST /api/v1/exports（确认预览摘要 + 幂等键 → 任务）
- GET /api/v1/exports、GET /api/v1/exports/{id}
- GET /api/v1/exports/{id}/download
- POST /api/v1/exports/{id}/submit（标记用户已提交）
- GET /api/v1/exports/{id}/checks
- POST /api/v1/exports/{id}/checks/evidence
- POST /api/v1/exports/{id}/checks/evidence/{evidence_ref}/revoke
"""

from __future__ import annotations

from urllib.parse import quote

from ...export import service as export_service
from ...imports import common as import_common


def _params(req):
    return {key: (values[-1] if values else "") for key, values in req.query.items()}


def register(router):
    @router.post("/api/v1/exports")
    def exports_create(ctx, req):
        from ..app import Response

        body = req.json_or_empty()
        conn = ctx.open_db()
        try:
            result = export_service.create_export(ctx, conn, body)
        finally:
            conn.close()
        return Response.json(result, status=202 if result.get("job_id") else 200)

    @router.get("/api/v1/exports")
    def exports_list(ctx, req):
        filters = _params(req)
        conn = ctx.open_db(read_only=True)
        try:
            return export_service.list_exports(conn, filters)
        finally:
            conn.close()

    @router.get("/api/v1/exports/{export_id}")
    def exports_get(ctx, req, export_id: str):
        conn = ctx.open_db(read_only=True)
        try:
            return export_service.get_export(conn, export_id, config=ctx.config)
        finally:
            conn.close()

    @router.get("/api/v1/exports/{export_id}/download")
    def exports_download(ctx, req, export_id: str):
        from ..app import Response

        conn = ctx.open_db(read_only=True)
        try:
            data, info = export_service.download_export(ctx, conn, export_id)
        finally:
            conn.close()
        filename = import_common.sanitize_filename(info.get("file_name") or f"{export_id}.xlsx")
        # 中文文件名按 RFC 5987 编码，兼容本机浏览器
        disposition = f"attachment; filename=\"{export_id}.xlsx\"; filename*=UTF-8''{quote(filename)}"
        headers = {
            "Content-Disposition": disposition,
            "X-AOAS-File-SHA256": info.get("file_sha256") or "",
            "X-AOAS-Export-Id": export_id,
        }
        return Response(
            status=200,
            body=data,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers=headers,
        )

    @router.post("/api/v1/exports/{export_id}/submit")
    def exports_submit(ctx, req, export_id: str):
        body = req.json_or_empty()
        conn = ctx.open_db()
        try:
            return export_service.mark_submitted(ctx, conn, export_id, body)
        finally:
            conn.close()

    @router.get("/api/v1/exports/{export_id}/checks")
    def exports_checks(ctx, req, export_id: str):
        conn = ctx.open_db(read_only=True)
        try:
            return export_service.compute_checks(conn, export_id)
        finally:
            conn.close()

    @router.post("/api/v1/exports/{export_id}/checks/evidence")
    def exports_evidence(ctx, req, export_id: str):
        body = req.json_or_empty()
        conn = ctx.open_db()
        try:
            return export_service.record_evidence(ctx, conn, export_id, body)
        finally:
            conn.close()

    @router.post("/api/v1/exports/{export_id}/checks/evidence/{evidence_ref}/revoke")
    def exports_evidence_revoke(ctx, req, export_id: str, evidence_ref: str):
        body = req.json_or_empty()
        conn = ctx.open_db()
        try:
            return export_service.revoke_evidence(ctx, conn, export_id, evidence_ref, body)
        finally:
            conn.close()
