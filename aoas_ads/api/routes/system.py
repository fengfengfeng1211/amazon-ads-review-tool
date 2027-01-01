# -*- coding: utf-8 -*-
"""退出、备份与恢复接口（Panshi 基础 + Xingzhou T9 完整备份恢复）。"""

from __future__ import annotations

from ...db.backup import create_backup, list_backups
from ...db.restore import RestoreError, confirm_restore, preview_restore
from ..errors import ApiError


def _raise_api(exc: RestoreError) -> None:
    raise ApiError(exc.status, exc.code, exc.message, exc.hint, **exc.extra)


def register(router):
    @router.post("/api/v1/shutdown")
    def shutdown(ctx, req):
        # 先应答（202），响应发送完成后再优雅停止服务（不杀其他 Python 进程）。
        from ..app import Response

        return Response.json({"ok": True}, status=202, after_send=ctx.app.request_shutdown)

    @router.post("/api/v1/backups")
    def backups_create(ctx, req):
        body = req.json_or_empty()
        note = body.get("note", "")
        if note is None:
            note = ""
        if not isinstance(note, str):
            raise ApiError(400, "BAD_REQUEST", "备份备注必须是文本。", "请把 note 改为文本或留空。", field="note")
        full = body.get("full", False)
        if full is None:
            full = False
        if not isinstance(full, bool):
            raise ApiError(400, "BAD_REQUEST", "备份类型参数 full 必须是布尔值。", "请把 full 改为 true 或 false。", field="full")
        result = create_backup(ctx.config, note=note, clock=ctx.clock, full=full)
        from ..app import Response

        return Response.json(result, status=201)

    @router.get("/api/v1/backups")
    def backups_list(ctx, req):
        items = list_backups(ctx.config)
        return {
            "items": items,
            "total": len(items),
            "backups_dir": str(ctx.config.backups_dir),
            "full_backup_supported": True,
            "restore_supported": True,
        }

    @router.post("/api/v1/restore/preview")
    def restore_preview(ctx, req):
        body = req.json()
        backup_id = body.get("backup_id")
        file_name = body.get("file_name")
        if not isinstance(backup_id, str) or not backup_id.strip():
            raise ApiError(
                400,
                "INVALID_BACKUP_REF",
                "未提供备份编号。",
                "请在请求体提供 backup_id（受管备份编号，形如 BK-...）。",
                field="backup_id",
            )
        if file_name is not None and not isinstance(file_name, str):
            raise ApiError(400, "INVALID_BACKUP_REF", "备份文件名必须是文本。", "请省略 file_name 或传文本。", field="file_name")
        try:
            return preview_restore(ctx.config, backup_id=backup_id, file_name=file_name, clock=ctx.clock)
        except RestoreError as exc:
            _raise_api(exc)

    @router.post("/api/v1/restore/confirm")
    def restore_confirm(ctx, req):
        body = req.json()
        backup_id = body.get("backup_id")
        preview_id = body.get("preview_id")
        confirm = body.get("confirm")
        file_name = body.get("file_name")
        if confirm is not True:
            raise ApiError(
                400,
                "RESTORE_NEEDS_CONFIRM",
                "恢复操作需要显式确认。",
                "请先调用 /api/v1/restore/preview 核对内容，再提交 confirm=true 确认恢复。",
                field="confirm",
            )
        if not isinstance(backup_id, str) or not backup_id.strip():
            raise ApiError(400, "INVALID_BACKUP_REF", "未提供备份编号。", "请在请求体提供 backup_id。", field="backup_id")
        if not isinstance(preview_id, str) or not preview_id.strip():
            raise ApiError(409, "RESTORE_PREVIEW_STALE", "缺少恢复预览编号。", "请先预览再确认恢复。", field="preview_id")
        if file_name is not None and not isinstance(file_name, str):
            raise ApiError(400, "INVALID_BACKUP_REF", "备份文件名必须是文本。", "请省略 file_name 或传文本。", field="file_name")
        try:
            return confirm_restore(
                ctx.config,
                preview_id=preview_id,
                backup_id=backup_id,
                confirm=confirm,
                file_name=file_name,
                clock=ctx.clock,
                jobs=ctx.jobs,
            )
        except RestoreError as exc:
            _raise_api(exc)
