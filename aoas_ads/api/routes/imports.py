# -*- coding: utf-8 -*-
"""导入预览、确认、预览修订与任务状态接口（Caiwei）。"""

from __future__ import annotations

import shutil
from pathlib import Path

from ...imports import commit, common, preview as preview_mod
from ...jobs import JobCancelled
from ..errors import ApiError


def register(router):
    @router.post("/api/v1/imports/preview")
    def imports_preview(ctx, req):
        from ..app import Response

        form = req.form()
        upload = form.get_file("file")
        if upload is None:
            raise ApiError(
                400,
                "FILE_REQUIRED",
                "上传请求中缺少文件（字段名应为 file）。",
                "请重新选择要导入的 .xlsx 报表文件后上传。",
                field="file",
            )
        filename = common.sanitize_filename(upload.filename or "upload.xlsx")
        suffix = Path(filename).suffix.lower()
        if suffix != ".xlsx":
            raise ApiError(
                400,
                "UNSUPPORTED_FILE_TYPE",
                "仅支持 .xlsx 格式的报表文件（当前扩展名与要求不符）。",
                "请在 Excel/WPS 中将文件另存为 .xlsx 后重新上传。",
                field="file",
                value=filename,
            )
        if upload.size_bytes <= 0:
            raise ApiError(
                400,
                "EMPTY_FILE",
                "上传的文件内容为空。",
                "请选择有效的 .xlsx 报表文件后重试。",
                field="file",
            )
        kind = (form.fields.get("kind") or "auto").strip().lower()
        if kind not in ("ads", "sif", "auto"):
            raise ApiError(
                400,
                "BAD_REQUEST",
                "kind 只能是 ads、sif 或 auto。",
                "请检查上传表单中的 kind 字段。",
                field="kind",
                value=kind,
            )
        fields = dict(form.fields)
        fields["filename"] = filename
        fields.pop("kind", None)
        preview_id = common.new_id("P")
        preview_mod.create_preview_storage(ctx.config, preview_id, filename, upload.data)
        config = ctx.config
        clock = ctx.clock

        def _job(jctx):
            preview_mod.update_state(
                config, preview_id, lambda s: s.__setitem__("job_id", jctx.job_id)
            )
            jctx.set_stage("reading")

            def _cancel_check():
                jctx.check_cancelled()

            try:
                jctx.check_cancelled()
                jctx.set_stage("parsing")
                result = preview_mod.parse_preview_job(
                    config, clock, preview_id, kind, fields, cancel_check=_cancel_check
                )
                jctx.set_stage("validating")
                jctx.check_cancelled()
                jctx.set_progress(int(result.get("data_rows") or 0), total=None)
                jctx.set_stage("done")
                return preview_id
            except JobCancelled:
                directory = preview_mod.preview_dir(config, preview_id)
                shutil.rmtree(directory, ignore_errors=True)
                raise
            except BaseException:
                directory = preview_mod.preview_dir(config, preview_id)
                shutil.rmtree(directory, ignore_errors=True)
                raise

        job_id = ctx.jobs.submit(
            commit.JOB_KIND_PREVIEW,
            _job,
            payload={"preview_id": preview_id, "kind": kind},
            total=None,
            cancellable=True,
        )
        preview_mod.update_state(config, preview_id, lambda s: s.__setitem__("job_id", job_id))
        return Response.json({"job_id": job_id, "preview_id": preview_id}, status=202)

    @router.get("/api/v1/jobs/{job_id}")
    def jobs_get(ctx, req, job_id: str):
        job = ctx.jobs.get(job_id) if ctx.jobs is not None else None
        if job is None:
            raise ApiError(404, "JOB_NOT_FOUND", "任务不存在。", "请确认任务编号是否正确，或刷新任务列表。")
        return job

    @router.get("/api/v1/previews/{preview_id}")
    def previews_get(ctx, req, preview_id: str):
        preview = preview_mod.load_preview(ctx.config, preview_id)
        if preview is None:
            raise ApiError(404, "PREVIEW_NOT_FOUND", "预览不存在或已取消。", "请重新上传文件进行预览。")
        return preview_mod.public_view(preview)

    @router.patch("/api/v1/previews/{preview_id}")
    def previews_patch(ctx, req, preview_id: str):
        body = req.json_or_empty()
        conn = ctx.open_db()
        try:
            return preview_mod.patch_preview(ctx.config, conn, preview_id, body, ctx.clock)
        finally:
            conn.close()

    @router.post("/api/v1/previews/{preview_id}/confirm")
    def previews_confirm(ctx, req, preview_id: str):
        from ..app import Response

        body = req.json_or_empty()
        result = commit.confirm_preview(ctx, preview_id, body)
        return Response.json(result, status=202)

    @router.post("/api/v1/previews/{preview_id}/cancel")
    def previews_cancel(ctx, req, preview_id: str):
        # 取消接口不依赖请求体，但必须消费 Content-Length 声明的字节（空 body 或 "{}" 均兼容），
        # 否则残留的 "{}" 会污染同一 HTTP/1.1 keep-alive 连接上的下一个请求（被解析成 "{}GET"）。
        _ = req.body
        return preview_mod.cancel_preview(ctx.config, preview_id, ctx.jobs)
