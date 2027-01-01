# -*- coding: utf-8 -*-
"""规则配置、版本、试算与旧 config.xlsx 导入导出接口（Zhichi / T6）。

路径（契约 03 §8 / 需求说明 §5.2）：
- GET/POST /api/v1/rulesets
- GET/PATCH /api/v1/rulesets/{id}
- POST /api/v1/rulesets/{id}/simulate
- POST /api/v1/rulesets/{id}/publish
- POST /api/v1/config/import
- GET /api/v1/config/export
"""

from __future__ import annotations

import json
from pathlib import Path

from ...imports import common as import_common
from ...rules import service as rules_service
from ...rules.constants import OWNER_COMMON
from ..errors import ApiError


def _truthy(value, default=False):
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes", "是", "on")


def register(router):
    @router.get("/api/v1/rulesets")
    def rulesets_list(ctx, req):
        owner = req.query_one("owner")
        state = req.query_one("state")
        conn = ctx.open_db(read_only=True)
        try:
            result = rules_service.list_rulesets(conn, owner=owner, state=state)
            conn2 = ctx.open_db(read_only=True)
            try:
                effective, source = rules_service.effective_ruleset(conn2, owner if owner and owner != OWNER_COMMON else None)
            finally:
                conn2.close()
            result["effective"] = {"ruleset": effective, "source": source}
            return result
        finally:
            conn.close()

    @router.post("/api/v1/rulesets")
    def rulesets_create(ctx, req):
        body = req.json_or_empty()
        conn = ctx.open_db()
        try:
            result = rules_service.create_ruleset(ctx, conn, body)
            return result
        finally:
            conn.close()

    @router.post("/api/v1/rulesets/global-switch")
    def rulesets_global_switch(ctx, req):
        body = req.json_or_empty()
        conn = ctx.open_db()
        try:
            return rules_service.set_global_rules_enabled(ctx, conn, body)
        finally:
            conn.close()

    @router.get("/api/v1/rulesets/{ruleset_id}")
    def rulesets_get(ctx, req, ruleset_id: str):
        conn = ctx.open_db(read_only=True)
        try:
            return rules_service.get_ruleset(conn, ruleset_id)
        finally:
            conn.close()

    @router.patch("/api/v1/rulesets/{ruleset_id}")
    def rulesets_patch(ctx, req, ruleset_id: str):
        body = req.json_or_empty()
        conn = ctx.open_db()
        try:
            return rules_service.patch_ruleset(ctx, conn, ruleset_id, body)
        finally:
            conn.close()

    @router.post("/api/v1/rulesets/{ruleset_id}/simulate")
    def rulesets_simulate(ctx, req, ruleset_id: str):
        body = req.json_or_empty()
        conn = ctx.open_db(read_only=True)
        try:
            return rules_service.simulate_ruleset(conn, ruleset_id, body)
        finally:
            conn.close()

    @router.post("/api/v1/rulesets/{ruleset_id}/publish")
    def rulesets_publish(ctx, req, ruleset_id: str):
        body = req.json_or_empty()
        conn = ctx.open_db()
        try:
            return rules_service.publish_ruleset(ctx, conn, ruleset_id, body)
        finally:
            conn.close()

    @router.post("/api/v1/config/import")
    def config_import(ctx, req):
        content_type = (req.header("Content-Type", "") or "").lower()
        owner = OWNER_COMMON
        name = None
        enabled = False
        default_template = False
        upload = None
        filename = "config.xlsx"
        if content_type.startswith("multipart/form-data") or content_type.startswith("application/x-www-form-urlencoded"):
            form = req.form()
            owner = (form.fields.get("owner") or OWNER_COMMON).strip() or OWNER_COMMON
            name = (form.fields.get("name") or "").strip() or None
            enabled = _truthy(form.fields.get("enabled"), False)
            template = (form.fields.get("template") or "").strip().lower()
            default_template = template in ("default", "default_template", "1", "true")
            upload = form.get_file("file")
            if upload is not None:
                filename = import_common.sanitize_filename(upload.filename or "config.xlsx")
        else:
            body = req.json_or_empty()
            owner = str(body.get("owner") or OWNER_COMMON).strip() or OWNER_COMMON
            name = (str(body.get("name")).strip() if body.get("name") else None)
            enabled = _truthy(body.get("enabled"), False)
            template = str(body.get("template") or "").strip().lower()
            default_template = template in ("default", "default_template", "1", "true") or bool(body.get("use_default_template"))

        conn = ctx.open_db()
        try:
            if default_template and upload is None:
                result = rules_service.import_default_template(ctx, conn, owner=owner, name=name, enabled=enabled)
                return result
            if upload is None:
                raise ApiError(
                    400,
                    "FILE_REQUIRED",
                    "上传请求中缺少 config.xlsx 文件（字段名 file）。",
                    "请选择旧 config.xlsx 上传，或传入 template=default 导入默认模板。",
                    field="file",
                )
            suffix = Path(filename).suffix.lower()
            if suffix != ".xlsx":
                raise ApiError(400, "UNSUPPORTED_FILE_TYPE", "仅支持 .xlsx 格式的 config 文件。", "请在 Excel/WPS 中另存为 .xlsx 后上传。", field="file", value=filename)
            if upload.size_bytes <= 0:
                raise ApiError(400, "EMPTY_FILE", "上传的文件内容为空。", "请选择有效的 config.xlsx 后重试。", field="file")
            result = rules_service.import_config(
                ctx,
                conn,
                upload.data,
                owner=owner,
                name=name,
                enabled=enabled,
                filename=filename,
            )
            return result
        finally:
            conn.close()

    @router.get("/api/v1/config/export")
    def config_export(ctx, req):
        from ..app import Response

        ruleset_id = req.query_one("ruleset_id")
        owner = req.query_one("owner")
        fmt = (req.query_one("format") or "xlsx").strip().lower()
        if fmt not in ("xlsx", "json"):
            raise ApiError(400, "BAD_REQUEST", "format 只能是 xlsx 或 json。", "请使用 format=xlsx 或 format=json。", field="format")
        conn = ctx.open_db(read_only=True)
        try:
            ruleset, data = rules_service.export_config(conn, ruleset_id=ruleset_id, owner=owner)
            if fmt == "json":
                return {"ruleset": ruleset}
            filename = import_common.sanitize_filename(f"config_{ruleset.get('owner') or OWNER_COMMON}_v{ruleset.get('ver')}.xlsx")
            headers = {
                "Content-Disposition": f"attachment; filename=\"{filename}\"",
                "X-AOAS-File-SHA256": import_common.sha256_bytes(data),
            }
            return Response(status=200, body=data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers=headers)
        finally:
            conn.close()
