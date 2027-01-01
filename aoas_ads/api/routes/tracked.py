# -*- coding: utf-8 -*-
"""重点词与人工标签接口（Zhishu / T3）。

- GET  /api/v1/tracked            重点词列表（含停用项）
- PUT  /api/v1/tracked            按 (scope_id, term, tag) 新增/更新/停用
- POST /api/v1/tracked/import     名单导入（.xlsx/.csv/.txt）
- GET  /api/v1/tracked/export     当前重点词清单导出（csv|xlsx）
"""

from __future__ import annotations

from urllib.parse import quote

from ..app import Response
from ..errors import ApiError
from ...queries import tracked as tracked_service


def register(router):
    @router.get("/api/v1/tracked")
    def tracked_list(ctx, req):
        scope_id = req.query_one("scope_id")
        include_disabled = req.query_one("include_disabled")
        if include_disabled is None or str(include_disabled).strip() == "":
            include_disabled_bool = True
        else:
            text = str(include_disabled).strip().lower()
            if text in ("true", "1", "yes", "是"):
                include_disabled_bool = True
            elif text in ("false", "0", "no", "否"):
                include_disabled_bool = False
            else:
                raise ApiError(
                    400,
                    "BAD_REQUEST",
                    "include_disabled 只能是 true 或 false。",
                    "请检查 include_disabled 参数。",
                    field="include_disabled",
                    value=str(include_disabled),
                )
        conn = ctx.open_db(read_only=True)
        try:
            return tracked_service.list_tracked(conn, scope_id, include_disabled=include_disabled_bool)
        finally:
            conn.close()

    @router.put("/api/v1/tracked")
    def tracked_put(ctx, req):
        body = req.json()
        return tracked_service.upsert_tracked(ctx, body)

    @router.post("/api/v1/tracked/import")
    def tracked_import(ctx, req):
        form = req.form()
        scope_id = form.fields.get("scope_id") or req.query_one("scope_id")
        tag = form.fields.get("tag") or req.query_one("tag")
        file = form.get_file("file")
        if file is None:
            raise ApiError(400, "FILE_REQUIRED", "缺少上传文件。", "请选择重点词名单（.xlsx/.csv/.txt）后重试。", field="file")
        return tracked_service.import_tracked(
            ctx,
            scope_id=scope_id,
            filename=file.filename,
            data=file.data,
            tag=tag,
        )

    @router.get("/api/v1/tracked/export")
    def tracked_export(ctx, req):
        scope_id = req.query_one("scope_id")
        fmt = req.query_one("format") or "csv"
        filename, content_type, content = tracked_service.export_tracked(ctx, scope_id=scope_id, fmt=fmt)
        disposition = "attachment; filename*=UTF-8''" + quote(filename)
        return Response(
            status=200,
            body=content,
            content_type=content_type,
            headers={"Content-Disposition": disposition},
        )
